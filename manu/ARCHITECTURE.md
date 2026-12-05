# Architecture: Manu — your manufacturing assistant

Manu has two halves:
- **Gemini Live** is the ears and mouth. It hears the worker, speaks the answer and handles small talk.
- **The plant brain** (`brain.py`, wrapping the original `plant_helper` package) decides every plant fact. Procedures, lockout checks, alarm causes, stock and tickets never come from the model's own knowledge.

Gemini calls the brain through tools. The brain's answer comes back as the text Gemini must say.

## Overview

```mermaid
flowchart LR
  subgraph Browser["Worker's browser (ui/)"]
    UI["index.html<br/>orb, captions, manual panel,<br/>ticket card, transcript, intro"]
    BR["bridge.js<br/>mic, playback, tool calls"]
    UI <--> BR
  end

  subgraph PC["This PC"]
    APP["app_server.py :8811<br/>access code, filler and phantom guards"]
    BRAIN["brain.py<br/>ManuSession, ManuGate,<br/>stock, purchase requests"]
    PH["plant_helper<br/>session, runner, gate,<br/>retrieval, identifiers"]
    DB[("plant_data/plant.db<br/>SQLite")]
    CON["console_server.py :8812<br/>admin console"]
    APP --> BRAIN --> PH --> DB
    CON --> DB
  end

  GEM["Gemini Live API<br/>gemini-3.8-live"]
  CF["Cloudflare quick tunnels<br/>(optional public links)"]

  BR -- "POST /token, /turn, /search, /show, /event" --> APP
  BR <-- "audio and tool calls over WebSocket<br/>(one-time token)" --> GEM
  CF --> APP
  CF --> CON
```

The API key stays on the server. The browser gets a one-time token and talks to Gemini directly for audio. The browser, not Gemini, calls the plant server whenever Gemini asks for a tool.

## One spoken turn

```mermaid
sequenceDiagram
  participant W as Worker
  participant B as Browser (bridge.js)
  participant G as Gemini Live
  participant S as app_server.py
  participant P as brain.py + plant_helper

  B->>S: POST /token
  S-->>B: one-time token (prompt and tools locked), session id
  B->>G: open WebSocket with the token
  W->>B: speaks
  B->>G: microphone audio
  G-->>B: input transcript ("heard")
  G-->>B: tool call ask_plant(text, english)
  B->>S: POST /turn {sid, text, english, heard}
  S->>S: drop it if nothing was heard (phantom call) or it is a filler
  S->>P: brain.turn(sid, english)
  P-->>S: say, verbatim flag, in_progress, ui_events
  S-->>B: result
  B->>B: show ui_events (manual table, picture, ticket card)
  B->>G: tool response
  G-->>W: speaks the result (exact words when verbatim)
```

## Components

### Browser: `ui/`

| File | Role |
|---|---|
| `index.html` | The whole worker screen: the three.js orb with bloom, the state machine, the manual panel (tables, pages, figures, zoom viewer), the ticket card, the Yes / Not yet bar, the transcript drawer, End, the first-visit intro, and the phone layout |
| `bridge.js` | The voice layer. It asks for the token, opens the Gemini WebSocket and streams the microphone through `capture-worklet.js`. It plays the reply audio, answers tool calls by calling the plant server, and turns brain events into screen events |
| From `plant_helper/client/` | `lib/` (three.js), `vendor/` (onnxruntime-web), and the wake-word, voice and offline scripts. `app_server.py` serves these from the old build's folder |

**Orb states** (`STATES` in `index.html`): resting, listening, thinking, speaking, speaking with the manual open, showing the manual, and confirming. The orb eases between states over real elapsed time, so a hidden tab never replays the changes it missed.

### Worker app server: `app_server.py` (port 8811)

Serves the UI, figures and manual page images. Its POST endpoints:

| Endpoint | What it does |
|---|---|
| `/token` | Mints a one-time Gemini token (`step5_server.mint`) locked to the system prompt and tools. It adds a state hint so a new voice session can pick up a walkthrough in progress |
| `/turn` | The `ask_plant` tool. Drops calls with no heard speech and filler words, then runs `brain.turn` |
| `/search` | The `search_manuals` tool. Read-only manual passages and part stock, or the whole low-stock list |
| `/show` | The `show_manual` tool. Read-only tables, pages and figures, and writes an audit row |
| `/event` | Screen events: wake, tap, barge-in, the on-screen Yes / Not yet, and end |
| `/access` | The access-code page for visitors coming through Cloudflare |

### Gemini setup: `step5_server.py`

- **`SYSTEM`:** Manu's system prompt. It covers language matching, the rule that plant facts come only from tools, the in-progress rule, stock, tickets, manual answers, showing things, ending, and exact versus free wording.
- **`TOOLS`:** `ask_plant`, `search_manuals`, `show_manual`, `end_conversation`.
- **`mint()`:** creates the token. It is single use, lasts 30 minutes, and must start a session within 1 minute. It is locked to the model, audio output, the prompt and the tools.

### Brain: `brain.py`

This wraps `plant_helper` without changing it. It subclasses the session and swaps the gate's class.

