"""Build a styled A4 PDF from a technical markdown file.

    python -m docgen --config techdoc.toml            # build once
    python -m docgen --config techdoc.toml --watch    # rebuild when the .md changes

Pipeline: markdown -> HTML (markdown-it-py + Pygments + custom SVG diagrams)
-> Chromium print via Playwright. The document is printed twice: the first pass
finds the page of every heading, the second fills those numbers into the table
of contents.
"""
from __future__ import annotations

import argparse
import html as htmllib
import io
import os
import re
import sys
import time
import tomllib
from pathlib import Path

from markdown_it import MarkdownIt
from mdit_py_plugins.anchors import anchors_plugin
from pygments import highlight as pyg_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound
from pypdf import PdfReader

from .diagram import LAYERING_NODES, dot_node_ids, render_diagram, render_layering

HERE = Path(__file__).resolve().parent
FONTS_DIR = Path(os.environ.get("DOCGEN_FONTS_DIR", "/opt/docgen/fonts"))


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def load_config(path: Path) -> dict:
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    base = path.parent
    cfg["input"] = (base / cfg["input"]).resolve()
    cfg["output"] = (base / cfg["output"]).resolve()
    cfg.setdefault("document", {})
    cfg.setdefault("figures", {})
    return cfg


# ---------------------------------------------------------------------------
# 1. normalise the source
# ---------------------------------------------------------------------------
def normalise(src: str) -> str:
    src = src.replace("\r\n", "\n").replace("\u200b", "").replace("\u00a0", " ")
    # Pasted files sometimes have every newline doubled.
    if src.count("\n\n") > len(src.split("\n")) * 0.4:
        src = src.replace("\n\n", "\n")
    # A '---' right under a paragraph would turn it into a setext heading.
    src = re.sub(r"([^\n])\n(-{3,})\n", r"\1\n\n\2\n", src)
    return src


def split_front(src: str):
    """Title, metadata table (-> cover) and body (without the manual TOC)."""
    lines = src.split("\n")
    title = next((l[2:].strip() for l in lines if l.startswith("# ")), "Dokumen")
    first_h2 = next(i for i, l in enumerate(lines) if l.startswith("## ") and not re.search(r"daftar isi", l, re.I))
    meta = []
    for l in lines[:first_h2]:
        m = re.match(r"^\|\s*\*\*(.+?)\*\*\s*\|\s*(.+?)\s*\|\s*$", l)
        if m:
            meta.append((m.group(1).strip(), m.group(2).strip()))
    return title, meta, "\n".join(lines[first_h2:])


# ---------------------------------------------------------------------------
# 2. markdown -> html
# ---------------------------------------------------------------------------
def slugify(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^\w\s-]", "", s)
    return re.sub(r"\s", "-", s)


def code_highlight(code: str, lang: str) -> str:
    try:
        lexer = get_lexer_by_name(lang)
    except ClassNotFound:
        return htmllib.escape(code)
    return pyg_highlight(code, lexer, HtmlFormatter(nowrap=True))


def section_number(tokens, idx) -> str | None:
    """Number of the closest heading before token idx, e.g. '6.2'."""
    for i in range(idx - 1, -1, -1):
        if tokens[i].type == "heading_open":
            m = re.match(r"^\s*(\d+(?:\.\d+)*)", tokens[i + 1].content)
            return m.group(1) if m else None
    return None


def make_markdown(cfg: dict, state: dict) -> MarkdownIt:
    md = MarkdownIt("js-default", {"html": True, "linkify": False, "typographer": False})
    anchors_plugin(md, min_level=2, max_level=4, slug_func=slugify, permalink=False)

    def render_fence(self, tokens, idx, options, env):
        t = tokens[idx]
        lang = (t.info or "").strip().split(" ")[0]
        if lang == "dot":
            return render_figure(t.content, section_number(tokens, idx), cfg, state)
        code = t.content.rstrip("\n")
        if not lang:
            tree = " tree" if re.search(r"[├└│]", code) else ""
            return f'<pre class="code plain{tree}"><code>{htmllib.escape(code)}</code></pre>\n'
        return (f'<pre class="code dark" data-lang="{lang}"><code class="hl language-{lang}">'
                f"{code_highlight(code, lang)}</code></pre>\n")

    md.add_render_rule("fence", render_fence)
    md.add_render_rule("hr", lambda self, tokens, idx, options, env: "")
    return md


