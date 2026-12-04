const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { readRaw } = require('./lib/http');
const { cargarCorpus } = require('./lib/urbin-engine');
const CUDA_URL = (process.env.URBIN_CUDA_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const MAX_CUDA_BODY = 50 * 1024 * 1024;
// Vista local: usa api/ (Vercel) para chat/documentos y reenvía visión al motor CUDA local (:8000) si está activo.
const handlers = {
  'GET /api/health': require('./api/health'),
  'POST /api/chat': require('./api/chat'),
  'POST /api/analizar': require('./api/analizar'),
  'POST /api/analyze': require('./api/analyze'),
  'POST /api/exportar_excel': require('./api/exportar_excel'),
  'POST /api/live_reset': require('./api/live_reset'),
};

const root = __dirname;
const port = Number(process.env.PORT || 3000);
// Rendimiento: /api/health se sondea con frecuencia (reconexión automática del
// frontend), así que se cachea brevemente para no golpear el motor CUDA en cada consulta.
const SALUD_TTL_MS = 5000;
let saludCache = { at: 0, data: null };
const mimeTypes = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8', '.json': 'application/json; charset=utf-8',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon', '.wasm': 'application/wasm', '.mjs': 'text/javascript; charset=utf-8', '.onnx': 'application/octet-stream', '.txt': 'text/plain; charset=utf-8', '.pdf': 'application/pdf',
};
const blocked = new Set([
  '/server.js', '/package.json', '/package-lock.json', '/vercel.json', '/build.js',
  '/build-rag-index.js', '/README.md', '/LEEME.md', '/INDEX.TXT', '/.vercelignore', '/_headers',
]);

function sendJson(res, status, payload) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(payload));
}

async function probeCudaHealth() {
  try {
    const r = await fetch(`${CUDA_URL}/api/v1/health`, { signal: AbortSignal.timeout(600) });
    if (!r.ok) return null;
    return await r.json();
  } catch (_) {
    return null;
  }
}

async function forwardToCuda(req, res, targetPath, rawBody, timeoutMs = 120000) {
  const headers = {};
  if (req.headers['content-type']) headers['Content-Type'] = req.headers['content-type'];
  if (req.headers.accept) headers.Accept = req.headers.accept;
  const r = await fetch(`${CUDA_URL}${targetPath}`, {
    method: 'POST',
    headers,
    body: rawBody,
    signal: AbortSignal.timeout(timeoutMs),
  });
  const buf = Buffer.from(await r.arrayBuffer());
  res.writeHead(r.status, {
    'Content-Type': r.headers.get('content-type') || 'application/octet-stream',
    'Cache-Control': 'no-store',
  });
  res.end(buf);
}

const server = http.createServer(async (req, res) => {
  let pathname = new URL(req.url, 'http://localhost').pathname;
  if (pathname.length > 1 && pathname.endsWith('/')) {
    pathname = pathname.slice(0, -1);
  }
  if (req.method === 'GET' && pathname === '/api/health') {
    const ahora = Date.now();
    if (saludCache.data && ahora - saludCache.at < SALUD_TTL_MS) {
      return sendJson(res, 200, saludCache.data);
    }
    const gpu = await probeCudaHealth();
    if (gpu && gpu.status === 'online') {
      let chunks = 0;
      try { chunks = cargarCorpus().chunks.length; } catch (_) {}
      const payload = {
        ...gpu,
        backend: 'UrbanBuild (CUDA Local + Node)',
        vector_store_configured: chunks > 0,
        indexed_chunks: chunks,
      };
      saludCache = { at: ahora, data: payload };
      return sendJson(res, 200, payload);
    }
    saludCache = { at: 0, data: null }; // motor caído: no cachear el fallo
  }
  if (req.method === 'POST' && pathname === '/api/live_frame') {
    try {
      const raw = await readRaw(req, 8 * 1024 * 1024);
      await forwardToCuda(req, res, '/api/v1/live_frame', raw, 10000);
    } catch (_) {
      if (!res.headersSent) sendJson(res, 503, { detail: 'Motor CUDA local no disponible.' });
    }
    return;
  }
  if (req.method === 'POST' && (pathname === '/api/analizar' || pathname === '/api/analyze')) {
    const ct = String(req.headers['content-type'] || '');
    if (/multipart\/form-data/i.test(ct)) {
      const raw = await readRaw(req, MAX_CUDA_BODY);
      const headSample = raw.slice(0, 4096).toString('latin1');
      const esDoc = /filename="[^"]*\.(pdf|txt|docx)"/i.test(headSample);
      if (!esDoc) {
        try {
          await forwardToCuda(req, res, '/api/v1/analizar', raw, 120000);
          return;
        } catch (_) {
          // Si el motor CUDA no está encendido, cae al manejador Node estándar.
        }
      }
      req.body = raw;
    }
  }
  const handler = handlers[`${req.method} ${pathname}`];
  if (handler) {
    try {
      await handler(req, res);
    } catch (error) {
      if (!res.headersSent) sendJson(res, 500, { detail: 'Error interno del servidor local.' });
      else res.end();
    }
    return;
  }
  if (pathname.startsWith('/api/')) {
    sendJson(res, 404, { detail: 'Ruta de API no disponible.' });
    return;
  }
  if (pathname.startsWith('/.') || pathname.startsWith('/lib/') || pathname.startsWith('/functions/') || pathname.startsWith('/node_modules/') || blocked.has(pathname)) {
    res.writeHead(404); res.end('Not found'); return;
  }

  let relativePath;
  try { relativePath = decodeURIComponent(pathname === '/' ? '/index.html' : pathname); }
  catch { relativePath = ''; }
  let target = path.resolve(root, `.${relativePath}`);
  if (!target.startsWith(`${root}${path.sep}`)) {
    res.writeHead(403); res.end('Forbidden'); return;
  }

  if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
    if (!path.extname(target) && fs.existsSync(`${target}.html`)) {
      target = `${target}.html`;
    }
  }

  fs.stat(target, (error, stat) => {
    if (error || !stat.isFile()) { res.writeHead(404); res.end('Not found'); return; }
    const ext = path.extname(target).toLowerCase();
    // Rendimiento: los assets estáticos (el modelo ONNX, imágenes, JS/CSS minificados)
    // son inmutables entre despliegues locales, así que se cachean en el navegador;
    // el HTML se revalida para no servir vistas desactualizadas.
    const cacheControl = ext === '.html'
      ? 'no-cache'
      : (ext === '.onnx' ? 'public, max-age=604800' : 'public, max-age=3600');
    res.writeHead(200, {
      'Content-Type': mimeTypes[ext] || 'application/octet-stream',
      'Content-Length': stat.size,
      'Cache-Control': cacheControl,
      'Last-Modified': stat.mtime.toUTCString(),
      'X-Content-Type-Options': 'nosniff',
      'X-Frame-Options': 'SAMEORIGIN',
      'Referrer-Policy': 'strict-origin-when-cross-origin',
      'Permissions-Policy': 'camera=(self), microphone=(self), geolocation=(self), payment=(), usb=(), interest-cohort=()',
    });
    const stream = fs.createReadStream(target);
    stream.on('error', () => res.destroy());
    stream.pipe(res);
  });
});

// Solo este equipo, igual que el motor. URBIN_HOST=0.0.0.0 lo abre a la red local.
server.listen(port, process.env.URBIN_HOST || '127.0.0.1', () => {
  console.log(`UrbanBuild frontend disponible en http://localhost:${port}`);
  console.log('Chat, análisis y Excel se resuelven en api/ (igual que en Vercel); la detección corre en el navegador.');
});
