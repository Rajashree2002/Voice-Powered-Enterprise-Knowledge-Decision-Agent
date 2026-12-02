# Plant voice pilot

## Local setup

Open **Start Voice** from Home or use the microphone in **Voice Copilot**. The browser must run on localhost or HTTPS. Gemini Live follows the operator's spoken language. After four seconds of initial silence it asks how it can help, in English. **End voice** releases the microphone. In hands-free mode, speak to interrupt playback.

Voice requires an administrator or a user with the `PLANT` role. It searches manufacturing RAG first, gives labeled general manufacturing guidance when it finds no usable evidence, and declines unrelated questions. The Evidence panel links to sources and displays cited PDF pages with images or diagrams. Set `VOICE_OLLAMA_MODEL` to an installed Ollama model for voice knowledge routing and retrieval.

The transcript is visible during the live session and clears when the session ends. The server stores operator audio, Copilot audio, and the timestamped transcript under `data/voice_sessions` by default. Set `VOICE_SESSIONS_DIR` to change the server directory.

For recovery when Gemini misses a microphone turn, install the public Faster Whisper base model locally with `hf download Systran/faster-whisper-base config.json model.bin tokenizer.json vocabulary.txt --local-dir data/models/whisper-base`. Override the directory with `WHISPER_MODEL_DIR`. Gemini Live still generates the spoken reply.

Configure `GEMINI_API_KEY` in the ignored server file `configs/.env` or the backend process environment. `GEMINI_LIVE_MODEL` and `GEMINI_TEXT_MODEL` override the configured model names. The server sends the pilot audio and Plant retrieval results to Gemini. Only a site-approved corpus should be used with real plant material. The supplied Plant files are fictional training examples.

To try Gemini for text chat, open the **Chat Assistant** model selector, clear **Open-weight models only**, and select **Gemini**. This uses the server’s Gemini quota.

The Windows startup script applies the additive v10 migration. For other setups, run:

```sh
python -m scripts.migrate_v10
python -m scripts.seed_plant_pilot --email YOUR_ADMIN_EMAIL
```

Run the seeder with the backend running. It prompts for the admin password and loads the 11 PDFs and 240 closed work orders from [the Plant input folder](../input/Plant). Existing filenames and ticket IDs are skipped. The migration initializes an empty spares table from the 24-part master CSV.

## Maintenance access and approvals

In **Admin → Users**, set each user's department and role. Administrators can view maintenance tasks, update history, work orders, and fault logs across departments. Managers can manage schedules and review updates in their own department. Workers with the **PLANT** or **MAINTENANCE_WORKER** role see their assignments and the work orders or fault logs they submitted. **MAINTENANCE_WORKER** grants access to Maintenance. **PLANT** also grants Plant ticket and repository access.

Workers request a start or completion from **Maintenance → Scheduled tasks**. Managers approve or reject requests in **Pending approval**. PostgreSQL records the requester, reviewer, timestamps, and notes. An approved completion of a recurring preventive task schedules its next occurrence.

## Demo sequence

1. Play the [recorded industrial ambience](demo/industrial-workshop-ambience.mp3) from a nearby speaker at a safe level. Start the console with microphone access and say “CNC machine-la spindle alarm varudhu, E-204.” The recording is Joseph Sardin’s *Technical room of an industry*, released under CC0. [Recording and license](https://bigsoundbank.com/technical-room-of-an-industry-s0504.html)
2. Check that the answer links the Plant evidence and shows confidence, first audio, API latency, and the pipeline trace. Interrupt the reply to exercise barge-in.
3. Say “Adhu work aagala, work order podunga.” Review the read-back. Say “Aama, confirm” after it finishes. The app should show the same mock work-order ID that it reads aloud.
4. Repeat the action with an edit and a cancellation. Check `SP-SW-11` for a part below minimum stock. Try an unsupported fault and confirm the app offers a mock work order after explaining that it lacks evidence.
5. Record a technician's fix through voice, then open **Admin → Plant Knowledge** and review the draft. Export the approved draft and upload it to the Plant repository through the normal ingestion tab.

## Metrics

Mark a language and outcome in **Pilot metrics**, then export the metrics before ending the session. First-audio and voice-turn timing starts from Google’s activity-start event when available, or when the gateway receives the first input transcript. The console measures time to outcome from session readiness.

Add a `relevant_sources` array to each exported JSON to score the first five displayed sources against independently judged document filenames and ticket IDs. The app's [retrieval evaluator](../retrieval/rag_evaluator.py) remains available for internal retrieval analytics. Use the aggregate billed cost for the same run when reporting cost per completed case.

```sh
python -m scripts.plant_pilot_report session-en.json session-ta.json --cost-usd 0.25
```

## BGE-M3 upgrade

For an isolated multilingual trial, set `EMBEDDING_MODEL=BAAI/bge-m3`, `QDRANT_COLLECTION=enterprise_knowledge_m3`, and a separate `REDIS_DB`. Use a separate pilot PostgreSQL database and upload directory when replaying ingestion. Re-ingest from source to populate the new vector index, then compare it with the default BGE-small baseline. The upgrade code uses unprefixed BGE-M3 queries and validates collection dimensions at startup. [BGE-M3 model card](https://huggingface.co/BAAI/bge-m3)

The five-record trial verified the downloaded model checksum and used a separate in-memory Qdrant collection. Each of the five language and code-switching text queries retrieved the CNC manual or the matching ticket in its first three dense results. Spoken-language testing is part of the Gemini Live pilot.

[Cloud deployment configuration](../deploy/gke/README.md)
