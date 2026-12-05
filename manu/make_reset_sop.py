"""Builds manuals_extra/SOP-MNT-030 (controller reset, with pictures) in the same layout as the other manuals, so the normal ingest
turns it into a step-by-step procedure with a picture per step.   python make_reset_sop.py"""
import io, pathlib, textwrap
import pymupdf
from PIL import Image, ImageDraw, ImageFont

OUT = pathlib.Path(__file__).with_name("manuals_extra"); OUT.mkdir(exist_ok=True)
DOC_ID, VER = "SOP-MNT-030", "1.0"
TITLE = "SOP: Controller Reset and Restart (VMC-650 / CNC 2)"
F = lambda s, b=True: ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf" if b else r"C:\Windows\Fonts\arial.ttf", s)
W, H = 990, 360
BG, PANEL, INK, RED, GREEN, AMBER, BLUE = "#E9ECEF", "#9AA3AB", "#1D2329", "#D62828", "#2E9E4F", "#F2A900", "#2F6DB5"

def canvas():
    im = Image.new("RGB", (W, H), BG); return im, ImageDraw.Draw(im)
def label(d, xy, text, size=26, fill=INK, bold=True, anchor="mm"): d.text(xy, text, font=F(size, bold), fill=fill, anchor=anchor)
def ring(d, c, r, col=RED, w=8): d.ellipse([c[0]-r, c[1]-r, c[0]+r, c[1]+r], outline=col, width=w)
def arrow(d, a, b, col=RED, w=8):
    d.line([a, b], fill=col, width=w); import math
    ang = math.atan2(b[1]-a[1], b[0]-a[0])
    for s in (+0.5, -0.5): d.line([b, (b[0]-34*math.cos(ang+s), b[1]-34*math.sin(ang+s))], fill=col, width=w)

def fig_estop():
    im, d = canvas(); d.rounded_rectangle([60, 40, 930, 320], 24, fill=PANEL, outline=INK, width=5)
    d.rectangle([110, 80, 520, 200], fill="#14202B", outline=INK, width=4); label(d, (315, 125), "E-401  CONTROLLER", 30, "#FF6B6B"); label(d, (315, 168), "COMMUNICATION FAULT", 24, "#FF6B6B")
    for i, t in enumerate(("CYCLE START", "FEED HOLD", "RESET")):
        x = 150 + i*125; d.rounded_rectangle([x-50, 235, x+50, 290], 10, fill=("#3C8D5A", "#C9A227", "#3A6EA5")[i], outline=INK, width=3); label(d, (x, 262), t, 15, "white")
    d.ellipse([640, 90, 840, 290], fill="#7B1E1E", outline=INK, width=5); d.ellipse([665, 115, 815, 265], fill=RED, outline="#5A0E0E", width=4); label(d, (740, 190), "E-STOP", 34, "white")
    ring(d, (740, 190), 118); arrow(d, (900, 60), (835, 125)); return im

def fig_isolator():
    im, d = canvas(); d.rectangle([60, 30, 930, 330], fill="#C7CCD1", outline=INK, width=5); label(d, (495, 62), "ELECTRICAL CABINET - FRONT", 24)
    d.ellipse([360, 100, 630, 310], fill="#2B2F33", outline=INK, width=5); d.ellipse([400, 140, 590, 270], fill=AMBER, outline=INK, width=4)
    d.rectangle([477, 100, 513, 205], fill=INK); label(d, (495, 232), "MAIN POWER", 17, INK)
    label(d, (250, 205), "ON", 40, GREEN); label(d, (740, 205), "OFF", 46, RED); arrow(d, (610, 205), (690, 205), RED, 9); ring(d, (495, 205), 150, RED, 7); return im

def fig_boot():
    im, d = canvas(); d.rounded_rectangle([160, 30, 830, 330], 20, fill="#14202B", outline=INK, width=6)
    label(d, (495, 85), "CNC 2   BOOTING", 34, "#9ED6A8"); d.rectangle([260, 130, 730, 168], outline="#9ED6A8", width=3); d.rectangle([264, 134, 600, 164], fill="#9ED6A8")
    label(d, (495, 205), "Loading axis drives ... OK", 22, "#9ED6A8", False); label(d, (495, 245), "Loading spindle ... OK", 22, "#9ED6A8", False)
    d.rounded_rectangle([340, 268, 650, 314], 8, fill=GREEN); label(d, (495, 291), "READY", 32, "white"); arrow(d, (900, 291), (665, 291), GREEN, 8); return im

