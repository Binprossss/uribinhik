"""Detector YOLOv8 con ONNX Runtime (sin PyTorch ni Ultralytics).

Orden de aceleradores: DirectML (cualquier GPU en Windows, incluida la RTX 5050,
sin instalar el toolkit de CUDA) > CUDA (solo si no hay DirectML) > CPU.
"""
import logging
import os
import shutil
import time
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

try:  # mismo reescalado que Ultralytics si OpenCV está disponible
    import cv2
except Exception:
    cv2 = None

logger = logging.getLogger("cuda_ia")

PREFERENCIA = ("DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider")
NOMBRES_AMIGABLES = {
    "CUDAExecutionProvider": "CUDA",
    "DmlExecutionProvider": "DirectML",
    "CPUExecutionProvider": "CPU",
}


def info_gpu_nvidia() -> Tuple[str, int]:
    """Nombre y VRAM (MB) de la GPU NVIDIA vía nvidia-smi; ('', 0) si no existe."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return "", 0
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip().splitlines()
        if out:
            nombre, _, mem = out[0].rpartition(",")
            return nombre.strip(), int(float(mem.strip()))
    except Exception:
        pass
    return "", 0


class DetectorONNX:
    def __init__(self, ruta: Path, intra_threads: int = 0):
        import onnxruntime as ort

        disponibles = ort.get_available_providers()
        orden = [p for p in PREFERENCIA if p in disponibles] or ["CPUExecutionProvider"]
        so = ort.SessionOptions()
        so.log_severity_level = 3
        if intra_threads:
            so.intra_op_num_threads = intra_threads
        if "DmlExecutionProvider" in orden:  # requisitos de DirectML
            so.enable_mem_pattern = False
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.dml_id: Optional[int] = None
        self.dml_ms: Optional[float] = None
        try:
            if orden[0] == "DmlExecutionProvider":
                self.sesion = self._elegir_dml(ort, ruta, so)
            else:
                self.sesion = ort.InferenceSession(str(ruta), so, providers=orden)
        except Exception as e:  # p. ej. no hay adaptador DirectML: se cae a CPU
            logger.warning(f"No se pudo iniciar con {orden[0]} ({e}); usando CPU.")
            orden = ["CPUExecutionProvider"]
            self.sesion = ort.InferenceSession(str(ruta), so, providers=orden)

        self.proveedor = self.sesion.get_providers()[0]
        entrada = self.sesion.get_inputs()[0]
        self.nombre_entrada = entrada.name
        alto, ancho = entrada.shape[2], entrada.shape[3]
        self.tam = int(alto) if isinstance(alto, int) else 640
        self.tam_ancho = int(ancho) if isinstance(ancho, int) else self.tam
        self.aceleracion = self.proveedor != "CPUExecutionProvider"

    def _elegir_dml(self, ort, ruta: Path, so):
        """En laptops con GPU integrada + NVIDIA, DirectML puede arrancar en la integrada.
        Se prueban los adaptadores y se usa el más rápido (o DML_DEVICE_ID si está definido)."""
        forzado = os.environ.get("DML_DEVICE_ID", "").strip()
        ids = [int(forzado)] if forzado.isdigit() else range(4)
        entrada = self.nombre_entrada_tmp(ruta, ort)
        mejor = None
        for i in ids:
            try:
                ses = ort.InferenceSession(
                    str(ruta), so, providers=["DmlExecutionProvider", "CPUExecutionProvider"],
                    provider_options=[{"device_id": i}, {}])
                dummy = np.zeros((1, 3, entrada[1], entrada[2]), dtype=np.float32)
                ses.run(None, {entrada[0]: dummy})  # calentamiento
                t = time.perf_counter()
                for _ in range(5):
                    ses.run(None, {entrada[0]: dummy})
                ms = (time.perf_counter() - t) / 5 * 1000
            except Exception:
                break  # ya no hay más adaptadores
            logger.info(f"Adaptador DirectML #{i}: {ms:.1f} ms por inferencia")
            if mejor is None or ms < mejor[0]:
                mejor = (ms, i, ses)
        if mejor is None:
            raise RuntimeError("sin adaptadores DirectML")
        self.dml_ms, self.dml_id = mejor[0], mejor[1]
        return mejor[2]

    @staticmethod
    def nombre_entrada_tmp(ruta: Path, ort):
        so = ort.SessionOptions(); so.log_severity_level = 3
        m = ort.InferenceSession(str(ruta), so, providers=["CPUExecutionProvider"])
        i = m.get_inputs()[0]
        alto = i.shape[2] if isinstance(i.shape[2], int) else 640
        ancho = i.shape[3] if isinstance(i.shape[3], int) else 640
        return i.name, alto, ancho

    @property
    def etiqueta(self) -> str:
        return NOMBRES_AMIGABLES.get(self.proveedor, self.proveedor)

    def _preparar(self, img: Image.Image) -> Tuple[np.ndarray, float, float, float]:
        w, h = img.size
        r = min(self.tam_ancho / w, self.tam / h)
        nw, nh = max(1, round(w * r)), max(1, round(h * r))
        rgb = np.asarray(img.convert("RGB"))
        if cv2 is not None:
            pequena = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
        else:
            pequena = np.asarray(Image.fromarray(rgb).resize((nw, nh), Image.BILINEAR))
        px, py = (self.tam_ancho - nw) / 2, (self.tam - nh) / 2
        izq, arr = int(round(px - 0.1)), int(round(py - 0.1))
        lienzo = np.full((self.tam, self.tam_ancho, 3), 114, dtype=np.uint8)
        lienzo[arr:arr + nh, izq:izq + nw] = pequena
        x = lienzo.astype(np.float32) / 255.0
        return x.transpose(2, 0, 1)[None], r, px, py

    def detectar(self, img: Image.Image, conf: float = 0.25, iou: float = 0.45) -> List[Tuple[int, float, int, int, int, int]]:
        """Devuelve [(clase_coco, confianza, x1, y1, x2, y2)] en píxeles de la imagen original."""
        w, h = img.size
        x, r, px, py = self._preparar(img)
        salida = self.sesion.run(None, {self.nombre_entrada: x})[0]
        pred = salida[0].T  # (N, 4 + clases)
        cajas, puntajes = pred[:, :4], pred[:, 4:]
        cls = puntajes.argmax(axis=1)
        cnf = puntajes.max(axis=1)
        m = cnf >= conf
        if not m.any():
            return []
        cajas, cls, cnf = cajas[m], cls[m], cnf[m]
        xyxy = np.empty_like(cajas)
        xyxy[:, 0] = cajas[:, 0] - cajas[:, 2] / 2
        xyxy[:, 1] = cajas[:, 1] - cajas[:, 3] / 2
        xyxy[:, 2] = cajas[:, 0] + cajas[:, 2] / 2
        xyxy[:, 3] = cajas[:, 1] + cajas[:, 3] / 2
        xyxy[:, [0, 2]] = ((xyxy[:, [0, 2]] - px) / r).clip(0, w)
        xyxy[:, [1, 3]] = ((xyxy[:, [1, 3]] - py) / r).clip(0, h)
        keep = _nms(xyxy + cls[:, None] * 8192.0, cnf, iou)  # NMS por clase
        return [
            (int(cls[i]), float(cnf[i]), int(xyxy[i, 0]), int(xyxy[i, 1]), int(xyxy[i, 2]), int(xyxy[i, 3]))
            for i in keep
        ]


def _nms(cajas: np.ndarray, puntajes: np.ndarray, umbral: float) -> List[int]:
    orden = puntajes.argsort()[::-1]
    x1, y1, x2, y2 = cajas[:, 0], cajas[:, 1], cajas[:, 2], cajas[:, 3]
    area = (x2 - x1).clip(0) * (y2 - y1).clip(0)
    elegidos: List[int] = []
    while orden.size:
        i = int(orden[0])
        elegidos.append(i)
        if orden.size == 1:
            break
        resto = orden[1:]
        ix1 = np.maximum(x1[i], x1[resto]); iy1 = np.maximum(y1[i], y1[resto])
        ix2 = np.minimum(x2[i], x2[resto]); iy2 = np.minimum(y2[i], y2[resto])
        inter = (ix2 - ix1).clip(0) * (iy2 - iy1).clip(0)
        iou = inter / (area[i] + area[resto] - inter + 1e-9)
        orden = resto[iou <= umbral]
    return elegidos
