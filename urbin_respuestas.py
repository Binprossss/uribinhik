"""Motor de respuestas de UrbanBuild (sin dependencias externas).

- Búsqueda normativa BM25 sobre rag/index.json (sin acentos, con sinónimos).
- Respuestas de chat ancladas en los fragmentos encontrados.
- Textos de análisis de aforo (imagen/video) y de documentos.

Las respuestas salen en texto plano: el proxy elimina asteriscos y emojis.
"""
import math
import re
import unicodedata
import zipfile
import io
import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from collections import Counter, OrderedDict
from typing import Any, Dict, List, Optional, Tuple

STOP = set("""
de la el los las y o u e en a al del un una unos unas por para con sin que se su sus es son ser
como mas lo le les ya no si sobre entre este esta estos estas cual cuales cuando donde quien
puede pueden debe deben hay tiene tienen cada todo toda todos todas otro otra tambien solo
muy pero porque segun hacia desde hasta ante bajo tras durante mediante favor quiero necesito
dame dime indica explica cuales cuanto cuantos cuanta cuantas aplica aplicable
dilo expresamente evidencia fuente respalda respaldan punto dato datos aqui ubicacion fundamento
normativa normativo gis consulta respuesta
""".split())

# Conceptos relacionados: la búsqueda expande cada término con sus afines.
SINONIMOS = {
    "banqueta": ["acera", "peatonal", "peaton"],
    "acera": ["banqueta", "peatonal"],
    "peaton": ["peatonal", "banqueta", "cruce"],
    "peatonal": ["peaton", "banqueta"],
    "discapacidad": ["accesibilidad", "rampa", "movilidad reducida"],
    "accesibilidad": ["discapacidad", "rampa", "universal"],
    "rampa": ["accesibilidad", "discapacidad", "pendiente"],
    "ciclovia": ["bicicleta", "ciclista", "ciclopista"],
    "ciclista": ["bicicleta", "ciclovia"],
    "bicicleta": ["ciclista", "ciclovia"],
    "estacionamiento": ["cajon", "cajones"],
    "cajon": ["estacionamiento"],
    "autobus": ["transporte publico", "parada"],
    "transporte": ["autobus", "parada"],
    "vialidad": ["calle", "arroyo", "seccion vial"],
    "calle": ["vialidad", "arroyo"],
    "cesion": ["donacion", "area de cesion", "destinos"],
    "lote": ["predio"],
    "predio": ["lote"],
}

