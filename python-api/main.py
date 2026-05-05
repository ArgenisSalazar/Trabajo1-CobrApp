"""
CobrApp — API Python con FastAPI
Desarrollo de Soluciones en la Nube | TECSUP 2025
Autor: Argenis Salazar Sihuay

Endpoints:
  POST /procesar-imagen   → Recibe imagen, aplica OCR, retorna datos estructurados
  GET  /pagos             → Lista todos los pagos del día
  GET  /reporte           → Total recaudado del día + estadísticas
  GET  /health            → Health check del servicio
  GET  /metrics           → Métricas de uso del sistema
  GET  /eventos           → SSE — stream en tiempo real para el dashboard
"""

import os
import re
import json
import hashlib
import logging
import asyncio
from datetime import datetime, date
from typing import Optional, AsyncGenerator

import cv2
import numpy as np
import pytesseract
import redis.asyncio as aioredis
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
from PIL import Image
import io

# ──────────────────────────────────────────────
# Configuración de logging estructurado (JSON)
# ──────────────────────────────────────────────
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format='{"time": "%(asctime)s", "level": "%(levelname)s", "msg": "%(message)s"}',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("/app/logs/cobrapp.log", mode="a"),
    ]
)
logger = logging.getLogger("cobrapp")

# ──────────────────────────────────────────────
# Instancia FastAPI con metadatos
# ──────────────────────────────────────────────
app = FastAPI(
    title="CobrApp API",
    description="Procesamiento OCR de pagos Yape/Plin para Academia Fitness Lima",
    version="2.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ──────────────────────────────────────────────
# Variables globales / estado en memoria
# ──────────────────────────────────────────────
REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))
REDIS_DEDUP_TTL = int(os.getenv("REDIS_DEDUP_TTL", 86400))

# Cola de eventos SSE para el dashboard
_sse_queue: asyncio.Queue = asyncio.Queue()

# Contador de métricas en memoria
_metrics = {
    "total_requests": 0,
    "successful_ocr": 0,
    "duplicates_rejected": 0,
    "invalid_images": 0,
    "started_at": datetime.now().isoformat(),
}


# ──────────────────────────────────────────────
# Conexión Redis (lazy)
# ──────────────────────────────────────────────
async def get_redis() -> aioredis.Redis:
    return await aioredis.from_url(
        f"redis://{REDIS_HOST}:{REDIS_PORT}",
        encoding="utf-8",
        decode_responses=True,
    )


# ──────────────────────────────────────────────
# Utilidades OCR
# ──────────────────────────────────────────────
def preprocesar_imagen(image_bytes: bytes) -> np.ndarray:
    """
    Preprocesa la imagen para mejorar la detección OCR:
    1. Escala de grises
    2. Redimensionado x2 para mayor resolución
    3. Umbralización adaptativa con auto-inversión para fondos oscuros (Yape/Plin)
    4. Eliminación de ruido
    """
    nparr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

    if img is None:
        raise ValueError("No se pudo decodificar la imagen")

    # Escala de grises
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # Escalar solo si la imagen es pequeña (no escalar capturas ya grandes)
    h, w = gray.shape
    if max(h, w) < 800:
        gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)

    # Si la imagen tiene fondo oscuro (Yape/Plin en zona superior morada), invertir
    media_brillo = np.mean(gray)
    if media_brillo < 140:
        gray = cv2.bitwise_not(gray)

    # Umbralización adaptativa (mejor para capturas de pantalla)
    thresh = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 11, 2
    )

    # Eliminar ruido
    kernel = np.ones((1, 1), np.uint8)
    thresh = cv2.dilate(thresh, kernel, iterations=1)
    thresh = cv2.erode(thresh, kernel, iterations=1)

    return thresh


