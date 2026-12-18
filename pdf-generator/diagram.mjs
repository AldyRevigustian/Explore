// Render Graphviz DOT as a custom-styled SVG.
// Graphviz (via @viz-js/viz) only computes the layout; every shape, edge and
// label is drawn here so the diagrams share the document's visual language.
import { instance } from '@viz-js/viz';

const viz = await instance();

// ---- palette (kept in sync with theme.css) ---------------------------------
export const C = {
  ink: '#0b1f26', ink2: '#12323b', text: '#1d2a30', muted: '#5f7177',
  line: '#c9d8d8', edge: '#7d9196',
  teal: '#0d9488', teal50: '#e3f3f1', teal100: '#c4e7e2',
  amber: '#d99a06', amber50: '#fff5dc', amberInk: '#7a5200',
  coral: '#e2603f', coral50: '#fdece6', coralInk: '#9c3418',
  red: '#d4473b', red50: '#fdeceb', redInk: '#a32a20',
  violet: '#7458d6', violet50: '#efeafd', violetInk: '#4b35a0',
  sky: '#2c86c9', sky50: '#e6f1fa', skyInk: '#1b5a8a',
  slate: '#64748b', slate50: '#eef2f5', slateInk: '#334155',
};

// Cluster (layer) colours, matched by label keyword.
const LAYER = [
  [/user/i, { c: C.sky, bg: C.sky50, ink: C.skyInk }],
  [/facade/i, { c: C.teal, bg: C.teal50, ink: '#0b6b62' }],
  [/core/i, { c: C.amber, bg: C.amber50, ink: C.amberInk }],
  [/util/i, { c: C.violet, bg: C.violet50, ink: C.violetInk }],
  [/infra/i, { c: C.coral, bg: C.coral50, ink: C.coralInk }],
  [/external/i, { c: C.slate, bg: C.slate50, ink: C.slateInk }],
  [/main/i, { c: C.sky, bg: C.sky50, ink: C.skyInk }],
  [/consumer/i, { c: C.teal, bg: C.teal50, ink: '#0b6b62' }],
];
const layerFor = (label) => (LAYER.find(([re]) => re.test(label || '')) || [, { c: C.teal, bg: C.teal50, ink: '#0b6b62' }])[1];