# Temas con criterios de diseño. No llevan cifras: los valores normativos solo
# se citan de los fragmentos encontrados en los PDF.
TEMAS = [
    {
        "id": "peatonal", "busqueda": "banqueta peatonal cruce", "titulo": "banquetas y circulación peatonal",
        "claves": ["banqueta", "acera", "peaton", "peatonal", "cruce", "cruces", "paso peatonal", "caminar"],
        "criterios": [
            "Mantener una franja de circulación continua y libre de obstáculos; ubicar mobiliario, arbolado y registros fuera de ella.",
            "Resolver los cruces a nivel con continuidad de la banqueta, rampas y tiempos semafóricos suficientes para peatones lentos.",
            "Reducir distancias de cruce con orejas o extensiones de banqueta donde haya estacionamiento en vía pública.",
            "Garantizar iluminación peatonal y visibilidad en esquinas (sin vehículos estacionados sobre la esquina).",
        ],
    },
    {
        "id": "accesibilidad", "busqueda": "accesibilidad personas con discapacidad rampas", "titulo": "accesibilidad universal",
        "claves": ["discapacidad", "accesibilidad", "rampa", "silla de ruedas", "invidente", "movilidad reducida", "universal", "inclusion"],
        "criterios": [
            "Asegurar una ruta accesible continua desde el acceso al predio hasta cada destino, sin escalones ni desniveles bruscos.",
            "Colocar rampas en cada cruce y cambio de nivel, con superficie antiderrapante y guía táctil donde corresponda.",
            "Reservar cajones de estacionamiento para personas con discapacidad cerca de los accesos y señalizarlos.",
            "Usar señalización vertical y horizontal con el símbolo de accesibilidad y alertas audibles o táctiles en cruces.",
        ],
    },
    {
        "id": "ciclista", "busqueda": "ciclovía bicicleta ciclista", "titulo": "movilidad ciclista",
        "claves": ["ciclovia", "ciclista", "bicicleta", "bici", "ciclopista", "biciestacionamiento"],
        "criterios": [
            "Conectar los tramos en una red continua; una ciclovía aislada que termina de golpe pierde la mayor parte de su utilidad.",
            "Definir el nivel de segregación según velocidad y volumen vehicular: a más velocidad, más separación física.",
            "Proteger las intersecciones, que es donde ocurren la mayoría de los conflictos (cruces señalizados, giros controlados).",
            "Prever biciestacionamiento seguro en destinos y paradas de transporte público.",
        ],
    },
    {
        "id": "transporte", "busqueda": "transporte público parada", "titulo": "transporte público",
        "claves": ["transporte", "autobus", "parada", "paradero", "camion", "ruta", "brt", "intermodal"],
        "criterios": [
            "Ubicar paradas accesibles con refugio, banca, iluminación e información de rutas, conectadas con banquetas continuas.",
            "Evaluar carriles o prioridad semafórica en corredores con alta frecuencia de unidades.",
            "Integrar la parada con cruces seguros y biciestacionamiento para facilitar la intermodalidad.",
        ],
    },
    {
        "id": "estacionamiento", "busqueda": "estacionamiento cajones", "titulo": "estacionamiento",
        "claves": ["estacionamiento", "cajon", "cajones", "parking"],
        "criterios": [
            "Calcular el número de cajones con la tabla del reglamento según el uso y la superficie del proyecto (ver fragmentos citados).",
            "Incluir cajones reservados para personas con discapacidad y espacios para bicicletas y motocicletas.",
            "Resolver accesos y salidas sin invadir la banqueta ni generar colas sobre la vía pública.",
        ],
    },
    {
        "id": "zonificacion", "busqueda": "zonificación usos destinos coeficiente ocupación utilización", "titulo": "zonificación y uso de suelo",
        "claves": ["zonificacion", "uso de suelo", "usos", "cos", "cus", "coeficiente", "altura", "compatibilidad", "ppdu", "plan parcial", "densidad", "restriccion"],
        "criterios": [
            "Identificar la clave de zona del predio en el Plan Parcial (PPDU) o el instrumento vigente del municipio.",
            "Con esa clave, revisar la tabla de usos y destinos (permitido, condicionado o prohibido) y los coeficientes de ocupación y utilización.",
            "Verificar restricciones frontales, laterales y de altura, y las afectaciones por vialidad o infraestructura.",
        ],
        "requiere_predio": True,
    },
    {
        "id": "seguridad", "busqueda": "seguridad vial velocidad señalización", "titulo": "seguridad vial",
        "claves": ["seguridad vial", "velocidad", "accidente", "pacificacion", "reductor", "semaforo", "senalizacion", "atropello"],
        "criterios": [
            "Diseñar la calle para la velocidad objetivo: ancho de carriles, radios de giro cerrados y cruces elevados donde hay peatones.",
            "Revisar señalización horizontal y vertical y la sincronización semafórica en los puntos de mayor conflicto.",
            "Priorizar la intervención en intersecciones con historial de incidentes y cerca de escuelas y equipamientos.",
        ],
    },
    {
        "id": "cesiones", "busqueda": "áreas de cesión para destinos urbanización", "titulo": "urbanización, cesiones y equipamiento",
        "claves": ["cesion", "cesiones", "urbanizacion", "equipamiento", "destinos", "fraccionamiento", "donacion"],
        "criterios": [
            "Determinar las áreas de cesión para destinos según la superficie y el tipo de acción urbanística.",
            "Confirmar las obras de urbanización que deben tener las áreas de cesión para su operación inmediata.",
        ],
    },
]

MAX_SESIONES = 500
_ultima_consulta: "OrderedDict[str, str]" = OrderedDict()


