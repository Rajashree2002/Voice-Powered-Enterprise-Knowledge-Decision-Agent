"""Read PDFs into positioned lines, headings, tables. Everything keeps (page, bbox)."""
import re, warnings
from dataclasses import dataclass, field
from pathlib import Path
warnings.filterwarnings("ignore")
import pymupdf

SAMPLE_RE = re.compile(r"SAMPLE / SYNTHETIC DATA[^|\n]*")

@dataclass
class Line:
    page: int; bbox: tuple; text: str; bold: bool; size: float; x0: float

@dataclass
class Doc:
    doc_id: str; version: str; title: str; path: str; pages: int
    sample_marking: str | None
    lines: list = field(default_factory=list)
    tables: list = field(default_factory=list)   # (page, bbox, rows)

def load(path) -> Doc:
    path = str(path)
    d = pymupdf.open(path)
    lines = []
    for pn, pg in enumerate(d, 1):
        for b in pg.get_text("dict")["blocks"]:
            if b["type"] != 0: continue
            for l in b["lines"]:
                t = "".join(s["text"] for s in l["spans"]).strip()
                if not t: continue
                s0 = l["spans"][0]
                lines.append(Line(pn, tuple(round(v, 1) for v in l["bbox"]), t,
                                  "Bold" in s0["font"], s0["size"], l["bbox"][0]))
    full = "\n".join(l.text for l in lines)
    m = re.search(r"Document ID:\s*([A-Z]+-[A-Z]+-\d+)\s*\|\s*Version:\s*([\d.]+)", full)
    if m: doc_id, ver = m.group(1), m.group(2)
    else:
        m2 = re.search(r"([A-Z]{2,4}-[A-Z]{2,4}-\d{3})", Path(path).name)
        doc_id, ver = (m2.group(1) if m2 else Path(path).stem), "1.0"
    title = ""
    first = next((l for l in lines if "|" in l.text and l.page == 1), None)
    if first:
        parts = [p.strip() for p in first.text.split("|")]
        title = parts[1] if len(parts) > 1 else ""
    sm = SAMPLE_RE.search(full)
    doc = Doc(doc_id, ver, title, path, d.page_count, sm.group(0).strip() if sm else None, lines)
    for pn, pg in enumerate(d, 1):
        for t in pg.find_tables().tables:
            doc.tables.append((pn, tuple(round(v, 1) for v in t.bbox), t.extract()))
    # drop running header/footer lines from body
    doc.lines = [l for l in doc.lines if not (l.size <= 8.1 and (l.text.startswith(doc_id + " |") or re.fullmatch(r"Page \d+", l.text)))]
    return doc

@dataclass
class Section:
    ref: str; title: str; page: int; bbox: tuple; lines: list

HEAD = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+(\S.*)$")
ANNEX = re.compile(r"^(\d+)\.\s+(Annex [A-Z]:.*)$")

def sections(doc: Doc):
    """Split on bold >=10 pt headings. Returns Section list in reading order."""
    out, cur = [], None
    for l in doc.lines:
        if l.bold and l.size >= 10.4 and HEAD.match(l.text):
            ref, title = HEAD.match(l.text).groups()
            cur = Section(ref, title, l.page, l.bbox, [])
            out.append(cur)
        elif cur is not None:
            cur.lines.append(l)
    return out
