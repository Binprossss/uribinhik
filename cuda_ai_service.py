import os
import re
import sys
import hmac
import asyncio
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

# Configurar directorio temporal para Matplotlib
os.environ["MPLCONFIGDIR"] = tempfile.gettempdir()

import io
import time
import json
import base64
import logging
from typing import Optional, Dict, Any, List
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# Configuración de registro
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("cuda_ia")

# Aceleración: ONNX Runtime con DirectML (CPU como respaldo). No se usa PyTorch.
CUDA_AVAILABLE = False      # True si la inferencia corre en GPU (nombre heredado; la web lee esta clave)
DEVICE_NAME = "CPU"
CUDA_DEVICE = "cpu"
PROVEEDOR = "CPU"
VRAM_TOTAL_MB = 0

# Dependencias opcionales
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator
    MATPLOTLIB_AVAILABLE = True
except Exception:
    MATPLOTLIB_AVAILABLE = False

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    OPENPYXL_AVAILABLE = True
except Exception:
    OPENPYXL_AVAILABLE = False

import urbin_respuestas as respuestas
from detector_onnx import DetectorONNX, info_gpu_nvidia
from fastapi import FastAPI, UploadFile, File, Form, Request, HTTPException
from fastapi.responses import JSONResponse, Response, FileResponse
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="UrbanBuild DirectML Neural Engine", version="2.0.0")

# ================= ORÍGENES PERMITIDOS =================
# Solo el sitio de UrbanBuild y las páginas locales pueden usar el motor desde un
# navegador. Para agregar otro: URBIN_ORIGINS=https://uno.example,https://dos.example
ORIGEN_REGEX = (r"https://(www\.)?sectaaldiosdeloscamastros\.com"
                r"|https://demourban\.vercel\.app"
                r"|http://(localhost|127\.0\.0\.1)(:\d+)?")
ORIGENES_EXTRA = [o.strip().rstrip("/") for o in os.environ.get("URBIN_ORIGINS", "").split(",") if o.strip()]

def origen_permitido(origen: str, host: str) -> bool:
    if re.fullmatch(ORIGEN_REGEX, origen) or origen in ORIGENES_EXTRA:
        return True
    return urlsplit(origen).netloc == host  # la propia página servida por este motor

# ================= LÍMITE DE TAMAÑO =================
# Tamaño máximo de cada petición. Se cambia con URBIN_MAX_MB.
MAX_MB = int(os.environ.get("URBIN_MAX_MB", "50"))

class LimiteTamano:
    """Rechaza con 413 los cuerpos mayores al límite, declaren o no su tamaño."""
    def __init__(self, app, maximo: int):
        self.app, self.maximo = app, maximo

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        declarado = dict(scope["headers"]).get(b"content-length", b"")
        excedido = declarado.isdigit() and int(declarado) > self.maximo
        mensajes, total = [], 0
        while not excedido:
            mensaje = await receive()
            mensajes.append(mensaje)
            if mensaje["type"] != "http.request":
                break
            total += len(mensaje.get("body", b""))
            excedido = total > self.maximo
            if not mensaje.get("more_body", False):
                break
        if excedido:
            respuesta = JSONResponse(status_code=413, content={
                "detail": f"El archivo supera el límite de {self.maximo // (1024 * 1024)} MB del motor local."})
            return await respuesta(scope, receive, send)

        async def repetir():
            return mensajes.pop(0) if mensajes else await receive()
        return await self.app(scope, repetir, send)

app.add_middleware(LimiteTamano, maximo=MAX_MB * 1024 * 1024)  # va antes de CORS para que el 413 sea legible
app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGENES_EXTRA,
    allow_origin_regex=ORIGEN_REGEX,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent

# ================= PROTECCIÓN PARA EL TÚNEL DE CLOUDFLARE =================
# Las peticiones que llegan por el túnel traen encabezados de Cloudflare. Por el
# túnel solo se expone /api/*, y si hay clave (PIMUS_API_KEY o el archivo
# .urbin_key) se exige en X-API-Key. Las peticiones locales no necesitan clave.
KEY_FILE = BASE_DIR / ".urbin_key"

def clave_api() -> str:
    clave = os.environ.get("PIMUS_API_KEY", "").strip()
    if clave:
        return clave
    try:
        return KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""