def extraer_datos(texto: str) -> dict:
    """
    Parsea el texto OCR para extraer:
    - monto (S/.)
    - nombre del pagador
    - fecha y hora de la operación
    - número de operación
    - tipo de pago (Yape / Plin)
    """
    texto_lower = texto.lower()
    logger.info(f"OCR texto extraído: {texto[:300].replace(chr(10), ' ')}")

    # Monto: S/45 | S/ 45 | S/. 45.00 | S /45 | s/45 | 5/45 (OCR error S→5)
    monto = re.search(r'[Ss5]\s*[/\\]\s*\.?\s*(\d{1,6}(?:[.,]\d{2})?)', texto)
    if not monto:
        monto = re.search(r'[Ss]\s*/\s*(\d{1,6}(?:[.,]\d{2})?)', texto)
    if not monto:
        # Número standalone grande (el monto principal en Yape ocupa línea sola)
        monto = re.search(r'(?:^|\n)\s*[Ss]?[/\\]?\s*(\d{2,5}(?:[.,]\d{2})?)\s*(?:\n|$)', texto, re.MULTILINE)

    # Número de operación (Yape suele tener 9-12 dígitos)
    operacion = re.search(
        r'(?:operaci[oó]n|n[uú]mero|n°|nro)[:\s#]+(\d{6,15})',
        texto_lower
    )
    if not operacion:
        # Buscar patrón numérico largo alternativo
        operacion = re.search(r'\b(\d{9,12})\b', texto)

    # Fecha DD/MM/YYYY, DD-MM-YYYY, o "24 abr. 2026" (formato Yape)
    MESES = {"ene":"01","feb":"02","mar":"03","abr":"04","may":"05","jun":"06",
             "jul":"07","ago":"08","sep":"09","oct":"10","nov":"11","dic":"12"}
    fecha = re.search(r'(\d{2}[/\-]\d{2}[/\-]\d{4})', texto)
    if not fecha:
        m_textual = re.search(r'(\d{1,2})\s+(ene|feb|mar|abr|may|jun|jul|ago|sep|oct|nov|dic)[a-z.]*\s+(\d{4})', texto_lower)
        if m_textual:
            dia, mes_str, anio = m_textual.group(1), m_textual.group(2)[:3], m_textual.group(3)
            fecha_str = f"{dia.zfill(2)}/{MESES.get(mes_str,'01')}/{anio}"
        else:
            fecha_str = datetime.now().strftime("%d/%m/%Y")
    else:
        fecha_str = fecha.group(1)

    # Hora HH:MM o HH:MM:SS
    hora = re.search(r'(\d{2}:\d{2}(?::\d{2})?)', texto)

    # Nombre: línea que empiece con mayúscula y no sea una palabra clave
    PALABRAS_CLAVE = {
        "yape", "plin", "bcp", "bbva", "interbank", "operacion",
        "pago", "monto", "soles", "total", "fecha", "hora", "confirmado"
    }
    nombre = None
    for linea in texto.split("\n"):
        linea_clean = linea.strip()
        if (
            linea_clean
            and linea_clean[0].isupper()
            and len(linea_clean.split()) >= 2
            and linea_clean.split()[0].lower() not in PALABRAS_CLAVE
        ):
            nombre = linea_clean
            break

    # Tipo de pago
    if "yape" in texto_lower:
        tipo = "Yape"
    elif "plin" in texto_lower:
        tipo = "Plin"
    else:
        tipo = "Desconocido"

    return {
        "monto": monto.group(1).replace(",", ".") if monto else None,
        "operacion": operacion.group(1) if operacion else None,
        "fecha": fecha_str,
        "hora": hora.group(1) if hora else datetime.now().strftime("%H:%M"),
        "nombre": nombre,
        "tipo": tipo,
        "texto_raw": texto.strip(),
    }


def extraer_monto_zona_superior(image_bytes: bytes) -> Optional[str]:
    """
    Extrae el monto del encabezado de Yape/Plin recortando la zona superior
    donde aparece el importe grande en blanco sobre fondo morado (S/45).
    Aplica preprocesamiento dedicado a esa franja y usa PSM 7 / PSM 8.
    """
    try:
        pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        w, h = pil_img.size

        # Franja 10 %–40 % de la altura: ahí vive el "S/45" en Yape/Plin
        top_crop = pil_img.crop((0, int(h * 0.10), w, int(h * 0.40)))
        img_np = np.array(top_crop)
        img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)

        # Escalar 3× para que el texto grande sea fácil de leer
        gray = cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)

        # La franja superior de Yape es oscura → invertir siempre
        if np.mean(gray) < 180:
            gray = cv2.bitwise_not(gray)

        # Binarización OTSU (óptima para fondos uniformes)
        _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        for psm in [7, 8, 6, 4]:
            config = f"--oem 3 --psm {psm} -l spa+eng"
            texto = pytesseract.image_to_string(thresh, config=config)
            logger.info(f"Zona superior PSM {psm}: {texto.strip()[:120].replace(chr(10),' ')}")

            # Intentar extraer "S/45", "s/45", "5/45", etc.
            m = re.search(r'[Ss5$]\s*[/\\]\s*\.?\s*(\d{1,6}(?:[.,]\d{2})?)', texto)
            if not m:
                # Número solitario en la franja (sin prefijo): probar captura directa
                m = re.search(r'(?:^|\n)\s*(\d{2,5}(?:[.,]\d{2})?)\s*(?:\n|$)', texto, re.MULTILINE)
            if m:
                valor = m.group(1).replace(",", ".")
                logger.info(f"Monto extraído de zona superior (PSM {psm}): {valor}")
                return valor

        return None
    except Exception as e:
        logger.error(f"Error en extracción zona superior: {e}")
        return None