const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const unq = (s) => (s || '').replace(/\\n/g, '\n').replace(/\\l/g, '\n').replace(/\\"/g, '"');

// ---- classification ---------------------------------------------------------
function classify(n) {
  const fill = (n.fillcolor || '').toLowerCase();
  const shape = n.shape || 'box';
  const label = unq(n.label || n.name).trim();
  if (/^(impala|hdfs)$/i.test(label) || (shape === 'ellipse' && fill === '#ddd')) return 'store';
  if (fill === '#d6eaff' && !n._inCluster) return 'entry';
  if (fill === '#ffd6d6') return 'error';
  if (fill === '#ffe8cc' && shape === 'ellipse') return 'warn';
  if (shape === 'ellipse' && /queue/i.test(label)) return 'queue';
  if (shape === 'ellipse') return 'success';
  if (shape === 'diamond' && (/\?$/.test(label) || String(n.fontsize) === '8')) return 'decision';
  return 'process';
}

// ---- layout -----------------------------------------------------------------
function layout(dot) {
  return JSON.parse(viz.renderString(dot, { format: 'json' }));
}

// Build a clean DOT from the parsed original so sizes fit the shapes we draw.
function rebuild(g, opts) {
  const rankdir = opts.rankdir || g.rankdir || 'TB';
  const nodes = (g.objects || []).filter((o) => !o.nodes && o._gvid !== undefined && o.name && !o.name.startsWith('cluster'));
  const clusters = (g.objects || []).filter((o) => o.nodes && o.name && o.name.startsWith('cluster'));
  const inCluster = new Map();
  clusters.forEach((cl) => cl.nodes.forEach((id) => inCluster.set(id, cl)));

  const meta = {};
  const line = (n) => {
    const cls = classify({ ...n, _inCluster: inCluster.has(n._gvid) });
    const label = unq(n.label || n.name).replace(/\s*\(conn→transport→socket\)/, '\n(conn → transport → socket)');
    meta[n.name] = { cls, label, layer: inCluster.has(n._gvid) ? layerFor(inCluster.get(n._gvid).label) : null };
    const lines = label.split('\n');
    const longest = Math.max(...lines.map((l) => l.length));
    // generous padding; decisions get extra width for the hexagon tips
    const pad = cls === 'decision' ? '0.42,0.16' : cls === 'store' ? '0.26,0.2' : cls === 'queue' ? '0.42,0.14' : '0.2,0.12';
    const h = cls === 'store' ? 0.62 : 0.42;
    return `  "${n.name}" [label="${label.replace(/"/g, '\\"').replace(/\n/g, '\\n')}", margin="${pad}", height=${h}, width=${Math.max(0.9, longest * 0.075)}];`;
  };

  const out = [];
  out.push('digraph G {');
  out.push(`  rankdir=${rankdir}; splines=${opts.splines || 'ortho'}; nodesep=${opts.nodesep ?? 0.38}; ranksep=${opts.ranksep ?? 0.5};`);
  out.push('  pad=0.15; fontname="Helvetica"; fontsize=12; compound=true;');
  out.push('  node [shape=box, fontname="Helvetica", fontsize=12, fixedsize=false];');
  out.push('  edge [fontname="Helvetica", fontsize=10, arrowsize=0.6];');
  clusters.forEach((cl, i) => {
    out.push(`  subgraph cluster_${i} { label="${cl.label}"; fontsize=11; margin=14; labeljust=l;`);
    cl.nodes.forEach((id) => out.push('  ' + line(nodes.find((n) => n._gvid === id))));
    out.push('  }');
  });
  nodes.filter((n) => !inCluster.has(n._gvid)).forEach((n) => out.push(line(n)));
  (g.edges || []).forEach((e) => {
    const t = nodes.find((n) => n._gvid === e.tail).name;
    const h = nodes.find((n) => n._gvid === e.head).name;
    let lbl = e.label ? unq(e.label) : (opts.edgeLabels?.[`${t}->${h}`] || '');
    const attrs = [];
    if (lbl) attrs.push(`xlabel="${lbl.replace(/\n/g, '\\n')}"`);
    if (e.style) attrs.push(`style=${e.style}`);
    if (e.style === 'bold') attrs.push('penwidth=2');
    out.push(`  "${t}" -> "${h}" [${attrs.join(', ')}];`);
  });
  out.push('}');
  return { dot: out.join('\n'), meta, rankdir };
}

// ---- drawing ----------------------------------------------------------------
const FONT = "Inter, 'Helvetica Neue', Arial, sans-serif";
const PT = 72; // graphviz inches -> points

function textBlock(cx, cy, label, { size = 10.5, weight = 500, fill = C.text, mono = false } = {}) {
  const lines = label.split('\n');
  const lh = size * 1.28;
  const y0 = cy - ((lines.length - 1) * lh) / 2 + size * 0.36;
  return lines
    .map((l, i) => {
      const isCode = mono || /^[\w.]+\(.*\)$|^_\w|^hdfs dfs|^session\.|^df\.|^\.\w/.test(l.trim());
      const fam = isCode ? "'JetBrains Mono', monospace" : FONT;
      const sz = isCode ? size * 0.94 : size;
      return `<text x="${cx}" y="${(y0 + i * lh).toFixed(1)}" text-anchor="middle" font-family="${fam}" font-size="${sz}" font-weight="${weight}" fill="${fill}">${esc(l)}</text>`;
    })
    .join('');
}

function drawNode(n, m, H) {
  const [x, y] = n.pos.split(',').map(Number);
  const cx = x, cy = H - y;
  const w = n.width * PT, h = n.height * PT;
  const L = cx - w / 2, T = cy - h / 2;
  const shadow = (path) => `<g transform="translate(0,1.6)" opacity="0.10">${path.replace(/fill="[^"]*"/, `fill="${C.ink}"`).replace(/stroke="[^"]*"/, 'stroke="none"')}</g>`;
  let s = '';
  switch (m.cls) {
    case 'entry': {
      const r = `<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="${h / 2}" fill="${C.ink2}" stroke="none"/>`;
      s += shadow(r) + r;
      s += textBlock(cx, cy, m.label, { weight: 600, fill: '#ffffff', mono: true });
      break;
    }
    case 'success': {
      const r = `<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="${h / 2}" fill="${C.teal}" stroke="none"/>`;
      s += shadow(r) + r;
      s += `<path d="M${L + 11} ${cy} l3.2 3.2 l6 -6.4" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`;
      s += textBlock(cx + 7, cy, m.label, { weight: 600, fill: '#ffffff' });
      break;
    }
    case 'decision': {
      const k = Math.min(14, h / 2);
      const pts = `${L},${cy} ${L + k},${T} ${L + w - k},${T} ${L + w},${cy} ${L + w - k},${T + h} ${L + k},${T + h}`;
      const p = `<polygon points="${pts}" fill="${C.amber50}" stroke="${C.amber}" stroke-width="1.3" stroke-linejoin="round"/>`;
      s += shadow(p) + p;
      s += textBlock(cx, cy, m.label, { weight: 600, fill: C.amberInk });
      break;
    }
    case 'error': {
      const r = `<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="8" fill="${C.red50}" stroke="${C.red}" stroke-width="1.2"/>`;
      s += shadow(r) + r;
      s += `<circle cx="${L + 13}" cy="${cy}" r="6" fill="${C.red}"/><text x="${L + 13}" y="${cy + 3.4}" text-anchor="middle" font-family="${FONT}" font-size="9" font-weight="800" fill="#fff">!</text>`;
      s += textBlock(cx + 7, cy, m.label, { weight: 600, fill: C.redInk });
      break;
    }
    case 'warn': {
      const r = `<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="${h / 2}" fill="${C.coral50}" stroke="${C.coral}" stroke-width="1.2"/>`;
      s += shadow(r) + r;
      s += textBlock(cx, cy, m.label, { weight: 600, fill: C.coralInk });
      break;
    }
    case 'queue': {
      const r = `<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="9" fill="${C.violet50}" stroke="${C.violet}" stroke-width="1.3"/>`;
      s += shadow(r) + r;
      for (let i = 0; i < 4; i++) s += `<rect x="${L + 9 + i * 5.5}" y="${cy - 7}" width="3.4" height="14" rx="1.2" fill="${C.violet}" opacity="${0.35 + i * 0.18}"/>`;
      s += textBlock(cx + 14, cy, m.label, { weight: 600, fill: C.violetInk });
      break;
    }
    case 'store': {
      const ry = 6;
      const body = `<path d="M${L} ${T + ry} v${h - 2 * ry} a${w / 2} ${ry} 0 0 0 ${w} 0 v${-(h - 2 * ry)}" fill="${C.slate50}" stroke="${C.slate}" stroke-width="1.2"/>`;
      s += shadow(`<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="8" fill="x" stroke="none"/>`);
      s += body + `<ellipse cx="${cx}" cy="${T + ry}" rx="${w / 2}" ry="${ry}" fill="#ffffff" stroke="${C.slate}" stroke-width="1.2"/>`;
      s += textBlock(cx, cy + 4, m.label, { weight: 700, fill: C.slateInk });
      break;
    }
    default: {
      const lay = m.layer;
      const accent = lay ? lay.c : C.teal;
      const r = `<rect x="${L}" y="${T}" width="${w}" height="${h}" rx="7" fill="#ffffff" stroke="${lay ? lay.c + '66' : C.line}" stroke-width="1.1"/>`;
      s += shadow(r) + r;
      s += `<path d="M${L + 7} ${T} h-0 a7 7 0 0 0 -7 7 v${h - 14} a7 7 0 0 0 7 7 h3 v-${h} z" fill="${accent}"/>`;
      s += textBlock(cx + 2, cy, m.label, { weight: 500, fill: C.text });
    }
  }
  return s;
}

function parsePos(pos, H) {
  // "e,x,y x1,y1 x2,y2 ..." (and/or "s,x,y")
  let end = null, start = null;
  const pts = [];
  pos.split(' ').forEach((tok) => {
    const p = tok.split(',');
    if (p[0] === 'e') end = [Number(p[1]), H - Number(p[2])];
    else if (p[0] === 's') start = [Number(p[1]), H - Number(p[2])];
    else pts.push([Number(p[0]), H - Number(p[1])]);
  });
  return { pts, end, start };
}

// Turn the (ortho) polyline into a path with rounded corners.
function roundedPath(points, r = 6) {
  // drop consecutive duplicates / collinear points
  const P = [];
  points.forEach((p) => {
    const last = P[P.length - 1];
    if (!last || Math.hypot(p[0] - last[0], p[1] - last[1]) > 0.5) P.push(p);
  });
  const Q = [P[0]];
  for (let i = 1; i < P.length - 1; i++) {
    const a = Q[Q.length - 1], b = P[i], c = P[i + 1];
    const cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]);
    if (Math.abs(cross) > 0.5) Q.push(b);
  }
  Q.push(P[P.length - 1]);
  let d = `M${Q[0][0].toFixed(1)} ${Q[0][1].toFixed(1)}`;
  for (let i = 1; i < Q.length - 1; i++) {
    const a = Q[i - 1], b = Q[i], c = Q[i + 1];
    const d1 = Math.hypot(b[0] - a[0], b[1] - a[1]), d2 = Math.hypot(c[0] - b[0], c[1] - b[1]);
    const rr = Math.min(r, d1 / 2, d2 / 2);
    const p1 = [b[0] - ((b[0] - a[0]) / d1) * rr, b[1] - ((b[1] - a[1]) / d1) * rr];
    const p2 = [b[0] + ((c[0] - b[0]) / d2) * rr, b[1] + ((c[1] - b[1]) / d2) * rr];
    d += ` L${p1[0].toFixed(1)} ${p1[1].toFixed(1)} Q${b[0].toFixed(1)} ${b[1].toFixed(1)} ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
  }
  const z = Q[Q.length - 1];
  d += ` L${z[0].toFixed(1)} ${z[1].toFixed(1)}`;
  return d;
}

function edgeLabelColor(l) {
  const t = l.trim().toLowerCase();
  if (t === 'ya') return [C.teal, C.teal50];
  if (t === 'tidak') return [C.coral, C.coral50];
  return [C.muted, '#ffffff'];
}

export function renderDiagram(dotSrc, opts = {}) {
  const g0 = layout(dotSrc);
  const { dot, meta } = rebuild(g0, opts);
  const g = layout(dot);
  const [, , W, H] = g.bb.split(',').map(Number);
  const id = 'd' + Math.random().toString(36).slice(2, 8);
  let svg = '';
  svg += `<defs><marker id="${id}a" viewBox="0 0 10 10" refX="8.6" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1.2 L9 5 L1 8.8 Q2.6 5 1 1.2 Z" fill="${C.edge}"/></marker>`;
  svg += `<marker id="${id}b" viewBox="0 0 10 10" refX="8.6" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1.2 L9 5 L1 8.8 Q2.6 5 1 1.2 Z" fill="${C.ink2}"/></marker></defs>`;

  // clusters
  (g.objects || []).filter((o) => o.nodes && o.name?.startsWith('cluster')).forEach((cl) => {
    const [x1, y1, x2, y2] = cl.bb.split(',').map(Number);
    const lay = layerFor(cl.label);
    const X = x1, Y = H - y2, w = x2 - x1, h = y2 - y1;
    svg += `<rect x="${X}" y="${Y}" width="${w}" height="${h}" rx="12" fill="${lay.bg}" stroke="${lay.c}" stroke-opacity="0.35" stroke-width="1"/>`;
    const lbl = cl.label.toUpperCase();
    const lw = lbl.length * 6.4 + 18;
    svg += `<rect x="${X + 10}" y="${Y - 8}" width="${lw}" height="16" rx="8" fill="${lay.c}"/>`;
    svg += `<text x="${X + 10 + lw / 2}" y="${Y + 3.4}" text-anchor="middle" font-family="${FONT}" font-size="8.6" font-weight="700" letter-spacing="0.9" fill="#fff">${esc(lbl)}</text>`;
  });

  // edges (under nodes)
  const labels = [];
  (g.edges || []).forEach((e) => {
    if (!e.pos) return;
    const { pts, end, start } = parsePos(e.pos, H);
    const all = [...(start ? [start] : []), ...pts, ...(end ? [end] : [])];
    const bold = e.style === 'bold';
    const dashed = e.style === 'dashed';
    const stroke = bold ? C.ink2 : C.edge;
    svg += `<path d="${roundedPath(all)}" fill="none" stroke="${stroke}" stroke-width="${bold ? 1.9 : 1.15}" ${dashed ? 'stroke-dasharray="4 3.5"' : ''} stroke-linecap="round" stroke-linejoin="round" marker-end="url(#${id}${bold ? 'b' : 'a'})"/>`;
    if (e.xlabel) {
      // place the label on the last straight run of the edge, close to its target
      const segs = [];
      for (let i = 1; i < all.length; i++) {
        const a = all[i - 1], b = all[i];
        const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
        if (len > 0.5) segs.push({ a, b, len });
      }
      let seg = segs[segs.length - 1];
      if (seg.len < 30) seg = segs.reduce((m, x) => (x.len > m.len ? x : m), seg);
      const t = seg.len > 60 ? 0.5 : 0.45;
      labels.push({ x: seg.a[0] + (seg.b[0] - seg.a[0]) * t, y: seg.a[1] + (seg.b[1] - seg.a[1]) * t, t: unq(e.xlabel) });
    }
  });

  (g.objects || []).filter((o) => !o.nodes && o.pos).forEach((n) => {
    svg += drawNode(n, meta[n.name], H);
  });

  labels.forEach(({ x, y, t }) => {
    const [fg, bg] = edgeLabelColor(t);
    const lines = t.split('\n');
    const w = Math.max(...lines.map((l) => l.length)) * 5.3 + 12;
    const h = lines.length * 11 + 5;
    svg += `<rect x="${x - w / 2}" y="${y - h / 2}" width="${w}" height="${h}" rx="${Math.min(8, h / 2)}" fill="${bg}" stroke="${fg}" stroke-opacity="0.55" stroke-width="0.8"/>`;
    lines.forEach((l, i) => {
      svg += `<text x="${x}" y="${(y - h / 2 + 11 + i * 11).toFixed(1)}" text-anchor="middle" font-family="${FONT}" font-size="8.6" font-weight="600" fill="${fg}">${esc(l)}</text>`;
    });
  });

  return { svg: `<svg viewBox="-12 -14 ${W + 24} ${H + 26}" width="${W + 24}" height="${H + 26}" xmlns="http://www.w3.org/2000/svg" role="img">${svg}</svg>`, width: W + 24, height: H + 26 };
}

