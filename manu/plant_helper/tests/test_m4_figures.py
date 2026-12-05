"""M4 done when: every figure has a stored dark variant, no detected photograph was inverted, E-204 table renders banded as in the reference."""
import io, json, numpy as np, pymupdf, pytest
from pathlib import Path
from PIL import Image
from plant_helper import figures as fg
from plant_helper.db import DB, uj

def test_every_figure_has_stored_dark_variant(db):
    rows = db.q("SELECT * FROM figure")
    assert rows
    for f in rows:
        assert f["asset_svg"] or f["content"] or (f["asset_png"] and Path(f["asset_png"]).exists()), f["id"]
        if f["asset_png"]:
            a = np.asarray(Image.open(f["asset_png"]).convert("L"), dtype=float)
            assert a.mean() < 110, "stored variant is not dark"        # the white page never ships

def test_alarm_table_banded_row_anchors(db):
    f = db.one("SELECT * FROM figure WHERE kind='mixed' AND doc_id='MAN-CNC-002'")
    anchors = {a["label"]: a["bbox"] for a in uj(f["anchors"])}
    assert {"E-204", "E-130", "E-131", "E-132"} <= set(anchors)           # range row anchors every code in it
    bb = uj(f["bbox"]); assert bb[1] <= anchors["E-204"][1] and anchors["E-204"][3] <= bb[3]
    # the E-204 row sits where the page text says it does
    page = pymupdf.open(db.one("SELECT path FROM document WHERE doc_id='MAN-CNC-002'")["path"])[f["page"] - 1]
    hit = page.search_for("E-204")[0]
    assert anchors["E-204"][1] - 2 <= hit.y0 <= anchors["E-204"][3] + 2

def test_other_tables_are_text_not_raster(db):
    t = db.q("SELECT * FROM figure WHERE kind='text'")
    assert len(t) >= 20 and all(f["asset_png"] is None and f["content"] for f in t)

def test_caution_keeps_its_colour(db):
    f = db.one("SELECT * FROM figure WHERE kind='colour_semantic' AND doc_id='MAN-CNC-004'")
    im = np.asarray(Image.open(f["asset_png"]).convert("RGB"), dtype=float)
    bgpx = im[5:20, 5:60].reshape(-1, 3).mean(0)               # box fill: warm hue survives (R > B)
    assert bgpx[0] > bgpx[2] + 5

# ---- synthetic page with every region type ----
@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    d = tmp_path_factory.mktemp("synth")
    rng = np.random.default_rng(1)
    base = np.linspace(40, 200, 200)[None, :].repeat(120, 0)
    img = np.stack([base, base * 0.8, base * 0.5], -1) + rng.normal(0, 10, (120, 200, 3))
    Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(d / "photo.png")
    doc = pymupdf.open(); pg = doc.new_page()
    pg.insert_text((60, 60), "MAN-TEST-001 | Test", fontsize=10)
    pg.insert_image(pymupdf.Rect(60, 100, 260, 220), filename=str(d / "photo.png"))
    pg.insert_text((60, 240), "Figure 1: Chiller flow switch assembly", fontsize=9)
    for i in range(6):                                              # line art: a few linked shapes
        pg.draw_circle((340 + i * 18, 160), 12, color=(0, 0, 0), width=1.2)
    pg.draw_line((330, 160), (450, 160), color=(0, 0, 0), width=1.2)
    pg.draw_rect(pymupdf.Rect(60, 300, 400, 340), color=(0.8, 0, 0), fill=(1, 0.85, 0.8))
    pg.insert_text((70, 325), "DANGER: stored energy", fontsize=11, color=(0.5, 0, 0))
    doc.save(d / "synth.pdf"); return d / "synth.pdf", d

def test_routing_by_region_kind(synth):
    pdf, d = synth
    regs = {r["kind"] for r in fg.detect_regions(pymupdf.open(pdf)[0])}
    assert {"photo", "lineart", "colour_semantic"} <= regs

def test_photo_never_inverted(synth):
    pdf, d = synth; db = DB(); fg.process_pdf(db, pdf, "MAN-TEST-001", d / "out")
    f = db.one("SELECT * FROM figure WHERE kind='photo'")
    orig = np.asarray(Image.open(d / "photo.png").convert("L").resize((200, 120)), dtype=float).ravel()
    out = np.asarray(Image.open(f["asset_png"]).convert("L").resize((200, 120)), dtype=float).ravel()
    assert np.corrcoef(orig, out)[0, 1] > 0.9        # inversion would give a strongly negative correlation
    assert out.mean() < orig.mean()                  # dimmed, not punched bright

def test_lineart_becomes_sage_svg(synth):
    pdf, d = synth; db = DB(); fg.process_pdf(db, pdf, "MAN-TEST-001", d / "out2")
    f = db.one("SELECT * FROM figure WHERE kind='lineart'")
    assert f["asset_svg"].lstrip().startswith("<svg") and fg.SAGE_HEX in f["asset_svg"] and "rgb(0,0,0)" not in f["asset_svg"].lower()

def test_red_danger_stays_red_oklab():
    im = Image.new("RGB", (40, 40), (255, 217, 204)); 
    out = np.asarray(fg.invert_luminance_oklab(im), dtype=float)[0, 0]
    assert out.sum() < 3 * 128 and out[0] > out[2]   # dark now, but hue is still warm/red, not cyan
    white = np.asarray(fg.invert_luminance_oklab(Image.new("RGB", (4, 4), (255, 255, 255))), dtype=float)[0, 0]
    assert white.max() < 70                           # paper goes to ground

def test_caption_and_binding_need_both_signals(synth):
    pdf, d = synth; db = DB(); fg.process_pdf(db, pdf, "MAN-TEST-001", d / "out3")
    ph = db.one("SELECT * FROM figure WHERE kind='photo'"); assert "flow switch" in ph["caption"]
    def proc(text, y):
        st = [dict(n=1, instruction=text, source=dict(page=1, bbox=[60, y, 500, y + 12]), speak_as="", safety=False, on_fail=None),
              dict(n=2, instruction="Do something else entirely here.", source=dict(page=1, bbox=[60, 700, 500, 712]), speak_as="", safety=False, on_fail=None)]
        db.x("DELETE FROM procedure"); db.x("INSERT INTO procedure(id,doc_id,steps) VALUES('p','MAN-TEST-001',?)", json.dumps(st))
    proc("Inspect the chiller flow switch assembly for blockage.", 250)
    assert fg.bind_steps(db) == 1 and uj(db.one("SELECT steps FROM procedure")["steps"])[0]["figure_id"] == ph["id"]
    proc("Inspect the chiller flow switch assembly for blockage.", 600)           # caption matches, proximity does not
    assert fg.bind_steps(db) == 0
    proc("Tighten the bolts to the correct torque value.", 250)                     # proximity ok, model check disagrees
    assert fg.bind_steps(db) == 0

def test_console_override_rerenders(synth):
    pdf, d = synth; db = DB(); db.x("INSERT INTO document(doc_id,version,path) VALUES('MAN-TEST-001','1',?)", str(pdf))
    fg.process_pdf(db, pdf, "MAN-TEST-001", d / "out4")
    f = db.one("SELECT * FROM figure WHERE kind='lineart'")
    fg.reclassify(db, f["id"], "photo", str(pdf), d / "out4")
    g = db.one("SELECT * FROM figure WHERE id=?", f["id"])
    assert g["kind"] == "photo" and g["overridden"] == 1 and g["asset_svg"] is None and Path(g["asset_png"]).exists() and g["region_kind_auto"] == "lineart"
