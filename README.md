# Radar Entradas España vs Francia (25 marzo 2027 · Mestalla)

Sistema automático 24/7 diseñado a medida para:
1. **Enterarte con días/horas de antelación** del calendario, precios y preventa (socios Valencia CF y venta general).
2. **Detectar al instante** cuando cambie el botón `Próximamente` en la ficha oficial `tickets.rfef.es`.

## Qué vigila (`monitor.py`)
1. **Ficha exacta del partido:** `https://tickets.rfef.es/evento/espana-francia-uefa-nations-league-sam-2027-03-25/` (detecta cualquier cambio en precios/calendario y en el botón `Próximamente` / enlaces de compra).
2. **Taquilla + Sitemap RFEF:** portada, `seleccion-absoluta-masculina` y `sitemap-0.xml` (caza nuevas URLs de preventa).
3. **Noticias oficiales RFEF:** `https://rfef.es/es/noticias`.
4. **Noticias Valencia CF:** `https://www.valenciacf.com/noticias` (preventa de 24h para socios).
5. **Prensa en tiempo real (Google News RSS):** filtraciones en prensa local y deportiva.

Además incluye:
- **Anti-ceguera:** si Cloudflare o un error tumban una fuente 3 veces seguidas, te envía una alerta técnica `[SALUD RADAR]`.
- **Anti-pausa GitHub Actions:** actualiza un *heartbeat* en `state.json` cada 14 días para que GitHub nunca desactive el `cron` por inactividad (límite de 60 días).

## Uso rápido en local
```bash
pip install -r requirements.txt
cp .env.example .env   # Rellena tus tokens
python monitor.py --test     # Probar Telegram, ntfy y Gmail
python monitor.py --init     # Guardar estado base actual
python monitor.py --dry-run  # Comprobar sin enviar alertas
```

## Modo Día D ("al segundo")
Cuando ya sepamos la fecha y hora exactas de venta:
```bash
python sprint_local.py --interval 15
```
Revisa la ficha oficial cada ~15 s desde tu IP doméstica, hace sonar alarma, abre el navegador automáticamente y te manda aviso urgente si cambia `Próximamente` o aparece enlace de compra/cola.

## Secrets necesarios en GitHub (`Settings → Secrets and variables → Actions`)
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `GMAIL_USER`
- `GMAIL_APP_PASSWORD`
- `NTFY_TOPIC`
