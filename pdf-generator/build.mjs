// Build a styled PDF from a technical markdown document.
//   node build.mjs [input.md] [output.pdf]
// Pipeline: markdown -> HTML (markdown-it + highlight.js + custom diagrams)
//           -> Chromium print (Playwright), rendered twice so the table of
//              contents can show real page numbers.
import fs from 'fs';
import path from 'path';
import { execFileSync } from 'child_process';
import { createRequire } from 'module';
import { fileURLToPath, pathToFileURL } from 'url';
import MarkdownIt from 'markdown-it';
import anchor from 'markdown-it-anchor';
import hljs from 'highlight.js';
import { renderDiagram, renderLayering } from './diagram.mjs';

const require = createRequire(import.meta.url);
const { chromium } = require('playwright');
const HERE = path.dirname(fileURLToPath(import.meta.url));
const INPUT = path.resolve(process.argv[2] || path.join(HERE, '..', 'Techdoc.md'));
const OUTPUT = path.resolve(process.argv[3] || path.join(HERE, '..', 'Techdoc.pdf'));
const BUILD = path.join(HERE, '.build');
fs.mkdirSync(BUILD, { recursive: true });

// ---------------------------------------------------------------------------
// 1. Normalise the source.
//    The pasted file has every newline doubled, a zero-width space before the
//    first heading and non-breaking spaces used as indentation.
// ---------------------------------------------------------------------------
let src = fs.readFileSync(INPUT, 'utf8')
  .replace(/\r\n/g, '\n')
  .replace(/\u200b/g, '')
  .replace(/\u00a0/g, ' ');
if ((src.match(/\n\n/g) || []).length > src.split('\n').length * 0.4) src = src.replace(/\n\n/g, '\n');

src = src.replace(/([^\n])\n(-{3,})\n/g, '$1\n\n$2\n');

