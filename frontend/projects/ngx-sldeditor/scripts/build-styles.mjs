// Builds the one shippable stylesheet, styles/sldeditor.css:
//
//   1. Tailwind v4 CLI on styles/tailwind.css (theme + preflight + the
//      utilities used by src/lib/ui/**.ts, the React original's tokens);
//   2. every selector of that output scoped under `.ole-root` (what the
//      original's library build did with postcss-prefix-selector), so the
//      host page is never reset or restyled;
//   3. styles/src/*.css appended unchanged (the canvas rules, verbatim from
//      the original, and the host extensions).
//
// Tailwind is a build-time devDependency of frontend/ (@tailwindcss/cli).
import { readdirSync, readFileSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const dir = join(here, '..', 'styles');
const SCOPE = '.ole-root';

// ---------------------------------------------------------------- 1. Tailwind
function runTailwind() {
  const require = createRequire(join(here, '..', '..', '..', 'package.json'));
  const cli = require.resolve('@tailwindcss/cli/package.json').replace(/package\.json$/, 'dist/index.mjs');
  const tmp = mkdtempSync(join(tmpdir(), 'sld-tw-'));
  const out = join(tmp, 'out.css');
  try {
    const r = spawnSync(process.execPath, [cli, '-i', join(dir, 'tailwind.css'), '-o', out], {
      cwd: join(here, '..'),
      encoding: 'utf8',
    });
    if (r.status !== 0) {
      process.stderr.write(r.stderr || r.stdout || '');
      throw new Error(`tailwindcss exited with ${r.status}`);
    }
    return readFileSync(out, 'utf8');
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
}

// ------------------------------------------------------------- 2. scoping
/** Split on top-level commas (not inside (), [] or strings). */
function splitSelectors(sel) {
  const out = [];
  let depth = 0;
  let quote = null;
  let cur = '';
  for (const ch of sel) {
    if (quote) {
      cur += ch;
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(' || ch === '[') depth++;
    else if (ch === ')' || ch === ']') depth--;
    else if (ch === ',' && depth === 0) {
      out.push(cur.trim());
      cur = '';
      continue;
    }
    cur += ch;
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

function scopeOne(s) {
  // Already scoped to the editor root (the tokens) — leave alone.
  if (s.includes(SCOPE)) return s;
  // Theme variables and the document-level preflight land on the root itself.
  if (s === ':root' || s === ':host' || s === 'html' || s === 'body') return SCOPE;
  if (s.startsWith('html ') || s.startsWith('body ')) return `${SCOPE} ${s.slice(5)}`;
  if (s.startsWith(':host ')) return `${SCOPE} ${s.slice(6)}`;
  // Dark-mode parent selector: keep `.dark` as an ancestor so the host
  // toggling `<html class="dark">` still flips the editor.
  if (s === '.dark') return `.dark ${SCOPE}`;
  if (s.startsWith('.dark ')) return `.dark ${SCOPE} ${s.slice(6)}`;
  return `${SCOPE} ${s}`;
}

function scopeSelector(sel) {
  const parts = splitSelectors(sel).map(scopeOne);
  return [...new Set(parts)].join(',\n');
}

/**
 * Walk the stylesheet and prefix the selector of every top-level rule (also
 * inside @layer / @media / @supports / @container). Nested rules (`&:hover`)
 * follow their parent; @keyframes, @property and @font-face are untouched.
 */
function scopeCss(css) {
  let i = 0;
  const n = css.length;
  const CONTAINER = /^@(layer|media|supports|container|scope|starting-style)\b/;

  function skipString(q) {
    i++;
    while (i < n && css[i] !== q) {
      if (css[i] === '\\') i++;
      i++;
    }
    i++;
  }
  /** Read the block body from just after `{` to its matching `}` (exclusive). */
  function readBlock() {
    const start = i;
    let depth = 1;
    while (i < n && depth > 0) {
      const ch = css[i];
      if (ch === '"' || ch === "'") {
        skipString(ch);
        continue;
      }
      if (ch === '/' && css[i + 1] === '*') {
        const end = css.indexOf('*/', i + 2);
        i = end < 0 ? n : end + 2;
        continue;
      }
      if (ch === '{') depth++;
      else if (ch === '}') depth--;
      i++;
    }
    return css.slice(start, i - 1);
  }

  function walk(stopAtClose) {
    let out = '';
    while (i < n) {
      // whitespace / comments
      const ch = css[i];
      if (ch === '}' && stopAtClose) {
        i++;
        return out;
      }
      if (/\s/.test(ch)) {
        out += ch;
        i++;
        continue;
      }
      if (ch === '/' && css[i + 1] === '*') {
        const end = css.indexOf('*/', i + 2);
        const stop = end < 0 ? n : end + 2;
        out += css.slice(i, stop);
        i = stop;
        continue;
      }
      // Read a prelude up to `{` or `;`.
      const start = i;
      while (i < n && css[i] !== '{' && css[i] !== ';') {
        if (css[i] === '"' || css[i] === "'") {
          skipString(css[i]);
          continue;
        }
        i++;
      }
      const prelude = css.slice(start, i).trim();
      if (css[i] === ';') {
        out += `${prelude};`;
        i++;
        continue;
      }
      i++; // past `{`
      if (prelude.startsWith('@')) {
        if (CONTAINER.test(prelude)) {
          out += `${prelude} {`;
          out += walk(true);
          out += '}';
        } else {
          out += `${prelude} {${readBlock()}}`;
        }
      } else {
        out += `${scopeSelector(prelude)} {${readBlock()}}`;
      }
    }
    return out;
  }
  return walk(false);
}

// ---------------------------------------------------------------- 3. output
const tailwind = scopeCss(runTailwind().replace(/\r\n/g, '\n'));
const parts = readdirSync(join(dir, 'src')).filter((f) => f.endsWith('.css')).sort();
const css =
  '/* ngx-sldeditor stylesheet — AUTO-GENERATED by scripts/build-styles.mjs from\n' +
  '   styles/tailwind.css (Tailwind v4, scoped under .ole-root) + styles/src/*.css */\n\n' +
  tailwind.trim() +
  '\n\n' +
  parts.map((f) => readFileSync(join(dir, 'src', f), 'utf8').replace(/\r\n/g, '\n')).join('\n\n');
writeFileSync(join(dir, 'sldeditor.css'), css);
console.log(
  `styles: tailwind (${tailwind.length} bytes) + ${parts.length} parts -> styles/sldeditor.css (${css.length} bytes)`,
);
