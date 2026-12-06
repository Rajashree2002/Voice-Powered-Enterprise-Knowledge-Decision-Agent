# plant_helper — voice-first shop-floor assistant

Built from the Plant Helper build spec. Self-contained: SQLite + PyMuPDF + FastAPI. The tests need no model key, no microphone and no Postgres.

    pip install pymupdf fastapi uvicorn rank-bm25 pillow numpy pytest httpx bcrypt playwright && playwright install chromium
    export PLANT_SECRET=<long random value>            # no default; the app refuses to start without one
    export CONSOLE_ADMIN_PASSWORD=<10+ characters>     # seeds the first console admin
    export GEMINI_API_KEY=<key>                        # optional: switches the voice to Gemini Live
    python -m plant_helper.serve                       # ingests input/Plant on first run, prints a worker token
    python -m pytest plant_helper/tests -q

On Windows, `powershell -File plant_helper\run.ps1` does the same from the bundled `.venv`: it creates `.env` on first run, fills in a random `PLANT_SECRET` and `CONSOLE_ADMIN_PASSWORD`, adds an empty `GEMINI_API_KEY=` line, loads `.env` and starts the server. If `.venv` is missing or broken (a Windows venv does not survive being zipped or moved), the script rebuilds it and installs `requirements.txt` first. Needs Python 3.11+ on PATH. `.env` is git-ignored; never commit it or share the folder with it inside.

## Configuration
| Variable | Default | Meaning |
| --- | --- | --- |
| `PLANT_SECRET` | none (required) | Signs worker and console tokens. The app refuses to start without it, or with `changeme`, `secret` or `dev` |
| `CONSOLE_ADMIN_PASSWORD` | unset | 10+ characters. Seeds the `admin` console user the first time it is set |
| `GEMINI_API_KEY` | unset | When set, the voice is Gemini Live; otherwise the browser speaks (`NullSpeech`) |
| `PLANT_LIVE_MODEL` | `gemini-2.5-flash-native-audio-preview-09-2025` | Gemini Live model name. Live needs the `v1beta` API |
| `PLANT_LIVE_VOICE` | `Kore` | Gemini voice |
| `PLANT_DATA` | `plant_data` | Database, uploads and pre-rendered figures |
| `PLANT_CORPUS` | `input/Plant` | PDFs ingested on first run (when `plant.db` does not exist yet) |
| `PLANT_HOST` / `PLANT_PORT` | `127.0.0.1` / `8800` | Bind address |
| `PLANT_PACE` | `1.0` | Speaking pace sent to the client |
| `PLANT_VOICE_MODE` | `direct` | With a Gemini key: `direct` = the browser talks to Gemini Live itself using a short-lived token from `POST /voice/token`; `server` = audio is relayed through this server (old path) |
| `PLANT_TOKEN_API` | `v1beta` | API version used to mint the Gemini token (try `v1alpha` if token creation fails) |

## HTTP surface
| Path | Purpose |
| --- | --- |
| `/health` | Liveness check |
| `/app/` | Worker client (static) |
| `/console/` and the console API (`/login`, `/sessions`, `/procedures`, `/documents`, `/figures/{id}/reclassify`, `/audit`, `/people`) | Review console |
| `/figures/{id}` | Figure as SVG, PNG or a text table |
| `POST /voice/token` | Worker-only. Returns a one-session Gemini Live token; the real key never reaches the browser |
| `/offline/bundle`, `/offline/sync` | Offline bundle and idempotent sync |
| `WS /voice/live` | Conversation socket; the first message carries the HMAC auth token |

Worker app: `/app/index.html?token=<printed token>&machine=CNC-02` (add `&lang=ta` or `hi` for browser speech recognition; `&nowake` to disable on-device wake). Console: `/console/`.