// Pull the title, the metadata table and the hand-written "Daftar Isi" out of
// the body: they become the cover and a generated table of contents.
const lines = src.split('\n');
const title = (lines.find((l) => /^# /.test(l)) || '# Dokumen').replace(/^# /, '').trim();
const firstH2 = lines.findIndex((l) => /^## /.test(l) && !/Daftar Isi/i.test(l));
const front = lines.slice(0, firstH2).join('\n');
const meta = [];
front.split('\n').forEach((l) => {
  const m = l.match(/^\|\s*\*\*(.+?)\*\*\s*\|\s*(.+?)\s*\|\s*$/);
  if (m) meta.push([m[1].trim(), m[2].trim()]);
});
let body = lines.slice(firstH2).join('\n');

// ---------------------------------------------------------------------------
// 2. Markdown -> HTML
// ---------------------------------------------------------------------------
const slug = (s) => s.trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, '').replace(/\s/g, '-');
const md = new MarkdownIt({
  html: true,
  linkify: false,
  typographer: false,
  highlight: (code, lang) => {
    if (lang && hljs.getLanguage(lang)) return hljs.highlight(code, { language: lang, ignoreIllegals: true }).value;
    return md.utils.escapeHtml(code);
  },
});
md.use(anchor, { slugify: slug, level: [2, 3, 4] });

const CAPTIONS = [
  'Lapisan Pyla. User hanya menyentuh <code>ImpylaSession</code>; akses ke Impala dan HDFS selalu lewat lapisan di bawahnya.',
  'Siklus hidup koneksi: dibuat eager, reconnect proaktif saat idle &gt; 60 detik, dan retry sebelum menyerah.',
  'Alur <code>session.write()</code> untuk mode <code>create</code>, <code>overwrite</code> dan <code>append</code>.',
  'Upsert: tabel non-partitioned ditulis ulang lewat LEFT JOIN CTAS; tabel partitioned hanya menimpa partisi yang terdampak.',
  '<code>session.sql()</code> bersifat lazy: query baru dijalankan saat hasilnya benar-benar dibutuhkan.',
  '<code>to_parquet()</code>: mode tunggal untuk kasus umum, mode column-chunked untuk tabel sangat lebar.',
  '<code>bulk_insert()</code>: main thread menyiapkan file Parquet, consumer thread mengunggahnya ke HDFS.',
];
// Branch labels taken from the text of section 5.6.5 / 6.3.
const EDGE_LABELS = {
  2: { 'PS->AC': 'tabel\nbelum ada', 'PS->AD': 'kolom data\nbaru', 'PS->AM': 'kolom partition\nbaru', 'PS->ERR1': 'kolom\nkurang', 'PS->ACID': 'tabel\nACID' },
};
const DIAGRAM_OPTS = { 2: { nodesep: 0.3, ranksep: 0.55 }, 6: { rankdir: 'TB', ranksep: 0.6, nodesep: 0.5 } };

let figNo = 0;
const defaultFence = md.renderer.rules.fence;
md.renderer.rules.fence = (tokens, idx, opts, env, self) => {
  const t = tokens[idx];
  const lang = (t.info || '').trim().split(/\s+/)[0];
  if (lang === 'dot') {
    const i = figNo++;
    let art;
    try {
      art = i === 0 && /cluster_User/.test(t.content) ? renderLayering() : renderDiagram(t.content, { ...(DIAGRAM_OPTS[i] || {}), edgeLabels: EDGE_LABELS[i] });
    } catch (e) {
      console.warn('diagram failed', i, e.message);
      return `<pre class="code"><code>${md.utils.escapeHtml(t.content)}</code></pre>`;
    }
    const tall = art.height / art.width > 1.05;
    return `<figure class="diagram${tall ? ' tall' : ''}"><div class="art">${art.svg}</div>` +
      `<figcaption><span class="fig-no">Gambar ${i + 1}</span><span class="fig-text">${CAPTIONS[i] || ''}</span></figcaption></figure>\n`;
  }
  const code = opts.highlight(t.content.replace(/\n$/, ''), lang);
  if (!lang) {
    const isTree = /[├└│]/.test(t.content);
    return `<pre class="code plain${isTree ? ' tree' : ''}"><code>${code}</code></pre>\n`;
  }
  return `<pre class="code dark" data-lang="${lang}"><code class="hljs language-${lang}">${code}</code></pre>\n`;
};
md.renderer.rules.hr = () => '';

let html = md.render(body);

// ---------------------------------------------------------------------------
// 3. Post-process the HTML into the document's components
// ---------------------------------------------------------------------------
const toc = [];
let chapterNo = 0;
let currentChapter = null;
const stripTags = (s) => s.replace(/<[^>]+>/g, '');

// Chapters: "## 5. Penjelasan Per File"
html = html.replace(/<h2 id="([^"]+)"[^>]*>(.*?)<\/h2>/g, (_, id, inner) => {
  const m = stripTags(inner).match(/^(\d+)\.\s*(.*)$/);
  const num = m ? m[1].padStart(2, '0') : String(++chapterNo).padStart(2, '0');
  const label = m ? inner.replace(/^\s*\d+\.\s*/, '') : inner;
  currentChapter = { id, num, title: stripTags(label), subs: [] };
  toc.push(currentChapter);
  return `</section><section class="chapter" id="ch-${num}">` +
    `<header class="chap-head"><div class="chap-num">${num}</div><div class="chap-titles"><div class="chap-eyebrow">Bab ${num}<span class="mk">@@${id}@@</span></div>` +
    `<h2 id="${id}">${label}</h2></div></header>`;
});
html = html.replace(/^<\/section>/, '') + '</section>';

// Sub-sections: "### 5.6 `core/table_manager.py`"
html = html.replace(/<h3 id="([^"]+)"[^>]*>(.*?)<\/h3>/g, (_, id, inner) => {
  const m = inner.match(/^\s*(\d+(?:\.\d+)+)\s+(.*)$/);
  const owner = [...toc].reverse().find((c) => html.indexOf(`id="${c.id}"`) < html.indexOf(`id="${id}"`)) || toc[toc.length - 1];
  const num = m ? m[1] : '';
  const label = m ? m[2] : inner;
  owner?.subs.push({ id, num, title: label });
  return `<h3 id="${id}">${num ? `<span class="h-num">${num}</span>` : ''}<span class="h-text">${label}</span><span class="mk">@@${id}@@</span></h3>`;
});
html = html.replace(/<h4 id="([^"]+)"[^>]*>(.*?)<\/h4>/g, (_, id, inner) => {
  const m = inner.match(/^\s*(\d+(?:\.\d+)+)\s+(.*)$/);
  return `<h4 id="${id}">${m ? `<span class="h-num">${m[1]}</span>${m[2]}` : inner}</h4>`;
});