def calcular_hash_imagen(image_bytes: bytes) -> str:
    """Calcula hash SHA-256 de la imagen para detectar duplicados."""
    return hashlib.sha256(image_bytes).hexdigest()


# ──────────────────────────────────────────────
# Almacenamiento local en JSON (respaldo)
# ──────────────────────────────────────────────
PAGOS_FILE = "/app/pagos/pagos.json"


def cargar_pagos() -> list:
    if not os.path.exists(PAGOS_FILE):
        return []
    try:
        with open(PAGOS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def guardar_pago(pago: dict):
    pagos = cargar_pagos()
    pagos.append(pago)
    os.makedirs("/app/pagos", exist_ok=True)
    with open(PAGOS_FILE, "w", encoding="utf-8") as f:
        json.dump(pagos, f, ensure_ascii=False, indent=2)


# ──────────────────────────────────────────────
# ENDPOINTS
# ──────────────────────────────────────────────

@app.get("/health", tags=["Sistema"])
async def health_check():
    """Health check — verifica Redis y sistema de archivos."""
    try:
        r = await get_redis()
        await r.ping()
        redis_status = "ok"
    except Exception as e:
        redis_status = f"error: {e}"

    return {
        "status": "healthy" if redis_status == "ok" else "degraded",
        "timestamp": datetime.now().isoformat(),
        "services": {
            "api": "ok",
            "redis": redis_status,
        },
    }


@app.get("/metrics", tags=["Sistema"])
async def get_metrics():
    """Métricas de operación del sistema."""
    return {**_metrics, "timestamp": datetime.now().isoformat()}


@app.post("/procesar-imagen", tags=["Pagos"])
async def procesar_imagen(file: UploadFile = File(...)):
    """
    Recibe una imagen de pago (Yape/Plin), aplica OCR y retorna datos estructurados.

    Mejoras respecto al código base:
    - Detección de duplicados via hash SHA-256 + Redis
    - Preprocesamiento adaptativo para mejor accuracy
    - Reintentos con configuración OCR alternativa
    - Persistencia local en JSON como respaldo
    - Publicación de evento SSE para el dashboard en tiempo real
    """
    _metrics["total_requests"] += 1

    # Validar tipo de archivo (acepta octet-stream para compatibilidad con n8n)
    tipos_validos = ["image/jpeg", "image/png", "image/webp", "application/octet-stream", "image/jpg"]
    if file.content_type and file.content_type not in tipos_validos and not file.content_type.startswith("image/"):
        _metrics["invalid_images"] += 1
        raise HTTPException(
            status_code=415,
            detail=f"Formato no soportado: {file.content_type}. Usa JPEG, PNG o WEBP."
        )

    contenido = await file.read()

    # ── 1. Detección de duplicados ─────────────────────────
    img_hash = calcular_hash_imagen(contenido)
    redis_key = f"cobrapp:img:{img_hash}"
    try:
        r = await get_redis()
        if await r.exists(redis_key):
            _metrics["duplicates_rejected"] += 1
            logger.warning(f"Imagen duplicada detectada: hash={img_hash[:16]}...")
            return JSONResponse(
                status_code=409,
                content={
                    "valido": False,
                    "duplicado": True,
                    "mensaje": "⚠️ Esta imagen ya fue procesada anteriormente.",
                    "hash": img_hash[:16],
                }
            )
    except Exception as e:
        logger.error(f"Redis error en dedup: {e}")

    # ── 2. Preprocesamiento y OCR ──────────────────────────
    try:
        img_proc = preprocesar_imagen(contenido)
    except ValueError as e:
        _metrics["invalid_images"] += 1
        raise HTTPException(status_code=422, detail=str(e))

    # Primer intento: configuración optimizada para capturas de pantalla
    config_ocr = "--oem 3 --psm 6 -l spa+eng"
    texto = pytesseract.image_to_string(img_proc, config=config_ocr)

    # Reintento si el resultado está vacío o muy corto
    if len(texto.strip()) < 20:
        logger.info("OCR primer intento insuficiente, reintentando con psm 4...")
        config_ocr_alt = "--oem 3 --psm 4 -l spa+eng"
        texto = pytesseract.image_to_string(img_proc, config=config_ocr_alt)

    datos = extraer_datos(texto)

    # Segundo intento con imagen invertida (para recibos con fondo oscuro tipo Yape)
    if datos["monto"] is None:
        logger.info("Monto no encontrado, reintentando con imagen invertida...")
        img_inv = cv2.bitwise_not(img_proc)
        texto_inv = pytesseract.image_to_string(img_inv, config=config_ocr)
        datos_inv = extraer_datos(texto_inv)
        # Usar el resultado más completo
        if datos_inv["monto"] is not None:
            datos = datos_inv
        elif datos_inv.get("operacion") and not datos.get("operacion"):
            datos["operacion"] = datos_inv["operacion"]

    # Tercer intento: OCR dedicado a la franja superior (donde Yape muestra "S/45")
    if datos["monto"] is None:
        logger.info("Monto no encontrado, intentando extracción de zona superior...")
        monto_zona = extraer_monto_zona_superior(contenido)
        if monto_zona:
            datos["monto"] = monto_zona

    # Pago válido si tiene monto O si es un recibo Yape/Plin con número de operación
    es_yape_plin = datos.get("tipo") in ("Yape", "Plin")
    tiene_operacion = datos.get("operacion") is not None
    datos["valido"] = datos["monto"] is not None or (es_yape_plin and tiene_operacion)

    # Si no hay monto pero hay operación válida, usar monto 0.00 como placeholder
    if datos["valido"] and datos["monto"] is None:
        datos["monto"] = "0.00"
        logger.warning(f"Pago aceptado sin monto legible. Op: {datos.get('operacion')}")
    datos["hash"] = img_hash[:16]
    datos["procesado_en"] = datetime.now().isoformat()

    # ── 3. Persistir si es válido ──────────────────────────
    if datos["valido"]:
        _metrics["successful_ocr"] += 1
        guardar_pago(datos)

        # Marcar hash en Redis para evitar duplicados futuros
        try:
            await r.setex(redis_key, REDIS_DEDUP_TTL, "1")
            # Publicar evento para el dashboard (SSE)
            await r.publish("cobrapp:pagos", json.dumps(datos))
        except Exception as e:
            logger.error(f"Redis error al guardar hash: {e}")

        # Encolar evento SSE local
        await _sse_queue.put(datos)

        logger.info(
            f"Pago registrado | tipo={datos['tipo']} | "
            f"monto={datos['monto']} | nombre={datos['nombre']}"
        )
    else:
        _metrics["invalid_images"] += 1
        logger.warning(f"No se pudo extraer monto de la imagen. Hash: {img_hash[:16]}")

    return datos


@app.get("/pagos", tags=["Pagos"])
async def listar_pagos(tipo: Optional[str] = None, fecha: Optional[str] = None):
    """
    Lista todos los pagos registrados.
    Filtros opcionales: ?tipo=Yape  ?fecha=04/05/2025
    """
    pagos = cargar_pagos()
    hoy = date.today().strftime("%d/%m/%Y")

    if fecha:
        pagos = [p for p in pagos if p.get("fecha") == fecha]
    else:
        pagos = [p for p in pagos if p.get("fecha") == hoy]

    if tipo:
        pagos = [p for p in pagos if p.get("tipo", "").lower() == tipo.lower()]

    return {"total": len(pagos), "pagos": pagos}


@app.get("/reporte", tags=["Pagos"])
async def reporte_diario(fecha: Optional[str] = None):
    """
    Reporte del día: total recaudado, cantidad por tipo, promedio de pago.
    """
    hoy = fecha or date.today().strftime("%d/%m/%Y")
    pagos = cargar_pagos()
    pagos_hoy = [p for p in pagos if p.get("fecha") == hoy and p.get("valido")]

    total = sum(float(p["monto"]) for p in pagos_hoy if p.get("monto"))
    por_tipo = {}
    for p in pagos_hoy:
        t = p.get("tipo", "Desconocido")
        por_tipo[t] = por_tipo.get(t, 0) + float(p.get("monto") or 0)

    return {
        "fecha": hoy,
        "total_recaudado": round(total, 2),
        "cantidad_pagos": len(pagos_hoy),
        "promedio_pago": round(total / len(pagos_hoy), 2) if pagos_hoy else 0,
        "por_tipo": por_tipo,
        "generado_en": datetime.now().isoformat(),
    }


@app.get("/eventos", tags=["Dashboard"])
async def stream_eventos():
    """
    Server-Sent Events (SSE) — Transmite nuevos pagos en tiempo real al dashboard.
    Conectar desde el navegador con: new EventSource('/eventos')
    """
    async def generar() -> AsyncGenerator[str, None]:
        # Enviar ping inicial
        yield "data: {\"tipo\": \"ping\"}\n\n"
        while True:
            try:
                pago = await asyncio.wait_for(_sse_queue.get(), timeout=25.0)
                yield f"data: {json.dumps(pago, ensure_ascii=False)}\n\n"
            except asyncio.TimeoutError:
                # Keepalive para que el navegador no cierre la conexión
                yield "data: {\"tipo\": \"keepalive\"}\n\n"

    return StreamingResponse(
        generar(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