def render_figure(dot: str, section: str | None, cfg: dict, state: dict) -> str:
    state["fig"] += 1
    n = state["fig"]
    fig_cfg = dict(cfg["figures"].get(section or "", {}))
    caption = fig_cfg.pop("caption", None) or state["headings"].get(section or "", "")
    renderer = fig_cfg.pop("renderer", "auto")
    opts = {k: v for k, v in fig_cfg.items()}
    try:
        if renderer == "layering":
            ids = dot_node_ids(dot)
            if ids == LAYERING_NODES:
                art = render_layering(uid=f"f{n}")
            else:
                print(f"  ! figure {section}: node set changed, using automatic layout instead of the hand-drawn one",
                      file=sys.stderr)
                art = render_diagram(dot, opts, uid=f"f{n}")
        else:
            art = render_diagram(dot, opts, uid=f"f{n}")
    except Exception as exc:  # keep building; show the source instead
        print(f"  ! figure {section}: {exc}", file=sys.stderr)
        return f'<pre class="code plain"><code>{htmllib.escape(dot)}</code></pre>\n'
    tall = " tall" if art["height"] / art["width"] > 1.05 else ""
    return (f'<figure class="diagram{tall}"><div class="art">{art["svg"]}</div>'
            f'<figcaption><span class="fig-no">Gambar {n}</span><span class="fig-text">{caption}</span></figcaption></figure>\n')


# ---------------------------------------------------------------------------
# 3. post-process html into the document components
# ---------------------------------------------------------------------------
def strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)


WARN_ICON = ('<span class="warn-ico"><svg viewBox="0 0 16 16" width="10" height="10"><path d="M8 1.6 15 14H1z" '
             'fill="#d99a06" stroke="#d99a06" stroke-width="1.4" stroke-linejoin="round"/><rect x="7.25" y="5.6" '
             'width="1.5" height="4.6" rx=".7" fill="#fff"/><circle cx="8" cy="12" r=".9" fill="#fff"/></svg></span>')