def norm(texto: Any) -> str:
    s = unicodedata.normalize("NFKD", str(texto or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower()


def _stem(w: str) -> str:
    if len(w) > 5 and w.endswith("es"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s"):
        return w[:-1]
    return w


def tokens(texto: Any) -> List[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", norm(texto)) if len(w) > 2 and w not in STOP]


def limpiar(texto: Any) -> str:
    return re.sub(r"\s+", " ", str(texto or "")).strip()


class Corpus:
    """Índice BM25 en memoria sobre los fragmentos de rag/index.json."""

    K1, B = 1.4, 0.75

    def __init__(self, docs: List[Dict[str, Any]], chunks: List[Dict[str, Any]]):
        self.docs = docs or []
        self.chunks = chunks or []
        self.tf: List[Counter] = []
        self.norm_text: List[str] = []
        self.len: List[int] = []
        df: Counter = Counter()
        for c in self.chunks:
            cuerpo = tokens(c.get("t", ""))
            cab = tokens(f"{c.get('h', '')} {c.get('ref', '')}")
            cnt = Counter(cuerpo)
            for t in cab:  # el encabezado y la referencia pesan el doble
                cnt[t] += 2
            self.tf.append(cnt)
            self.len.append(max(1, len(cuerpo)))
            self.norm_text.append(norm(c.get("t", "")))
            df.update(cnt.keys())
        n = max(1, len(self.chunks))
        self.avg = sum(self.len) / n if self.chunks else 1.0
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def __bool__(self) -> bool:
        return bool(self.chunks)

    def titulo(self, d: int) -> str:
        if isinstance(d, int) and 0 <= d < len(self.docs):
            return self.docs[d].get("title", f"Documento {d}")
        return "Normativa"

    def _expandir(self, consulta: str) -> Tuple[List[str], List[str]]:
        base = tokens(consulta)
        extra: List[str] = []
        crudo = norm(consulta)
        for t in base:
            for sin in SINONIMOS.get(t, []):
                extra.extend(tokens(sin))
        for clave, sins in SINONIMOS.items():
            if " " in clave and clave in crudo:
                for sin in sins:
                    extra.extend(tokens(sin))
        return base, [e for e in dict.fromkeys(extra) if e not in base]

    def buscar(self, consulta: str, top_k: int = 4) -> List[Dict[str, Any]]:
        if not self.chunks or not isinstance(consulta, str) or not consulta.strip():
            return []
        base, extra = self._expandir(consulta)
        if not base and not extra:
            return []
        articulos = {f"Art. {n}" for n in re.findall(r"art[ií]culos?\s+(\d+)", consulta, flags=re.I)}
        palabras = re.findall(r"[a-z0-9]+", norm(consulta))
        pares = [f"{a} {b}" for a, b in zip(palabras, palabras[1:]) if a not in STOP and b not in STOP]

        puntuados: List[Tuple[float, int, float]] = []
        for i, cnt in enumerate(self.tf):
            score, hits = 0.0, 0
            norma_len = 1 - self.B + self.B * self.len[i] / self.avg
            for peso, lista in ((1.0, base), (0.4, extra)):
                for t in lista:
                    f = cnt.get(t, 0)
                    if f:
                        if peso == 1.0:
                            hits += 1
                        score += peso * self.idf.get(t, 0) * f * (self.K1 + 1) / (f + self.K1 * norma_len)
            if not score:
                continue
            for p in pares:
                if p in self.norm_text[i]:
                    score += 1.5
            if len(limpiar(self.chunks[i].get("t", ""))) < 60:
                score *= 0.3  # fragmentos casi vacíos ("Artículo 138.…")
            if self.chunks[i].get("ref") in articulos:
                score += 20
            cobertura = hits / len(base) if base else 0.0
            puntuados.append((score * (0.5 + cobertura), i, cobertura))

        if not puntuados:
            return []
        puntuados.sort(reverse=True)
        mejor = puntuados[0][0]
        minimo = max(0.35 * mejor, 1.0)
        elegidos: List[Tuple[float, int, float]] = []
        vistos, por_doc = set(), Counter()
        for pasada in (2, 99):  # primero máx. 2 por documento, luego se completa
            for s, i, cob in puntuados:
                if len(elegidos) >= top_k:
                    break
                c = self.chunks[i]
                clave = (c.get("d"), c.get("ref"), c.get("p"))
                if s < minimo or clave in vistos or por_doc[c.get("d")] >= pasada:
                    continue
                # Consultas de 3 o más palabras: el fragmento debe cubrir al menos dos
                # (cuenta la palabra o un sinónimo), salvo que se pida ese artículo.
                propias = set(base)
                if len(propias) >= 3 and c.get("ref") not in articulos:
                    cubiertas = sum(
                        1 for t in propias
                        if t in self.tf[i] or any(x in self.tf[i] for s in SINONIMOS.get(t, []) for x in tokens(s)))
                    if cubiertas < 2:
                        continue
                vistos.add(clave)
                por_doc[c.get("d")] += 1
                elegidos.append((s, i, cob))

        resultados = []
        claves = set(base) | set(extra)
        for s, i, _ in elegidos:
            c = self.chunks[i]
            resultados.append({
                "texto": c.get("t", ""),
                "fragmento": self._fragmento(c.get("t", ""), claves),
                "ref": c.get("ref", "") or "Disposición general",
                "encabezado": limpiar(c.get("h", "")),
                "pagina": c.get("p", 1),
                "documento": self.titulo(c.get("d", 0)),
                "score": round(s, 2),
            })
        return resultados

    @staticmethod
    def _fragmento(texto: str, claves: set, limite: int = 330) -> str:
        t = limpiar(texto)
        if len(t) <= limite:
            return t
        frases = re.split(r"(?<=[.;:])\s+", t)
        mejor, mejor_s = 0, -1
        for k, fr in enumerate(frases):
            s = sum(1 for w in tokens(fr) if w in claves)
            if s > mejor_s:
                mejor, mejor_s = k, s
        out = frases[mejor]
        k = mejor + 1
        while k < len(frases) and len(out) + len(frases[k]) < limite:
            out += " " + frases[k]
            k += 1
        if len(out) > limite:
            out = out[:limite].rsplit(" ", 1)[0] + "…"
        elif k < len(frases) or mejor > 0:
            out = ("…" if mejor > 0 else "") + out + ("…" if k < len(frases) else "")
        return out


# ------------------------------------------------------------------ GIS

FUENTES_GIS = [
    ("IMEPLAN Zonificación primaria", "https://geoserver2.imeplan.mx/geoserver/sigmetro/wms", "Zonificación primaria"),
    ("Guadalajara E3 Zonificación primaria", "https://mapa.guadalajara.gob.mx:8443/geoserver/ordenamiento/wms",
     "ordenamiento:E3-Zonificación Primaria"),
]
_cache_gis: Dict[Tuple[float, float], Tuple[float, Dict[str, Any]]] = {}
PALABRAS_PREDIO = {"zonificacion", "uso", "suelo", "ppdu", "coeficient", "cos", "cus", "altura", "predio",
                   "terreno", "restriccion", "construir", "lote", "zona", "plan"}


def pregunta_de_predio(consulta: str) -> bool:
    return bool(set(tokens(consulta)) & PALABRAS_PREDIO)


def _wms_feature_info(nombre: str, url: str, capa: str, lat: float, lon: float, timeout: float = 8.0) -> Dict[str, Any]:
    d = 0.0005  # ~55 m alrededor del punto
    params = {
        "service": "WMS", "version": "1.1.1", "request": "GetFeatureInfo", "layers": capa,
        "query_layers": capa, "styles": "", "srs": "EPSG:4326",
        "bbox": f"{lon - d},{lat - d},{lon + d},{lat + d}", "width": "101", "height": "101",
        "x": "50", "y": "50", "info_format": "application/json", "feature_count": "5",
    }
    try:
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                     headers={"User-Agent": "UrbanBuild/2.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read(2_000_000).decode("utf-8", errors="ignore"))
        feats = []
        for f in (data.get("features") or [])[:5]:
            props = f.get("properties") or {}
            limpio = {k: v for k, v in props.items()
                      if v not in (None, "") and isinstance(v, (str, int, float, bool))}
            feats.append({"properties": dict(list(limpio.items())[:12])})
        return {"status": "consultado" if feats else "sin_elementos_en_el_punto", "features": feats}
    except Exception as e:  # sin red, capa inexistente, respuesta no JSON, etc.
        return {"status": f"no_disponible ({type(e).__name__})", "features": []}


def consultar_gis(lat: Any, lon: Any) -> Dict[str, Any]:
    """Consulta en vivo (WMS GetFeatureInfo) la zonificación del punto. Bloqueante."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return {}
    clave = (round(la, 5), round(lo, 5))
    previo = _cache_gis.get(clave)
    if previo and time.time() - previo[0] < 300:
        return previo[1]
    with ThreadPoolExecutor(max_workers=len(FUENTES_GIS)) as ex:
        futuros = [(n, ex.submit(_wms_feature_info, n, u, c, la, lo)) for n, u, c in FUENTES_GIS]
        res = {n: f.result() for n, f in futuros}
    if any(v["features"] for v in res.values()):
        _cache_gis[clave] = (time.time(), res)
        if len(_cache_gis) > 200:
            _cache_gis.pop(next(iter(_cache_gis)))
    return res


def _texto_gis(gis: Dict[str, Any]) -> str:
    lineas = []
    for nombre, fuente in gis.items():
        feats = fuente.get("features", [])
        if not feats:
            lineas.append(f"- {nombre}: sin datos en este punto ({fuente.get('status', 'sin estado')})")
            continue
        lineas.append(f"- {nombre}:")
        for f in feats[:3]:
            attrs = [f"{k}: {str(v)[:70]}" for k, v in list(f["properties"].items())[:6]]
            lineas.append("   • " + " · ".join(attrs))
    return "\n".join(lineas)


def _terminos_zona(gis: Dict[str, Any]) -> str:
    """Valores cortos de texto de la zonificación (p. ej. 'Habitacional') para afinar la búsqueda normativa."""
    vals = []
    for fuente in gis.values():
        for f in fuente.get("features", [])[:2]:
            for v in f["properties"].values():
                if isinstance(v, str) and 3 <= len(v) <= 60 and not v.isdigit():
                    vals.append(v)
    return " ".join(vals[:4])


def _formatear_hallazgos(hallazgos: List[Dict[str, Any]]) -> str:
    lineas = []
    for n, h in enumerate(hallazgos, 1):
        lineas.append(f"{n}. {h['documento']}, {h['ref']} (pág. {h['pagina']})")
        lineas.append(f"   \"{h['fragmento']}\"")
    return "\n".join(lineas)


def _detectar_temas(consulta: str) -> List[Dict[str, Any]]:
    crudo = " " + norm(consulta) + " "
    toks = set(tokens(consulta))
    pts = []
    for tema in TEMAS:
        n = 0
        for clave in tema["claves"]:
            if " " in clave:
                n += 2 if clave in crudo else 0
            elif _stem(clave) in toks or clave in toks:
                n += 1
        if n:
            pts.append((n, tema))
    pts.sort(key=lambda x: -x[0])
    return [t for _, t in pts[:2]]


def extraer_coeficientes(hallazgos: List[Dict[str, Any]]) -> List[str]:
    """Coeficientes mencionados literalmente en los fragmentos (no se inventan)."""
    patron = re.compile(r"\b(COS|CUS|CUZ)\b[^0-9\n]{0,40}?(\d+[.,]\d+)")
    out = []
    for h in hallazgos:
        for m in patron.finditer(h["texto"]):
            out.append(f"{m.group(1)}: {m.group(2).replace(',', '.')} ({h['documento']}, {h['ref']})")
    return list(dict.fromkeys(out))[:8]


def _recordar(session_id: str, consulta: str) -> str:
    """Si la pregunta es muy corta, se completa con el tema de la anterior."""
    if session_id in ("", "default"):
        return consulta
    previa = _ultima_consulta.get(session_id, "")
    if previa and len(tokens(consulta)) <= 2:
        efectiva = f"{previa} {consulta}"
    else:
        efectiva = consulta
    _ultima_consulta[session_id] = efectiva
    _ultima_consulta.move_to_end(session_id)
    while len(_ultima_consulta) > MAX_SESIONES:
        _ultima_consulta.popitem(last=False)
    return efectiva


def responder_chat(corpus: Corpus, pregunta: str, lat: Any = None, lon: Any = None,
                   session_id: str = "default", gis: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    pregunta = limpiar(pregunta) or "Consulta normativa y de movilidad"
    efectiva = _recordar(session_id, pregunta)
    gis = gis or {}
    gis_con_datos = any(f.get("features") for f in gis.values())
    if gis_con_datos:
        efectiva = f"{efectiva} {_terminos_zona(gis)}"
    hallazgos = corpus.buscar(efectiva, top_k=4)
    temas = _detectar_temas(efectiva)
    aproximado = False
    if not hallazgos and temas:  # redacción rara: se busca con las palabras clave del tema
        hallazgos = corpus.buscar(temas[0]["busqueda"], top_k=4)
        aproximado = bool(hallazgos)
    pide_predio = any(t.get("requiere_predio") for t in temas)
    tiene_coords = lat not in (None, "") and lon not in (None, "")

    partes: List[str] = []
    if tiene_coords:
        partes.append(f"UBICACIÓN: {lat}, {lon}")
    if gis:
        encabezado = "ZONIFICACIÓN EN EL PUNTO (consulta en vivo a los visores de IMEPLAN y Guadalajara)"
        partes.append(encabezado + "\n" + _texto_gis(gis))

    if hallazgos:
        docs = sorted({h["documento"] for h in hallazgos})
        if aproximado:
            partes.append(
                f"No encontré coincidencias exactas con tu redacción; estos artículos corresponden al tema "
                f"\"{temas[0]['titulo']}\" y están en: {', '.join(docs)}."
            )
        else:
            partes.append(f"Encontré {len(hallazgos)} fragmentos relacionados con tu consulta en: {', '.join(docs)}.")
        partes.append("FUNDAMENTO NORMATIVO\n" + _formatear_hallazgos(hallazgos))
    else:
        partes.append(
            "No encontré texto relacionado con tu consulta en los documentos indexados "
            "(Código Urbano, Reglamento de Zonificación, Ley de Movilidad, Ley de Inclusión y accesibilidad). "
            "Prueba con términos más específicos, por ejemplo: banquetas, rampas, ciclovías, estacionamiento, "
            "cesiones, o cita un artículo (\"artículo 138\")."
        )

    for tema in temas:
        partes.append(
            f"CRITERIOS TÉCNICOS: {tema['titulo'].upper()}\n" + "\n".join(f"- {c}" for c in tema["criterios"])
        )

    if pide_predio or (tiene_coords and pregunta_de_predio(efectiva)):
        if gis_con_datos:
            partes.append(
                "ALCANCE: la zonificación se consultó en vivo a los visores públicos; confirma la clave de zona y "
                "los coeficientes COS/CUS en el PPDU vigente o con una constancia de compatibilidad urbanística antes "
                "de usarlos en un trámite."
            )
        elif tiene_coords:
            partes.append(
                "ALCANCE: no pude obtener la zonificación de este punto de los visores públicos (sin conexión, sin "
                "datos o capa no disponible), y los PDF no contienen la clave de zona de predios. Obtén la clave en el "
                "PPDU o en el visor de IMEPLAN y luego consulta aquí los artículos que la regulan."
            )
        else:
            partes.append(
                "ALCANCE: sin coordenadas no puedo consultar la zonificación de un predio. Indica latitud y longitud, "
                "u obtén la clave de zona en el PPDU, y luego consulta aquí los artículos que la regulan."
            )

    if hallazgos:
        partes.append(
            "NOTA: los fragmentos se extraen automáticamente de los PDF y pueden estar cortados; "
            "confirma el texto vigente en el documento antes de usarlo en un trámite."
        )

    coef = extraer_coeficientes(hallazgos)
    return {
        "respuesta_texto": "\n\n".join(partes),
        "datos_normativos": {
            "status": "con_fundamento" if hallazgos else "sin_fundamento",
            "coefficients": coef,
            "compatibility": [],
            "normativas_encontradas": len(hallazgos),
            "referencias": [
                {"documento": h["documento"], "ref": h["ref"], "pagina": h["pagina"]} for h in hallazgos
            ],
            "temas": [t["id"] for t in temas],
        },
        "contexto_gis": {"lat": lat, "lon": lon, "sources": gis},
    }


# ---------------------------------------------------------------- aforo

ETIQUETAS = {
    "peatones": "Peatones",
    "vehiculos": "Vehículos particulares",
    "transporte_publico": "Transporte público",
    "ciclistas": "Ciclistas",
    "motocicletas": "Motocicletas",
    "camiones": "Transporte de carga",
}
CONSULTAS_DEFECTO = {"", "analizar escena vial", "analisis de aforo y movilidad", "consulta normativa y de movilidad"}


def densidad(total: int) -> str:
    if total == 0:
        return "sin elementos detectados"
    if total < 10:
        return "baja"
    if total < 25:
        return "moderada"
    return "alta"


def _observaciones(conteo: Dict[str, int], total: int) -> List[str]:
    if not total:
        return []
    p = lambda k: conteo.get(k, 0) / total
    obs = []
    if p("peatones") + p("ciclistas") >= 0.4:
        obs.append("Predominan usuarios vulnerables: revisa cruces peatonales, tiempos semafóricos, iluminación y banquetas continuas.")
    if conteo.get("ciclistas", 0):
        obs.append("Hay ciclistas en la escena: evalúa si existe infraestructura ciclista segura o si comparten carril con vehículos.")
    if conteo.get("transporte_publico", 0):
        obs.append("Hay transporte público: revisa paradas accesibles, bahías y conflictos con el estacionamiento en vía pública.")
    if conteo.get("camiones", 0):
        obs.append("Hay transporte de carga: revisa maniobras, horarios de carga y descarga y radios de giro.")
    if p("vehiculos") + p("motocicletas") >= 0.6:
        obs.append("Predomina el tráfico motorizado: considera medidas de pacificación y control de velocidad si hay peatones cerca.")
    return obs


def _consulta_normativa(conteo: Dict[str, int]) -> str:
    tem = {"peatones": "peatonal banqueta cruce", "ciclistas": "ciclovía bicicleta",
           "transporte_publico": "transporte público parada", "vehiculos": "vialidad estacionamiento",
           "camiones": "transporte de carga vialidad", "motocicletas": "motocicleta vialidad"}
    top = [k for k, v in sorted(conteo.items(), key=lambda kv: -kv[1]) if v][:2]
    return " ".join(tem[k] for k in top if k in tem)


def texto_aforo(corpus: Corpus, conteo: Dict[str, int], total: int, tipo: str, dispositivo: str,
                nombre_archivo: str = "", duracion: float = 0, consulta: str = "") -> Tuple[str, str]:
    """Devuelve (texto, descripción de densidad)."""
    dens = densidad(total)
    if tipo == "video":
        cab = f"ANÁLISIS DE VIDEO VIAL ({nombre_archivo}, ~{duracion} s) · procesado en {dispositivo}"
    else:
        cab = f"ANÁLISIS DE IMAGEN VIAL ({nombre_archivo or 'imagen'}) · procesado en {dispositivo}"
    partes = [cab]

    if total == 0:
        partes.append(
            "No se detectaron peatones, ciclistas ni vehículos. Prueba con una toma más frontal o elevada, "
            "con buena iluminación, y sujetos de tamaño visible en la imagen."
        )
    else:
        filas = sorted(((k, v) for k, v in conteo.items() if v), key=lambda kv: -kv[1])
        lineas = [f"- {ETIQUETAS.get(k, k.capitalize())}: {v} ({v * 100 / total:.0f}%)" for k, v in filas]
        partes.append(f"ELEMENTOS CLASIFICADOS: {total}\n" + "\n".join(lineas))
        partes.append(f"DENSIDAD DE LA ESCENA: {dens}")
        obs = _observaciones(conteo, total)
        if obs:
            partes.append("LECTURA\n" + "\n".join(f"- {o}" for o in obs))

    q = _consulta_normativa(conteo)
    if norm(consulta).strip() not in CONSULTAS_DEFECTO and consulta:
        partes.append("SOBRE TU PREGUNTA\n" + _bloque_rag(corpus, consulta, 2))
    elif q:
        bloque = _bloque_rag(corpus, q, 2, vacio="")
        if bloque:
            partes.append("NORMATIVA RELACIONADA\n" + bloque)

    if tipo == "video":
        partes.append(
            "NOTA: las cifras son el máximo detectado a la vez en un fotograma (muestreo de 2 por segundo, "
            "hasta 60 muestras), no el total de personas o vehículos que pasaron. Para un aforo por intervalo "
            "usa videos de un tramo fijo y compara el mismo periodo."
        )
    else:
        partes.append(
            "NOTA: es el conteo de una sola imagen, no un aforo por periodo ni un nivel de servicio vial. "
            "Las detecciones con baja confianza o muy lejanas pueden omitirse."
        )
    return "\n\n".join(partes), dens


def _bloque_rag(corpus: Corpus, consulta: str, n: int, vacio: str = "No encontré fragmentos relacionados.") -> str:
    h = corpus.buscar(consulta, top_k=n)
    return _formatear_hallazgos(h) if h else vacio


# ------------------------------------------------------------ documentos

def _extraer_texto(nombre: str, datos: bytes) -> Tuple[str, int]:
    n = nombre.lower()
    try:
        if n.endswith(".txt"):
            return datos.decode("utf-8", errors="ignore"), 0
        if n.endswith(".pdf"):
            try:
                from pypdf import PdfReader
            except Exception:
                return "", -1
            lector = PdfReader(io.BytesIO(datos))
            paginas = len(lector.pages)
            texto = " ".join((p.extract_text() or "") for p in lector.pages[:40])
            return texto, paginas
        if n.endswith(".docx"):
            with zipfile.ZipFile(io.BytesIO(datos)) as z:
                xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
            xml = re.sub(r"</w:p>", "\n", xml)
            return re.sub(r"<[^>]+>", "", xml), 0
    except Exception:
        return "", 0
    return "", 0


def texto_documento(corpus: Corpus, nombre: str, datos: bytes, consulta: str = "") -> Dict[str, Any]:
    texto, paginas = _extraer_texto(nombre, datos)
    kb = max(1, len(datos) // 1024)
    partes = [f"ANÁLISIS DEL DOCUMENTO: {nombre} ({kb} KB" + (f", {paginas} páginas)" if paginas > 0 else ")")]
    hallazgos: List[Dict[str, Any]] = []

    if paginas == -1:
        partes.append("No pude leer el PDF porque falta la librería pypdf en el equipo. Instálala con: pip install pypdf")
    elif len(limpiar(texto)) < 40:
        partes.append(
            "No se pudo extraer texto del archivo (puede ser un PDF escaneado, protegido o un formato no compatible). "
            "Prueba con un PDF con texto seleccionable, un .docx o un .txt."
        )
    else:
        palabras = tokens(texto)
        frecuentes = [w for w, _ in Counter(w for w in palabras if len(w) > 4).most_common(8)]
        partes.append(f"CONTENIDO: {len(palabras)} palabras relevantes.\nTemas frecuentes: {', '.join(frecuentes)}.")
        consulta_ok = consulta and norm(consulta).strip() not in CONSULTAS_DEFECTO
        q = f"{consulta} {' '.join(frecuentes[:4])}" if consulta_ok else " ".join(frecuentes[:6])
        hallazgos = corpus.buscar(q, top_k=3)
        if hallazgos:
            partes.append("NORMATIVA RELACIONADA CON EL DOCUMENTO\n" + _formatear_hallazgos(hallazgos))
        partes.append(
            "ALCANCE: este análisis resume el texto y sugiere normativa relacionada; no verifica el cumplimiento "
            "del proyecto ni emite un dictamen."
        )
    return {
        "respuesta_texto": "\n\n".join(partes),
        "media_base64": None,
        "media_type": "document",
        "conteo": {},
        "datos_normativos": {
            "status": "documento_procesado" if hallazgos else "documento_sin_coincidencias",
            "coefficients": extraer_coeficientes(hallazgos),
            "compatibility": [],
            "normativas_encontradas": len(hallazgos),
        },
    }
