"""Speech shaping: text written for eyes -> text written for ears. No markdown, no refs."""
import re

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()

def num(n: int) -> str:
    if n < 20: return ONES[n]
    if n < 100: return TENS[n // 10] + ("" if n % 10 == 0 else "-" + ONES[n % 10])
    if n < 1000:
        r = n % 100
        return ONES[n // 100] + " hundred" + ("" if r == 0 else " " + num(r))
    if n < 1_000_000:
        r = n % 1000
        return num(n // 1000) + " thousand" + ("" if r == 0 else (" " if r >= 100 else " and ") + num(r))
    return str(n)

def decimal(s: str) -> str:
    s = s.replace(",", "")
    if "." in s:
        a, b = s.split(".")
        if set(b) == {"0"}: return num(int(a))
        return num(int(a)) + " point " + " ".join(ONES[int(c)] for c in b)
    return num(int(s))

def digits(s: str) -> str:
    return " ".join(ONES[int(c)] for c in s if c.isdigit())

def spell_code(code: str) -> str:
    """E-204 -> 'E two zero four'; SP-FLT-04 -> 'S P, F L T, zero four'."""
    parts = code.upper().replace(" ", "-").split("-")
    out = []
    for p in parts:
        out.append(digits(p) if p.isdigit() else " ".join(p))
    return ", ".join(out) if len(parts) > 2 else " ".join(out)

DOC_ID = re.compile(r"\b(?:MAN|SOP|POL|EHS)-[A-Z]{3}-\d{3}\b")
CODE = re.compile(r"\b(E-\d{3}|[A-Z]{2}-[A-Z]{2,3}-\d{2})\b")
UNITS = [
    (r"°\s?C|\bC\b(?=[\s,.;)]|$)", "degrees"),
    (r"\bkN\b", "kilonewtons"), (r"\bkW\b", "kilowatts"), (r"\bmm/s\b", "millimetres per second"),
    (r"\bmm\b", "millimetres"), (r"\brpm\b", "R P M"), (r"\bbar\b", "bar"),
    (r"\bpercent\b|%", "percent"), (r"\bkg\b", "kilograms"), (r"\bmin\b", "minutes"),
    (r"\bV\b", "volts"),
]

def shape(text: str) -> str:
    t = text
    t = re.sub(r"\b([Ff]ollow|[Ss]ee) (?:the )?(?:Section|§)\s?\d+(?:\.\d+)*", r"\1 the steps in the manual", t)
    t = re.sub(r"\((?:per |see |under )?(?:§|Section|SOP|MAN|POL|EHS)[^)]*\)", "", t)   # parenthetical refs
    t = re.sub(r"\b(?:per|under|in|see) §?\s?\d+(?:\.\d+)+", "", t)
    t = re.sub(r"§\s?\d+(?:\.\d+)*", "", t)
    t = re.sub(r"\b(?:per |under |see |in )?(?:MAN|SOP|POL|EHS)-[A-Z]{3}-\d{3}(?: Section \d+(?:\.\d+)*)?", "", t)
    t = re.sub(r"\bSection \d+(?:\.\d+)*", "", t)
    t = re.sub(r"\(\s*\)", "", t)
    # sub-codes like 204-1 : digit by digit
    t = re.sub(r"\b(\d{3})-(\d)\b", lambda m: f"{digits(m.group(1))} dash {num(int(m.group(2)))}", t)
    # codes (alarms, parts)
    t = CODE.sub(lambda m: spell_code(m.group(1)), t)
    # ranges 11 to 13 kN, 0.8 mm plus or minus 0.2 mm
    t = re.sub(r"\b(\d[\d,]*(?:\.\d+)?)\b", lambda m: decimal(m.group(1)), t)
    for pat, word in UNITS:
        t = re.sub(pat, word, t)
    t = re.sub(r"\bplus or minus\b", "plus or minus", t)
    t = re.sub(r"\bM05\b", "M zero five", t)
    t = re.sub(r"\bO9001\b", "O nine zero zero one", t).replace("O9002", "O nine zero zero two")
    t = re.sub(r"[*_`#>•]", "", t)
    t = re.sub(r"\[[^\]]*\]", "", t)
    t = re.sub(r"\s{2,}", " ", t).replace(" ,", ",").replace(" .", ".").strip()
    return t

def sentences(t: str):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(])", t) if s.strip()]

def split_speech(instruction: str, max_words=34):
    """Return (speak_as, speak_more): first utterance short enough to interrupt cleanly."""
    ss = sentences(instruction)
    first, i = [], 0
    while i < len(ss) and (not first or len(" ".join(first + [ss[i]]).split()) <= max_words) and len(first) < 2:
        first.append(ss[i]); i += 1
    return shape(" ".join(first)), shape(" ".join(ss[i:]))

def speakable(text: str) -> str:
    """Final guard for anything sent to TTS: strip markdown, bullets and citation markers."""
    t = re.sub(r"\[\d+\]|\[[^\]]*\]\([^)]*\)", "", text)
    t = re.sub(r"[*_`#>]|^\s*[-•]\s+", "", t, flags=re.M)
    return re.sub(r"\s{2,}", " ", t).strip()