def postprocess(html: str, cfg: dict):
    toc: list[dict] = []

    def chapter(m):
        hid, inner = m.group(1), m.group(2)
        mm = re.match(r"^\s*(\d+)\.\s*(.*)$", strip_tags(inner))
        num = mm.group(1).zfill(2) if mm else str(len(toc) + 1).zfill(2)
        label = re.sub(r"^\s*\d+\.\s*", "", inner) if mm else inner
        toc.append({"id": hid, "num": num, "title": strip_tags(label), "subs": []})
        return (f'</section><section class="chapter" id="ch-{num}"><header class="chap-head">'
                f'<div class="chap-num">{num}</div><div class="chap-titles">'
                f'<div class="chap-eyebrow">Bab {num}<span class="mk">@@{hid}@@</span></div>'
                f'<h2 id="{hid}">{label}</h2></div></header>')

    def sub(m):
        hid, inner = m.group(1), m.group(2)
        mm = re.match(r"^\s*(\d+(?:\.\d+)+)\s+(.*)$", inner, re.S)
        num, label = (mm.group(1), mm.group(2)) if mm else ("", inner)
        if toc:
            toc[-1]["subs"].append({"id": hid, "num": num, "title": label})
        badge = f'<span class="h-num">{num}</span>' if num else ""
        return f'<h3 id="{hid}">{badge}<span class="h-text">{label}</span><span class="mk">@@{hid}@@</span></h3>'

    # h2 and h3 are handled in one pass, in document order, so every
    # subsection attaches to the right chapter.
    html_parts = []
    pos = 0
    for m in re.finditer(r'<h2 id="([^"]+)"[^>]*>(.*?)</h2>|<h3 id="([^"]+)"[^>]*>(.*?)</h3>', html):
        html_parts.append(html[pos:m.start()])
        if m.group(1):
            html_parts.append(chapter(re.match(r'<h2 id="([^"]+)"[^>]*>(.*?)</h2>', m.group(0))))
        else:
            html_parts.append(sub(re.match(r'<h3 id="([^"]+)"[^>]*>(.*?)</h3>', m.group(0))))
        pos = m.end()
    html_parts.append(html[pos:])
    html = re.sub(r"^</section>", "", "".join(html_parts)) + "</section>"

    def h4(m):
        mm = re.match(r"^\s*(\d+(?:\.\d+)+)\s+(.*)$", m.group(2), re.S)
        inner = f'<span class="h-num">{mm.group(1)}</span>{mm.group(2)}' if mm else m.group(2)
        return f'<h4 id="{m.group(1)}">{inner}</h4>'

    html = re.sub(r'<h4 id="([^"]+)"[^>]*>(.*?)</h4>', h4, html)
    html = html.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")
    # "> ⚠️ ..." becomes an amber warning callout; other quotes are notes.
    html = re.sub(r"<blockquote>\s*<p>\s*(?:⚠️|⚠\ufe0f?)\s*",
                  '<aside class="callout warn"><div class="callout-ico">!</div><div class="callout-body"><p>', html)
    html = re.sub(r"<blockquote>\s*", '<aside class="callout"><div class="callout-ico">i</div><div class="callout-body">', html)
    html = re.sub(r"\s*</blockquote>", "</div></aside>", html)
    html = re.sub("⚠️|⚠\ufe0f?", WARN_ICON, html)
    html = html.replace("✅", '<span class="ok">✓</span>').replace("❌", '<span class="no">✗</span>')

    pit = cfg["document"].get("pitfall_chapter")
    if pit:
        sec_id = f"ch-{int(pit):02d}"

        def cards(sec):
            def card(m):
                label = re.sub(r":\s*$", "", m.group(1).strip())
                body = re.sub(r"^\s*:\s*", "", m.group(2))
                return f'<div class="pitfall"><div class="pitfall-label">{label}</div><p>{body}</p></div>'
            # label may hold inline code, so match up to the closing </strong>
            return re.sub(r"<p><strong>((?:(?!</strong>).)+?)</strong>(.*?)</p>", card, sec.group(0), flags=re.S)

        html = re.sub(rf'<section class="chapter" id="{sec_id}">.*?</section>', cards, html, flags=re.S)
    return html, toc


# ---------------------------------------------------------------------------
# 4. cover + table of contents
# ---------------------------------------------------------------------------
def parquet_pattern() -> str:
    """Herringbone 'parquet floor' made of rounded planks."""
    L, T, cols, rows = 46, 13, 9, 12
    colors = ["#0d9488", "#14b8a6", "#2c86c9", "#7458d6", "#d99a06", "#e2603f"]
    s, k = [], 0
    for r in range(rows):
        for c in range(cols):
            x = c * (L + T) * 0.72 + (r % 2) * 22
            y = r * (L * 0.62)
            op = ((c * 7 + r * 3) % 11) / 30 + 0.06
            hue = colors[(c + r * 2 + k) % len(colors)]
            k += 1
            accent = (c * 5 + r * 7) % 13 == 0
            s.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{L}" height="{T}" rx="3.2" '
                     f'transform="rotate(45 {x + L / 2:.1f} {y + T / 2:.1f})" fill="{hue if accent else "#ffffff"}" '
                     f'opacity="{0.85 if accent else round(op, 2)}"/>')
            s.append(f'<rect x="{x + 16:.1f}" y="{y + 16:.1f}" width="{L}" height="{T}" rx="3.2" '
                     f'transform="rotate(-45 {x + 16 + L / 2:.1f} {y + 16 + T / 2:.1f})" fill="#ffffff" '
                     f'opacity="{round(op * 0.7, 2)}"/>')
    return f'<svg class="cover-pattern" viewBox="0 0 470 460" xmlns="http://www.w3.org/2000/svg">{"".join(s)}</svg>'


