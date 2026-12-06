# Manu — your manufacturing assistant

A voice-first assistant for machine operators and technicians on the shop floor. Workers talk to Manu in English, Tamil, Hindi or a mix, and it answers from the plant's own manuals. It can:
- walk them through procedures step by step, including lockout checks;
- show tables and pictures from the manuals;
- check spare-part stock;
- raise fault tickets and purchase requests.

Built for the Build with Gemini hackathon. Gemini Live is the ears and mouth. A separate rule-based "brain" (`plant_helper`) decides every plant fact. So safety steps, alarm causes and procedures never come from the model's own knowledge.

## What it does

- **Voice chat** in English, Tamil, Hindi, Tanglish or Hinglish. Manu replies in the language the worker last used.
- **Manual answers** from 11 plant manuals. Manu quotes figures exactly and names the source page.
- **Step-by-step procedures** with a lockout (LOTO) gate. Confirmations need an explicit "yes", and every one is written to an append-only audit log.
- **Show on demand:** tables, pages and figures from the manuals, on screen. Tap a picture to zoom.
- **Stock:** "check stocks" lists every part below its minimum, worst first.
- **Tickets:**
  - Fault tickets (`WO-…`) for something wrong with a machine.
  - Purchase requests (`PR-…`) for spare parts.
  - Both are read back and shown on a card, then raised only after a "yes".
- **Past repairs:** name an alarm and Manu adds what fixed it before (from 240 closed work orders) in a table: times, fix, typical downtime, parts.
- **Fix notes:** a technician says "I fixed it by…". Manu reads it back and saves it as `KN-…`. It is used in answers only after an admin approves it in the console.
- **Latency chip** on the worker screen (time to first reply, lookup time), and a **Pilot metrics** page in the console (language, outcome, time taken, tokens, cost per resolved query; CSV and JSON export). Set `LIVE_PRICE_IN_PER_M` and `LIVE_PRICE_OUT_PER_M` in `.env` to see a cost.
- **Transcript** drawer, **End** button, and a first-visit **intro**.
- **Admin console** with a live view of conversations and the audit log.
- Works on desktop and phone screens.

## Run it

Built and run on Python 3.14. Needs a Gemini API key with Live access.

```powershell
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r plant_helper\requirements.txt
$env:PLANT_PARENT = (Get-Location).Path        # the folder that contains plant_helper\ and input\
.venv\Scripts\python.exe -u app_server.py      # worker app:  http://127.0.0.1:8811/ui/?machine=CNC-02&nowake
.venv\Scripts\python.exe -u console_server.py  # console:     http://127.0.0.1:8812/console/   (user: admin)
```

- **Keys:** `.env` holds `GEMINI_API_KEY`, `LIVE_MODEL` (default `gemini-3.8-live`) and `CONSOLE_ADMIN_PASSWORD`. Start from `.env.example` if it is missing.
- **Headphones:** use them for voice, so Manu does not hear itself.
- **URL options:**
  - `?demo`: state buttons, no live voice.
  - `?intro` / `?nointro`: force or skip the intro.
  - `?nowake`: no wake word.
- **Rebuilding the database:** stop `app_server.py`, run `ingest_all.py`, then restart both servers.

## How it works

1. The page asks `/token` for a one-time Gemini token. The token is locked to Manu's system prompt and tools, so the API key never reaches the browser.
2. The worker speaks. Gemini calls `ask_plant` for any plant fact, and for every reply while a walkthrough or confirmation is in progress.
3. `/turn` runs the brain (`brain.py`, which wraps `plant_helper`). The brain handles procedures, the lockout gate, stock, tickets and manual passages.
4. Gemini speaks the result. It uses exact wording for safety steps and read-backs, and its own words elsewhere.

Gemini's tools are `ask_plant`, `search_manuals`, `show_manual` and `end_conversation`.

## Files

| Path | What it is |
|---|---|
| `app_server.py` | Worker app server (port 8811): UI, token, turns, search, show, events |
| `brain.py` | Wraps the old brain: stock lists, tickets and purchase requests, routing |
| `step5_server.py` | Gemini system prompt, tool declarations, token minting |
| `ui/index.html`, `ui/bridge.js` | Orb UI and the Gemini WebSocket bridge |
| `console_server.py`, `console_ui/` | Admin console (port 8812) |
| `ingest_all.py`, `spares.py`, `make_reset_sop.py` | Build `plant_data/plant.db` from the manuals and spares CSV |
| `plant_helper/` | The original brain package (session, gate, retrieval). Used unchanged |
| `input/` | Source spares and work-order CSVs |
| `design/manu-intro/` | Design reference for the intro animation |
| `step1..4_*.py`, `web/` | Early test layers, kept for reference |

## Deploy to Google Cloud Run

Live: https://manu-550888351592.asia-south1.run.app (worker app at `/ui/`, access code required; console at `/console/`). Project `corei4-bwg-hackathon`, region `asia-south1`.

```powershell
gcloud auth login
powershell -ExecutionPolicy Bypass -File deploy\cloudrun\deploy.ps1 -Project corei4-bwg-hackathon
```

- One container (`deploy/cloudrun/Dockerfile`, entry `cloud_run.py`) serves the worker app and the console on one port, sharing `plant_data/plant.db`.
- Keys come from `.env` and are passed as Cloud Run settings; they are never copied into the image.
- One instance, kept warm: tickets and metrics survive idle time but reset on each new deploy.
- The Gemini key must allow the Gemini API (`generativelanguage.googleapis.com`).

## Safety rules

- **Phantom tool-call guard:** a tool call counts only if new worker speech was heard. So a phantom "yes" can never confirm a lockout or submit a ticket. Do not remove it.
- **Fillers** such as "mhm" and "okay" are ignored. Yes, no and next are not fillers, because they answer questions.
- **Audit log:** the table is append-only. Triggers block updates and deletes.
- **Keys:** rotate the Gemini key before any public demo, and never commit `.env`.

`handoff.md` has the full status, known gaps and next steps.