@app.middleware("http")
async def proteger_tunel(request: Request, call_next):
    # CORS no impide que un sitio ajeno envíe un POST simple: se rechaza aquí.
    origen = request.headers.get("origin")
    if origen and not origen_permitido(origen, request.headers.get("host", "")):
        return JSONResponse(status_code=403, content={"detail": "Origen no permitido."})
    via_tunel = "cf-ray" in request.headers or "cf-connecting-ip" in request.headers
    if via_tunel:
        if not request.url.path.startswith("/api/"):
            return JSONResponse(status_code=404, content={"detail": "No disponible por el túnel."})
        clave = clave_api()
        if clave and request.method != "OPTIONS":
            recibida = request.headers.get("x-api-key", "")
            if not hmac.compare_digest(recibida.encode(), clave.encode()):
                return JSONResponse(status_code=401, content={
                    "detail": "Clave de API inválida: PIMUS_API_KEY de Vercel no coincide con la del motor local."})
    return await call_next(request)
RAG_INDEX_PATH = BASE_DIR / "rag" / "index.json"
PDF_DIR = BASE_DIR / "pdf"

# Carga de base de conocimientos RAG local (normativas urbanas)
rag_chunks: List[Dict[str, Any]] = []
rag_docs: List[Dict[str, Any]] = []