// ---- hand-drawn layered architecture (section 4.1) ---------------------------
export function renderLayering() {
  const W = 700;
  const id = 'lay' + Math.random().toString(36).slice(2, 6);
  let s = `<defs><marker id="${id}a" viewBox="0 0 10 10" refX="8.6" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1.2 L9 5 L1 8.8 Q2.6 5 1 1.2 Z" fill="${C.edge}"/></marker>
<marker id="${id}b" viewBox="0 0 10 10" refX="8.6" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1.2 L9 5 L1 8.8 Q2.6 5 1 1.2 Z" fill="${C.ink2}"/></marker>
<marker id="${id}v" viewBox="0 0 10 10" refX="8.6" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1.2 L9 5 L1 8.8 Q2.6 5 1 1.2 Z" fill="${C.violet}"/></marker></defs>`;
  const L = (name) => layerFor(name);
  const band = (x, y, w, h, name) => {
    const l = L(name);
    const lbl = name.toUpperCase();
    const lw = lbl.length * 6.4 + 18;
    return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="12" fill="${l.bg}" stroke="${l.c}" stroke-opacity="0.35"/>` +
      `<rect x="${x + 12}" y="${y - 8}" width="${lw}" height="16" rx="8" fill="${l.c}"/>` +
      `<text x="${x + 12 + lw / 2}" y="${y + 3.4}" text-anchor="middle" font-family="${FONT}" font-size="8.6" font-weight="700" letter-spacing="0.9" fill="#fff">${lbl}</text>`;
  };
  const card = (x, y, w, h, title, sub, layer, { mono = true, strong = false } = {}) => {
    const l = L(layer);
    const shadow = `<rect x="${x}" y="${y + 1.6}" width="${w}" height="${h}" rx="7" fill="${C.ink}" opacity="0.08"/>`;
    const body = `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="7" fill="#fff" stroke="${l.c}${strong ? '' : '66'}" stroke-width="${strong ? 1.5 : 1.1}"/>`;
    const bar = `<path d="M${x + 7} ${y} a7 7 0 0 0 -7 7 v${h - 14} a7 7 0 0 0 7 7 h3 v-${h} z" fill="${l.c}"/>`;
    const cx = x + w / 2 + 2;
    const t1 = `<text x="${cx}" y="${y + (sub ? h / 2 - 2 : h / 2 + 3.6)}" text-anchor="middle" font-family="${mono ? "'JetBrains Mono', monospace" : FONT}" font-size="${mono ? 9.8 : 10.5}" font-weight="600" fill="${C.text}">${esc(title)}</text>`;
    const t2 = sub ? `<text x="${cx}" y="${y + h / 2 + 11}" text-anchor="middle" font-family="${FONT}" font-size="8.4" font-weight="500" fill="${C.muted}">${esc(sub)}</text>` : '';
    return shadow + body + bar + t1 + t2;
  };
  const arrow = (d, { color = C.edge, w = 1.15, dash = false, m = 'a' } = {}) =>
    `<path d="${d}" fill="none" stroke="${color}" stroke-width="${w}" ${dash ? 'stroke-dasharray="4 3.5"' : ''} stroke-linecap="round" stroke-linejoin="round" marker-end="url(#${id}${m})"/>`;
  const tag = (x, y, t, fg = C.muted, bg = '#fff') => {
    const w = t.length * 5.2 + 14;
    return `<rect x="${x - w / 2}" y="${y - 8}" width="${w}" height="16" rx="8" fill="${bg}" stroke="${fg}" stroke-opacity="0.5" stroke-width="0.8"/>` +
      `<text x="${x}" y="${y + 3.2}" text-anchor="middle" font-family="${FONT}" font-size="8.6" font-weight="600" fill="${fg}">${esc(t)}</text>`;
  };
  const cyl = (cx, y, w, h, title, sub) => {
    const ry = 7, x = cx - w / 2;
    return `<rect x="${x}" y="${y + 1.6}" width="${w}" height="${h}" rx="9" fill="${C.ink}" opacity="0.07"/>` +
      `<path d="M${x} ${y + ry} v${h - 2 * ry} a${w / 2} ${ry} 0 0 0 ${w} 0 v${-(h - 2 * ry)}" fill="${C.slate50}" stroke="${C.slate}" stroke-width="1.2"/>` +
      `<ellipse cx="${cx}" cy="${y + ry}" rx="${w / 2}" ry="${ry}" fill="#fff" stroke="${C.slate}" stroke-width="1.2"/>` +
      `<text x="${cx}" y="${y + h / 2 + 5}" text-anchor="middle" font-family="${FONT}" font-size="11" font-weight="700" fill="${C.slateInk}">${title}</text>` +
      `<text x="${cx}" y="${y + h / 2 + 17}" text-anchor="middle" font-family="${FONT}" font-size="8.4" font-weight="500" fill="${C.muted}">${sub}</text>`;
  };

  // bands
  s += band(0, 8, W, 50, 'User');
  s += band(0, 82, W, 62, 'Facade');
  s += band(0, 176, W, 76, 'Core');
  s += band(0, 288, 470, 120, 'Utils');
  s += band(490, 288, 210, 120, 'Infra');
  s += band(0, 440, W, 86, 'External');

  // user -> facade
  s += `<rect x="255" y="${33 - 15 + 1.6}" width="190" height="30" rx="15" fill="${C.ink}" opacity="0.12"/><rect x="255" y="18" width="190" height="30" rx="15" fill="${C.ink2}"/>`;
  s += `<text x="350" y="36.6" text-anchor="middle" font-family="'JetBrains Mono', monospace" font-size="10" font-weight="600" fill="#fff">pyla.ImpylaSession()</text>`;
  s += arrow('M350 48 V94', { color: C.ink2, w: 1.9, m: 'b' });

  // facade
  s += card(240, 95, 220, 40, 'ImpylaSession', 'facade tunggal · semua method user', 'Facade', { strong: true });

  // core cards
  const core = [
    ['TableManager', 'write · upsert · delete'],
    ['ImpylaDataFrame', 'hasil query lazy'],
    ['DataExporter', 'pandas · polars · parquet'],
    ['TableInspector', 'info · count · describe'],
    ['BatchInserter', 'producer-consumer'],
  ];
  const cw = (W - 32 - 4 * 12) / 5;
  const cx = (i) => 16 + i * (cw + 12);
  // bus from facade to core
  s += `<path d="M350 135 V160 M${cx(0) + cw / 2} 160 H${cx(4) + cw / 2}" fill="none" stroke="${C.edge}" stroke-width="1.15" stroke-linecap="round"/>`;
  core.forEach((_, i) => { s += arrow(`M${cx(i) + cw / 2} 160 V190`); });
  core.forEach(([t, sub], i) => { s += card(cx(i), 192, cw, 44, t, sub, 'Core', { strong: i === 0 }); });
  s += tag(410, 160, 'delegasi');

  // BatchInserter -> ImpylaSession (chunk pertama lewat session.write)
  const bx = cx(4) + cw / 2 + 18;
  s += arrow(`M${bx} 192 V174 Q${bx} 166 ${bx - 8} 166 H${bx - 30} Q${bx - 38} 166 ${bx - 38} 158 V122 Q${bx - 38} 115 ${bx - 45} 115 H462`, { color: C.violet, dash: true, m: 'v' });
  s += tag(548, 115, 'chunk 1 → session.write()', C.violetInk, C.violet50);

  // utils cards
  const utils = [
    ['query_builder', 'semua SQL (pure function)'],
    ['progress', 'tampilan step & summary'],
    ['memory', 'RAM advisor (cgroup)'],
    ['parquet', 'baca/tulis + batch sizing'],
    ['type_mappings', 'Impala ↔ pandas/polars'],
    ['hdfs', 'resolve_hdfs_path()'],
  ];
  const uw = (470 - 28 - 20) / 3;
  utils.forEach(([t, sub], i) => {
    const x = 14 + (i % 3) * (uw + 10);
    const y = i < 3 ? 306 : 356;
    s += card(x, y, uw, 40, t, sub, 'Utils');
  });
  s += arrow('M200 236 V302');
  s += tag(200, 270, 'merakit SQL, progres, Parquet');

  // infra: Configs (top) <- ConnectionManager (bottom)
  s += card(520, 304, 166, 36, 'Configs', 'PYLA_IMPALA_HOSTNAME', 'Infra');
  s += card(520, 356, 166, 40, 'ConnectionManager', 'retry · idle-reconnect', 'Infra', { strong: true });
  s += arrow('M603 356 V345');
  s += tag(640, 348.5, 'baca env', C.coralInk, '#fff');
  s += arrow(`M${cx(3) + cw / 2} 236 V270 Q${cx(3) + cw / 2} 276 ${cx(3) + cw / 2 + 6} 276 H497 Q503 276 503 282 V370 Q503 376 509 376 H516`);
  s += tag(cx(3) + cw / 2 - 2, 262, '1 koneksi bersama', C.coralInk, C.coral50);

  // external
  const hx = 14 + 2 * (uw + 10) + uw / 2;
  s += cyl(hx, 458, 150, 56, 'HDFS', 'file Parquet tabel');
  s += cyl(603, 458, 150, 56, 'Impala', 'query engine');
  s += arrow(`M${hx} 396 V454`);
  s += tag(hx - 2, 425, 'hdfs dfs put / get');
  s += arrow('M603 396 V454');
  s += tag(603, 425, 'Thrift · Kerberos', C.coralInk, C.coral50);

  return { svg: `<svg viewBox="-4 -4 ${W + 8} 538" width="${W + 8}" height="538" xmlns="http://www.w3.org/2000/svg" role="img">${s}</svg>`, width: W + 8, height: 538 };
}
