"""Figure pipeline: classify page regions, route each to its render path, pre-render at ingest.

Nothing here runs at request time. Inversion is the *fallback*, never applied to a detected photo.
"""
import re, uuid, io, colorsys
from pathlib import Path
import numpy as np
import pymupdf
from PIL import Image, ImageFilter, ImageDraw
from .db import DB, j, uj

BG = np.array([0.043, 0.059, 0.047]); SAGE = np.array([0.84, 0.98, 0.74])
SAGE_HEX = "#d6fabc"
SCALE = 4

# ---------------- colour maths ----------------
def _lin(c): return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
def _gam(c): c = np.clip(c, 0, 1); return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)
M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566], [0.0883024619, 0.2817188376, 0.6299787005]])
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099], [0.0259040371, 0.7827717662, -0.8086757660]])

def to_oklab(rgb):
    lms = np.cbrt(_lin(rgb) @ M1.T); return lms @ M2.T
def from_oklab(lab):
    lms = (lab @ np.linalg.inv(M2).T) ** 3; return _gam(lms @ np.linalg.inv(M1).T)

def invert_luminance_oklab(img: Image.Image) -> Image.Image:
    """Invert L only; leave a/b (hue and chroma) alone. A red warning stays red."""
    a = np.asarray(img.convert("RGB"), dtype=np.float64) / 255
    lab = to_oklab(a)
    lab[..., 0] = 0.17 + 0.78 * (1 - np.clip(lab[..., 0], 0, 1))
    return Image.fromarray((from_oklab(lab) * 255 + 0.5).astype(np.uint8))

def sage_invert(img: Image.Image) -> Image.Image:
    """Fallback for unclassifiable regions: inverted luminance mapped onto the sage ramp."""
    y = np.asarray(img.convert("L"), dtype=np.float64) / 255
    t = (1 - y)[..., None]
    return Image.fromarray(((BG + (SAGE - BG) * t) * 255 + 0.5).astype(np.uint8))

def dim_photo(img: Image.Image) -> Image.Image:
    """Never invert. Dim, desaturate slightly, add a sage rim."""
    im = img.convert("RGB")
    g = np.asarray(im.convert("L"), dtype=np.float64)[..., None]
    a = np.asarray(im, dtype=np.float64)
    a = (a * 0.78 + g * 0.22) * 0.68            # desaturate 22%, dim 32%
    out = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(out); w, h = out.size
    for i, op in enumerate((1.0, 0.55, 0.25)):
        c = tuple(int(v * 255 * op + BG[k] * 255 * (1 - op)) for k, v in enumerate(SAGE))
        d.rectangle([i, i, w - 1 - i, h - 1 - i], outline=c)
    return out

# ---------------- region detection ----------------
def _warn_colour(c):
    if not c: return False
    r, g, b = c; h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return s > 0.45 and v > 0.5 and (h < 0.14 or h > 0.93)     # red, orange, amber, yellow

def _inside(a, b, pad=2):
    return a[0] >= b[0] - pad and a[1] >= b[1] - pad and a[2] <= b[2] + pad and a[3] <= b[3] + pad

def _union(rs):
    return (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))

def _near(a, b, g=10):
    return not (a[2] + g < b[0] or b[2] + g < a[0] or a[3] + g < b[1] or b[3] + g < a[1])

def detect_regions(page):
    """Cluster vector drawing operators and embedded images into regions; returns [dict(kind,bbox,...)]."""
    regs = []
    tables = page.find_tables().tables
    tb = [tuple(t.bbox) for t in tables]
    for t in tables:
        head = [(c or "").strip().lower() for c in (t.extract()[0] if t.extract() else [])]
        meaningful = head[:1] == ["code"] and any("first response" in h for h in head)   # layout carries meaning
        regs.append(dict(kind="mixed" if meaningful else "text", bbox=tuple(t.bbox), table=t))
    for info in page.get_image_info():
        regs.append(dict(kind="photo", bbox=tuple(info["bbox"])))
    cl = []
    for d in page.get_drawings():
        r = tuple(d["rect"])
        if any(_inside(r, t) for t in tb): continue                     # table cells and rules
        if (r[3] - r[1]) < 2.5 and (r[2] - r[0]) > 300: continue         # page-width rules
        if r[1] > 790 or r[3] < 40 and (r[2] - r[0]) > 300: continue     # header/footer furniture
        cl.append(dict(r=r, warn=_warn_colour(d.get("fill")) or _warn_colour(d.get("color"))))
    groups = []
    for c in cl:
        hit = [g for g in groups if _near(g["r"], c["r"])]
        if not hit: groups.append(dict(r=c["r"], warn=c["warn"], n=1)); continue
        g = hit[0]; g["r"] = _union([g["r"], c["r"]]); g["warn"] |= c["warn"]; g["n"] += 1
        for h in hit[1:]:
            g["r"] = _union([g["r"], h["r"]]); g["warn"] |= h["warn"]; g["n"] += h["n"]; groups.remove(h)
    for g in groups:
        if (g["r"][2] - g["r"][0]) < 12 or (g["r"][3] - g["r"][1]) < 12: continue
        if g["warn"]: regs.append(dict(kind="colour_semantic", bbox=g["r"]))
        elif g["n"] >= 3: regs.append(dict(kind="lineart", bbox=g["r"]))
        else: regs.append(dict(kind="unclassified", bbox=g["r"]))
    return regs

def caption_for(page, bbox):
    best = None
    for b in page.get_text("blocks"):
        t = b[4].strip().replace("\n", " ")
        if re.match(r"(Figure|Fig\.?)\s*\d+", t, re.I) and abs(b[1] - bbox[3]) < 40 or re.match(r"(Figure|Fig\.?)\s*\d+", t, re.I) and abs(bbox[1] - b[3]) < 40:
            best = t
    return best

