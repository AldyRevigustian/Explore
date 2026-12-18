"""Render Graphviz DOT as custom-styled SVG.

Graphviz (`dot -Tjson`) only computes the layout. Every shape, edge and label is
drawn here, so the diagrams share the document's visual language.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from html import escape

# ---- palette (kept in sync with theme.css) ----------------------------------
C = {
    "ink": "#0b1f26", "ink2": "#12323b", "text": "#1d2a30", "muted": "#5f7177",
    "line": "#c9d8d8", "edge": "#7d9196",
    "teal": "#0d9488", "teal50": "#e3f3f1", "teal100": "#c4e7e2", "tealInk": "#0b6b62",
    "amber": "#d99a06", "amber50": "#fff5dc", "amberInk": "#7a5200",
    "coral": "#e2603f", "coral50": "#fdece6", "coralInk": "#9c3418",
    "red": "#d4473b", "red50": "#fdeceb", "redInk": "#a32a20",
    "violet": "#7458d6", "violet50": "#efeafd", "violetInk": "#4b35a0",
    "sky": "#2c86c9", "sky50": "#e6f1fa", "skyInk": "#1b5a8a",
    "slate": "#64748b", "slate50": "#eef2f5", "slateInk": "#334155",
}

# Cluster (layer) colours, matched by label keyword.
_LAYERS = [
    (r"user|main", ("sky", "sky50", "skyInk")),
    (r"facade|consumer", ("teal", "teal50", "tealInk")),
    (r"core", ("amber", "amber50", "amberInk")),
    (r"util", ("violet", "violet50", "violetInk")),
    (r"infra", ("coral", "coral50", "coralInk")),
    (r"external", ("slate", "slate50", "slateInk")),
]


def layer_for(label: str | None) -> dict:
    for rx, (c, bg, ink) in _LAYERS:
        if re.search(rx, label or "", re.I):
            return {"c": C[c], "bg": C[bg], "ink": C[ink]}
    return {"c": C["teal"], "bg": C["teal50"], "ink": C["tealInk"]}


FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
MONO = "'JetBrains Mono', monospace"
PT = 72  # graphviz inches -> points
_CODE_LINE = re.compile(r"^[\w.]+\(.*\)$|^_\w|^hdfs dfs|^session\.|^df\.|^\.\w")


def _esc(s) -> str:
    return escape(str(s), quote=False)


def _unq(s: str | None) -> str:
    return (s or "").replace("\\n", "\n").replace("\\l", "\n").replace('\\"', '"')


def _f(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


# ---- layout -------------------------------------------------------------------
def _layout(dot: str) -> dict:
    out = subprocess.run(["dot", "-Tjson"], input=dot.encode(), capture_output=True, check=True)
    return json.loads(out.stdout)


def _classify(n: dict, in_cluster: bool) -> str:
    fill = (n.get("fillcolor") or "").lower()
    shape = n.get("shape") or "box"
    label = _label(n).strip()
    if re.match(r"^(impala|hdfs)$", label, re.I) or (shape == "ellipse" and fill == "#ddd"):
        return "store"
    if fill == "#d6eaff" and not in_cluster:
        return "entry"
    if fill == "#ffd6d6":
        return "error"
    if fill == "#ffe8cc" and shape == "ellipse":
        return "warn"
    if shape == "ellipse" and re.search(r"queue", label, re.I):
        return "queue"
    if shape == "ellipse":
        return "success"
    if shape == "diamond" and (label.endswith("?") or str(n.get("fontsize")) == "8"):
        return "decision"
    return "process"


def _label(n: dict) -> str:
    lbl = n.get("label")
    if not lbl or lbl == "\\N":
        lbl = n.get("name", "")
    return _unq(lbl)


def _rebuild(g: dict, opts: dict):
    """Build a clean DOT from the parsed original so sizes fit the drawn shapes."""
    rankdir = opts.get("rankdir") or g.get("rankdir") or "TB"
    objects = g.get("objects", [])
    clusters = [o for o in objects if "nodes" in o and str(o.get("name", "")).startswith("cluster")]
    nodes = [o for o in objects if "nodes" not in o]
    by_id = {n["_gvid"]: n for n in nodes}
    in_cluster = {}
    for cl in clusters:
        for nid in cl["nodes"]:
            in_cluster[nid] = cl

    meta: dict[str, dict] = {}

    def node_line(n: dict) -> str:
        cls = _classify(n, n["_gvid"] in in_cluster)
        label = re.sub(r"\s*\(conn→transport→socket\)", "\n(conn → transport → socket)", _label(n))
        layer = layer_for(in_cluster[n["_gvid"]].get("label")) if n["_gvid"] in in_cluster else None
        meta[n["name"]] = {"cls": cls, "label": label, "layer": layer}
        longest = max(len(l) for l in label.split("\n"))
        pad = {"decision": "0.42,0.16", "store": "0.26,0.2", "queue": "0.42,0.14"}.get(cls, "0.2,0.12")
        h = 0.62 if cls == "store" else 0.42
        lbl = label.replace('"', '\\"').replace("\n", "\\n")
        return f'  "{n["name"]}" [label="{lbl}", margin="{pad}", height={h}, width={max(0.9, longest * 0.075):.3f}];'

    out = ["digraph G {",
           f"  rankdir={rankdir}; splines={opts.get('splines', 'ortho')}; "
           f"nodesep={opts.get('nodesep', 0.38)}; ranksep={opts.get('ranksep', 0.5)};",
           '  pad=0.15; fontname="Helvetica"; fontsize=12; compound=true;',
           '  node [shape=box, fontname="Helvetica", fontsize=12, fixedsize=false];',
           '  edge [fontname="Helvetica", fontsize=10, arrowsize=0.6, labelfloat=false];']
    for i, cl in enumerate(clusters):
        out.append(f'  subgraph cluster_{i} {{ label="{cl.get("label", "")}"; fontsize=15; margin=14; labeljust=l;')
        out += ["  " + node_line(by_id[nid]) for nid in cl["nodes"]]
        out.append("  }")
    out += [node_line(n) for n in nodes if n["_gvid"] not in in_cluster]
    edge_labels = opts.get("edge_labels") or {}
    for e in g.get("edges", []):
        t, h = by_id[e["tail"]]["name"], by_id[e["head"]]["name"]
        lbl = _unq(e.get("label")) if e.get("label") else edge_labels.get(f"{t}->{h}", "")
        attrs = []
        if lbl:
            if opts.get("splines", "ortho") == "ortho":
                # dot cannot place labels on ortho edges; keep the text as a
                # custom attribute and position the chip ourselves.
                attrs.append('plabel="%s"' % lbl.replace("\n", "\\n"))
            else:
                attrs.append('label="%s"' % lbl.replace("\n", "\\n"))
        if e.get("style"):
            attrs.append(f"style={e['style']}")
        if e.get("style") == "bold":
            attrs.append("penwidth=2")
        out.append(f'  "{t}" -> "{h}" [{", ".join(attrs)}];')
    out.append("}")
    return "\n".join(out), meta


# ---- drawing ------------------------------------------------------------------
def _text_block(cx, cy, label, size=10.5, weight=500, fill=C["text"], mono=False) -> str:
    lines = label.split("\n")
    lh = size * 1.28
    y0 = cy - (len(lines) - 1) * lh / 2 + size * 0.36
    parts = []
    for i, l in enumerate(lines):
        code = mono or bool(_CODE_LINE.search(l.strip()))
        fam, sz = (MONO, size * 0.94) if code else (FONT, size)
        parts.append(f'<text x="{_f(cx)}" y="{_f(y0 + i * lh)}" text-anchor="middle" font-family="{fam}" '
                     f'font-size="{_f(sz)}" font-weight="{weight}" fill="{fill}">{_esc(l)}</text>')
    return "".join(parts)


def _shadow(shape: str) -> str:
    s = re.sub(r'fill="[^"]*"', f'fill="{C["ink"]}"', shape, count=1)
    s = re.sub(r'stroke="[^"]*"', 'stroke="none"', s, count=1)
    return f'<g transform="translate(0,1.6)" opacity="0.10">{s}</g>'


def _draw_node(n: dict, m: dict, H: float) -> str:
    x, y = map(float, n["pos"].split(","))
    cx, cy = x, H - y
    w, h = float(n["width"]) * PT, float(n["height"]) * PT
    L, T = cx - w / 2, cy - h / 2
    cls, label = m["cls"], m["label"]
    s = ""
    if cls == "entry":
        r = f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="{_f(h / 2)}" fill="{C["ink2"]}" stroke="none"/>'
        s += _shadow(r) + r + _text_block(cx, cy, label, weight=600, fill="#ffffff", mono=True)
    elif cls == "success":
        r = f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="{_f(h / 2)}" fill="{C["teal"]}" stroke="none"/>'
        s += _shadow(r) + r
        s += (f'<path d="M{_f(L + 11)} {_f(cy)} l3.2 3.2 l6 -6.4" fill="none" stroke="#fff" stroke-width="1.8" '
              f'stroke-linecap="round" stroke-linejoin="round"/>')
        s += _text_block(cx + 7, cy, label, weight=600, fill="#ffffff")
    elif cls == "decision":
        k = min(14, h / 2)
        pts = f"{_f(L)},{_f(cy)} {_f(L + k)},{_f(T)} {_f(L + w - k)},{_f(T)} {_f(L + w)},{_f(cy)} {_f(L + w - k)},{_f(T + h)} {_f(L + k)},{_f(T + h)}"
        p = f'<polygon points="{pts}" fill="{C["amber50"]}" stroke="{C["amber"]}" stroke-width="1.3" stroke-linejoin="round"/>'
        s += _shadow(p) + p + _text_block(cx, cy, label, weight=600, fill=C["amberInk"])
    elif cls == "error":
        r = f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="8" fill="{C["red50"]}" stroke="{C["red"]}" stroke-width="1.2"/>'
        s += _shadow(r) + r
        s += (f'<circle cx="{_f(L + 13)}" cy="{_f(cy)}" r="6" fill="{C["red"]}"/><text x="{_f(L + 13)}" y="{_f(cy + 3.4)}" '
              f'text-anchor="middle" font-family="{FONT}" font-size="9" font-weight="800" fill="#fff">!</text>')
        s += _text_block(cx + 7, cy, label, weight=600, fill=C["redInk"])
    elif cls == "warn":
        r = f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="{_f(h / 2)}" fill="{C["coral50"]}" stroke="{C["coral"]}" stroke-width="1.2"/>'
        s += _shadow(r) + r + _text_block(cx, cy, label, weight=600, fill=C["coralInk"])
    elif cls == "queue":
        r = f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="9" fill="{C["violet50"]}" stroke="{C["violet"]}" stroke-width="1.3"/>'
        s += _shadow(r) + r
        for i in range(4):
            s += (f'<rect x="{_f(L + 9 + i * 5.5)}" y="{_f(cy - 7)}" width="3.4" height="14" rx="1.2" '
                  f'fill="{C["violet"]}" opacity="{0.35 + i * 0.18:.2f}"/>')
        s += _text_block(cx + 14, cy, label, weight=600, fill=C["violetInk"])
    elif cls == "store":
        ry = 6
        s += _shadow(f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="8" fill="x" stroke="none"/>')
        s += (f'<path d="M{_f(L)} {_f(T + ry)} v{_f(h - 2 * ry)} a{_f(w / 2)} {ry} 0 0 0 {_f(w)} 0 v{_f(-(h - 2 * ry))}" '
              f'fill="{C["slate50"]}" stroke="{C["slate"]}" stroke-width="1.2"/>')
        s += f'<ellipse cx="{_f(cx)}" cy="{_f(T + ry)}" rx="{_f(w / 2)}" ry="{ry}" fill="#ffffff" stroke="{C["slate"]}" stroke-width="1.2"/>'
        s += _text_block(cx, cy + 4, label, weight=700, fill=C["slateInk"])
    else:  # process
        lay = m["layer"]
        accent = lay["c"] if lay else C["teal"]
        stroke = lay["c"] + "66" if lay else C["line"]
        r = f'<rect x="{_f(L)}" y="{_f(T)}" width="{_f(w)}" height="{_f(h)}" rx="7" fill="#ffffff" stroke="{stroke}" stroke-width="1.1"/>'
        s += _shadow(r) + r
        s += f'<path d="M{_f(L + 7)} {_f(T)} a7 7 0 0 0 -7 7 v{_f(h - 14)} a7 7 0 0 0 7 7 h3 v-{_f(h)} z" fill="{accent}"/>'
        s += _text_block(cx + 2, cy, label, weight=500, fill=C["text"])
    return s


def _parse_pos(pos: str, H: float):
    end = start = None
    pts = []
    for tok in pos.split():
        p = tok.split(",")
        if p[0] == "e":
            end = (float(p[1]), H - float(p[2]))
        elif p[0] == "s":
            start = (float(p[1]), H - float(p[2]))
        else:
            pts.append((float(p[0]), H - float(p[1])))
    return ([start] if start else []) + pts + ([end] if end else [])


def _parse_spline(pos: str, H: float):
    """Bezier control points of an edge plus the arrow tip ('e,x,y')."""
    tip, start, pts = None, None, []
    for tok in pos.split():
        p = tok.split(",")
        if p[0] == "e":
            tip = (float(p[1]), H - float(p[2]))
        elif p[0] == "s":
            start = (float(p[1]), H - float(p[2]))
        else:
            pts.append((float(p[0]), H - float(p[1])))
    return pts, tip


def _rounded_path(points, r=6.0) -> str:
    P = []
    for p in points:
        if not P or math.dist(p, P[-1]) > 0.5:
            P.append(p)
    Q = [P[0]]
    for i in range(1, len(P) - 1):
        a, b, c = Q[-1], P[i], P[i + 1]
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(cross) > 0.5:
            Q.append(b)
    Q.append(P[-1])
    d = f"M{Q[0][0]:.1f} {Q[0][1]:.1f}"
    for i in range(1, len(Q) - 1):
        a, b, c = Q[i - 1], Q[i], Q[i + 1]
        d1, d2 = math.dist(a, b), math.dist(b, c)
        rr = min(r, d1 / 2, d2 / 2)
        p1 = (b[0] - (b[0] - a[0]) / d1 * rr, b[1] - (b[1] - a[1]) / d1 * rr)
        p2 = (b[0] + (c[0] - b[0]) / d2 * rr, b[1] + (c[1] - b[1]) / d2 * rr)
        d += f" L{p1[0]:.1f} {p1[1]:.1f} Q{b[0]:.1f} {b[1]:.1f} {p2[0]:.1f} {p2[1]:.1f}"
    d += f" L{Q[-1][0]:.1f} {Q[-1][1]:.1f}"
    return d, Q


def _edge_label_colors(t: str):
    t = t.strip().lower()
    if t == "ya":
        return C["teal"], C["teal50"]
    if t == "tidak":
        return C["coral"], C["coral50"]
    return C["muted"], "#ffffff"


def _markers(id_: str) -> str:
    def mk(suffix, color):
        return (f'<marker id="{id_}{suffix}" viewBox="0 0 10 10" refX="8.6" refY="5" markerWidth="7" markerHeight="7" '
                f'orient="auto-start-reverse"><path d="M1 1.2 L9 5 L1 8.8 Q2.6 5 1 1.2 Z" fill="{color}"/></marker>')
    return "<defs>" + mk("a", C["edge"]) + mk("b", C["ink2"]) + mk("v", C["violet"]) + "</defs>"


def _chip(x, y, text, color) -> str:
    lbl = text.upper()
    lw = len(lbl) * 6.4 + 18
    return (f'<rect x="{_f(x)}" y="{_f(y - 8)}" width="{_f(lw)}" height="16" rx="8" fill="{color}"/>'
            f'<text x="{_f(x + lw / 2)}" y="{_f(y + 3.4)}" text-anchor="middle" font-family="{FONT}" font-size="8.6" '
            f'font-weight="700" letter-spacing="0.9" fill="#fff">{_esc(lbl)}</text>')


def _label_size(t: str):
    lines = t.split("\n")
    return max(len(l) for l in lines) * 5.3 + 12, len(lines) * 11 + 5


def _hits(box, boxes, pad=3.0) -> bool:
    x, y, w, h = box
    return any(x - pad < bx + bw and bx - pad < x + w and y - pad < by + bh and by - pad < y + h
               for bx, by, bw, bh in boxes)


def _ortho_label_point(Q, text, taken, nodes):
    """Where a chip sits on a right-angled edge. Prefer a spot near the
    source (where a reader looks for the branch name), but never on top of a
    node or another chip."""
    w, h = _label_size(text)
    segs = [(Q[i], Q[i + 1], math.dist(Q[i], Q[i + 1])) for i in range(len(Q) - 1)]
    cands = []
    for a, b, ln in segs:
        if ln < 4:
            continue
        for t in (0.5, 0.3, 0.7, 0.18, 0.82):
            if ln * min(t, 1 - t) >= 6 or t == 0.5:
                cands.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    for x, y in cands:
        box = (x - w / 2, y - h / 2, w, h)
        if not _hits(box, taken) and not _hits(box, nodes, pad=1.0):
            return x, y
    a, b, _ = max(segs, key=lambda s: s[2])
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def render_diagram(dot_src: str, opts: dict | None = None, uid: str = "d") -> dict:
    opts = opts or {}
    dot, meta = _rebuild(_layout(dot_src), opts)
    g = _layout(dot)
    _, _, W, H = map(float, g["bb"].split(","))
    svg = _markers(uid)

    for cl in [o for o in g.get("objects", []) if "nodes" in o and str(o.get("name", "")).startswith("cluster")]:
        x1, y1, x2, y2 = map(float, cl["bb"].split(","))
        lay = layer_for(cl.get("label"))
        svg += (f'<rect x="{_f(x1)}" y="{_f(H - y2)}" width="{_f(x2 - x1)}" height="{_f(y2 - y1)}" rx="12" '
                f'fill="{lay["bg"]}" stroke="{lay["c"]}" stroke-opacity="0.35" stroke-width="1"/>')
        svg += _chip(x1 + 10, H - y2 + 13, cl.get("label", ""), lay["c"])

    labels, taken, node_boxes = [], [], []
    for n in g.get("objects", []):
        if "nodes" not in n and "pos" in n:
            nx, ny = map(float, n["pos"].split(","))
            nw, nh = float(n["width"]) * 72, float(n["height"]) * 72
            node_boxes.append((nx - nw / 2, H - ny - nh / 2, nw, nh))
    for e in g.get("edges", []):
        if "pos" not in e:
            continue
        pts, tip = _parse_spline(e["pos"], H)
        bold, dashed = e.get("style") == "bold", e.get("style") == "dashed"
        stroke = C["ink2"] if bold else C["edge"]
        ortho = opts.get("splines", "ortho") == "ortho"
        if ortho:
            d, Q = _rounded_path(pts + ([tip] if tip else []), r=7.0)
        elif len(pts) >= 4 and (len(pts) - 1) % 3 == 0:
            d = f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"
            for i in range(1, len(pts), 3):
                (a, b), (c, dd), (x, y) = pts[i], pts[i + 1], pts[i + 2]
                d += f" C{a:.1f} {b:.1f} {c:.1f} {dd:.1f} {x:.1f} {y:.1f}"
            if tip:
                d += f" L{tip[0]:.1f} {tip[1]:.1f}"
        else:
            d, _ = _rounded_path(pts)
            if tip:
                d += f" L{tip[0]:.1f} {tip[1]:.1f}"
        svg += (f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{1.9 if bold else 1.15}" '
                f'{"stroke-dasharray=\"4 3.5\" " if dashed else ""}stroke-linecap="round" stroke-linejoin="round" '
                f'marker-end="url(#{uid}{"b" if bold else "a"})"/>')
        if ortho and e.get("plabel"):
            t = _unq(e["plabel"])
            x, y = _ortho_label_point(Q, t, taken, node_boxes)
            w, h = _label_size(t)
            taken.append((x - w / 2, y - h / 2, w, h))
            labels.append((x, y, t))
            continue
        lbl = e.get("label") or e.get("xlabel")
        lp = e.get("lp") or e.get("xlp")
        if lbl and lp:
            lx, ly = map(float, lp.split(","))
            labels.append((lx, H - ly, _unq(lbl)))

    for n in [o for o in g.get("objects", []) if "nodes" not in o and "pos" in o]:
        svg += _draw_node(n, meta[n["name"]], H)

    for x, y, t in labels:
        fg, bg = _edge_label_colors(t)
        lines = t.split("\n")
        w = max(len(l) for l in lines) * 5.3 + 12
        h = len(lines) * 11 + 5
        svg += (f'<rect x="{_f(x - w / 2)}" y="{_f(y - h / 2)}" width="{_f(w)}" height="{_f(h)}" rx="{_f(min(8, h / 2))}" '
                f'fill="{bg}" stroke="{fg}" stroke-opacity="0.55" stroke-width="0.8"/>')
        for i, l in enumerate(lines):
            svg += (f'<text x="{_f(x)}" y="{_f(y - h / 2 + 11 + i * 11)}" text-anchor="middle" font-family="{FONT}" '
                    f'font-size="8.6" font-weight="600" fill="{fg}">{_esc(l)}</text>')

    vw, vh = W + 24, H + 26
    return {"svg": f'<svg viewBox="-12 -14 {_f(vw)} {_f(vh)}" width="{_f(vw)}" height="{_f(vh)}" '
                   f'xmlns="http://www.w3.org/2000/svg" role="img">{svg}</svg>', "width": vw, "height": vh}


# ---- hand-drawn layered architecture --------------------------------------------
# Used for the "Layering" figure when the DOT source still has exactly these
# nodes; if the source changes, build.py falls back to render_diagram().
LAYERING_NODES = {"U", "S", "TM", "DF", "DE", "TI", "BI", "QB", "PR", "MEM", "PQ", "TYM", "HDFS", "CM", "CFG", "IMP", "H"}


def dot_node_ids(dot_src: str) -> set[str]:
    g = _layout(dot_src)
    return {o["name"] for o in g.get("objects", []) if "nodes" not in o}


def render_layering(uid: str = "lay") -> dict:
    W = 700
    s = _markers(uid)

    def band(x, y, w, h, name):
        l = layer_for(name)
        return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{l["bg"]}" stroke="{l["c"]}" stroke-opacity="0.35"/>'
                + _chip(x + 12, y, name, l["c"]))

    def card(x, y, w, h, title, sub, layer, mono=True, strong=False):
        l = layer_for(layer)
        cx = x + w / 2 + 2
        out = f'<rect x="{_f(x)}" y="{_f(y + 1.6)}" width="{_f(w)}" height="{h}" rx="7" fill="{C["ink"]}" opacity="0.08"/>'
        out += (f'<rect x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" height="{h}" rx="7" fill="#fff" '
                f'stroke="{l["c"]}{"" if strong else "66"}" stroke-width="{1.5 if strong else 1.1}"/>')
        out += f'<path d="M{_f(x + 7)} {y} a7 7 0 0 0 -7 7 v{h - 14} a7 7 0 0 0 7 7 h3 v-{h} z" fill="{l["c"]}"/>'
        ty = y + (h / 2 - 2 if sub else h / 2 + 3.6)
        out += (f'<text x="{_f(cx)}" y="{_f(ty)}" text-anchor="middle" font-family="{MONO if mono else FONT}" '
                f'font-size="{9.8 if mono else 10.5}" font-weight="600" fill="{C["text"]}">{_esc(title)}</text>')
        if sub:
            out += (f'<text x="{_f(cx)}" y="{_f(y + h / 2 + 11)}" text-anchor="middle" font-family="{FONT}" font-size="8.4" '
                    f'font-weight="500" fill="{C["muted"]}">{_esc(sub)}</text>')
        return out

    def arrow(d, color=C["edge"], w=1.15, dash=False, m="a"):
        return (f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{w}" {"stroke-dasharray=\"4 3.5\" " if dash else ""}'
                f'stroke-linecap="round" stroke-linejoin="round" marker-end="url(#{uid}{m})"/>')

    def tag(x, y, t, fg=C["muted"], bg="#fff"):
        w = len(t) * 5.2 + 14
        return (f'<rect x="{_f(x - w / 2)}" y="{_f(y - 8)}" width="{_f(w)}" height="16" rx="8" fill="{bg}" stroke="{fg}" '
                f'stroke-opacity="0.5" stroke-width="0.8"/><text x="{_f(x)}" y="{_f(y + 3.2)}" text-anchor="middle" '
                f'font-family="{FONT}" font-size="8.6" font-weight="600" fill="{fg}">{_esc(t)}</text>')

    def cyl(cx, y, w, h, title, sub):
        ry, x = 7, cx - w / 2
        return (f'<rect x="{_f(x)}" y="{_f(y + 1.6)}" width="{w}" height="{h}" rx="9" fill="{C["ink"]}" opacity="0.07"/>'
                f'<path d="M{_f(x)} {y + ry} v{h - 2 * ry} a{_f(w / 2)} {ry} 0 0 0 {w} 0 v{-(h - 2 * ry)}" fill="{C["slate50"]}" '
                f'stroke="{C["slate"]}" stroke-width="1.2"/><ellipse cx="{_f(cx)}" cy="{y + ry}" rx="{_f(w / 2)}" ry="{ry}" '
                f'fill="#fff" stroke="{C["slate"]}" stroke-width="1.2"/>'
                f'<text x="{_f(cx)}" y="{_f(y + h / 2 + 5)}" text-anchor="middle" font-family="{FONT}" font-size="11" '
                f'font-weight="700" fill="{C["slateInk"]}">{title}</text>'
                f'<text x="{_f(cx)}" y="{_f(y + h / 2 + 17)}" text-anchor="middle" font-family="{FONT}" font-size="8.4" '
                f'font-weight="500" fill="{C["muted"]}">{sub}</text>')

    s += band(0, 8, W, 50, "User") + band(0, 82, W, 62, "Facade") + band(0, 176, W, 76, "Core")
    s += band(0, 288, 470, 120, "Utils") + band(490, 288, 210, 120, "Infra") + band(0, 440, W, 86, "External")

    s += (f'<rect x="255" y="19.6" width="190" height="30" rx="15" fill="{C["ink"]}" opacity="0.12"/>'
          f'<rect x="255" y="18" width="190" height="30" rx="15" fill="{C["ink2"]}"/>'
          f'<text x="350" y="36.6" text-anchor="middle" font-family="{MONO}" font-size="10" font-weight="600" fill="#fff">'
          f'pyla.ImpylaSession()</text>')
    s += arrow("M350 48 V94", color=C["ink2"], w=1.9, m="b")
    s += card(240, 95, 220, 40, "ImpylaSession", "facade tunggal · semua method user", "Facade", strong=True)

    core = [("TableManager", "write · upsert · delete"), ("ImpylaDataFrame", "hasil query lazy"),
            ("DataExporter", "pandas · polars · parquet"), ("TableInspector", "info · count · describe"),
            ("BatchInserter", "producer-consumer")]
    cw = (W - 32 - 4 * 12) / 5

    def cx(i):
        return 16 + i * (cw + 12)

    s += (f'<path d="M350 135 V160 M{_f(cx(0) + cw / 2)} 160 H{_f(cx(4) + cw / 2)}" fill="none" stroke="{C["edge"]}" '
          f'stroke-width="1.15" stroke-linecap="round"/>')
    for i in range(5):
        s += arrow(f"M{_f(cx(i) + cw / 2)} 160 V190")
    for i, (t, sub) in enumerate(core):
        s += card(cx(i), 192, cw, 44, t, sub, "Core", strong=i == 0)
    s += tag(410, 160, "delegasi")

    bx = cx(4) + cw / 2 + 18
    s += arrow(f"M{_f(bx)} 192 V174 Q{_f(bx)} 166 {_f(bx - 8)} 166 H{_f(bx - 30)} Q{_f(bx - 38)} 166 {_f(bx - 38)} 158 "
               f"V122 Q{_f(bx - 38)} 115 {_f(bx - 45)} 115 H462", color=C["violet"], dash=True, m="v")
    s += tag(548, 115, "chunk 1 → session.write()", C["violetInk"], C["violet50"])

    utils = [("query_builder", "semua SQL (pure function)"), ("progress", "tampilan step & summary"),
             ("memory", "RAM advisor (cgroup)"), ("parquet", "baca/tulis + batch sizing"),
             ("type_mappings", "Impala ↔ pandas/polars"), ("hdfs", "resolve_hdfs_path()")]
    uw = (470 - 28 - 20) / 3
    for i, (t, sub) in enumerate(utils):
        s += card(14 + (i % 3) * (uw + 10), 306 if i < 3 else 356, uw, 40, t, sub, "Utils")
    s += arrow("M200 236 V302") + tag(200, 270, "merakit SQL, progres, Parquet")

    s += card(520, 304, 166, 36, "Configs", "PYLA_IMPALA_HOSTNAME", "Infra")
    s += card(520, 356, 166, 40, "ConnectionManager", "retry · idle-reconnect", "Infra", strong=True)
    s += arrow("M603 356 V345") + tag(640, 348.5, "baca env", C["coralInk"], "#fff")
    c3 = cx(3) + cw / 2
    s += arrow(f"M{_f(c3)} 236 V270 Q{_f(c3)} 276 {_f(c3 + 6)} 276 H497 Q503 276 503 282 V370 Q503 376 509 376 H516")
    s += tag(c3 - 2, 262, "1 koneksi bersama", C["coralInk"], C["coral50"])

    hx = 14 + 2 * (uw + 10) + uw / 2
    s += cyl(hx, 458, 150, 56, "HDFS", "file Parquet tabel") + cyl(603, 458, 150, 56, "Impala", "query engine")
    s += arrow(f"M{_f(hx)} 396 V454") + tag(hx - 2, 425, "hdfs dfs put / get")
    s += arrow("M603 396 V454") + tag(603, 425, "Thrift · Kerberos", C["coralInk"], C["coral50"])

    return {"svg": f'<svg viewBox="-4 -4 {W + 8} 538" width="{W + 8}" height="538" xmlns="http://www.w3.org/2000/svg" '
                   f'role="img">{s}</svg>', "width": W + 8, "height": 538}
