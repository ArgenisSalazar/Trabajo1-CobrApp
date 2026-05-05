# 🏋️ CobrApp — Sistema Automatizado de Gestión de Pagos Yape/Plin

**Curso:** Desarrollo de Soluciones en la Nube | TECSUP 2025  
**Alumno:** Argenis Salazar Sihuay | argenis.salazar.sihuay@gmail.com  
**GitHub:** [ArgenisSalazar](https://github.com/ArgenisSalazar)

---

## 📌 Descripción del Proyecto

**CobrApp** es una solución para **Academia Fitness Lima**, un gimnasio con más de 200 socios que cobra mensualidades mediante Yape y Plin. El proceso manual de registro generaba pérdidas de 2-3 horas diarias, pagos duplicados y desorden.

Este sistema automatiza el proceso completo:
- El socio envía su captura de pago al grupo de Telegram
- El bot descarga la imagen y la envía a la API Python para OCR
- Se extraen automáticamente: monto, nombre, fecha y tipo de pago
- Se registra en Google Sheets y se confirma al grupo en segundos
- Un dashboard web muestra todos los pagos del día en tiempo real

---

## 🛠️ Tecnologías Utilizadas

| Tecnología | Versión | Rol |
|------------|---------|-----|
| Docker Desktop | 24+ | Contenedorización |
| Docker Compose | v2 | Orquestación local |
| n8n | latest | Motor de automatización de flujos |
| Python / FastAPI | 3.11 / 0.111 | API REST + procesamiento OCR |
| Tesseract OCR | 5.x | Reconocimiento de texto en imágenes |
| OpenCV | 4.9 | Preprocesamiento de imágenes |
| Redis | 7-alpine | Deduplicación + pub/sub en tiempo real |
| Nginx | alpine | Servidor del dashboard web |
| Cloudflare Tunnel | latest | HTTPS público para webhooks de Telegram |
| Google Sheets API | v4 | Registro de pagos en la nube |
| Telegram Bot API | — | Recepción de imágenes y confirmaciones |

---

## 📁 Estructura del Proyecto

```
Trabajo1-CobrApp/
├── docker-compose.yml          # Orquestación de los 5 servicios
├── .env                        # Variables de entorno (NO subir a Git)
├── .env.example                # Plantilla de variables (SÍ subir a Git)
├── .gitignore
├── README.md
│
├── python-api/                 # Servicio de procesamiento OCR
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── main.py                 # FastAPI: endpoints OCR, pagos, SSE
│   └── requirements.txt
│
├── dashboard/                  # Panel web en tiempo real (valor agregado)
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── nginx.conf
│   └── index.html              # Dashboard con Chart.js y SSE
│
├── n8n-workflow/
│   └── cobrapp-workflow.json   # Flujo n8n listo para importar (11 nodos)
│
└── credentials/                # (NO subir a Git)
    └── google-credentials.json # JSON de cuenta de servicio Google Cloud
```

---

## 📐 Arquitectura del Sistema

```
[Socio del Gimnasio]
        │  Envía captura Yape/Plin
        ▼
[Grupo Telegram]
        │  Webhook HTTPS
        ▼
[Cloudflare Tunnel] ── HTTPS público → http://n8n:5678
        │
        ▼
[n8n :5678] ──── Motor de Automatización
        │
        ├─ Verifica que el mensaje tenga imagen
        ├─ Descarga imagen desde Telegram API
        ├─ POST /procesar-imagen → Python API
        │
        ▼
[Python FastAPI :8000]
        ├─ Hash SHA-256 → consulta Redis (¿duplicado?)
        ├─ Preprocesamiento OpenCV (escala grises, threshold adaptativo)
        ├─ OCR pass 1: imagen completa (psm 6)
        ├─ OCR pass 2: imagen invertida (para fondos oscuros)
        ├─ OCR pass 3: franja superior recortada (para monto grande S/XX de Yape)
        ├─ Parseo regex: monto, nombre, fecha, tipo (Yape/Plin)
        ├─ Persiste en pagos.json
        └─ Publica evento SSE → Dashboard en tiempo real
        │
        ▼
[Redis :6379] ── Guarda hash (TTL 24h) + pub/sub
        │
        ▼
[n8n continúa el flujo]
        ├─ ✅ Pago válido → Google Sheets + Confirmación Telegram
        └─ ❌ Inválido  → Notificación de error al usuario
        │
        ▼
[Dashboard :3000] ── Visualización en tiempo real (valor agregado)
```

---

## ✅ Pre-requisitos

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) 24+ instalado y ejecutándose
- [Git](https://git-scm.com/) instalado
- Cuenta de Google (Gmail personal, no institucional)
- Cuenta de Telegram

---

## 🚀 Instalación y Configuración

### 1. Clonar el repositorio

```bash
git clone https://github.com/ArgenisSalazar/cobrapp-automatizacion.git
cd cobrapp-automatizacion
```

### 2. Configurar variables de entorno

```bash
cp .env.example .env
```

Edita `.env` con tus valores. Los campos marcados con `⚠️` son obligatorios:

```env
# ── Telegram ──────────────────────────────────────
TELEGRAM_BOT_TOKEN=        # ⚠️ Token de @BotFather
TELEGRAM_CHAT_ID=          # ⚠️ ID del grupo (negativo, ej: -1003955340632)

# ── n8n ───────────────────────────────────────────
N8N_BASIC_AUTH_ACTIVE=true
N8N_BASIC_AUTH_USER=admin
N8N_BASIC_AUTH_PASSWORD=CobrApp2025!
N8N_PORT=5678
N8N_PROTOCOL=https
N8N_BLOCK_ENV_ACCESS_IN_NODE=false   # ⚠️ Necesario para que n8n lea $env.*

# ── Google Sheets ──────────────────────────────────
GOOGLE_SHEETS_ID=          # ⚠️ ID de tu hoja (parte de la URL)
GOOGLE_SHEET_NAME=Pagos
GOOGLE_CREDENTIALS_FILE=credentials/google-credentials.json

# ── Redis ─────────────────────────────────────────
REDIS_HOST=redis
REDIS_PORT=6379
REDIS_DEDUP_TTL=86400

# ── Puertos ───────────────────────────────────────
API_PORT=8000
DASHBOARD_PORT=3000
```

> **Nota sobre N8N_HOST y WEBHOOK_URL:** Estas variables se configuran **después** de levantar los servicios, una vez que obtengas la URL del tunnel de Cloudflare (ver paso 6).

### 3. Crear el Bot de Telegram

1. Abre Telegram → busca **@BotFather** → escribe `/newbot`
2. Guarda el token recibido en `TELEGRAM_BOT_TOKEN`
3. Agrega el bot al grupo del gimnasio como **administrador**
4. Obtén el CHAT_ID visitando:
   ```
   https://api.telegram.org/bot<TOKEN>/getUpdates
   ```
   Busca `"chat": {"id": -XXXXXXXXXX}` → ese número es tu `TELEGRAM_CHAT_ID`

### 4. Configurar Google Sheets

1. Ve a [Google Cloud Console](https://console.cloud.google.com/) con Gmail personal
2. Crea un proyecto llamado `CobrApp`
3. Habilita: **Google Sheets API** y **Google Drive API**
4. Crea una **Cuenta de Servicio** → descarga el JSON → renómbralo `google-credentials.json`
5. Cópialo a `./credentials/google-credentials.json`
6. Crea una hoja de cálculo con una pestaña llamada `Pagos` y estas columnas en la fila 1:

   ```
   Fecha | Hora | Nombre | Monto | Tipo | Operacion | Hash | Procesado_en
   ```
7. Comparte la hoja con el **email de la cuenta de servicio** (permisos de Editor)
8. Copia el ID de la hoja desde la URL:
   ```
   https://docs.google.com/spreadsheets/d/[ESTE_ES_EL_ID]/edit
   ```
   Y ponlo en `GOOGLE_SHEETS_ID` del `.env`

### 5. Levantar los servicios

```bash
docker compose up -d --build
```

Verificar que todos los contenedores estén `healthy`:

```bash
docker compose ps
```

Salida esperada:
```
NAME                  STATUS              PORTS
cobrapp_n8n           Up (healthy)        0.0.0.0:5678->5678/tcp
cobrapp_api           Up (healthy)        0.0.0.0:8000->8000/tcp
cobrapp_redis         Up (healthy)        0.0.0.0:6379->6379/tcp
cobrapp_dashboard     Up (healthy)        0.0.0.0:3000->80/tcp
cobrapp_tunnel        Up
```

### 6. Obtener la URL pública del Cloudflare Tunnel

El servicio `cloudflared` crea automáticamente un tunnel HTTPS gratuito. Para obtener la URL:

```bash
docker logs cobrapp_tunnel 2>&1 | grep "trycloudflare.com"
```

Verás una línea como:
```
https://xxxx-yyyy-zzzz.trycloudflare.com
```

Copia esa URL y actualiza tu `.env`:
```env
N8N_HOST=xxxx-yyyy-zzzz.trycloudflare.com
N8N_PROTOCOL=https
WEBHOOK_URL=https://xxxx-yyyy-zzzz.trycloudflare.com/
```

Luego reinicia n8n para aplicar los cambios:
```bash
docker compose restart n8n
```

> **Importante:** Esta URL cambia cada vez que reinicias el contenedor `cloudflared`. Si reinicias Docker, repite este paso y actualiza el webhook en n8n.

### 7. Importar el flujo en n8n

1. Abre http://localhost:5678 → usuario: `admin` / contraseña: `CobrApp2025!`
2. **Workflows → Import from file** → selecciona `n8n-workflow/cobrapp-workflow.json`
3. Configura las credenciales (aparecerán con ícono de advertencia):
   - **Telegram API** (2 nodos): pega tu Bot Token
   - **Google Sheets** (1 nodo): conecta con cuenta de servicio o OAuth
4. En el nodo **"Registrar en Google Sheets"**, verifica que:
   - El ID del documento apunte a tu hoja (usa `$env.GOOGLE_SHEETS_ID` o pega el ID directo)
   - La columna de matching esté configurada como **Hash**
5. Activa el workflow con el toggle **Active** (esquina superior derecha)

---

## 🔍 Verificación

| Servicio | URL | Credenciales |
|----------|-----|-------------|
| n8n | http://localhost:5678 | admin / CobrApp2025! |
| API Docs (Swagger) | http://localhost:8000/docs | — |
| Health Check | http://localhost:8000/health | — |
| Dashboard | http://localhost:3000 | — |

```bash
# Health check de la API
curl http://localhost:8000/health

# Probar OCR con imagen de prueba
curl -X POST http://localhost:8000/procesar-imagen \
  -F "file=@captura_yape.jpg"

# Ver pagos del día
curl http://localhost:8000/pagos

# Ver reporte total recaudado
curl http://localhost:8000/reporte
```

---

## 🌟 Mejoras de Valor Agregado

| Mejora | Descripción Técnica | Valor para el Cliente |
|--------|--------------------|-----------------------|
| Dashboard en tiempo real | SSE + Chart.js, actualización automática sin refrescar | El administrador ve los pagos sin abrir Telegram ni Excel |
| Detección de duplicados | Hash SHA-256 de cada imagen en Redis (TTL 24h) | Elimina el error más frecuente: cobrar dos veces el mismo pago |
| OCR en 3 pasadas | Pass 1: imagen completa; Pass 2: imagen invertida; Pass 3: franja superior recortada (10–40 %) con escala 3× para leer el monto grande de Yape | Detecta el monto correctamente incluso en fondos oscuros morados |
| Tunnel HTTPS automático | Cloudflare Quick Tunnel integrado en docker-compose, sin configuración de red ni dominio propio | Webhooks de Telegram funcionan sin router/VPS/DNS |
| Health checks | Docker healthcheck en los 5 servicios, reinicio automático | El sistema se autorepara sin intervención humana |
| Logging JSON estructurado | Todos los eventos en formato JSON con timestamp | Auditoría completa de cada pago procesado |
| Reporte automático 23:59 | Schedule Trigger en n8n envía resumen al grupo | El administrador recibe el cierre del día sin hacer nada |
| Notificación de error | El bot avisa al usuario si la imagen no es válida | Reduce consultas al administrador sobre pagos no registrados |

---

## 🔧 Comandos Útiles

```bash
# Ver logs en tiempo real
docker compose logs -f

# Logs de un servicio específico
docker compose logs -f python-api

# Ver URL del tunnel Cloudflare
docker logs cobrapp_tunnel 2>&1 | grep "trycloudflare.com"

# Limpiar caché Redis (para re-procesar imágenes ya enviadas)
docker exec cobrapp_redis redis-cli FLUSHALL

# Detener los servicios
docker compose down

# Detener y eliminar datos (volúmenes)
docker compose down -v

# Reconstruir solo la API
docker compose up -d --build python-api
```

---

## 📤 Subir a GitHub

```bash
git init
git remote add origin https://github.com/ArgenisSalazar/cobrapp-automatizacion.git
git add .
git commit -m "feat: CobrApp - sistema automatizado de pagos Yape/Plin con n8n + FastAPI + OCR"
git branch -M main
git push -u origin main
```

---

## ⚠️ Notas importantes para despliegue

- El archivo `.env` **no se sube a Git** (está en `.gitignore`). Cada persona que clone el repo debe crear su propio `.env` desde `.env.example`.
- El archivo `credentials/google-credentials.json` **tampoco se sube a Git**.
- La URL del Cloudflare Tunnel **cambia con cada reinicio** del contenedor. Si el profesor clona y levanta el proyecto, debe ejecutar el paso 6 para obtener su propia URL.
- En el nodo de Google Sheets en n8n, si `$env.GOOGLE_SHEETS_ID` no funciona, pegue el ID directamente en el campo del nodo.