// Tables get a wrapper (rounded corners, zebra rows).
html = html.replace(/<table>/g, '<div class="table-wrap"><table>').replace(/<\/table>/g, '</table></div>');

// Blockquotes -> callouts
html = html.replace(/<blockquote>\s*/g, '<aside class="callout"><div class="callout-ico">i</div><div class="callout-body">').replace(/\s*<\/blockquote>/g, '</div></aside>');

// Status glyphs
const WARN = '<span class="warn-ico" title="Perhatian"><svg viewBox="0 0 16 16" width="10" height="10"><path d="M8 1.6 15 14H1z" fill="#d99a06" stroke="#d99a06" stroke-width="1.4" stroke-linejoin="round"/><rect x="7.25" y="5.6" width="1.5" height="4.6" rx=".7" fill="#fff"/><circle cx="8" cy="12" r=".9" fill="#fff"/></svg></span>';
html = html.replace(/⚠️|⚠\ufe0f?/g, WARN).replace(/✅/g, '<span class="ok">✓</span>').replace(/❌/g, '<span class="no">✗</span>');

// Pitfalls chapter: "**Label:** text" paragraphs become cards.
html = html.replace(/(<section class="chapter" id="ch-09">[\s\S]*?<\/section>)/, (sec) =>
  sec.replace(/<p><strong>([^<]+?):?<\/strong>:?\s*([\s\S]*?)<\/p>/g, '<div class="pitfall"><div class="pitfall-label">$1</div><p>$2</p></div>'));

// The first list after "Kemampuan inti" etc. stays as is; nothing else to do.

// ---------------------------------------------------------------------------
// 4. Cover + table of contents
// ---------------------------------------------------------------------------
const inline = (s) => md.renderInline(s);
const metaMap = Object.fromEntries(meta);
const version = (metaMap['Versi terakhir'] || '').replace(/\s*\(.*\)/, '');
const versionDate = ((metaMap['Versi terakhir'] || '').match(/\((.*)\)/) || [])[1] || '';

function parquetPattern() {
  // Herringbone "parquet floor" made of rounded planks.
  let s = '';
  const L = 46, T = 13, cols = 9, rows = 12;
  const colors = ['#0d9488', '#14b8a6', '#2c86c9', '#7458d6', '#d99a06', '#e2603f'];
  let k = 0;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const x = c * (L + T) * 0.72 + (r % 2) * 22;
      const y = r * (L * 0.62);
      const op = ((c * 7 + r * 3) % 11) / 30 + 0.06;
      const hue = colors[(c + r * 2 + k++) % colors.length];
      const accent = (c * 5 + r * 7) % 13 === 0;
      s += `<rect x="${x}" y="${y}" width="${L}" height="${T}" rx="3.2" transform="rotate(45 ${x + L / 2} ${y + T / 2})" fill="${accent ? hue : '#ffffff'}" opacity="${accent ? 0.85 : op.toFixed(2)}"/>`;
      s += `<rect x="${x + 16}" y="${y + 16}" width="${L}" height="${T}" rx="3.2" transform="rotate(-45 ${x + 16 + L / 2} ${y + 16 + T / 2})" fill="#ffffff" opacity="${(op * 0.7).toFixed(2)}"/>`;
    }
  }
  return `<svg class="cover-pattern" viewBox="0 0 470 460" xmlns="http://www.w3.org/2000/svg">${s}</svg>`;
}