ARROW = ('<span class="flow-arrow"><svg viewBox="0 0 24 10" width="22" height="9"><path d="M1 5h19M16 1.5 21 5l-5 3.5" '
         'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></span>')


def cover_html(md: MarkdownIt, title: str, meta, doc: dict, toc, n_figs: int, version: str, version_date: str) -> str:
    e = htmllib.escape
    name = re.sub(r"\s*Docs$", "", title, flags=re.I)
    flow = ARROW.join(f'<span class="flow-chip c{i % 4}">{e(f)}</span>' for i, f in enumerate(doc.get("flow", [])))
    items = "".join(f'<div class="cc-item"><div class="cc-k">{e(k)}</div><div class="cc-v">{md.renderInline(v)}</div></div>'
                    for k, v in meta)
    return f"""
<section class="cover">
  <div class="cover-glow"></div>
  {parquet_pattern()}
  <div class="cover-top">
    <div class="brandmark"><span class="bm-box">{e(doc.get("brand_badge", name[:2].lower()))}</span><span>{e(name)}</span></div>
    <div class="cover-tag">{e(doc.get("tag", "Dokumentasi Teknis"))}</div>
  </div>
  <div class="cover-main">
    <div class="eyebrow">{e(doc.get("eyebrow", ""))}</div>
    <h1 class="cover-title">{e(name)}<span>.</span></h1>
    <div class="cover-sub">{e(doc.get("subtitle", ""))}</div>
    <p class="cover-lede">{md.renderInline(doc.get("lede", ""))}</p>
    <div class="flow">{flow}</div>
  </div>
  <div class="cover-card">
    <div class="cc-head"><span>Identitas dokumen</span><span class="cc-ver">{e(version)}</span></div>
    <div class="cc-grid">{items}</div>
  </div>
  <div class="cover-foot"><span>{len(toc)} bab · {n_figs} diagram</span><span>{e(version_date)}</span></div>
</section>"""


def toc_html(toc, pages) -> str:
    def pg(i):
        return str(pages.get(i, "")) if pages else ""

    rows = []
    for c in toc:
        subs = ""
        if c["subs"]:
            subs = '<ul class="toc-subs">' + "".join(
                f'<li><a href="#{s["id"]}"><span class="toc-snum">{s["num"]}</span><span class="toc-st">{strip_tags(s["title"])}</span>'
                f'<span class="toc-dots"></span><span class="toc-spg">{pg(s["id"])}</span></a></li>' for s in c["subs"]) + "</ul>"
        rows.append(f'<li class="toc-ch"><a class="toc-row" href="#{c["id"]}"><span class="toc-num">{c["num"]}</span>'
                    f'<span class="toc-t">{c["title"]}</span><span class="toc-dots"></span><span class="toc-pg">{pg(c["id"])}</span></a>{subs}</li>')
    return (f'<section class="toc"><div class="toc-head"><div class="eyebrow dark">Isi dokumen</div>'
            f'<h2 class="toc-title">Daftar Isi</h2></div><ol class="toc-list">{"".join(rows)}</ol></section>')