def fig_release():
    im, d = canvas(); d.rounded_rectangle([60, 40, 930, 320], 24, fill=PANEL, outline=INK, width=5)
    d.ellipse([110, 90, 310, 290], fill="#7B1E1E", outline=INK, width=5); d.ellipse([135, 115, 285, 265], fill=RED, outline="#5A0E0E", width=4); label(d, (210, 190), "E-STOP", 30, "white")
    ring(d, (210, 190), 118, BLUE); label(d, (210, 60), "TWIST CLOCKWISE TO RELEASE", 18, INK)
    d.arc([160, 140, 260, 240], 200, 330, fill=BLUE, width=8); arrow(d, (250, 150), (262, 175), BLUE, 7)
    d.rounded_rectangle([520, 120, 780, 250], 18, fill=GREEN, outline=INK, width=5); label(d, (650, 185), "RESET", 44, "white"); ring(d, (650, 185), 150, GREEN, 7)
    arrow(d, (880, 80), (790, 140), GREEN, 8); label(d, (840, 290), "then press", 22, INK, False); return im

def fig_home():
    im, d = canvas(); d.rounded_rectangle([110, 25, 880, 335], 20, fill="#14202B", outline=INK, width=6)
    label(d, (495, 70), "REFERENCE RETURN", 32, "#9ED6A8")
    for i, (ax, st) in enumerate((("X", "HOME"), ("Y", "HOME"), ("Z", "HOME"))):
        y = 125 + i*58; label(d, (260, y), f"{ax} axis", 30, "white", True, "lm"); d.rounded_rectangle([560, y-22, 800, y+22], 8, fill=GREEN); label(d, (680, y), st, 26, "white")
    label(d, (495, 310), "all three axes at HOME - ready to run", 22, "#9ED6A8", False); ring(d, (680, 183), 150, GREEN, 6); return im


def fig_note():
    im, d = canvas(); d.rounded_rectangle([60, 30, 520, 330], 20, fill="#14202B", outline=INK, width=6)
    label(d, (290, 85), "ALARM  E-401", 38, "#FF6B6B"); label(d, (290, 140), "CONTROLLER", 26, "#FF6B6B", False); label(d, (290, 178), "COMMUNICATION FAULT", 26, "#FF6B6B", False)
    label(d, (290, 255), "do not clear yet", 22, "#9ED6A8", False)
    d.rectangle([620, 50, 900, 310], fill="white", outline=INK, width=4); label(d, (760, 80), "SHIFT SHEET", 24, INK)
    for i, t in enumerate(("Time  ____", "Alarm  E-401", "Message  noted", "Name  ____")): label(d, (645, 130 + i*45), t, 21, INK, False, "lm")
    arrow(d, (540, 180), (610, 180), BLUE, 8); return im

def fig_timer():
    im, d = canvas(); d.ellipse([340, 20, 650, 330], fill="#14202B", outline=INK, width=8); d.arc([350, 30, 640, 320], -90, 200, fill=AMBER, width=16)
    label(d, (495, 160), "60", 90, "white"); label(d, (495, 235), "SECONDS", 28, AMBER); label(d, (170, 175), "power OFF", 34, RED); label(d, (820, 175), "wait", 40, INK); return im

def fig_on():
    im, d = canvas(); d.rectangle([60, 30, 930, 330], fill="#C7CCD1", outline=INK, width=5); label(d, (495, 62), "ELECTRICAL CABINET - FRONT", 24)
    d.ellipse([360, 100, 630, 310], fill="#2B2F33", outline=INK, width=5); d.ellipse([400, 140, 590, 270], fill=AMBER, outline=INK, width=4)
    d.rectangle([477, 100, 513, 205], fill=INK); label(d, (495, 232), "MAIN POWER", 17, INK)
    label(d, (250, 205), "ON", 46, GREEN); label(d, (740, 205), "OFF", 40, "#8A8F94"); arrow(d, (385, 205), (310, 205), GREEN, 9); ring(d, (495, 205), 150, GREEN, 7); return im

def fig_wo():
    im, d = canvas(); d.rounded_rectangle([160, 25, 830, 335], 20, fill="white", outline=INK, width=6)
    label(d, (495, 75), "WORK ORDER", 36, INK); d.line([(200, 105), (790, 105)], fill=INK, width=3)
    for i, (k, v) in enumerate((("Machine", "CNC 2 (VMC-650)"), ("Fault", "E-401 after two resets"), ("Priority", "HIGH"), ("Tell", "shift supervisor"))):
        label(d, (210, 145 + i*45), k, 24, "#555", False, "lm"); label(d, (420, 145 + i*45), v, 26, RED if k == "Priority" else INK, True, "lm")
    return im