const flow = ['pandas · polars', 'Parquet', 'HDFS', 'Impala'];
const cover = `
<section class="cover">
  <div class="cover-glow"></div>
  ${parquetPattern()}
  <div class="cover-top">
    <div class="brandmark"><span class="bm-box">py</span><span>Pyla</span></div>
    <div class="cover-tag">Dokumentasi Teknis</div>
  </div>
  <div class="cover-main">
    <div class="eyebrow">Library internal · Impala di CML</div>
    <h1 class="cover-title">${md.utils.escapeHtml(title.replace(/\s*Docs$/i, ''))}<span>.</span></h1>
    <div class="cover-sub">Panduan arsitektur, alur dan pengembangan</div>
    <p class="cover-lede">Library <em>low-code data management</em> yang menjembatani pandas/polars dan Impala lewat HDFS Parquet, di dalam Cloudera Machine Learning.</p>
    <div class="flow">${flow.map((f, i) => `<span class="flow-chip c${i}">${f}</span>`).join('<span class="flow-arrow"><svg viewBox="0 0 24 10" width="22" height="9"><path d="M1 5h19M16 1.5 21 5l-5 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></span>')}</div>
  </div>
  <div class="cover-card">
    <div class="cc-head"><span>Identitas dokumen</span><span class="cc-ver">${md.utils.escapeHtml(version)}</span></div>
    <div class="cc-grid">
      ${meta.map(([k, v]) => `<div class="cc-item"><div class="cc-k">${k}</div><div class="cc-v">${inline(v)}</div></div>`).join('')}
    </div>
  </div>
  <div class="cover-foot"><span>${toc.length} bab · ${figNo} diagram</span><span>${md.utils.escapeHtml(versionDate)}</span></div>
</section>`;

function tocHtml(pages) {
  const pg = (id) => (pages && pages[id]) || '';
  return `<section class="toc">
  <div class="toc-head"><div class="eyebrow dark">Isi dokumen</div><h2 class="toc-title">Daftar Isi</h2></div>
  <ol class="toc-list">
  ${toc.map((c) => `<li class="toc-ch">
      <a class="toc-row" href="#${c.id}"><span class="toc-num">${c.num}</span><span class="toc-t">${c.title}</span><span class="toc-dots"></span><span class="toc-pg">${pg(c.id)}</span></a>
      ${c.subs.length ? `<ul class="toc-subs">${c.subs.map((s) => `<li><a href="#${s.id}"><span class="toc-snum">${s.num}</span><span class="toc-st">${stripTags(s.title)}</span><span class="toc-dots"></span><span class="toc-spg">${pg(s.id)}</span></a></li>`).join('')}</ul>` : ''}
    </li>`).join('')}
  </ol></section>`;
}

// ---------------------------------------------------------------------------
// 5. Assemble + print
// ---------------------------------------------------------------------------
const css = fs.readFileSync(path.join(HERE, 'theme.css'), 'utf8')
  .replace(/__FONTS__/g, pathToFileURL(path.join(HERE, 'node_modules', '@fontsource')).href)
  .replace(/__RUNNING_LEFT__/g, `${title.replace(/\s*Docs$/i, '').toUpperCase()}  ·  DOKUMENTASI TEKNIS`)
  .replace(/__RUNNING_RIGHT__/g, `${version}${versionDate ? '  ·  ' + versionDate : ''}`)
  .replace(/__FOOT_LEFT__/g, title);

const page = (pages) => `<!DOCTYPE html><html lang="id"><head><meta charset="utf-8"><title>${md.utils.escapeHtml(title)}</title><style>${css}</style></head>
<body>${cover}${tocHtml(pages)}<main>${pages ? html.replace(/<span class="mk">[^<]*<\/span>/g, '') : html}</main></body></html>`;

async function print(htmlStr, out) {
  const file = path.join(BUILD, 'doc.html');
  fs.writeFileSync(file, htmlStr);
  const browser = await chromium.launch();
  const p = await browser.newPage();
  await p.goto(pathToFileURL(file).href, { waitUntil: 'load' });
  await p.evaluate(() => document.fonts.ready);
  await p.pdf({ path: out, format: 'A4', printBackground: true, preferCSSPageSize: true, outline: true, tagged: true });
  await browser.close();
}

// pass 1: find which page every heading lands on
const pass1 = path.join(BUILD, 'pass1.pdf');
await print(page(null), pass1);
const text = execFileSync('pdftotext', ['-layout', pass1, '-']).toString();
const pages = {};
text.split('\f').forEach((pg, i) => {
  for (const m of pg.matchAll(/@@([^@\s]+)@@/g)) if (!pages[m[1]]) pages[m[1]] = i + 1;
});
const found = Object.keys(pages).length;
// pass 2: same layout, real page numbers in the TOC
await print(page(pages), OUTPUT);
const nPages = (execFileSync('pdfinfo', [OUTPUT]).toString().match(/Pages:\s+(\d+)/) || [])[1];
console.log(`PDF written: ${OUTPUT} (${nPages} pages, ${figNo} diagrams, ${found} headings located)`);
