> NOTA: esta guía es OPCIONAL. Desde esta versión el sitio funciona completo en Vercel sin `cuda_ai_service.py`, sin túnel de Cloudflare y sin `127.0.0.1:8000` (ver README.md). El motor de Python solo sirve si quieres detectar con la GPU de tu equipo en modo local.

# Guía de Funcionamiento: GPU con DirectML y Despliegue con Vercel

Esta guía explica cómo opera la inteligencia artificial acelerada con **DirectML** en tu tarjeta **NVIDIA GeForce RTX 5050 (8 GB VRAM)** y cómo integrarla con un despliegue en **Vercel**.

---

## 1. ¿Por qué Vercel no puede usar tu GPU directamente?

- **Falta de hardware NVIDIA**: Vercel ejecuta funciones Serverless sobre procesadores genéricos (CPU). La inferencia con GPU necesita físicamente una tarjeta gráfica y sus controladores.
- **Tamaño de librerías**: aunque ONNX Runtime es ligero, la inferencia con GPU necesita los controladores de tu tarjeta, y Vercel impone un límite de 250 MB por función y no tiene GPU.

Por esta razón, la arquitectura recomendada es **Híbrida**:
- **Vercel** aloja el frontend web rápido y de alcance mundial.
- **Tu GPU NVIDIA** (o un servidor con GPU) ejecuta la inferencia de las redes neuronales.

---

## Aceleración con GPU (onnxruntime-directml, sin PyTorch)

El motor usa **ONNX Runtime** con el modelo `yolov8n.onnx`. No necesita PyTorch ni Ultralytics.

En Windows, para usar la RTX 5050 sin instalar CUDA:

```powershell
pip uninstall -y onnxruntime onnxruntime-gpu onnxruntime-directml
pip install onnxruntime-directml
python cuda_ai_service.py
```
Al iniciar debe decir `Red de visión lista en GPU: ... vía DirectML` y el estado de la portada mostrará la GPU. En laptops con gráfica integrada, el motor prueba los adaptadores y elige el más rápido (se ve en el log como "Adaptador DirectML #N: X ms"). Para forzar uno: `set DML_DEVICE_ID=1`.

Si dice "Sin aceleración GPU", tienes instalado `onnxruntime` (CPU): repite los comandos de arriba.

Para confirmarlo, abre `http://localhost:8000/api/health`: `"provider"` debe decir `DirectML`. La clave `"cuda_available"` solo indica que hay GPU activa (nombre heredado).

---

## 2. Modo 1: Uso 100% Local (Tu máquina como Servidor Web y de IA)

Este modo no requiere Vercel ni internet para operar la IA. Todo se ejecuta de manera local y privada en tu laptop:

1. Haz doble clic en el archivo:
   ```
   iniciar_con_cuda.bat
   ```
   o ejecuta en la consola:
   ```powershell
   python cuda_ai_service.py
   ```
2. Abre tu navegador en:
   ```
   http://localhost:8000
   ```
3. Podrás realizar:
   - Detección y conteo de vehículos, peatones y transporte con la red neuronal YOLO en la GPU.
   - Procesamiento de cámara web en vivo a alta velocidad (`/api/live_frame`).
   - Consultas al asistente RAG normativo sobre los reglamentos de Jalisco (`/api/chat`).
   - Exportación de aforos a Excel (`/api/exportar_excel`).

---

## 3. Modo 2: Despliegue Híbrido (Vercel en la Web + Tu GPU en Casa)

Vercel no puede llamar a `127.0.0.1` (para Vercel, eso es su propio servidor). Por eso se usa un túnel de Cloudflare que expone tu motor local con una URL pública.

### Automático (recomendado)
1. Haz doble clic en `conectar_con_vercel.bat`. El script:
   - inicia `cuda_ai_service.py` si no está activo,
   - abre el túnel y detecta la URL `https://...trycloudflare.com`,
   - comprueba que responda,
   - si tienes el CLI de Vercel (`npm i -g vercel`) y ejecutaste `vercel link` en esta carpeta, actualiza `URBIN_API_BASE_URL` y `PIMUS_API_KEY` en Production y redespliega solo.
2. Si no tienes el CLI, el script muestra los dos valores. Ponlos en Vercel → Settings → Environment Variables → Production y haz Redeploy.
3. Deja la ventana abierta mientras uses el sitio.

### Cómo se protege
- Desde un navegador, el motor solo acepta peticiones de `sectaaldiosdeloscamastros.com`, `demourban.vercel.app`, las páginas locales y su propia dirección. Para otro dominio (por ejemplo, una vista previa de Vercel) define `URBIN_ORIGINS` antes de iniciar.
- Por el túnel solo se expone `/api/*` (no los archivos del proyecto).
- El script crea una clave aleatoria en `.urbin_key`. Vercel la envía en `X-API-Key` (variable `PIMUS_API_KEY`) y el motor rechaza con 401 las peticiones del túnel que no la traigan. Las peticiones locales (`localhost:3000/8000`) no la necesitan.

### Red local y tamaño de archivos
- El motor y el servidor Node (`server.js`) solo escuchan en tu equipo (`127.0.0.1`). Para usarlo desde otro dispositivo de tu red define `URBIN_HOST=0.0.0.0` antes de iniciar; en ese caso cualquiera en la red puede usarlo sin clave.
- Cada petición admite hasta 50 MB. Se cambia con `URBIN_MAX_MB`.

### Manual
```powershell
python cuda_ai_service.py
cloudflared.exe tunnel --url http://127.0.0.1:8000
```
Copia la URL del túnel y en Vercel define `URBIN_API_BASE_URL = https://TU-URL.trycloudflare.com/api/v1` (y `PIMUS_API_KEY` con el contenido de `.urbin_key`, si existe). Redeploy.

### Limitaciones del túnel gratuito
- La URL **cambia cada vez** que reinicias `cloudflared`; hay que actualizarla en Vercel (el script lo hace). Para una URL fija necesitas un túnel con nombre (cuenta gratuita de Cloudflare + un dominio).
- Cloudflare corta las peticiones que tardan más de 100 s; usa videos cortos.
- Vercel limita el cuerpo de cada petición a unos 4 MB.
- Si el túnel está apagado, el sitio muestra "No hay conexión con el túnel de Cloudflare".

## 4. Modo 3: Servidor en la Nube con GPU Dedicada (24/7)

Si requieres que el servicio funcione 24 horas al día sin depender de que tu laptop esté encendida:
- Puedes desplegar `cuda_ai_service.py` en una instancia con GPU NVIDIA en proveedores como:
  - **RunPod** (Instancias con RTX 3070 / 4070 desde ~$0.20 USD/hora).
  - **Modal.com** (Funciones serverless con GPU).
  - **AWS EC2** (Instancias `g4dn.xlarge` con NVIDIA T4).
- Una vez desplegado, configuras su URL en la variable `URBIN_API_BASE_URL` de Vercel.
