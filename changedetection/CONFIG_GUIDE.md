# Configuración exacta de changedetection.io (Capa Extra Visual + JS)

Puedes ejecutar `changedetection.io` en **local** (si instalas Docker Desktop, entrando en `changedetection/` y lanzando `docker compose up -d`, y abriendo `http://127.0.0.1:5000`) o en la **nube 24/7** (por ejemplo desplegando la plantilla oficial en Railway, Render o un VPS/Oracle Cloud).

## 1. Notificaciones globales (Settings → Notifications)
Pega estas 3 líneas (sustituyendo tus credenciales reales):

```text
tgram://TU_TELEGRAM_BOT_TOKEN/TU_TELEGRAM_CHAT_ID
ntfys://TU_NTFY_TOPIC/?priority=urgent
mailto://tu_correo:TU_GMAIL_APP_PASSWORD@gmail.com
```

## 2. Los 3 monitores exactos que debes crear

### Monitor 1 — Ficha exacta del partido (PRIORIDAD MÁXIMA)
- **URL:** `https://tickets.rfef.es/evento/espana-francia-uefa-nations-league-sam-2027-03-25/`
- **Fetch method:** `Playwright Chromium/Javascript`
- **Intervalo:** cada `5 minutos`
- **Filters & Triggers → CSS/JSONPath/XPath Filter:**
  ```text
  article.evento-detail
  ```
- **Objetivo:** te avisa con captura visual en cuanto cambie el texto de *"Próximamente se informará de los precios..."* o cambie el botón `Próximamente`.

### Monitor 2 — Noticias RFEF
- **URL:** `https://rfef.es/es/noticias`
- **Fetch method:** `Playwright Chromium/Javascript`
- **Intervalo:** cada `10 minutos`
- **Filters & Triggers → CSS Filter:**
  ```text
  article.node--type-noticias
  ```
- **Trigger/wait for text (una palabra por línea):**
  ```text
  Francia
  Mestalla
  ```

### Monitor 3 — Noticias Valencia CF (Preventa socios)
- **URL:** `https://www.valenciacf.com/noticias`
- **Fetch method:** `Basic fast Plaintext/HTTP` (no necesita JS)
- **Intervalo:** cada `15 minutos`
- **Filters & Triggers → CSS Filter:**
  ```text
  article.media.newsblock
  ```
- **Trigger/wait for text:**
  ```text
  España
  Selección
  Francia
  ```
