# UrbanBuild

Sitio de movilidad y normativa urbana. El navegador llama a rutas del mismo dominio (`/api/...`) y detecta vehículos y personas en el propio equipo.

## Despliegue en Vercel (sin motor externo)

Todo corre en Vercel; ya no se usa `http://127.0.0.1:8000`, Render ni túneles.

1. Sube la carpeta a un repositorio o proyecto Vercel (Root Directory vacío si subes su contenido como raíz). `vercel.json` ejecuta `build-rag-index.js` (índice de búsqueda sobre `pdf/`) y `build.js` (minifica y ofusca el JavaScript propio; `vendor/` no se toca; `NO_OBFUSCATE=1` lo desactiva).
2. No hay variables de entorno obligatorias. `npm install` instala `pdf-parse`, `jszip` y `exceljs` para las funciones de `api/`.
3. Despliega. La primera vez que alguien analiza una imagen, el navegador descarga el motor (`vendor/ort`, ~11 MB) y el modelo (`yolov8n.onnx`, ~13 MB); después queda en caché.

### Cómo se reparte el trabajo

- **En el navegador** (`js/detector-web.js`, onnxruntime-web): detección de imágenes, videos y cámara en vivo. La imagen no sale del equipo.
- **En funciones de Vercel** (`api/`, lógica en `lib/urbin-engine.js`): chat normativo (búsqueda BM25 en `rag/index.json`), consulta en vivo de zonificación (IMEPLAN y Guadalajara), redacción del análisis de aforo, lectura de documentos y Excel.

## Rutas

- `GET /api/health`: estado y banderas de configuración.
- `POST /api/chat`: chat normativo/GIS (`pregunta`, `lat`, `lon`, `previa`).
- `POST /api/analizar` (alias `/api/analyze`): JSON con el conteo (imagen/video) para redactar el análisis, o multipart con un documento (.pdf, .docx, .txt).
- `POST /api/exportar_excel`: exportación del conteo.
- `POST /api/live_reset`: sin efecto (la cámara se procesa en el navegador).

Los documentos subidos se limitan a 4 MiB (límite de payload de las funciones de Vercel).

### Mejoras de las respuestas

- La zonificación se muestra con nombres legibles (municipio, clasificación, distrito, superficie en ha) y sin campos técnicos.
- Las claves de zona (p. ej. `CV`, `H3-U`) se leen contra el catálogo del Reglamento Estatal (Art. 23 a 25). Si una clave no está (p. ej. `CS`), se dice y se remite al plan municipal.
- Los fragmentos citados empiezan en una frase completa y se descartan encabezados sueltos.
- Hay una sección de siguientes pasos con el dictamen de usos y destinos citado del Código Urbano.

### Mejoras de la detección

- Imágenes: pasada completa más 4 mosaicos para objetos lejanos o pequeños.
- Una persona sobre bicicleta o moto cuenta como ciclista o motociclista, no como peatón.
- Con 4 o más elementos de la misma clase se omite el texto sobre cada caja y se muestra un glosario (tipo y cantidad).

### Cómo conversa URBIN

La forma de hablar está en `lib/urbin-conversacion.js`; la búsqueda en los PDF sigue en `lib/urbin-engine.js`.

- **Texto corto y dividido.** Cada respuesta va en bloques: "En pocas palabras", "Lo que más suele importar" (3 puntos), "Qué dice la norma" (una sola cita) y una pregunta final. Sin encabezados en mayúsculas ni datos crudos del mapa o del API. Con "más detalle" (o un usuario que escribe en términos técnicos) se muestran los criterios técnicos, todas las citas y los datos del mapa.
- **Pensado para quien no es técnico.** Cada tema tiene un resumen, un ejemplo y los puntos que a la mayoría le importan (`GUIA`). Las siglas (COS, CUS, PPDU, IMEPLAN, dictamen de usos y destinos, áreas de cesión) se explican la primera vez que aparecen, y "¿qué es el COS?" se contesta con una definición.
- **Memoria entre preguntas.** El servidor no guarda nada: cada respuesta devuelve `memoria` (tipo de proyecto, m², municipio, temas vistos, siglas ya explicadas) y el navegador la reenvía (`js/urbin-memoria.js`, `sessionStorage`). Se borra con "olvida todo", al eliminar el chat o al cerrar sesión. El servidor la sanea campo por campo porque viene del navegador.
- **Seguimiento.** Entiende "no entendí", "dame un ejemplo", "más detalle", "sí", "no", "gracias" y saludos. Pide un solo dato a la vez, solo si falta y mejora la respuesta (ubicación, tipo de proyecto, municipio, m²), y termina preguntando si hace falta otra información.
- **Botones de respuesta rápida.** La respuesta trae `sugerencias` (hasta 4) que el chat y las páginas de consulta muestran como botones.
- **Agregar un tema.** Alta en `TEMAS` (engine, con sus criterios técnicos citando el artículo) y en `GUIA` (conversación). Verifica en los PDF cualquier cifra antes de ponerla: por ejemplo, la pendiente de una rampa es 6 % en rampas de acceso a edificios (Art. 248) y 10 % en las de esquina (Art. 249).

`POST /api/chat` acepta `memoria` y devuelve `respuesta_texto`, `sugerencias` y `memoria`.

## Vista local

Requiere Node.js 20 o posterior. Ejecuta `npm install` y después:

```sh
npm run dev
```

El sitio abre en `http://localhost:3000`. `server.js` es solo para vista local y usa las mismas funciones de `api/` que Vercel.

## Mejoras de accesibilidad del carrusel

La portada ahora incluye controles para pausar y reanudar el carrusel. El avance automático se desactiva cuando el sistema solicita movimiento reducido y mientras la pestaña está en segundo plano. Los indicadores anuncian cuál diapositiva está seleccionada.

Ejecuta `npm test` para verificar estas reglas.
