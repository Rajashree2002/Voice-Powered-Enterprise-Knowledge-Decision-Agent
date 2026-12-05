"""Shared bits: read .env, build the client."""
import os, pathlib, sys

def load_env():
    f = pathlib.Path(__file__).with_name(".env")
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip() and k.strip() not in os.environ: os.environ[k.strip()] = v.strip().strip('"').strip("'")

def client():
    load_env()
    key = os.environ.get("GEMINI_API_KEY")
    if not key: sys.exit("GEMINI_API_KEY is empty. Copy .env.example to .env and paste your key.")
    from google import genai
    from google.genai import types
    return genai.Client(api_key=key, http_options=types.HttpOptions(api_version="v1beta"))   # Live is v1beta
