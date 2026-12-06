"""Signed bearer tokens (HMAC). Shared by the worker socket and the console."""
import base64, hashlib, hmac, time

def make_token(secret: str, worker: str, role: str, ttl=8 * 3600, now=None) -> str:
    exp = int((now or time.time()) + ttl)
    body = f"{worker}|{role}|{exp}"
    sig = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{body}|{sig}".encode()).decode()

def check_token(secret: str, token: str, now=None):
    try:
        worker, role, exp, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
        good = hmac.new(secret.encode(), f"{worker}|{role}|{exp}".encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, good) and int(exp) > (now or time.time()):
            return worker, role
    except Exception:
        pass
    return None

