#!/usr/bin/env python3
"""
MODO DÍA D ("AL SEGUNDO") - Ejecución local desde tu PC e IP doméstica.

Usar SOLO cuando ya sepamos la fecha/hora de venta o en los días clave.
Revisa la ficha oficial cada 15 segundos (con pequeño jitter aleatorio):
  - Si desaparece 'Próximamente', aparece botón de compra/cola o cambia el contenido:
    1) Hace sonar una alarma sonora repetida en Windows.
    2) Abre automáticamente la URL oficial en tu navegador.
    3) Envía alerta URGENTE por Telegram, ntfy y Gmail (si configuraste .env).
"""

from __future__ import annotations

import argparse
import random
import sys
import time
import webbrowser
from datetime import datetime

from monitor import (
    EVENT_URL,
    Alert,
    dispatch_alert,
    fetch_url,
    parse_event_page,
)


def play_alarm(beeps: int = 8) -> None:
    try:
        import winsound

        for _ in range(beeps):
            winsound.Beep(1400, 250)
            winsound.Beep(1900, 250)
    except Exception:
        # Fallback terminal bell
        for _ in range(beeps):
            print("\a", end="", flush=True)
            time.sleep(0.3)


def main() -> int:
    parser = argparse.ArgumentParser(description="Modo Sprint Día D (chequeo rápido local cada ~15 s)")
    parser.add_argument("--interval", type=int, default=15, help="Segundos entre comprobaciones (por defecto 15)")
    parser.add_argument("--no-browser", action="store_true", help="No abrir el navegador automáticamente")
    args = parser.parse_args()

    print("=== MODO DÍA D ACTIVADO ===")
    print(f"Vigilando cada ~{args.interval}s: {EVENT_URL}")
    print("Pulsa Ctrl+C para detener.\n")

    baseline = None
    opened_once = False

    while True:
        now = datetime.now().strftime("%H:%M:%S")
        try:
            res = fetch_url(EVENT_URL, allow_playwright=False)
            current = parse_event_page(res.text)

            if baseline is None:
                baseline = current
                status = ", ".join(current["coming_soon_texts"]) or "SIN BOTÓN PRÓXIMAMENTE"
                print(f"[{now}] BASELINE OK | Botón: {status} | Enlaces compra: {len(current['buy_signals'])}")
            else:
                changed_button = baseline["has_coming_soon"] and not current["has_coming_soon"]
                new_buy = set(current["buy_signals"]) - set(baseline["buy_signals"])
                changed_text = current["content_hash"] != baseline["content_hash"]

                if changed_button or new_buy or changed_text:
                    reason = (
                        "¡BOTÓN DE COMPRA / COLA DETECTADO!"
                        if (changed_button or new_buy)
                        else "¡CAMBIO EN EL TEXTO DE LA FICHA!"
                    )
                    target_url = EVENT_URL
                    if new_buy:
                        first_sig = sorted(new_buy)[0]
                        if " -> http" in first_sig:
                            target_url = first_sig.split(" -> ")[-1]

                    print(f"\n🚨🚨🚨 [{now}] {reason} 🚨🚨🚨")
                    print(f"URL: {target_url}\n")

                    if not args.no_browser and not opened_once:
                        webbrowser.open(target_url)
                        opened_once = True

                    alert = Alert(
                        source="sprint_local",
                        severity="urgent" if (changed_button or new_buy) else "high",
                        title=f"MODO DÍA D: {reason}",
                        body=f"Detectado desde tu PC a las {now}.\nEnlace: {target_url}",
                        url=target_url,
                    )
                    dispatch_alert(alert, dry_run=False)
                    play_alarm(beeps=10)
                    baseline = current
                else:
                    status = ", ".join(current["coming_soon_texts"]) or "Activo"
                    print(f"[{now}] OK | Estado: {status} | Sin cambios")
        except KeyboardInterrupt:
            print("\nDetenido por el usuario.")
            return 0
        except Exception as exc:
            print(f"[{now}] WARN: {exc}")

        jitter = random.uniform(-2.0, 2.0)
        sleep_s = max(5.0, args.interval + jitter)
        try:
            time.sleep(sleep_s)
        except KeyboardInterrupt:
            print("\nDetenido por el usuario.")
            return 0


if __name__ == "__main__":
    sys.exit(main())