def cargar_rag_index():
    global rag_chunks, rag_docs
    if RAG_INDEX_PATH.exists():
        try:
            with open(RAG_INDEX_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                rag_docs = data.get("docs", [])
                rag_chunks = data.get("chunks", [])
            logger.info(f"Índice RAG local cargado: {len(rag_docs)} documentos, {len(rag_chunks)} fragmentos normativos.")
        except Exception as e:
            logger.error(f"Error al leer rag/index.json: {e}")
    else:
        logger.warning(f"No se encontró el archivo de índice RAG en {RAG_INDEX_PATH}")

cargar_rag_index()
corpus = respuestas.Corpus(rag_docs, rag_chunks)

# Inicialización del modelo de visión (YOLOv8n en formato ONNX)
MODELO_PATH = BASE_DIR / "yolov8n.onnx"
yolo_model = None


def get_yolo_model():
    global yolo_model, CUDA_AVAILABLE, DEVICE_NAME, CUDA_DEVICE, PROVEEDOR, VRAM_TOTAL_MB
    if yolo_model is None:
        if not MODELO_PATH.exists():
            logger.error(f"Falta el modelo {MODELO_PATH.name}; la detección está desactivada.")
            return None
        try:
            yolo_model = DetectorONNX(MODELO_PATH)
            PROVEEDOR = yolo_model.etiqueta
            CUDA_AVAILABLE = yolo_model.aceleracion
            if CUDA_AVAILABLE:
                nombre, vram = info_gpu_nvidia()
                DEVICE_NAME = nombre or f"GPU ({PROVEEDOR})"
                VRAM_TOTAL_MB = vram
                CUDA_DEVICE = PROVEEDOR.lower()
                extra = f", adaptador #{yolo_model.dml_id} ({yolo_model.dml_ms:.1f} ms)" if yolo_model.dml_id is not None else ""
                logger.info(f" Red de visión lista en GPU: {DEVICE_NAME} vía {PROVEEDOR}{extra}")
            else:
                logger.warning(
                    "Sin aceleración GPU: ONNX Runtime usa CPU. En Windows instala 'onnxruntime-directml' "
                    "(pip uninstall -y onnxruntime onnxruntime-gpu && pip install onnxruntime-directml).")
        except Exception as e:
            logger.error(f"Error cargando la red de visión: {e}")
            yolo_model = None
    return yolo_model


# Mapeo de categorías COCO a movilidad urbana
CLASES_MOVILIDAD = {
    0: ("peatones", "Peatón / Persona", "#10b981"),      # Verde esmeralda
    1: ("ciclistas", "Ciclista / Bicicleta", "#06b6d4"), # Cian
    2: ("vehiculos", "Vehículo Particular", "#3b82f6"),  # Azul
    3: ("motocicletas", "Motocicleta", "#f59e0b"),      # Ámbar
    5: ("transporte_publico", "Transporte Público", "#8b5cf6"),  # Púrpura
    7: ("camiones", "Transporte de Carga", "#ef4444"),  # Rojo
}

def cargar_fuente(tam: int):
    """Fuente TrueType con acentos (Arial en Windows; DejaVu, incluida en matplotlib)."""
    candidatas = ["arial.ttf", "DejaVuSans.ttf"]
    if MATPLOTLIB_AVAILABLE:
        candidatas.append(str(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"))
    for ruta in candidatas:
        try:
            return ImageFont.truetype(ruta, tam)
        except OSError:
            continue
    logger.warning("No se encontró una fuente TrueType; las etiquetas pueden verse sin acentos.")
    return ImageFont.load_default()

FUENTE_ETIQUETA = cargar_fuente(13)
FUENTE_CAMARA = cargar_fuente(11)

# Estado de sesiones para seguimiento y conteo en vivo
live_sessions: Dict[str, Dict[str, Any]] = {}

def buscar_en_rag(query: str, top_k: int = 4) -> List[Dict[str, Any]]:
    """Búsqueda BM25 en el corpus normativo local (ver urbin_respuestas.py)."""
    try:
        return corpus.buscar(query, top_k=top_k)
    except Exception as e:
        logger.error(f"Error en búsqueda RAG: {e}")
        return []

NOMBRES_GRAFICA = {
    "peatones": "Peatones", "ciclistas": "Ciclistas", "vehiculos": "Vehículos\nparticulares",
    "motocicletas": "Motocicletas", "transporte_publico": "Transporte\npúblico",
    "camiones": "Transporte\nde carga",
}

def generar_grafico_conteo_base64(conteo: Dict[str, int]) -> Optional[str]:
    """Genera gráfica de barras de aforo vehicular y peatonal."""
    if not MATPLOTLIB_AVAILABLE or not conteo or sum(conteo.values()) == 0:
        return None
    try:
        claves = [k for k in conteo if conteo[k] > 0]
        colores = {categoria: color for categoria, _nombre, color in CLASES_MOVILIDAD.values()}
        labels = [NOMBRES_GRAFICA.get(k, k.replace("_", " ").capitalize()) for k in claves]
        values = [conteo[k] for k in claves]
        if not labels:
            return None
        
        fig, ax = plt.subplots(figsize=(6, 3.2), dpi=100)
        fig.patch.set_facecolor('#0f172a')
        ax.set_facecolor('#1e293b')
        
        colors = [colores.get(k, "#94a3b8") for k in claves]  # los mismos de las cajas
        bars = ax.bar(labels, values, color=colors, edgecolor='#334155', width=0.6)
        
        for bar in bars:
            height = bar.get_height()
            ax.annotate(f'{height}',
                        xy=(bar.get_x() + bar.get_width() / 2, height),
                        xytext=(0, 3),
                        textcoords="offset points",
                        ha='center', va='bottom', color='#f8fafc', fontweight='bold', fontsize=9)
            
        ax.tick_params(colors='#94a3b8', labelsize=8)
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))  # no existen 3.5 personas
        ax.set_ylim(0, max(values) * 1.15)  # espacio para la cifra sobre la barra
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['bottom'].set_color('#334155')
        ax.spines['left'].set_color('#334155')
        ax.set_title("Aforo Detectado por la Red Neuronal", color='#f8fafc', fontsize=11, fontweight='bold', pad=10)
        ax.grid(axis='y', linestyle='--', alpha=0.2, color='#94a3b8')
        
        plt.tight_layout()
        buf = io.BytesIO()
        plt.savefig(buf, format='png', facecolor=fig.get_facecolor(), edgecolor='none')
        plt.close(fig)
        buf.seek(0)
        return "data:image/png;base64," + base64.b64encode(buf.read()).decode("utf-8")
    except Exception as e:
        logger.error(f"Error generando gráfico: {e}")
        return None

# Cuando hay muchos elementos de la misma clase, se omite el texto sobre cada caja
# y se muestra un glosario (color + tipo + cantidad) para no saturar la imagen.
UMBRAL_GLOSARIO = 4

def asignar_conductores(detecciones):
    """Persona sobre bicicleta/motocicleta: cuenta como ciclista/motociclista y no como peatón."""
    vehiculos = [d for d in detecciones if d[0] in (1, 3)]
    if not vehiculos:
        return list(detecciones)
    filtradas = []
    for d in detecciones:
        cls_id, conf, x1, y1, x2, y2 = d
        if cls_id != 0:
            filtradas.append(d)
            continue
        area = (x2 - x1) * (y2 - y1)
        cx = (x1 + x2) / 2.0
        es_conductor = False
        for _, _, bx1, by1, bx2, by2 in vehiculos:
            bw, bh = bx2 - bx1, by2 - by1
            ix = max(0, min(x2, bx2) - max(x1, bx1))
            iy = max(0, min(y2, by2) - max(y1, by1))
            if (area > 0 and (ix * iy) / area >= 0.2
                    and (bx1 - 0.1 * bw) <= cx <= (bx2 + 0.1 * bw)
                    and y2 >= (by1 + 0.3 * bh) and y1 <= by2):
                es_conductor = True
                break
        if not es_conductor:
            filtradas.append(d)
    return filtradas

def detectar_con_mosaicos(model, img: Image.Image, conf: float = 0.25):
    """Pasada completa + 4 mosaicos con traslape para objetos lejanos/pequeños, con NMS por clase."""
    from detector_onnx import _nms
    w, h = img.size
    dets = model.detectar(img, conf=conf)
    if max(w, h) >= 360:
        ov = 0.2
        tw, th = int(round(w / (2.0 - ov))), int(round(h / (2.0 - ov)))
        m = 0.03 * min(tw, th)
        extra = []
        for ty in (0, 1):
            for tx in (0, 1):
                x0 = int(round(tx * (w - tw)))
                y0 = int(round(ty * (h - th)))
                recorte = img.crop((x0, y0, min(w, x0 + tw), min(h, y0 + th)))
                for cls_id, cnf, bx1, by1, bx2, by2 in model.detectar(recorte, conf=max(conf, 0.30)):
                    gx1, gy1, gx2, gy2 = bx1 + x0, by1 + y0, bx2 + x0, by2 + y0
                    corta = ((tx == 0 and gx2 > x0 + tw - m) or (tx == 1 and gx1 < x0 + m)
                             or (ty == 0 and gy2 > y0 + th - m) or (ty == 1 and gy1 < y0 + m))
                    if not corta:
                        extra.append((cls_id, cnf, gx1, gy1, gx2, gy2))
        if extra:
            todas = dets + extra
            cajas = np.array([[d[2], d[3], d[4], d[5]] for d in todas], dtype=np.float32)
            clss = np.array([d[0] for d in todas], dtype=np.float32)
            cnfs = np.array([d[1] for d in todas], dtype=np.float32)
            keep = _nms(cajas + clss[:, None] * 8192.0, cnfs, 0.50)
            dets = [todas[i] for i in keep]
    return asignar_conductores(dets)

def dibujar_detecciones(img: Image.Image, detecciones, ancho_caja: int = 3,
                        fuente=None, con_confianza: bool = True, y_glosario: int = 8) -> Dict[str, int]:
    """Dibuja cajas y etiquetas. Las clases con >= UMBRAL_GLOSARIO elementos
    solo llevan caja de color y se explican en un glosario en la esquina.
    Devuelve el conteo por categoría."""
    fuente = fuente or FUENTE_ETIQUETA
    draw = ImageDraw.Draw(img)
    validas = [d for d in detecciones if d[0] in CLASES_MOVILIDAD]
    por_clase: Dict[int, int] = {}
    for d in validas:
        por_clase[d[0]] = por_clase.get(d[0], 0) + 1
    agrupadas = {c for c, n in por_clase.items() if n >= UMBRAL_GLOSARIO}

    conteo: Dict[str, int] = {}
    for cls_id, conf, x1, y1, x2, y2 in validas:
        categoria, nombre, color = CLASES_MOVILIDAD[cls_id]
        conteo[categoria] = conteo.get(categoria, 0) + 1
        draw.rectangle([x1, y1, x2, y2], outline=color, width=ancho_caja)
        if cls_id in agrupadas:
            continue
        label = f"{nombre} {int(conf * 100)}%" if con_confianza else nombre
        arriba = max(0, y1 - 18)
        ancho = draw.textlength(label, font=fuente)
        draw.rectangle([x1, arriba, x1 + ancho + 6, arriba + 18], fill=color)
        draw.text((x1 + 3, arriba + 1), label, fill="#ffffff", font=fuente)

    if agrupadas:
        filas = [(CLASES_MOVILIDAD[c][1], CLASES_MOVILIDAD[c][2], por_clase[c])
                 for c in sorted(agrupadas, key=lambda c: -por_clase[c])]
        textos = [f"{n}  x{k}" for n, _, k in filas]
        alto_fila, pad, caja = 20, 6, 12
        ancho_max = max(draw.textlength(t, font=fuente) for t in textos)
        w = int(pad * 2 + caja + 6 + ancho_max)
        h = pad * 2 + alto_fila * len(filas)
        x0, y0 = 8, y_glosario
        draw.rectangle([x0, y0, x0 + w, y0 + h], fill="#0f172a", outline="#334155")
        for i, ((nombre, color, _), t) in enumerate(zip(filas, textos)):
            ty = y0 + pad + i * alto_fila
            draw.rectangle([x0 + pad, ty + 3, x0 + pad + caja, ty + 3 + caja], fill=color)
            draw.text((x0 + pad + caja + 6, ty + 1), t, fill="#f8fafc", font=fuente)
    return conteo

# Nombres cortos para la franja de la cámara (los fotogramas son pequeños)
NOMBRES_CORTOS = {0: "Peatones", 1: "Ciclistas", 2: "Autos", 3: "Motos", 5: "T. público", 7: "Carga"}

def anotar_fotograma(img: Image.Image, detecciones, encabezado: str) -> Image.Image:
    """Cajas sin texto sobre la escena y, debajo, una franja con color y cantidad.
    La franja tiene altura fija para que la imagen no salte entre fotogramas."""
    validas = [d for d in detecciones if d[0] in CLASES_MOVILIDAD]
    draw = ImageDraw.Draw(img)
    por_clase: Dict[int, int] = {}
    for cls_id, _conf, x1, y1, x2, y2 in validas:
        por_clase[cls_id] = por_clase.get(cls_id, 0) + 1
        draw.rectangle([x1, y1, x2, y2], outline=CLASES_MOVILIDAD[cls_id][2], width=2)

    ancho, alto = img.size
    fila = 15
    lienzo = Image.new("RGB", (ancho, alto + fila * 3 + 4), "#0f172a")
    lienzo.paste(img, (0, 0))
    draw = ImageDraw.Draw(lienzo)
    draw.text((4, alto + 2), f"{encabezado} | Aforo: {len(validas)}", fill="#10b981", font=FUENTE_CAMARA)
    columna = ancho // 3
    for i, cls_id in enumerate(c for c in NOMBRES_CORTOS if c in por_clase):
        x, y = 4 + (i % 3) * columna, alto + 2 + fila * (1 + i // 3)
        draw.rectangle([x, y + 2, x + 8, y + 10], fill=CLASES_MOVILIDAD[cls_id][2])
        draw.text((x + 12, y), f"{NOMBRES_CORTOS[cls_id]} {por_clase[cls_id]}", fill="#f8fafc", font=FUENTE_CAMARA)
    return lienzo

def procesar_imagen_cuda(img: Image.Image) -> Dict[str, Any]:
    """Inferencia de visión artificial (GPU con DirectML o CPU)."""
    model = get_yolo_model()
    conteo = {
        "peatones": 0,
        "vehiculos": 0,
        "transporte_publico": 0,
        "ciclistas": 0,
        "motocicletas": 0,
        "camiones": 0
    }
    
    if model is None:
        # Fallback sin YOLO
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        return {
            "annotated_base64": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("utf-8"),
            "conteo": conteo,
            "total": 0
        }

    # Inferencia en GPU (ONNX Runtime) con mosaicos y deduplicación de conductores
    detecciones = detectar_con_mosaicos(model, img, conf=0.25)
    for k, v in dibujar_detecciones(img, detecciones, ancho_caja=3).items():
        conteo[k] = conteo.get(k, 0) + v

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    b64_img = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")
    
    total = sum(conteo.values())
    return {
        "annotated_base64": b64_img,
        "conteo": conteo,
        "total": total
    }

def procesar_video_cuda(video_bytes: bytes) -> Dict[str, Any]:
    """Procesamiento de video vial analizando fotogramas clave."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
        tmp.write(video_bytes)
        tmp_path = tmp.name
    try:
        import cv2
        cap = cv2.VideoCapture(tmp_path)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        fps = cap.get(cv2.CAP_PROP_FPS) or 25
        step = max(1, int(fps / 2)) # Muestrear 2 fotogramas por segundo para máxima velocidad
        
        best_frame = None
        max_detections = -1
        conteo_pico = {k: 0 for k in ["peatones", "vehiculos", "transporte_publico", "ciclistas", "motocicletas", "camiones"]}
        sampled_frames = 0
        
        idx = 0
        while cap.isOpened() and sampled_frames < 60:
            ret, frame = cap.read()
            if not ret:
                break
            if idx % step == 0:
                sampled_frames += 1
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                pil_f = Image.fromarray(rgb)
                res = procesar_imagen_cuda(pil_f)
                for k, v in res["conteo"].items():
                    conteo_pico[k] = max(conteo_pico[k], v)
                if res["total"] > max_detections:
                    max_detections = res["total"]
                    best_frame = res["annotated_base64"]
            idx += 1
        cap.release()
        
        return {
            "annotated_base64": best_frame or "",
            "conteo": conteo_pico,
            "total": sum(conteo_pico.values()),
            "duracion_seg": round(frame_count / fps, 1)
        }
    except Exception as e:
        logger.error(f"Error procesando video: {e}")
        return {
            "annotated_base64": "",
            "conteo": {"peatones": 0, "vehiculos": 0, "transporte_publico": 0, "ciclistas": 0, "motocicletas": 0, "camiones": 0},
            "total": 0,
            "duracion_seg": 0
        }
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

# ================= RUTAS DE LA API =================

@app.get("/api/health")
@app.get("/api/v1/health")
async def health_check():
    """Estado del motor de IA local."""
    return {
        "status": "online",
        "backend": "UrbanBuild Local Engine",
        "device": DEVICE_NAME,
        "cuda_available": CUDA_AVAILABLE,
        "cuda_device": CUDA_DEVICE,
        "provider": PROVEEDOR,
        "runtime": "onnxruntime",
        "vram_total_mb": VRAM_TOTAL_MB,
        "vector_store_configured": len(rag_chunks) > 0,
        "gis_sources_configured": True,
        "model_loaded": get_yolo_model() is not None,
        "timestamp": time.time()
    }

@app.post("/api/chat")
@app.post("/api/v1/chat")
async def chat_endpoint(request: Request):
    """Consulta de asistencia territorial, movilidad y normativa con RAG local."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    
    pregunta = str(data.get("pregunta") or data.get("prompt") or "Consulta normativa y de movilidad")
    session_id = str(data.get("session_id") or "default")
    try:
        lat, lon = data.get("lat"), data.get("lon")
        gis = {}
        if lat not in (None, "") and lon not in (None, "") and respuestas.pregunta_de_predio(pregunta):
            loop = asyncio.get_running_loop()
            gis = await loop.run_in_executor(None, respuestas.consultar_gis, lat, lon)
        return respuestas.responder_chat(corpus, pregunta, lat, lon, session_id, gis)
    except Exception as e:
        logger.error(f"Error generando respuesta de chat: {e}")
        raise HTTPException(status_code=500, detail="No se pudo generar la respuesta de la consulta.")

@app.post("/api/analizar")
@app.post("/api/v1/analizar")
@app.post("/api/analyze")
@app.post("/api/v1/analyze")
async def analizar_endpoint(
    archivo: Optional[UploadFile] = File(None),
    file: Optional[UploadFile] = File(None),
    image: Optional[UploadFile] = File(None),
    pregunta: Optional[str] = Form("Analizar escena vial"),
    prompt: Optional[str] = Form(None),
    session_id: Optional[str] = Form("default"),
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None)
):
    """Procesamiento de imagen/video o documento con la red neuronal."""
    upload = archivo or file or image
    consulta = prompt or pregunta or "Análisis de aforo y movilidad"
    
    if not upload:
        raise HTTPException(status_code=400, detail="No se recibió ningún archivo para analizar.")

    filename = upload.filename or "archivo.bin"
    contents = await upload.read()
    
    # Caso 1: Documento de texto o PDF
    if filename.lower().endswith((".pdf", ".txt", ".doc", ".docx")):
        return respuestas.texto_documento(corpus, filename, contents, consulta)

    # Caso 2: Video vial
    es_video = filename.lower().endswith((".mp4", ".avi", ".mov", ".webm", ".mkv")) or (upload.content_type and "video" in upload.content_type)
    if es_video:
        # Decodificación + inferencia son bloqueantes: se derivan a un hilo para
        # no congelar el event loop durante análisis de videos largos.
        resultado_video = await asyncio.to_thread(procesar_video_cuda, contents)
        conteo = resultado_video["conteo"]
        total = resultado_video["total"]
        img_anotada_b64 = resultado_video["annotated_base64"]
        grafico_b64 = generar_grafico_conteo_base64(conteo)
        duracion = resultado_video.get("duracion_seg", 0)
        
        analisis_texto, densidad = respuestas.texto_aforo(
            corpus, conteo, total, "video", DEVICE_NAME, filename, duracion, consulta)
        return {
            "respuesta_texto": analisis_texto,
            "media_base64": img_anotada_b64,
            "media_type": "image",
            "grafico_base64": grafico_b64,
            "conteo": conteo,
            "contexto_gis": {"lat": lat, "lon": lon, "sources": {}, "densidad": densidad},
            "datos_normativos": {"status": "video_procesado", "total_aforo": total}
        }

    # Caso 3: Imagen estática
    try:
        pil_img = Image.open(io.BytesIO(contents)).convert("RGB")
    except Exception as e:
        logger.error(f"Error abriendo imagen: {e}")
        raise HTTPException(status_code=400, detail="Formato de archivo no válido.")

    # Ejecución de la red neuronal (bloqueante: se corre en un hilo de trabajo)
    resultado_vision = await asyncio.to_thread(procesar_imagen_cuda, pil_img)
    conteo = resultado_vision["conteo"]
    total = resultado_vision["total"]
    img_anotada_b64 = resultado_vision["annotated_base64"]
    grafico_b64 = generar_grafico_conteo_base64(conteo)

    analisis_texto, densidad = respuestas.texto_aforo(
        corpus, conteo, total, "imagen", DEVICE_NAME, filename, 0, consulta)

    return {
        "respuesta_texto": analisis_texto,
        "media_base64": img_anotada_b64,
        "media_type": "image",
        "grafico_base64": grafico_b64,
        "conteo": conteo,
        "contexto_gis": {"lat": lat, "lon": lon, "sources": {}, "densidad": densidad},
        "datos_normativos": {"status": "imagen_procesada", "total_aforo": total}
    }

@app.post("/api/live_frame")
@app.post("/api/v1/live_frame")
async def live_frame_endpoint(request: Request):
    """Procesamiento de fotogramas de la cámara."""
    body = await request.body()
    if not body or len(body) < 100:
        return Response(status_code=400, content="Frame vacío")
    
    try:
        img = Image.open(io.BytesIO(body)).convert("RGB")
    except Exception:
        return Response(status_code=400, content="Frame corrupto")

    model = get_yolo_model()
    if model is not None:
        try:
            # Inferencia a alta velocidad en GPU. Se ejecuta en un hilo de trabajo
            # (asyncio.to_thread) para no bloquear el event loop de FastAPI: así el
            # servicio puede atender /api/health y otras peticiones mientras se
            # procesa cada fotograma de la cámara en vivo.
            detecciones, img = await asyncio.to_thread(_procesar_fotograma, model, img)
        except Exception as e:
            logger.error(f"Error procesando frame: {e}")

    out_buf = io.BytesIO()
    img.save(out_buf, format="JPEG", quality=70)
    return Response(content=out_buf.getvalue(), media_type="image/jpeg")


def _procesar_fotograma(model, img: Image.Image):
    """Pipeline CPU/GPU de un fotograma (bloqueante); corre fuera del event loop."""
    detecciones = asignar_conductores(model.detectar(img, conf=0.30))
    img = anotar_fotograma(img, detecciones, f"{PROVEEDOR}: {DEVICE_NAME[:18]}")
    return detecciones, img

@app.post("/api/live_reset")
@app.post("/api/v1/live_reset")
async def live_reset_endpoint(session_id: Optional[str] = None):
    """Resetea las estadísticas de la sesión de cámara en vivo."""
    return {"status": "reset_completado", "session_id": session_id}

@app.post("/api/exportar_excel")
@app.post("/api/v1/exportar_excel")
async def exportar_excel_endpoint(request: Request):
    """Generación y descarga de reporte Excel de aforo y movilidad urbana."""
    data = await request.json()
    conteo = data.get("conteo", {})
    lat = data.get("lat")
    lon = data.get("lon")

    wb = openpyxl.Workbook() if OPENPYXL_AVAILABLE else None
    if wb is None:
        raise HTTPException(status_code=500, detail="Módulo openpyxl no disponible.")

    ws = wb.active
    ws.title = "Aforo URBIN"
    
    # Estilos
    header_fill = PatternFill(start_color="1e293b", end_color="1e293b", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="ffffff")
    title_font = Font(name="Calibri", size=14, bold=True, color="0f172a")
    
    ws["A1"] = "REPORTE TÉCNICO DE AFORO Y MOVILIDAD URBANA"
    ws["A1"].font = title_font
    ws["A2"] = f"Generado por el motor de IA URBIN ({DEVICE_NAME}, {PROVEEDOR}) el {time.strftime('%Y-%m-%d %H:%M:%S')}"
    ws["A3"] = f"Ubicación Georreferenciada: Latitud {lat or 'N/A'}, Longitud {lon or 'N/A'}"
    
    ws["A5"] = "Categoría de Movilidad"
    ws["B5"] = "Conteo Registrado"
    ws["C5"] = "Porcentaje del Aforo"
    
    for col in ["A5", "B5", "C5"]:
        cell = ws[col]
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    
    total = sum(conteo.values()) or 1
    row = 6
    for k, v in conteo.items():
        ws.cell(row=row, column=1, value=respuestas.ETIQUETAS.get(k, k.replace("_", " ").capitalize()))
        ws.cell(row=row, column=2, value=v)
        pct = f"{(v / total) * 100:.1f}%"
        ws.cell(row=row, column=3, value=pct)
        row += 1
        
    ws.cell(row=row, column=1, value="TOTAL")
    ws.cell(row=row, column=1).font = Font(bold=True)
    ws.cell(row=row, column=2, value=sum(conteo.values()))
    ws.cell(row=row, column=2).font = Font(bold=True)
    ws.cell(row=row, column=3, value="100%")
    ws.cell(row=row, column=3).font = Font(bold=True)
    
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 22

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=URBIN_Reporte_Estadistico.xlsx"}
    )

