#!/usr/bin/env python3
"""
Radar 24/7 de entradas España vs Francia (25 de marzo de 2027 - Mestalla).

Vigila 5 fuentes reales de forma independiente:
  1. Ficha exacta del partido en tickets.rfef.es (cambio de botón 'Próximamente' o texto de precios/fechas).
  2. Portada + sección Absoluta Masculina + sitemap-0.xml de tickets.rfef.es (nuevas tarjetas o URLs de preventa).
  3. Noticias oficiales de la RFEF (rfef.es/es/noticias).
  4. Noticias oficiales del Valencia CF (valenciacf.com/noticias) para preventa de socios.
  5. Prensa en tiempo real vía Google News RSS (filtraciones y fechas previas).

Incluye:
  - Impersonación TLS de Chrome real (curl_cffi) con fallback automático a Playwright si Cloudflare reta.
  - Sistema anti-ceguera (healthcheck): alerta si una fuente falla 3 veces seguidas.
  - Alertas simultáneas por Telegram, ntfy.sh (con prioridad urgent si abre taquilla) y Gmail SMTP.
"""

from __future__ import annotations

import argparse
import difflib
import email.utils
import hashlib
import html
import json
import os
import re
import smtplib
import sys
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from dotenv import load_dotenv

# Cargar variables locales si existe .env
load_dotenv()

STATE_FILE = Path(__file__).parent / "state.json"

EVENT_URL = "https://tickets.rfef.es/evento/espana-francia-uefa-nations-league-sam-2027-03-25/"
TICKETS_HOME_URL = "https://tickets.rfef.es/"
TICKETS_ABSOLUTA_URL = "https://tickets.rfef.es/seleccion/seleccion-absoluta-masculina/"
TICKETS_SITEMAP_URL = "https://tickets.rfef.es/sitemap-0.xml"
RFEF_NEWS_URLS = [
    "https://rfef.es/es/noticias",
    "https://rfef.es/es/noticias?title=entradas",
    "https://rfef.es/es/noticias?title=Mestalla",
]
VCF_NEWS_URL = "https://www.valenciacf.com/noticias"
GOOGLE_NEWS_RSS_URLS = [
    "https://news.google.com/rss/search?q=entradas+Espa%C3%B1a+Francia+Mestalla&hl=es&gl=ES&ceid=ES:es",
    "https://news.google.com/rss/search?q=preventa+entradas+Espa%C3%B1a+Francia+RFEF&hl=es&gl=ES&ceid=ES:es",
    "https://news.google.com/rss/search?q=tickets.rfef.es+Francia+OR+Mestalla&hl=es&gl=ES&ceid=ES:es",
]

FAILURE_ALERT_THRESHOLD = 3
HEARTBEAT_INTERVAL_DAYS = 14

CLOUDFLARE_MARKERS = (
    "just a moment...",
    "checking your browser",
    "attention required! | cloudflare",
    "cf-browser-verification",
    "enable javascript and cookies to continue",
    "verify you are human",
)

BUY_KEYWORDS = (
    "comprar",
    "buy",
    "adquirir",
    "sacar entradas",
    "venta abierta",
    "cola virtual",
    "queue",
    "preventa",
    "onebox",
    "proticketing",
    "entradas.com",
    "checkout",
)

COMMON_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}


class SourceFetchError(Exception):
    """Error al descargar o validar una fuente."""


@dataclass
class Alert:
    source: str
    severity: str  # "urgent" | "high" | "normal" | "health"
    title: str
    body: str
    url: str = EVENT_URL


@dataclass
class FetchResult:
    url: str
    status_code: int
    text: str
    used_playwright: bool = False


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_text(text: str) -> str:
    """Minúsculas, sin tildes y espacios colapsados para matching robusto."""
    text = text.lower()
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text).strip()


