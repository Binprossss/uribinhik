const fs = require('fs'), path = require('path'), cp = require('child_process'), os = require('os');
const BUILD_DEPS = ['terser', 'clean-css', 'html-minifier-terser', 'javascript-obfuscator'];
const root = process.cwd(), NO_OBF = process.env.NO_OBFUSCATE === '1';
const inPlace = process.env.VERCEL === '1' || process.argv.includes('--in-place');
const outDir = inPlace ? root : path.resolve(root, process.env.BUILD_OUT_DIR || 'dist');

const defaultTmpTool = path.join(os.tmpdir(), 'urbanbuild-min-tools');
const tool = BUILD_DEPS.every(m => fs.existsSync(path.join(root, 'node_modules', m))) ? root : (process.env.MIN_DIR || defaultTmpTool);
try {
  fs.mkdirSync(tool, { recursive: true });
  if (!BUILD_DEPS.every(m => fs.existsSync(path.join(tool, 'node_modules', m))))
    cp.execSync('npm i --no-audit --no-fund --prefix ' + tool + ' terser@5 clean-css@5 html-minifier-terser@7 javascript-obfuscator@4', { stdio: 'inherit' });
} catch (e) { console.warn('min: sin herramientas, se publica sin minificar', e.message); process.exit(0); }
const req = m => require(path.join(tool, 'node_modules', m));
const { minify } = req('terser'), CleanCSS = req('clean-css'), { minify: minHtml } = req('html-minifier-terser');

let JSO = null;
if (!NO_OBF) { try { JSO = req('javascript-obfuscator'); } catch (e) { console.warn('obf: sin ofuscador, solo minificación', e.message); } }
const OBF = {
  compact: true, simplify: true, target: 'browser', renameGlobals: false, ignoreImports: true,
  identifierNamesGenerator: 'hexadecimal', stringArray: true, stringArrayThreshold: 0.75,
  stringArrayEncoding: ['base64'], rotateStringArray: true, shuffleStringArray: true,
  controlFlowFlattening: false, deadCodeInjection: false, selfDefending: true, debugProtection: true,
  debugProtectionInterval: 2000, disableConsoleOutput: true, splitStrings: false,
  transformObjectKeys: false, numbersToExpressions: false,
};
function obf(code) {
  if (!JSO) return code;
  try {
    const out = JSO.obfuscate(code, OBF).getObfuscatedCode();
    return out;
  } catch (err) {
    console.warn('obf: fallo al ofuscar código, usando original', err.message);
    return code;
  }
}
const skip = new Set(['node_modules', '.git', 'dist', 'tests', '__pycache__', 'api', 'functions', 'lib', 'pdf', 'img', 'rag', 'vendor', 'server.js', 'build-rag-index.js']);
function walk(d, out) {
  for (const n of fs.readdirSync(d)) {
    if (skip.has(n)) continue;
    const p = path.join(d, n), s = fs.statSync(p);
    if (s.isDirectory()) walk(p, out); else out.push(p);
  }
  return out;
}

(async () => {
  let ok = 0, bad = 0;
  for (const f of walk(root, [])) {
    const ext = path.extname(f).toLowerCase();
    if (!['.js', '.css', '.html'].includes(ext) || path.basename(f) === 'build.js') continue;
    const src = fs.readFileSync(f, 'utf8');
    try {
      let out;
      if (ext === '.js') {
        const r = await minify(src, { compress: { passes: 2 }, mangle: true, format: { comments: false } });
        out = obf(r.code);
      } else if (ext === '.css') {
        const r = new CleanCSS({ level: 1 }).minify(src);
        if (r.errors.length) throw new Error(r.errors.join(';'));
        out = r.styles;
      } else {
        out = await minHtml(src, {
          collapseWhitespace: true,
          conservativeCollapse: true,
          removeComments: true,
          minifyJS: async (text) => {
            try {
              const res = await minify(text, { mangle: false, compress: { passes: 1 } });
              return res.code || text;
            } catch (_) {
              return text;
            }
          },
          minifyCSS: true,
          ignoreCustomFragments: [/<%[\s\S]*?%>/]
        });
      }
      if (!out || (ext !== '.js' && out.length < src.length * 0.2 && path.basename(f) !== 'index.html')) throw new Error('resultado sospechoso');
      const dest = inPlace ? f : path.join(outDir, path.relative(root, f));
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, out); ok++;
      console.log('min:', path.relative(root, dest), src.length, '->', out.length);
    } catch (e) { bad++; console.warn('min: se conserva', path.relative(root, f), e.message); }
  }
  console.log('min: listo', ok, 'minificados,', bad, 'sin cambios');
})();