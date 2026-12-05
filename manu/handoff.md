# Handoff: Manu — your manufacturing assistant (Build with Gemini hackathon)

Brand: **Manu — your manufacturing assistant**. Not "mistri", not "plant helper" in anything a user sees. The folder `D:\mistri` and the Python package `plant_helper` (the old brain) keep their names because code imports them.

Voice-first shop-floor assistant. Gemini Live is the ears and mouth. The old plant_helper "brain" decides every plant fact, so the model never answers safety, procedure or alarm questions from its own knowledge.

Last updated: 2026-12-05.

## Layout

| Path | What it is |
|---|---|
| `D:\mistri` | This project (venv in `.venv`, key in `.env`) |
| `D:\build with gemini\plant_helper` | Old brain (session, runner, gate, retriever). Imported unchanged, never modified |
| `D:\build with gemini\input` | The 11 source manual PDFs, spares and work-order CSVs |

Key files in `D:\mistri`:
- `app_server.py`: worker app server (port 8811). Serves `/ui/`, `/figures/{id}`, `/page/{doc}/{n}`, `/token`, `/turn`, `/search`, `/show`, `/event`, `/health`. Ignores empty-`heard` calls and fillers on `/turn`.
- `brain.py`: wraps the old brain. Provides `turn`, `passages`, `parts_for`, `show`, `event`, `state_hint`, `_jump_step`, `_offer_by_name`.
- `step5_server.py`: Gemini system prompt, tool declarations and ephemeral-token minting.
- `ui/index.html` and `ui/bridge.js`: worker orb UI and the Gemini WebSocket bridge (mic, playback, tool calls, state machine, image panel).
- `console_server.py` (port 8812) with `console_ui/index.html`: admin console with the live view.
- `ingest_all.py`: rebuilds `plant_data/plant.db` from all PDFs plus `manuals_extra/`, and binds step figures by "(Step N)" captions.
- `spares.py`: loads stock for every part from `input/12_spares_master.csv` into `plant.db` (the manuals' spares table covers only 13 of 24 parts). Run by `ingest_all.py`, or alone with the app server stopped.
- `make_reset_sop.py`: generates `manuals_extra/11_SOP-MNT-030_Controller_Reset_and_Restart.pdf` (9 steps, 9 figures).
- `step1..4`, `web/`: earlier test layers (terminal voice, plain browser voice). Kept for reference.

## Run it

```powershell
cd D:\mistri
.venv\Scripts\python.exe -u app_server.py       # worker app, http://127.0.0.1:8811/ui/?machine=CNC-02&nowake
.venv\Scripts\python.exe -u console_server.py   # console,    http://127.0.0.1:8812/console/  (user: admin)
```

- The console admin password is in `.env` as `CONSOLE_ADMIN_PASSWORD`. Never paste it or the key into chat.
- **Public address (Cloudflare quick tunnel):** with `app_server.py` running, run `& 'C:\Program Files (x86)\cloudflared\cloudflared.exe' tunnel --no-autoupdate --url http://127.0.0.1:8811`. It prints a random `https://….trycloudflare.com` address, which changes on every start and works only while this PC, the server and the tunnel run. The console gets its own tunnel the same way (`--url http://127.0.0.1:8812`), protected by its admin login, not the access code. Visitors through the tunnel must enter `MANU_ACCESS_CODE` from `.env` once (30-day cookie); requests on this PC are not asked. Empty the value to turn the code off.
- To re-ingest manuals, stop `app_server.py` first (it holds `plant.db` open), run `ingest_all.py`, then restart both servers. The rebuild removes the console admin; `console_server.py` re-creates it on start.
- Model: `gemini-3.8-live`, API `v1alpha`, set in `.env` (`LIVE_MODEL`).

## How it works

1. The browser asks `/token` and gets a one-time Gemini token locked to the system prompt and tools, plus a state hint.
2. The worker speaks. Gemini calls `ask_plant(text, english)` for any plant fact, and for every utterance while a walkthrough, offer or confirmation is in progress.
3. `/turn` runs the brain: procedures, the lockout (LOTO) gate with explicit yes and an append-only audit, and manual passages.
4. Gemini speaks the result. It uses exact wording for safety steps, lockout checks and work-order read-backs, and its own words elsewhere, always in the worker's language (English, Tamil, Hindi, or a mix).

Tools: `ask_plant`, `search_manuals`, `show_manual` (tables, pages, figures, `want=all` for every picture), `end_conversation`.

## Safety rules to keep

- **Phantom tool-call guard:** `ask_plant` only counts if Gemini's input transcript, or typed text, shows new worker speech (`heard`). The server ignores empty `heard`. This stops a phantom "yes" confirming a lockout or submitting a work order. Do not remove it.
- **Fillers** (mhm, hmm, okay then, ahaan, achha, theek hai, ம்ம், हम्म and similar) are ignored in `app_server.py` (`is_filler`). Yes, yeah, sure, haan, aama, sari, no and next are deliberately not fillers, because they answer offers and gates.
- The SOP says "main power switch", not "isolator", so the validator does not flag the procedure as `needs_review` for a missing LOTO precondition.

## Audit log and console

- The brain writes audit rows synchronously and commits per insert (`gate.audit`). The table is append-only (triggers block update and delete).
- The console reads the same SQLite file from a separate process: SSE `/console/api/live` (polls every 0.5 s) plus an active fetch every 3 s from `/console/api/live/since?after=<id>`, de-duplicated by id.

## Status

Done and checked by typing in the browser pane: voice chat, language switching, manual reading over 11 manuals, show-on-demand (tables, pages, figures, galleries), the 9-step reset SOP with matching pictures, image panel behaviour (clickable, auto-close, wave while speaking, follows steps), `end_conversation` (closes panels, stops mic, returns to rest), live console, filler ignoring, "go to step N" and "and then".

Added 2026-12-05 (branch `feat/manu-tickets-stock`), checked by typing:
- Whole-stock questions ("check stocks", "what is low", "below minimum") list every part under its minimum, worst first, and show the table on screen (`brain.low_stock`, `_low_stock_turn`).
- Tickets: a draft card (machine, fault, priority, Raise ticket / Not yet) while the brain waits for a yes, then a "Ticket raised" card with the order number. The voice yes and the on-screen button go through the same gate. Demo preview: `?demo` then `__ticket('draft'|'raised', fields, {id})`.
- Two ticket kinds. Fault tickets (WO-...) as before. Purchase requests (PR-...) for spare parts: "order them" after a stock list, "buy 3 chiller flow switches", "no, it is not a fault, it is a purchase order" (redrafts a fault draft). Quantity defaults to the shortfall to minimum; priority defaults to high when a class A part is at zero. Same gate (read-back, explicit yes). Code: `ManuGate`, `_procure_turn` in `brain.py`.
- Orb easing is time-based; returning to a hidden tab jumps to the current state instead of replaying the missed transitions.
- Phone layout (<=720px): full-screen app; the manual panel sits in the page under a smaller orb (tabs scroll sideways); tables become row cards; tap a picture for a full-screen viewer (tap again to zoom, pinch works); the ticket is a bottom sheet; Yes / Not yet and the text box stay pinned at the bottom (16px input, so iPhones do not zoom). Demo hooks: `__apply(event)`, `__ticket(...)`, `__setState(state)` with `?demo`.
- First-visit intro (~10 s): "Hi, I'm Manu." and "your manufacturing assistant" sweep in left to right, then a green drop falls and the real orb blooms out of it (`runIntro`, `INTRO.k` in `ui/index.html`). Remembered in `localStorage` (`manu_intro_seen`); `?intro` forces it, `?nointro` skips it, reduced motion skips it, Skip intro / Escape end it. The wake word starts after it. Design reference: `design/manu-intro/`.
- Narrow-screen layout: top bar no longer overlaps the orb, the manual panel and the ticket card fit, the vignette spans the whole device (no seam).

**Tested by the user with a real microphone (2026-12-05):**
- Live voice with the ticket and purchase-request flows: saying "yes" out loud to raise one, and Gemini sending stock questions to the plant system.
- Returning to the tab after switching away: the orb jumps to the current state instead of replaying the missed animations.
- The End button during a live voice session.

## Known gaps and next steps

**Fix next (user's request, 2026-12-05):**
1. Part numbers such as SP-SW-11 are pronounced however the voice model chooses. Make them read out consistently (for example letter by letter, then the number).
2. DONE: past work orders now feed a Past repairs table (`brain.past_fixes`).

Other gaps:

- Step 6: offline bundle, service worker (currently unregistered), wake word with the new voice layer.
- "Show all images" opens on tab 1, not the current step's figure.
- The 12-image cap restart path was not re-tested.
- Fixed in `brain.ManuSession`: a ticket the worker describes in their own words now uses those words, not the last alarm discussed. Saying just "raise a ticket" after an alarm still uses that alarm.
- **Rotate the Gemini API key before any public demo** (it was shared in chat and zip files). Never zip `.env` or `.venv`.
- The old repo's `client/index.html` working copy was overwritten earlier with the console UI. It is not modified by this project and can be restored with `git checkout`.

## Gotchas

- Windows console encoding: `app_server.py` reconfigures stdout to UTF-8 (Tamil logs crashed under cp1252).
- Heredoc-written Python: `\n` and `\b` escapes can turn into real characters. Prefer the Edit tool or lookarounds.
- The in-app browser pane's screenshots can be stale. Check state with JS or a real-browser screenshot.


## Added 2026-12-05: latency, past repairs, metrics, fix notes
- Latency chip in `ui/index.html`; measurements in `ui/bridge.js`, posted to `/metrics`, stored in `voice_metric`, summarised in the console (`metrics.py`).
- Past repairs: `brain.past_fixes` reads `input/13_work_order_history.csv` plus approved fix notes.
- Fix notes: spoken "I fixed it by..." makes a pending `fix_note` (`KN-`); admin approves or rejects under Fix notes in the console.
- Tested with scripted turns and a stubbed console. NOT tested: real microphone latency, real Gemini `usageMetadata` token fields, phone-size layout of the new chip and table, console with a real sign-in.