STEPS = [
 ("Press the red EMERGENCY STOP button on the operator panel and wait until the spindle has stopped turning completely.",
  fig_estop, "Figure 1 (Step 1): Operator panel with the red emergency stop button circled."),
 ("Read the alarm code and message on the controller display and write them on the shift sheet. Do not clear the message yet.",
  fig_note, "Figure 2 (Step 2): The E-401 alarm on the controller display, and the shift sheet to write it on."),
 ("Turn the main power switch on the front of the electrical cabinet to OFF, and check that the controller display goes dark.",
  fig_isolator, "Figure 3 (Step 3): Main power switch on the electrical cabinet turned to the OFF position."),
 ("Wait 60 seconds with the power OFF. Do not shorten this wait, because the controller needs the full time to clear its memory.",
  fig_timer, "Figure 4 (Step 4): Sixty second wait with the power switched off."),
 ("Turn the main power switch back to ON.",
  fig_on, "Figure 5 (Step 5): Main power switch turned back to the ON position."),
 ("Wait for the controller to finish booting, about 90 seconds, until the display shows READY. Do not press any key while it boots.",
  fig_boot, "Figure 6 (Step 6): Controller display during booting, then showing READY."),
 ("Release the emergency stop by twisting it clockwise until it pops out, then press the green RESET key on the operator panel.",
  fig_release, "Figure 7 (Step 7): Emergency stop released by twisting clockwise, then the green RESET key pressed."),
 ("Home all axes: press REF RETURN, then CYCLE START, and wait until the X, Y and Z axes all show HOME.",
  fig_home, "Figure 8 (Step 8): Reference return screen with the X, Y and Z axes all showing HOME."),
 ("If E-401 comes back after two resets, do not try a third time. Raise a work order, priority High, and tell the shift supervisor.",
  fig_wo, "Figure 9 (Step 9): Work order for E-401, priority High, to the shift supervisor."),
]

doc = pymupdf.open(); state = {}
def new_page():
    pg = doc.new_page(); n = doc.page_count
    pg.insert_text((51, 812), f"{DOC_ID} | {TITLE}", fontname="helv", fontsize=7.5, color=(.33, .33, .33))
    pg.insert_text((500, 826), f"Page {n}", fontname="helv", fontsize=7.5, color=(.33, .33, .33))
    state.update(pg=pg, y=60); return pg
def need(h):
    if state["y"] + h > 780: new_page()
def text(x, s, size=10, bold=False, gap=13, color=0):
    pg = state["pg"]; pg.insert_text((x, state["y"]), s, fontname="hebo" if bold else "helv", fontsize=size, color=color); state["y"] += gap
def para(s, x=57, width=92):
    s = s.replace("SOP-EHS-007", "SOP2011EHS2011007") if False else s
    for ln in textwrap.wrap(s, width, break_on_hyphens=False): need(14); text(x, ln)

new_page(); state["y"] = 66
text(57, TITLE, 16, True, 24)
text(57, f"Document ID: {DOC_ID} | Version: {VER} | Effective: 01-Dec-2026", 9, False, 20, (.2, .2, .2))
text(57, "Department: Maintenance | Owner: Maintenance Manager | Plant: Sriperumbudur Machining Plant", 9, False, 24, (.2, .2, .2))
text(57, "SAMPLE / SYNTHETIC DATA for demo use", 9, False, 24, (.4, .4, .4))
text(57, "1. Purpose", 12.5, True, 20)
para("How an operator resets and restarts the controller of the VMC-650 (CNC 2) after alarm E-401 (controller communication fault), "
     "or after the controller freezes. It follows the picture steps below. It does not replace MAN-CNC-002.")
state["y"] += 10; text(57, "2. When to Use", 12.5, True, 20)
para("Use this procedure only for E-401 or a frozen controller display. For spindle alarms E-204 to E-210 follow SOP-MNT-022. "
     "A reset never needs lockout, because it only switches the main power switch off and on. If the cabinet door must be opened, stop and lock out under SOP-EHS-007.")
state["y"] += 10; text(57, "3. Controller Reset Procedure Steps for E-401", 12.5, True, 22)
for n, (s, fig, cap) in enumerate(STEPS, 1):
    lines = textwrap.wrap(s, 84, break_on_hyphens=False); need(len(lines) * 13 + (178 if fig else 20))
    for i, ln in enumerate(lines): text(72 if i == 0 else 88, (f"{n}. " if i == 0 else "") + ln)
    if fig:
        buf = io.BytesIO(); fig().save(buf, "PNG"); w = 300; h = w * H / W
        state["y"] += 4; state["pg"].insert_image(pymupdf.Rect(88, state["y"], 88 + w, state["y"] + h), stream=buf.getvalue()); state["y"] += h + 12
        text(72, cap, 8.5, False, 16, (.25, .25, .25))
    else: state["y"] += 5
state["y"] += 8; need(60); text(57, "4. Records", 12.5, True, 20)
para("Log the alarm code, the time of the reset and the result on the shift sheet. A work order is raised only when E-401 returns after two resets (SOP-MNT-021).")
path = OUT / "11_SOP-MNT-030_Controller_Reset_and_Restart.pdf"; doc.save(path)
print("wrote", path, doc.page_count, "pages")