# ---------------------------------------------------------------------------
# 5. assemble + print
# ---------------------------------------------------------------------------
def build(cfg: dict) -> Path:
    from playwright.sync_api import sync_playwright

    t0 = time.time()
    src = normalise(Path(cfg["input"]).read_text(encoding="utf-8"))
    title, meta, body = split_front(src)
    doc = cfg["document"]

    # headings by section number, used as default figure captions
    headings = {}
    for l in body.split("\n"):
        m = re.match(r"^#{2,4}\s+(\d+(?:\.\d+)*)\.?\s+(.*)$", l)
        if m:
            headings[m.group(1)] = htmllib.escape(m.group(2).replace("`", ""))
    state = {"fig": 0, "headings": headings}

    md = make_markdown(cfg, state)
    html, toc = postprocess(md.render(body), cfg)

    meta_map = dict(meta)
    vraw = meta_map.get(doc.get("version_field", "Versi terakhir"), "")
    version = re.sub(r"\s*\(.*\)", "", vraw)
    version_date = (re.search(r"\((.*)\)", vraw) or [None, ""])[1]
    name = re.sub(r"\s*Docs$", "", title, flags=re.I)

    css = (HERE / "theme.css").read_text(encoding="utf-8")
    css = (css.replace("__FONTS__", FONTS_DIR.as_uri())
              .replace("__RUNNING_LEFT__", f"{name.upper()}  ·  {doc.get('running_label', 'DOKUMENTASI TEKNIS')}")
              .replace("__RUNNING_RIGHT__", version + (f"  ·  {version_date}" if version_date else ""))
              .replace("__FOOT_LEFT__", title))
    cover = cover_html(md, title, meta, doc, toc, state["fig"], version, version_date)

    def page(pages):
        body_html = re.sub(r'<span class="mk">[^<]*</span>', "", html) if pages else html
        return (f'<!DOCTYPE html><html lang="id"><head><meta charset="utf-8"><title>{htmllib.escape(title)}</title>'
                f"<style>{css}</style></head><body>{cover}{toc_html(toc, pages)}<main>{body_html}</main></body></html>")

    build_dir = Path(cfg["output"]).parent / ".docgen-build"
    build_dir.mkdir(parents=True, exist_ok=True)
    out = Path(cfg["output"])

    launch = {}
    if os.environ.get("DOCGEN_CHROMIUM"):
        launch["executable_path"] = os.environ["DOCGEN_CHROMIUM"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**launch)

        def print_pdf(markup: str) -> bytes:
            f = build_dir / "doc.html"
            f.write_text(markup, encoding="utf-8")
            p = browser.new_page()
            p.goto(f.as_uri(), wait_until="load")
            p.evaluate("document.fonts.ready")
            data = p.pdf(format="A4", print_background=True, prefer_css_page_size=True, outline=True, tagged=True)
            p.close()
            return data

        # pass 1: find the page of every heading via the hidden @@id@@ markers
        first = print_pdf(page(None))
        pages: dict[str, int] = {}
        for i, pg in enumerate(PdfReader(io.BytesIO(first)).pages, start=1):
            for m in re.finditer(r"@@([^@\s]+)@@", pg.extract_text() or ""):
                pages.setdefault(m.group(1), i)
        # pass 2: same layout, real numbers in the table of contents
        final = print_pdf(page(pages))
        browser.close()

    out.write_bytes(final)
    n_pages = len(PdfReader(io.BytesIO(final)).pages)
    n_heads = sum(1 + len(c["subs"]) for c in toc)
    print(f"PDF written: {out} ({n_pages} pages, {state['fig']} diagrams, "
          f"{len(pages)}/{n_heads} headings located, {time.time() - t0:.1f}s)")
    if len(pages) < n_heads:
        print("  ! some table-of-contents entries have no page number", file=sys.stderr)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="docgen", description="Markdown -> styled PDF")
    ap.add_argument("--config", default="techdoc.toml", help="TOML config (paths inside are relative to it)")
    ap.add_argument("--watch", action="store_true", help="rebuild whenever the markdown or config changes")
    ap.add_argument("--interval", type=float, default=2.0, help="watch polling interval in seconds")
    args = ap.parse_args(argv)
    cfg_path = Path(args.config).resolve()

    if not args.watch:
        build(load_config(cfg_path))
        return 0

    def stamp():
        cfg = load_config(cfg_path)
        return cfg, (cfg_path.stat().st_mtime, Path(cfg["input"]).stat().st_mtime)

    last = None
    print(f"watching {cfg_path.name} and its markdown (Ctrl+C to stop)")
    while True:
        try:
            cfg, cur = stamp()
            if cur != last:
                last = cur
                build(cfg)
        except KeyboardInterrupt:
            return 0
        except Exception as exc:  # keep watching after a bad edit
            print(f"build failed: {exc}", file=sys.stderr)
            last = cur if "cur" in locals() else None
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