def clean_display_text(text: str) -> str:
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_cloudflare_block(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        return True
    sample = body[:4000].lower()
    return any(marker in sample for marker in CLOUDFLARE_MARKERS)


def fetch_with_playwright(url: str, timeout_ms: int = 25000) -> FetchResult:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SourceFetchError("Playwright no está instalado para fallback anti-Cloudflare") from exc

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            locale="es-ES",
            timezone_id="Europe/Madrid",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(3000)
            content = page.content()
            status = response.status if response else 200
            if is_cloudflare_block(status, content):
                # Espera adicional breve por si el JS challenge está resolviendo
                page.wait_for_timeout(5000)
                content = page.content()
            if is_cloudflare_block(status, content):
                raise SourceFetchError(f"Cloudflare bloqueó incluso con Playwright (HTTP {status})")
            return FetchResult(url=page.url, status_code=status, text=content, used_playwright=True)
        finally:
            browser.close()


def fetch_url(url: str, allow_playwright: bool = True, is_xml: bool = False) -> FetchResult:
    last_err: Exception | None = None
    try:
        resp = cffi_requests.get(
            url,
            headers=COMMON_HEADERS,
            impersonate="chrome",
            timeout=20,
            allow_redirects=True,
        )
        if not is_cloudflare_block(resp.status_code, resp.text) and 200 <= resp.status_code < 300:
            return FetchResult(url=str(resp.url), status_code=resp.status_code, text=resp.text)
        last_err = SourceFetchError(f"HTTP {resp.status_code} o reto Cloudflare en {url}")
    except Exception as exc:
        last_err = exc

    if allow_playwright and not is_xml:
        return fetch_with_playwright(url)

    raise SourceFetchError(str(last_err))


# ---------------------------------------------------------------------------
# PARSERS DE LAS 5 FUENTES
# ---------------------------------------------------------------------------


def parse_event_page(html_text: str) -> dict[str, Any]:
    soup = BeautifulSoup(html_text, "lxml")
    detail = soup.select_one("article.evento-detail") or soup.select_one("main") or soup

    # Botón 'Próximamente'
    coming_soon_nodes = detail.select(".btn-coming-soon-summary, .btn-coming-soon")
    coming_soon_texts = [clean_display_text(n.get_text(" ")) for n in coming_soon_nodes if n.get_text(strip=True)]

    # Enlaces y botones dentro de la ficha
    action_links: list[dict[str, str]] = []
    seen_links: set[tuple[str, str]] = set()
    for el in detail.select("a[href], button"):
        txt = clean_display_text(el.get_text(" "))
        href = el.get("href", "").strip() if el.name == "a" else ""
        if href:
            href = urllib.parse.urljoin(EVENT_URL, href)
        # Ignorar enlaces de navegación internos genéricos sin relevancia
        if href.rstrip("/") in {
            "https://tickets.rfef.es",
            "https://tickets.rfef.es/seleccion/seleccion-absoluta-masculina",
            EVENT_URL.rstrip("/"),
        }:
            continue
        if not txt and not href:
            continue
        key = (txt, href)
        if key not in seen_links:
            seen_links.add(key)
            action_links.append({"text": txt, "href": href})

    content_node = detail.select_one(".evento-content") or detail
    content_text = clean_display_text(content_node.get_text("\n"))
    full_detail_text = clean_display_text(detail.get_text("\n"))

    # Validar que realmente descargamos la ficha y no una página de error
    norm_full = normalize_text(full_detail_text)
    if "francia" not in norm_full and "mestalla" not in norm_full:
        raise SourceFetchError("La ficha descargada no contiene 'Francia' ni 'Mestalla' (posible página intermedia)")

    buy_signals: list[str] = []
    for item in action_links:
        combined = normalize_text(f"{item['text']} {item['href']}")
        if any(kw in combined for kw in BUY_KEYWORDS):
            buy_signals.append(f"{item['text']} -> {item['href']}".strip(" ->"))

    has_coming_soon = any("proximamente" in normalize_text(t) for t in coming_soon_texts)

    return {
        "has_coming_soon": has_coming_soon,
        "coming_soon_texts": coming_soon_texts,
        "action_links": action_links,
        "buy_signals": buy_signals,
        "content_text": content_text,
        "content_hash": sha256_text(content_text),
        "detail_hash": sha256_text(full_detail_text),
    }


def check_event_page(state: dict[str, Any], allow_playwright: bool) -> list[Alert]:
    res = fetch_url(EVENT_URL, allow_playwright=allow_playwright)
    current = parse_event_page(res.text)
    prev = state.setdefault("event_page", {})
    alerts: list[Alert] = []

    if prev:
        prev_coming = prev.get("has_coming_soon", True)
        prev_buy = set(prev.get("buy_signals", []))
        curr_buy = set(current["buy_signals"])
        new_buy = sorted(curr_buy - prev_buy)

        prev_links = {(l["text"], l["href"]) for l in prev.get("action_links", [])}
        curr_links = {(l["text"], l["href"]) for l in current["action_links"]}
        new_links = sorted(curr_links - prev_links)

        # 1) Apertura real / cambio de botón Próximamente
        if (prev_coming and not current["has_coming_soon"]) or new_buy:
            details = []
            if prev_coming and not current["has_coming_soon"]:
                details.append("¡Ha desaparecido el botón 'Próximamente' en la ficha oficial!")
            if new_buy:
                details.append("Nuevos enlaces/botones de compra detectados:\n- " + "\n- ".join(new_buy))
            elif new_links:
                formatted = [f"{t} ({h})" for t, h in new_links]
                details.append("Nuevos enlaces en la ficha:\n- " + "\n- ".join(formatted))
            alerts.append(
                Alert(
                    source="ticket_event_page",
                    severity="urgent",
                    title="¡POSIBLE APERTURA DE ENTRADAS! España vs Francia (Mestalla)",
                    body="\n\n".join(details) + f"\n\nEntra YA: {EVENT_URL}",
                    url=new_buy[0].split(" -> ")[-1] if new_buy and "http" in new_buy[0] else EVENT_URL,
                )
            )
        # 2) Cambio de texto en la ficha (precios, fechas, preventa...)
        elif current["content_hash"] != prev.get("content_hash"):
            old_lines = prev.get("content_text", "").splitlines()
            new_lines = current["content_text"].splitlines()
            diff_lines = [
                line[2:]
                for line in difflib.ndiff(old_lines, new_lines)
                if line.startswith("+ ")
            ]
            diff_preview = "\n".join(diff_lines[:15]) if diff_lines else current["content_text"][:600]
            body = f"La RFEF ha actualizado la ficha oficial del partido.\n\nTexto nuevo detectado:\n{diff_preview}"
            if new_links:
                body += "\n\nNuevos enlaces:\n" + "\n".join(f"- {t}: {h}" for t, h in new_links)
            alerts.append(
                Alert(
                    source="ticket_event_page",
                    severity="high",
                    title="Actualización en la ficha oficial España vs Francia (posibles fechas/precios)",
                    body=body,
                    url=EVENT_URL,
                )
            )
        elif new_links:
            formatted = "\n".join(f"- {t}: {h}" for t, h in new_links)
            alerts.append(
                Alert(
                    source="ticket_event_page",
                    severity="high",
                    title="Nuevo enlace añadido en la ficha España vs Francia",
                    body=f"Han aparecido nuevos enlaces/botones en la ficha oficial:\n{formatted}",
                    url=EVENT_URL,
                )
            )

    state["event_page"] = current
    return alerts


def parse_ticket_cards(html_text: str, base_url: str) -> dict[str, dict[str, str]]:
    soup = BeautifulSoup(html_text, "lxml")
    cards: dict[str, dict[str, str]] = {}
    for card in soup.select("article.event-card"):
        text = clean_display_text(card.get_text(" "))
        norm = normalize_text(text)
        if "francia" not in norm and "mestalla" not in norm:
            continue
        link_el = card.select_one("h3.card-title a[href], a[href]")
        href = urllib.parse.urljoin(base_url, link_el["href"]) if link_el and link_el.get("href") else base_url
        status_el = card.select_one(".btn-coming-soon, .btn-buy, a.btn, button")
        status_text = clean_display_text(status_el.get_text(" ")) if status_el else ""
        action_href = ""
        if status_el and status_el.name == "a" and status_el.get("href"):
            action_href = urllib.parse.urljoin(base_url, status_el["href"])
        cards[href] = {
            "href": href,
            "status": status_text,
            "action_href": action_href,
            "text": text,
            "hash": sha256_text(f"{status_text}|{action_href}|{text}"),
        }
    return cards


def check_ticket_catalog(state: dict[str, Any], allow_playwright: bool) -> list[Alert]:
    alerts: list[Alert] = []
    prev = state.setdefault("ticket_catalog", {})

    # 2A) Tarjetas en portada y en Absoluta Masculina
    merged_cards: dict[str, dict[str, str]] = {}
    for page_url in (TICKETS_HOME_URL, TICKETS_ABSOLUTA_URL):
        res = fetch_url(page_url, allow_playwright=allow_playwright)
        merged_cards.update(parse_ticket_cards(res.text, page_url))

    if not merged_cards:
        raise SourceFetchError(
            "No se encontró ninguna tarjeta de España/Francia en tickets.rfef.es (posible bloqueo o cambio de DOM)"
        )

    # 2B) Sitemap-0.xml para detectar URLs nuevas de preventa/evento
    sitemap_res = fetch_url(TICKETS_SITEMAP_URL, allow_playwright=False, is_xml=True)
    relevant_urls: list[str] = []
    try:
        root = ET.fromstring(sitemap_res.text)
        for loc in root.iter():
            if loc.tag.endswith("loc") and loc.text:
                u = loc.text.strip()
                nu = normalize_text(u)
                if any(k in nu for k in ("francia", "mestalla", "valencia", "preventa", "socios", "nations")):
                    relevant_urls.append(u)
    except ET.ParseError as exc:
        raise SourceFetchError(f"Error parseando sitemap-0.xml: {exc}") from exc

    relevant_urls = sorted(set(relevant_urls))

    if prev:
        prev_cards = prev.get("cards", {})
        for href, card in merged_cards.items():
            if href not in prev_cards:
                alerts.append(
                    Alert(
                        source="ticket_catalog",
                        severity="urgent",
                        title="Nueva tarjeta de España/Francia detectada en tickets.rfef.es",
                        body=f"Se ha publicado una nueva tarjeta en taquilla:\n{card['text']}\nEstado: {card['status']}\nEnlace: {href}",
                        url=card["action_href"] or href,
                    )
                )
            elif card["hash"] != prev_cards[href].get("hash"):
                old_status = prev_cards[href].get("status", "")
                sev = "urgent" if normalize_text(old_status) != normalize_text(card["status"]) else "high"
                alerts.append(
                    Alert(
                        source="ticket_catalog",
                        severity=sev,
                        title="Cambio en la tarjeta de España vs Francia en tickets.rfef.es",
                        body=(
                            f"Estado anterior: {old_status or '(vacío)'}\n"
                            f"Estado nuevo: {card['status'] or '(vacío)'}\n"
                            f"Texto tarjeta: {card['text']}"
                        ),
                        url=card["action_href"] or href,
                    )
                )

        prev_urls = set(prev.get("sitemap_urls", []))
        new_urls = sorted(set(relevant_urls) - prev_urls)
        if new_urls:
            alerts.append(
                Alert(
                    source="ticket_catalog",
                    severity="urgent",
                    title="Nueva URL detectada en el sitemap de tickets.rfef.es",
                    body="Han aparecido nuevas URLs relacionadas en sitemap-0.xml:\n- " + "\n- ".join(new_urls),
                    url=new_urls[0],
                )
            )

    state["ticket_catalog"] = {
        "cards": merged_cards,
        "sitemap_urls": relevant_urls,
    }
    return alerts


def matches_rfef_news(text: str) -> bool:
    norm = normalize_text(text)
    match_terms = ("francia", "mestalla", "valencia", "nations", "cuartos")
    ticket_terms = (
        "entrada",
        "entradas",
        "preventa",
        "venta",
        "taquilla",
        "localidad",
        "localidades",
        "precio",
        "precios",
        "socio",
        "socios",
        "abonado",
        "abonados",
        "tickets",
    )
    has_match = any(t in norm for t in match_terms)
    has_ticket = any(t in norm for t in ticket_terms)
    if has_match and has_ticket:
        return True
    if "francia" in norm and "mestalla" in norm:
        return True
    return False


def check_rfef_news(state: dict[str, Any], allow_playwright: bool) -> list[Alert]:
    articles: list[dict[str, str]] = []
    seen_local: set[str] = set()

    for page_url in RFEF_NEWS_URLS:
        res = fetch_url(page_url, allow_playwright=allow_playwright)
        soup = BeautifulSoup(res.text, "lxml")
        found_on_page = 0

        for art in soup.select("article.node--type-noticias"):
            links = art.select("a[href*='/noticias/']")
            if not links:
                continue
            # En Drupal el primer enlace suele envolver la imagen (sin texto); priorizamos el enlace con titular
            chosen = next((a for a in links if clean_display_text(a.get_text(" "))), links[0])
            href = chosen.get("href", "").strip()
            if not href:
                continue
            url = urllib.parse.urljoin(page_url, href)
            found_on_page += 1
            if url in seen_local:
                continue
            seen_local.add(url)
            title = clean_display_text(chosen.get_text(" ")) or clean_display_text(art.get_text(" "))[:140]
            summary_el = art.select_one(".field--name-field-entradilla")
            summary = clean_display_text(summary_el.get_text(" ")) if summary_el else ""
            card_full_text = clean_display_text(art.get_text(" "))
            if matches_rfef_news(card_full_text):
                articles.append({"url": url, "title": title, "summary": summary})

        # Fallback si Drupal cambia las clases de artículo
        if found_on_page == 0:
            for link_el in soup.select("a[href*='/es/noticias/']"):
                url = urllib.parse.urljoin(page_url, link_el["href"].strip())
                title = clean_display_text(link_el.get_text(" "))
                if len(title) < 15 or url in seen_local:
                    continue
                seen_local.add(url)
                if matches_rfef_news(title):
                    articles.append({"url": url, "title": title, "summary": ""})

    if not seen_local:
        raise SourceFetchError("No se encontraron noticias en rfef.es/es/noticias (posible cambio de DOM o bloqueo)")

    prev_seen = set(state.get("rfef_news_seen", []))
    is_initialized = "rfef_news_seen" in state
    alerts: list[Alert] = []

    for item in articles:
        if item["url"] not in prev_seen:
            if is_initialized:
                alerts.append(
                    Alert(
                        source="rfef_news",
                        severity="high",
                        title=f"Noticia RFEF: {item['title']}",
                        body=(f"{item['summary']}\n\n" if item["summary"] else "") + f"Leer comunicado: {item['url']}",
                        url=item["url"],
                    )
                )
            prev_seen.add(item["url"])

    state["rfef_news_seen"] = sorted(prev_seen)
    return alerts


def matches_vcf_news(text: str) -> bool:
    norm = normalize_text(text)
    spain_terms = ("espana", "seleccion", "rfef", "francia", "nations")
    ticket_terms = ("entrada", "entradas", "preventa", "venta", "socio", "socios", "abonado", "abonados", "tickets", "taquilla")
    if any(s in norm for s in spain_terms) and any(t in norm for t in ticket_terms):
        return True
    if "espana" in norm and "francia" in norm:
        return True
    return False


def check_vcf_news(state: dict[str, Any], allow_playwright: bool) -> list[Alert]:
    res = fetch_url(VCF_NEWS_URL, allow_playwright=allow_playwright)
    soup = BeautifulSoup(res.text, "lxml")

    articles: list[dict[str, str]] = []
    seen_local: set[str] = set()

    for card in soup.select("article.media.newsblock"):
        link_el = card.select_one("h2.newsblock__title a[href]") or next(
            (a for a in card.select("a[href]") if clean_display_text(a.get_text(" "))), None
        )
        if not link_el or not link_el.get("href"):
            continue
        url = urllib.parse.urljoin(VCF_NEWS_URL, link_el["href"].strip())
        if url in seen_local:
            continue
        seen_local.add(url)
        title = clean_display_text(link_el.get_text(" "))
        date_el = card.select_one("em.newsblock__date")
        date_str = clean_display_text(date_el.get_text(" ")) if date_el else ""
        if matches_vcf_news(clean_display_text(card.get_text(" "))):
            articles.append({"url": url, "title": title, "date": date_str})

    if not seen_local:
        raise SourceFetchError("No se encontraron noticias en valenciacf.com/noticias")

    prev_seen = set(state.get("vcf_news_seen", []))
    is_initialized = "vcf_news_seen" in state
    alerts: list[Alert] = []

    for item in articles:
        if item["url"] not in prev_seen:
            if is_initialized:
                alerts.append(
                    Alert(
                        source="valenciacf_news",
                        severity="high",
                        title=f"Noticia Valencia CF (posible preventa socios): {item['title']}",
                        body=f"Fecha: {item['date']}\nEnlace: {item['url']}",
                        url=item["url"],
                    )
                )
            prev_seen.add(item["url"])

    state["vcf_news_seen"] = sorted(prev_seen)
    return alerts


def check_press_rss(state: dict[str, Any]) -> list[Alert]:
    prev_seen = set(state.get("press_rss_seen", []))
    is_initialized = "press_rss_seen" in state
    alerts: list[Alert] = []
    cutoff = utc_now() - timedelta(days=7)

    total_items = 0
    for rss_url in GOOGLE_NEWS_RSS_URLS:
        res = fetch_url(rss_url, allow_playwright=False, is_xml=True)
        try:
            root = ET.fromstring(res.text)
        except ET.ParseError as exc:
            raise SourceFetchError(f"Error parseando Google News RSS: {exc}") from exc

        for item in root.findall(".//item"):
            total_items += 1
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            source_name = (item.findtext("source") or "Prensa").strip()

            if not title or not link:
                continue

            # Ignorar noticias de más de 7 días para evitar ruido histórico
            if pub_raw:
                try:
                    pub_dt = email.utils.parsedate_to_datetime(pub_raw)
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                    if pub_dt < cutoff:
                        continue
                except Exception:
                    pass

            norm_title = normalize_text(title)
            has_match = ("francia" in norm_title) or ("mestalla" in norm_title)
            has_ticket = any(k in norm_title for k in ("entrada", "entradas", "preventa", "venta", "taquilla", "precio", "tickets"))
            if not (has_match and has_ticket):
                continue

            fp = sha256_text(norm_title)[:16]
            if fp not in prev_seen:
                if is_initialized:
                    alerts.append(
                        Alert(
                            source="press_rss",
                            severity="normal",
                            title=f"Prensa ({source_name}): {title}",
                            body=f"Publicado: {pub_raw}\nEnlace: {link}",
                            url=link,
                        )
                    )
                prev_seen.add(fp)

    if total_items == 0:
        raise SourceFetchError("Google News RSS devolvió 0 artículos")

    # Mantener el set acotado a los últimos 300 hashes
    state["press_rss_seen"] = sorted(prev_seen)[-300:]
    return alerts


# ---------------------------------------------------------------------------
# NOTIFICACIONES (TELEGRAM + NTFY + GMAIL)
# ---------------------------------------------------------------------------


def send_telegram(alert: Alert) -> tuple[bool, str]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False, "TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID no configurados"

    prefix = {
        "urgent": "🚨🚨 [URGENTE - TAQUILLA]",
        "high": "🔔 [AVISO OFICIAL]",
        "normal": "📰 [PRENSA]",
        "health": "⚠️ [SALUD RADAR]",
    }.get(alert.severity, "🔔 [ALERTA]")

    text = (
        f"<b>{html.escape(prefix)}</b>\n"
        f"<b>{html.escape(alert.title)}</b>\n\n"
        f"{html.escape(alert.body)}\n\n"
        f"🔗 <a href=\"{html.escape(alert.url)}\">Abrir enlace directo</a>"
    )
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = cffi_requests.post(
        api_url,
        json={
            "chat_id": chat_id,
            "text": text[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        },
        timeout=15,
    )
    if resp.status_code == 200:
        return True, "OK"
    return False, f"HTTP {resp.status_code}: {resp.text[:200]}"


def send_ntfy(alert: Alert) -> tuple[bool, str]:
    topic = os.getenv("NTFY_TOPIC", "").strip()
    if not topic:
        return False, "NTFY_TOPIC no configurado"

    priority_map = {
        "urgent": "urgent",
        "high": "high",
        "normal": "default",
        "health": "low",
    }
    tags_map = {
        "urgent": "rotating_light,soccer,ticket",
        "high": "mega,soccer",
        "normal": "newspaper,soccer",
        "health": "warning",
    }
    # Cabeceras HTTP deben ir en latin-1/ASCII seguro; el cuerpo admite UTF-8 completo
    safe_title = alert.title.encode("latin-1", "ignore").decode("latin-1").strip() or "Alerta Entradas RFEF"
    url = f"https://ntfy.sh/{urllib.parse.quote(topic, safe='')}"
    headers = {
        "Title": safe_title[:120],
        "Priority": priority_map.get(alert.severity, "default"),
        "Tags": tags_map.get(alert.severity, "soccer"),
        "Click": alert.url,
    }
    resp = cffi_requests.post(
        url,
        data=alert.body.encode("utf-8"),
        headers=headers,
        timeout=15,
    )
    if 200 <= resp.status_code < 300:
        return True, "OK"
    return False, f"HTTP {resp.status_code}: {resp.text[:200]}"


def send_gmail(alert: Alert) -> tuple[bool, str]:
    user = os.getenv("GMAIL_USER", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    if not user or not password:
        return False, "GMAIL_USER o GMAIL_APP_PASSWORD no configurados"

    subject_tag = {
        "urgent": "[URGENTE ENTRADAS]",
        "high": "[ALERTA ENTRADAS]",
        "normal": "[ALERTA ENTRADAS - PRENSA]",
        "health": "[SALUD RADAR ENTRADAS]",
    }.get(alert.severity, "[ALERTA ENTRADAS]")

    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = user
    msg["Subject"] = f"{subject_tag} {alert.title}"
    msg.set_content(
        f"{alert.title}\n"
        f"{'=' * len(alert.title)}\n\n"
        f"{alert.body}\n\n"
        f"Enlace directo: {alert.url}\n"
        f"Fuente: {alert.source}\n"
        f"Hora UTC: {utc_now().strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
    )

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)
    return True, "OK"


def dispatch_alert(alert: Alert, dry_run: bool = False) -> dict[str, tuple[bool, str]]:
    if dry_run:
        print(f"[DRY-RUN][{alert.severity.upper()}][{alert.source}] {alert.title}\n{alert.body}\nURL: {alert.url}\n")
        return {"dry_run": (True, "Simulado")}

    results: dict[str, tuple[bool, str]] = {}
    for name, sender in (("telegram", send_telegram), ("ntfy", send_ntfy), ("gmail", send_gmail)):
        try:
            ok, info = sender(alert)
            results[name] = (ok, info)
            print(f"  -> {name}: {'OK' if ok else 'SKIP/ERR'} ({info})")
        except Exception as exc:
            results[name] = (False, str(exc))
            print(f"  -> {name}: ERROR ({exc})")
    return results


# ---------------------------------------------------------------------------
# ESTADO Y SALUD (ANTI-CEGUERA + HEARTBEAT ANTI-PAUSA GITHUB)
# ---------------------------------------------------------------------------


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("[WARN] state.json corrupto, reiniciando estado.")
    return {}


def save_state(state: dict[str, Any]) -> None:
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def update_health(state: dict[str, Any], source: str, ok: bool, error_msg: str = "") -> Alert | None:
    health = state.setdefault("health", {})
    entry = health.setdefault(source, {"consecutive_failures": 0, "alerted": False, "last_error": ""})

    if ok:
        was_alerted = entry.get("alerted", False)
        entry["consecutive_failures"] = 0
        entry["alerted"] = False
        entry["last_error"] = ""
        if was_alerted:
            return Alert(
                source=source,
                severity="health",
                title=f"Fuente recuperada: {source}",
                body=f"La fuente '{source}' vuelve a responder con normalidad.",
                url=EVENT_URL,
            )
        return None

    entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
    entry["last_error"] = error_msg[:300]
    if entry["consecutive_failures"] >= FAILURE_ALERT_THRESHOLD and not entry.get("alerted", False):
        entry["alerted"] = True
        return Alert(
            source=source,
            severity="health",
            title=f"Posible bloqueo o fallo repetido en {source}",
            body=(
                f"La fuente '{source}' ha fallado {entry['consecutive_failures']} veces seguidas.\n"
                f"Último error: {entry['last_error']}\n\n"
                "Revisa GitHub Actions para asegurarte de que Cloudflare no esté bloqueando esta fuente."
            ),
            url=EVENT_URL,
        )
    return None


def maybe_update_heartbeat(state: dict[str, Any]) -> None:
    """Actualiza una marca cada 14 días para que GitHub Actions no pause el cron por inactividad (60 días)."""
    today_str = utc_now().strftime("%Y-%m-%d")
    last_hb = state.get("last_heartbeat_date")
    if not last_hb:
        state["last_heartbeat_date"] = today_str
        return
    try:
        last_dt = datetime.strptime(last_hb, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if (utc_now() - last_dt).days >= HEARTBEAT_INTERVAL_DAYS:
            state["last_heartbeat_date"] = today_str
    except ValueError:
        state["last_heartbeat_date"] = today_str


def main() -> int:
    parser = argparse.ArgumentParser(description="Radar 24/7 entradas España vs Francia (Mestalla)")
    parser.add_argument(
        "--mode",
        choices=("cloud", "full"),
        default="full",
        help="cloud: vigila RFEF noticias + búsquedas, Valencia CF y Google News RSS (sin bloqueo datacenter en tickets.rfef.es); full: añade también tickets.rfef.es (ideal en IP doméstica)",
    )
    parser.add_argument("--init", action="store_true", help="Inicializa state.json con el estado actual sin enviar alertas")
    parser.add_argument("--dry-run", action="store_true", help="Ejecuta sin enviar alertas ni guardar cambios")
    parser.add_argument("--test", action="store_true", help="Envía una alerta de prueba a Telegram, ntfy y Gmail")
    parser.add_argument("--no-playwright", action="store_true", help="Desactiva el fallback de Playwright")
    args = parser.parse_args()

    if args.test:
        print("Enviando alerta de prueba a los canales configurados...")
        test_alert = Alert(
            source="test",
            severity="high",
            title="Prueba del Radar España vs Francia (Mestalla)",
            body=(
                "Si recibes este mensaje, tu sistema de alertas está conectado y funcionando.\n"
                "Vigila 24/7: ficha oficial, taquilla/sitemap RFEF, noticias RFEF, Valencia CF y prensa."
            ),
            url=EVENT_URL,
        )
        res = dispatch_alert(test_alert, dry_run=False)
        any_ok = any(ok for ok, _ in res.values())
        return 0 if any_ok else 1

    allow_playwright = not args.no_playwright
    state = {} if args.init else load_state()
    before_dump = json.dumps(state, ensure_ascii=False, sort_keys=True)

    checks = []
    if args.mode == "full":
        checks.extend(
            [
                ("ticket_event_page", lambda: check_event_page(state, allow_playwright)),
                ("ticket_catalog", lambda: check_ticket_catalog(state, allow_playwright)),
            ]
        )
    checks.extend(
        [
            ("rfef_news", lambda: check_rfef_news(state, allow_playwright)),
            ("valenciacf_news", lambda: check_vcf_news(state, allow_playwright)),
            ("press_rss", lambda: check_press_rss(state)),
        ]
    )

    all_alerts: list[Alert] = []
    for name, fn in checks:
        print(f"[CHECK] {name} ...")
        try:
            found = fn()
            health_alert = update_health(state, name, ok=True)
            print(f"  OK ({len(found)} alertas)")
            if not args.init:
                all_alerts.extend(found)
                if health_alert:
                    all_alerts.append(health_alert)
        except Exception as exc:
            print(f"  ERROR en {name}: {exc}")
            if not args.init:
                health_alert = update_health(state, name, ok=False, error_msg=str(exc))
                if health_alert:
                    all_alerts.append(health_alert)

    maybe_update_heartbeat(state)

    if args.init:
        save_state(state)
        print(f"\n[INIT] Estado base guardado en {STATE_FILE}.")
        return 0

    for alert in all_alerts:
        print(f"\n[ALERTA] ({alert.severity}) {alert.title}")
        dispatch_alert(alert, dry_run=args.dry_run)

    after_dump = json.dumps(state, ensure_ascii=False, sort_keys=True)
    if not args.dry_run and after_dump != before_dump:
        save_state(state)
        print(f"\n[STATE] Actualizado {STATE_FILE}.")
    else:
        print("\n[STATE] Sin cambios en el estado.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