**`ManuSession(Session)`**
- Keeps the parts just listed (`last_parts`) and whether a purchase request was offered.
- A ticket uses the worker's own words for the fault unless they named an alarm code.

**`ManuGate(Gate)`**
- Adds purchase requests (`PR-yymmdd-nnnn`) beside fault work orders (`WO-…`).
- Both go through the same draft, read-back and explicit-yes gate.

**`turn()` routing**, tried in order:
1. Jump to a step ("go to step N").
2. A purchase request.
3. A low-stock list.
4. Offer a procedure by name.
5. Otherwise the old session's own handling.

Then `_wording` keeps the brand name and ticket wording consistent.

**Other functions**
- `ui_events()` turns brain output into screen events (`manual_view`, `figure`, `step`, `action_result`, …).
- `low_stock()`, `parts_for()`, `passages()`, `show()`, `event()`, `state_hint()`.

### Original brain: `plant_helper/` (used unchanged)

| Module | Role |
|---|---|
| `session.py`, `runner.py`, `procedures.py` | Conversation state and step-by-step procedure walkthroughs |
| `gate.py` | The lockout (LOTO) gate and the draft, read-back and confirm flow, with audit rows |
| `retrieval.py`, `corpus.py` | Manual search over chunks |
| `identifiers.py`, `speech.py` | Alarm codes, part numbers and bins, and spoken shapes of numbers and IDs |
| `ingest.py`, `figures.py` | Turning PDFs into documents, chunks, procedures and figures |
| `db.py` | SQLite access |
| `console.py`, `gateway_auth.py` | Console API, users and sign-in |

### Data: `plant_data/plant.db` (SQLite)

Tables include:
- `document`, `chunk`, `procedure`, `figure`: the manuals and pictures.
- `identifier`: alarm codes and spare parts with stock.
- `draft` and `work_order`: tickets and purchase requests.
- `audit`: append-only. Triggers block updates and deletes.
- `app_user`: console users.
- `review_flag` and `finding`.

Built by:
- `ingest_all.py`: all PDFs in `input/` plus `manuals_extra/`. It binds step pictures by their "(Step N)" captions.
- `spares.py`: stock for every part from `input/12_spares_master.csv`.
- `make_reset_sop.py`: generates the 9-step controller reset SOP.

The app server holds the database open, so stop it before re-ingesting.

### Console: `console_server.py` and `console_ui/` (port 8812)

The admin console reads the same SQLite file from its own process. The live view uses server-sent events from `/console/api/live`, which polls every 0.5 s. It also fetches `/console/api/live/since?after=<id>` every 3 s and drops duplicates by id. It is guarded by its own sign-in.

## Safety design

| Risk | Guard |
|---|---|
| The model invents a plant fact | The prompt forbids plant facts from its own knowledge. Every such fact goes through `ask_plant` |
| A phantom "yes" confirms a lockout or submits a ticket | `/turn` runs only if the Gemini transcript or typed text shows new worker speech (`heard`) |
| "mhm" or "okay" moves a step or starts something | Filler words are ignored. Yes, no and next are not fillers |
| Safety steps get paraphrased | The brain marks them `verbatim`, and the model must say them exactly, translated faithfully |
| A ticket is raised by mistake | Draft, read-back, then an explicit yes (by voice or button) through the gate |
| Records are changed after the fact | The audit table is append-only, enforced by database triggers |
| The API key leaks to the browser | Only one-time tokens, locked to the prompt and tools, reach the page |
| Strangers use the public link | An access code for tunnel visitors (cookie for 30 days). The console uses its own sign-in |

## Deployment

Both servers run on this PC (Python, SQLite). They can be made public with Cloudflare quick tunnels:
- `cloudflared tunnel --url http://127.0.0.1:8811` for the worker app.
- `cloudflared tunnel --url http://127.0.0.1:8812` for the console.

Each tunnel gets a random `trycloudflare.com` link that changes on restart. The links work only while this PC, both servers and the tunnels are running.

Requests through Cloudflare carry `Cf-Connecting-IP`. `app_server.py` uses that header to ask only remote visitors for the access code.

To run without this PC, the servers would need porting, for example to Cloudflare Workers with D1. That includes the Python brain.

## Known limits

See `handoff.md` for the current list. The main next fixes are consistent pronunciation of part numbers and a "similar past faults" feature built on `work_order_history.csv`.


## Added: latency, past repairs, metrics, fix notes
- Tables: `voice_metric` (one row per voice session: turns, outcomes, tokens) and `fix_note` (`KN-`, status pending/approved/rejected).
- Worker app: `POST /metrics`; `/search` also returns `history` (past repairs for an alarm).
- Console: `/console/api/metrics`, `/console/api/metrics/export?format=csv|json`, `/console/api/fixnotes`, `POST /console/api/fixnotes/{id}` (admin only, audited).
- Past repairs come from `input/13_work_order_history.csv` grouped by fault code, plus approved fix notes. Pending or rejected notes are never used.
- Cost is shown only when `LIVE_PRICE_IN_PER_M` and `LIVE_PRICE_OUT_PER_M` are set.