# ---------------- rendering ----------------
def render_png(page, bbox, scale=SCALE):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=pymupdf.Rect(*bbox), alpha=False)
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")

def render_svg_sage(page, bbox):
    old = page.cropbox
    try:
        page.set_cropbox(pymupdf.Rect(*bbox) & page.mediabox)
        svg = page.get_svg_image(text_as_path=True)
    finally:
        page.set_cropbox(old)
    svg = re.sub(r'stroke="[^"]+"', f'stroke="{SAGE_HEX}"', svg)
    svg = re.sub(r'fill="(?!none)[^"]+"', f'fill="{SAGE_HEX}"', svg)
    return svg

def table_anchors(table):
    anchors = []
    for r, row in zip(table.rows, table.extract()):
        if not row or not row[0]: continue
        cell = re.sub(r"\s+", " ", row[0])
        codes = re.findall(r"E-(\d{3})", cell)
        if " to " in cell and len(codes) == 2: codes = [f"{n:03d}" for n in range(int(codes[0]), int(codes[1]) + 1)]
        for c in codes: anchors.append(dict(label=f"E-{c}", bbox=[round(v, 1) for v in r.bbox]))
    return anchors

def _save(img, out_dir, fid):
    if out_dir is None: return None
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{fid}.png"; img.save(p); return str(p)

def process_page(db, doc_id, page, pn, out_dir, version=None):
    n = 0
    for reg in detect_regions(page):
        kind, bb = reg["kind"], reg["bbox"]
        fid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}/{version}/{pn}/{[round(v) for v in bb]}"))
        cap = caption_for(page, bb)
        svg = png = content = None; anchors = []
        if kind == "text":
            content = reg["table"].extract()                              # re-render as app typography, no raster
        elif kind == "lineart":
            svg = render_svg_sage(page, bb)
        elif kind == "photo":
            png = _save(dim_photo(render_png(page, bb)), out_dir, fid)
        elif kind == "colour_semantic":
            png = _save(invert_luminance_oklab(render_png(page, bb)), out_dir, fid)
        elif kind == "mixed":
            png = _save(sage_invert(render_png(page, bb)), out_dir, fid)
            anchors = table_anchors(reg["table"])
        else:                                                              # unclassified: documented fallback
            png = _save(sage_invert(render_png(page, bb)), out_dir, fid)
        db.x("INSERT OR REPLACE INTO figure(id,doc_id,page,bbox,kind,caption,asset_svg,asset_png,anchors,content,region_kind_auto,doc_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
             fid, doc_id, pn, j([round(v, 1) for v in bb]), kind, cap, svg, png, j(anchors), j(content) if content else None, kind, version)
        n += 1
    return n

def process_doc(db: DB, doc, out_dir=None):
    d = pymupdf.open(doc.path); n = 0
    for pn, pg in enumerate(d, 1): n += process_page(db, doc.doc_id, pg, pn, out_dir, doc.version)
    return n

def process_pdf(db: DB, path, doc_id, out_dir=None):
    d = pymupdf.open(path); n = 0
    for pn, pg in enumerate(d, 1): n += process_page(db, doc_id, pg, pn, out_dir)
    return n

# ---------------- binding figures to steps ----------------
def _words(s): return {w for w in re.findall(r"[a-z]{4,}", s.lower())}

def default_model_check(step_text, caption):
    """Stand-in for the explicit model check ('which step, if any, does this figure illustrate?')."""
    return len(_words(step_text) & _words(caption or "")) >= 2

def bind_steps(db: DB, model_check=default_model_check):
    """Bind only where caption proximity AND the model check agree. Disagreement binds nothing."""
    bound = 0
    for p in db.q("SELECT id, doc_id, doc_version, steps FROM procedure"):
        steps = uj(p["steps"]); changed = False
        for s in steps:
            pg = s["source"]["page"]
            for f in db.q("SELECT * FROM figure WHERE doc_id=? AND page=? AND caption IS NOT NULL AND kind IN ('photo','lineart','colour_semantic','mixed') AND (doc_version IS ? OR ? IS NULL)", p["doc_id"], pg, p.get("doc_version"), p.get("doc_version")):
                fb = uj(f["bbox"]); sb = s["source"]["bbox"]
                near = abs(fb[1] - sb[3]) < 160 or abs(sb[1] - fb[3]) < 160            # signal 1: caption proximity
                asked = model_check(s["instruction"], f["caption"])                     # signal 2: explicit check
                if near and asked and not s.get("figure_id"):
                    s["figure_id"] = f["id"]; changed = True; bound += 1
        if changed: db.x("UPDATE procedure SET steps=? WHERE id=?", j(steps), p["id"])
    return bound

def reclassify(db: DB, fig_id, kind, doc_path, out_dir=None):
    """Console override: supervisor says 'this is a photo, not line art'. Re-render from the source page."""
    f = db.one("SELECT * FROM figure WHERE id=?", fig_id)
    d = pymupdf.open(doc_path); page = d[f["page"] - 1]; bb = uj(f["bbox"])
    svg = png = None
    if kind == "photo": png = _save(dim_photo(render_png(page, bb)), out_dir, fig_id)
    elif kind == "lineart": svg = render_svg_sage(page, bb)
    elif kind == "colour_semantic": png = _save(invert_luminance_oklab(render_png(page, bb)), out_dir, fig_id)
    else: png = _save(sage_invert(render_png(page, bb)), out_dir, fig_id)
    db.x("UPDATE figure SET kind=?, asset_svg=?, asset_png=?, overridden=1 WHERE id=?", kind, svg, png, fig_id)