## What runs where
| Piece | Where | Notes |
| --- | --- | --- |
| Wake word | On the device (openWakeWord, ONNX, in-browser) | Nothing goes to the cloud until wake. Tap and Bluetooth/HID buttons always work |
| Speech | `config.voice` decides: `browser` (Web Speech API + speechSynthesis), `gemini-direct` (browser <-> Gemini Live, text to and from the server) or `gemini` (audio relayed through the server) | Gemini is ears and mouth only; it voices our text verbatim and decides nothing |
| Answers, steps, gates | Server (`session.py`, `runner.py`, `gate.py`) | The server owns conversation state; the client renders |
| Offline | Device (`client/offline.js`, `sw.js`) | Saved procedures, same lockout gate, queued confirmations |

## Layout
| File | Job |
| --- | --- |
| `corpus.py` `ingest.py` | PDF -> positioned lines, headings, tables; orchestration; versions and the coverage guard |
| `identifiers.py` | Exact-match index (alarm, part, machine, document). Never embedded |
| `procedures.py` | Extract numbered procedures once; mechanical validator; review queue |
| `figures.py` | Region detection, routing table, pre-render at ingest, console override, step binding |
| `runner.py` `gate.py` | Step state and lockout gate; draft tokens, read-back, explicit-yes, idempotent submit, audit |
| `session.py` `retrieval.py` | Conversation brain; tier-two BM25 with language bridge |
| `voice.py` | Speech engines (`NullSpeech`, `GeminiLive`), the speech contract and its checker |
| `gateway.py` `gateway_auth.py` | `/voice/live`, first-message HMAC auth, atomic frames, binary agent audio |
| `offline_api.py` | `/offline/bundle` (top 50 approved procedures, versioned) and `/offline/sync` (idempotent, audited) |
| `console.py` `console_ui/` | Review queue, versions, sessions, audit (append-only by trigger), people |
| `client/` | Orb, `wake.js`, `voice.js`, `offline.js`, `sw.js`, vendored openWakeWord + onnxruntime-web |
| `tools/false_accept.py` | False-accepts-per-hour harness for the wake word over your own recordings |

## Wake word
`python -m plant_helper.tools.false_accept <folder of recordings> --threshold 0.6` runs the exact pipeline the client uses over every file and reports false accepts per hour. Record real shifts (press, compressor, radio, people talking in Tamil, Hindi and English, with no one saying the phrase) and run those. The shipped default is the pretrained `hey_mycroft`. A trained "Hey Mistri" model is not included; see `TRAINING.md`.

Local patch to the vendored engine (`client/vendor/oww/WakeWordEngine.js`): microphone requested with echo cancellation, noise suppression and auto-gain; no detection is emitted until the keyword model's window holds real audio (the cold start otherwise scores ~1.0 on any noise).

## Offline
The device holds the 50 most-asked approved procedures (by `procedure_started` count), their alarm-code map and figures. The bundle `version` is a content hash; the client replaces its copy whole, so an edited, superseded or retired procedure leaves the device on the next connection. Offline the helper only answers from those: alarm code -> procedure -> walkthrough, with the same lockout gate, the same yes rules and the same "same turn is never consent" rule. The first offline reply says so once. Lockout confirmations and work orders queue with a client-generated token and are sent on reconnect; the server is idempotent on the token, takes the worker from the auth token, never from the body, and audits them as offline confirmations beside the client's own timestamp. Browser speech recognition is cloud-based, so offline input is the on-screen Next / Repeat / Back / Didn't work buttons and the text box.

## Seams for the pieces that need external services
- `voice.GeminiLive` — the Gemini Live adapter (model name via `PLANT_LIVE_MODEL`)
- `retrieval.Bridge(translate=...)` -> Gemini translation (codes are masked before and restored after)
- `procedures.extract` -> a Gemini extractor for messy documents; `validate` stays as the gate either way
- `figures.bind_steps(model_check=...)` -> the explicit "which step does this figure illustrate" check
- `session.Session(retriever=...)` -> a dense + BM25 + RRF + rerank pipeline behind `Retriever.search`

## Notes
- `minimal_test.py` is a scratch Gemini Live smoke script (fully commented out). It is not part of the test suite; set the key from the environment rather than pasting it into the file.
- `speech.py` shapes text for the ear (numbers to words, no markdown or references) before any engine speaks it.