# ================= SERVIDOR DE ARCHIVOS ESTÁTICOS Y FRONTEND =================

@app.get("/")
async def serve_root():
    """Sirve la portada principal index.html."""
    return FileResponse(BASE_DIR / "index.html")

@app.get("/{full_path:path}")
async def serve_static_or_html(full_path: str):
    """Sirve archivos estáticos y páginas HTML de UrbanBuild de forma autónoma."""
    if not full_path or full_path == "/":
        return FileResponse(BASE_DIR / "index.html")
    
    try:
        target = (BASE_DIR / full_path).resolve()
        target.relative_to(BASE_DIR)
    except Exception:
        raise HTTPException(status_code=403, detail="Acceso denegado")

    # Manejo de rutas sin extensión (ej: /normatividad -> normatividad.html)
    if not target.exists() and not target.suffix:
        html_candidate = target.with_suffix(".html")
        if html_candidate.exists():
            target = html_candidate

    if target.exists() and target.is_file():
        # Evitar servir código fuente, configuración y binarios internos
        rel_parts = {p.lower() for p in target.relative_to(BASE_DIR).parts}
        blocked_dirs = {"__pycache__", "lib", "functions", "tests", "node_modules", "dev", "api"}
        blocked_names = {
            ".env", ".urbin_key", "vercel.json", "package.json", "package-lock.json", ".vercelignore",
            "cuda_ai_service.py", "server.js", "build.js", "build-rag-index.js",
            "requirements.txt", "README.md", "GUIA_CUDA_Y_VERCEL.md", "_headers",
            "yolov8n.pt", "yolov8n.onnx", "cloudflared.exe",
        }
        # En Windows los nombres no distinguen mayúsculas: se compara en minúsculas
        nombres = {n.lower() for n in blocked_names}
        extensiones = (".bat", ".cmd", ".ps1", ".py", ".pt", ".onnx", ".exe")
        if target.name.startswith(".") or target.name.lower() in nombres or target.suffix.lower() in extensiones or rel_parts & blocked_dirs:
            raise HTTPException(status_code=403, detail="Acceso denegado")
        return FileResponse(target)

    raise HTTPException(status_code=404, detail="Archivo no encontrado")

get_yolo_model()  # carga el modelo al iniciar para mostrar el dispositivo

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("CUDA_PORT", 8000))
    # Por defecto solo este equipo. URBIN_HOST=0.0.0.0 lo abre a la red local.
    host = os.environ.get("URBIN_HOST", "").strip() or "127.0.0.1"
    print(f"\n=======================================================")
    print(f" Iniciando motor de IA (ONNX Runtime) en http://127.0.0.1:{port}")
    print(f" Aceleración activa: {DEVICE_NAME}")
    print(f" Sin dependencias de APIs externas ni cobros en la nube.")
    if host not in ("127.0.0.1", "localhost"):
        print(f" AVISO: URBIN_HOST={host}; otros equipos de tu red pueden usar el motor sin clave.")
    if not clave_api():
        print(" AVISO: sin PIMUS_API_KEY ni .urbin_key; el API queda abierto si publicas un túnel.")
    print(f"=======================================================\n")
    uvicorn.run(app, host=host, port=port)
