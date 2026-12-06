"""Step 1: which models can YOUR key use for live voice?  python step1_list_models.py"""
from common import client

c = client()
live, other = [], 0
try: models = list(c.models.list())
except Exception as e: raise SystemExit("Could not list models: " + str(e)[:300] + "\n(400/403 = key rejected or revoked. Network error = check your internet.)")
for m in models:
    acts = m.supported_actions or []
    if "bidiGenerateContent" in acts: live.append(m.name.removeprefix("models/"))
    else: other += 1
print(f"{len(live)} model(s) support live voice (bidiGenerateContent):")
for n in sorted(live): print("   ", n)
if not live: print("None. Check the key (AI Studio), or that the Gemini API is enabled for it.")
print(f"({other} other models skipped)")
