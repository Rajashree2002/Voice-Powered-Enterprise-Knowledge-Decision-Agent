"""python -m plant_helper.serve  (needs PLANT_SECRET). Ingests input/Plant on first run."""
import os, sys, pathlib, uvicorn
from .db import DB
from . import ingest, gateway

def main():
    root = pathlib.Path(os.environ.get("PLANT_DATA", "plant_data")); root.mkdir(exist_ok=True)
    dbp = root / "plant.db"; fresh = not dbp.exists()
    db = DB(dbp)
    if fresh:
        print("ingesting…", ingest.ingest_dir(db, os.environ.get("PLANT_CORPUS", "input/Plant"), out_dir=root / "figures"))
    pw = os.environ.get("CONSOLE_ADMIN_PASSWORD")
    if pw and not db.one("SELECT 1 x FROM app_user WHERE user_id='admin'"):
        if len(pw) < 10: sys.exit("CONSOLE_ADMIN_PASSWORD must be at least 10 characters")
        from .console import hash_pw
        db.x("INSERT INTO app_user(user_id,name,role,pw_hash,kind) VALUES('admin','Administrator','admin',?,'console')", hash_pw(pw))
    app = gateway.create_app(db, data_dir=root)
    token = gateway.make_token(os.environ["PLANT_SECRET"], "W-001", "technician")
    host, port = os.environ.get("PLANT_HOST", "127.0.0.1"), int(os.environ.get("PLANT_PORT", "8800"))
    show = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    voice = "Gemini Live, direct from the browser" if os.environ.get("GEMINI_API_KEY") and os.environ.get("PLANT_VOICE_MODE", "direct").lower() != "server" \
        else "Gemini Live, relayed through the server" if os.environ.get("GEMINI_API_KEY") else "browser speech"
    lines = [("Worker app", f"http://{show}:{port}/app/index.html?token={token}&machine=CNC-02"),
             ("Worker app (no wake word)", f"http://{show}:{port}/app/index.html?token={token}&machine=CNC-02&nowake"),
             ("Console", f"http://{show}:{port}/console/   (login: admin / CONSOLE_ADMIN_PASSWORD from .env)"),
             ("Health check", f"http://{show}:{port}/health")]
    if host in ("0.0.0.0", "::"):
        try:
            import socket; ip = socket.gethostbyname(socket.gethostname())
            lines.insert(2, ("Worker app (other devices)", f"http://{ip}:{port}/app/index.html?token={token}&machine=CNC-02"))
        except Exception: pass
    w = max(len(k) for k, _ in lines)
    print("\n" + "=" * 70 + "\n  PLANT HELPER IS RUNNING\n" + "=" * 70)
    for k, v in lines: print(f"  {k:<{w}}  {v}")
    print(f"\n  Voice         {voice}\n  Data folder   {root.resolve()}\n  Worker token  {token}\n  Stop          Ctrl+C\n" + "=" * 70 + "\n", flush=True)
    uvicorn.run(app, host=host, port=port)

if __name__ == "__main__": main()