const fs = require('fs');
const path = require('path');
const pdf = require('pdf-parse');

const PDF_DIR = path.join(__dirname, 'pdf');
const OUT_DIR = path.join(__dirname, 'rag');
const TARGET = 900;
const MAX = 1400;
const OVERLAP = 150;

const TITULOS = {
  'Codigo-Urbano.pdf': 'Código Urbano',
  'Discapacitados.pdf': 'Accesibilidad para personas con discapacidad',
  'Ley-Inclusion.pdf': 'Ley de Inclusión',
  'Ley-Movilidad.pdf': 'Ley de Movilidad',
  'Reglamento-Zonificacion.pdf': 'Reglamento de Zonificación',
};

async function leerPaginas(buf) {
  const out = [];
  await pdf(buf, {
    pagerender: async (page) => {
      const tc = await page.getTextContent();
      let last = null, t = '';
      for (const it of tc.items) {
        if (last && last.transform[5] !== it.transform[5]) t += '\n';
        t += it.str;
        last = it;
      }
      out.push(t);
      return t;
    },
  });
  return out;
}

function limpiar(t) {
  return t
    .replace(/-\n(?=[a-záéíóúñ])/g, '')
    .replace(/[ \t]+/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function parrafos(txt) {
  return limpiar(txt)
    .split(/\n(?=\s*(?:Art[ií]culo|ARTÍCULO|CAP[ÍI]TULO|T[ÍI]TULO|Secci[oó]n)\b)|\n\n/)
    .map((s) => s.replace(/\n/g, ' ').trim())
    .filter((s) => s.length > 20);
}

function partir(p) {
  if (p.length <= MAX) return [p];
  const out = [];
  let resto = p;
  while (resto.length > MAX) {
    let corte = Math.max(resto.lastIndexOf('. ', MAX), resto.lastIndexOf('; ', MAX));
    if (corte < MAX * 0.5) corte = resto.lastIndexOf(' ', MAX);
    if (corte < 1) corte = MAX;
    out.push(resto.slice(0, corte + 1).trim());
    resto = resto.slice(corte + 1).trim();
  }
  if (resto) out.push(resto);
  return out;
}

function trocear(parr, pagina, doc, out, estado) {
  for (const p of parr.flatMap(partir)) {
    const h = p.match(/^(CAP[ÍI]TULO|T[ÍI]TULO|Secci[oó]n)\s+[^.]{0,80}/i);
    if (h) estado.encabezado = h[0].trim();
    const art = p.match(/^Art[ií]culo\s+(\d+[\w.\-]*)/i);
    if (estado.buf && (art || estado.buf.length + p.length > MAX)) vaciar(doc, out, estado);
    if (art) estado.art = 'Art. ' + art[1].replace(/[.\-]+$/, '');
    if (!estado.nuevo) { estado.pagina = pagina; estado.nuevo = true; }
    estado.buf = estado.buf ? estado.buf + ' ' + p : p;
    if (estado.buf.length >= TARGET) vaciar(doc, out, estado);
  }
}

function vaciar(doc, out, estado) {
  const t = estado.buf.trim();
  if (!estado.nuevo || t.length < 40) { estado.buf = ''; estado.nuevo = false; return; }
  out.push({ i: out.length, d: doc, p: estado.pagina, ref: estado.art || '', h: estado.encabezado || '', t });
  estado.buf = t.length > OVERLAP * 2 ? t.slice(-OVERLAP) : '';
  estado.nuevo = false;
}

(async () => {
  const docs = [];
  const chunks = [];
  const files = fs.readdirSync(PDF_DIR).filter((f) => /\.pdf$/i.test(f)).sort();
  for (const f of files) {
    const id = docs.length;
    docs.push({ id, file: 'pdf/' + f, title: TITULOS[f] || f.replace(/[-_]/g, ' ').replace(/\.pdf$/i, '') });
    const pages = await leerPaginas(fs.readFileSync(path.join(PDF_DIR, f)));
    const estado = { buf: '', pagina: 1, encabezado: '', art: '', nuevo: false };
    const local = [];
    pages.forEach((txt, n) => trocear(parrafos(txt), n + 1, id, local, estado));
    if (estado.buf) vaciar(id, local, estado);
    local.forEach((c) => { c.i = chunks.length; chunks.push(c); });
    console.log(`${f}: ${pages.length} págs → ${local.length} fragmentos`);
    if (!local.length) console.warn(`AVISO: ${f} no produjo texto (¿PDF escaneado?). Necesita OCR para entrar al RAG.`);
  }
  fs.mkdirSync(OUT_DIR, { recursive: true });
  fs.writeFileSync(path.join(OUT_DIR, 'index.json'), JSON.stringify({ v: 1, built: new Date().toISOString(), docs, chunks }));
  console.log('rag/index.json listo:', chunks.length, 'fragmentos');
})().catch((e) => { console.error(e); process.exit(1); });
