"""Make the Cloud Run build folder: Manu at the top, plant_helper and input beside it, no secrets, no local-only files.
python deploy/cloudrun/stage.py <out_dir>"""
import os, shutil, sys, pathlib
HERE = pathlib.Path(__file__).resolve().parents[2]                      # D:\mistri
PARENT = pathlib.Path(os.environ.get("PLANT_PARENT") or r"D:\build with gemini")
OUT = pathlib.Path(sys.argv[1]).resolve()
SKIP_DIRS = {".venv", ".git", "__pycache__", "node_modules", ".impeccable", "recordings", "design", "tests", "demo", "submission"}
SKIP_FILES = {".env", "plant_backup.db", "reply.wav", "step3_talk,py", "minimal_test.py", "run.ps1"}

def copy(src, dest):
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f in SKIP_FILES or f.endswith((".pyc", ".zip")): continue
            s = pathlib.Path(root) / f; d = dest / s.relative_to(src)
            d.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(s, d)

if OUT.exists(): shutil.rmtree(OUT)
copy(HERE, OUT); copy(PARENT / "plant_helper", OUT / "plant_helper"); copy(PARENT / "input", OUT / "input")
(OUT / ".gcloudignore").write_text(".env\n*.zip\n", encoding="utf-8")
assert not (OUT / ".env").exists()
print("staged", sum(1 for _ in OUT.rglob("*") if _.is_file()), "files in", OUT)
