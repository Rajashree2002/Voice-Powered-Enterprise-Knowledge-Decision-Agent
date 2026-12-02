# Plant voice pilot

## Local setup

The voice console is available at `/voice` for administrators and users with the `PLANT` role. Grant it in **Admin → Users**. The browser must run on localhost or HTTPS for microphone access. Choose hands-free or push-to-talk, select **Manufacturing RAG** for the knowledge-base demo, then select **Start voice**. End the session to change the knowledge mode.

Text and voice start in **General chat**. **Manufacturing RAG** searches the separate `manufacturing_knowledge` Qdrant collection and gives a labeled general answer when a manufacturing source cannot answer the question. **Workspace RAG** in text chat searches the existing repositories and bundles. The manufacturing collection is seeded at backend startup from the [manufacturing reference passages](../input/Manufacturing/references.json) and the fictional [Plant demo files](../input/Plant). Only users with Plant access can retrieve the Plant demo records. Set `MANUFACTURING_COLLECTION` to use a different collection name.

Configure `GEMINI_API_KEY` in the ignored server file `configs/.env` or the backend process environment. `GEMINI_LIVE_MODEL` and `GEMINI_TEXT_MODEL` override the configured model names. The server sends the pilot audio and Plant retrieval results to Gemini. Only a site-approved corpus should be used with real plant material. The supplied Plant files are fictional training examples.

To try Gemini for text chat, open the **Chat Assistant** model selector, clear **Open-weight models only**, and select **Gemini**. This uses the server’s Gemini quota.

The Windows startup script applies the additive v10 migration. For other setups, run:

```sh
python -m scripts.migrate_v10
python -m scripts.seed_plant_pilot --email YOUR_ADMIN_EMAIL
```

Run the seeder with the backend running. It prompts for the admin password, loads three PDFs and two maintenance tickets, and skips existing filenames and ticket IDs.

## Demo sequence

1. Play the [recorded industrial ambience](demo/industrial-workshop-ambience.mp3) from a nearby speaker at a safe level. Start the console with microphone access and say “CNC machine-la spindle alarm varudhu, E-204.” The recording is Joseph Sardin’s *Technical room of an industry*, released under CC0. [Recording and license](https://bigsoundbank.com/technical-room-of-an-industry-s0504.html)
2. Check that the answer links the Plant evidence and shows confidence, first audio, API latency, and the pipeline trace. Interrupt the reply to exercise barge-in.
3. Say “Adhu work aagala, work order podunga.” Review the read-back. Say “Aama, confirm” after it finishes. The app should show the same mock work-order ID that it reads aloud.
4. Repeat the action with an edit and a cancellation. Check `SP-CNC-02` for available stock and `CB-CNC-02` for zero stock. Try an unsupported fault and confirm the app offers a mock work order after explaining that it lacks evidence.
5. Record a technician's fix through voice, then open **Admin → Plant Knowledge** and review the draft. Export the approved draft and upload it to the Plant repository through the normal ingestion tab.

## Metrics

Mark a language and outcome in **Pilot metrics**, then export each session. First-audio and voice-turn timing starts from Google’s activity-start event when available, or when the gateway receives the first input transcript. The console measures time to outcome from session readiness.

Add a `relevant_sources` array to each exported JSON to score the first five displayed sources against independently judged document filenames and ticket IDs. The app's [retrieval evaluator](../retrieval/rag_evaluator.py) remains available for internal retrieval analytics. Use the aggregate billed cost for the same run when reporting cost per completed case.

```sh
python -m scripts.plant_pilot_report session-en.json session-ta.json --cost-usd 0.25
```

## BGE-M3 upgrade

For an isolated multilingual trial, set `EMBEDDING_MODEL=BAAI/bge-m3`, `QDRANT_COLLECTION=enterprise_knowledge_m3`, and a separate `REDIS_DB`. Use a separate pilot PostgreSQL database and upload directory when replaying ingestion. Re-ingest from source to populate the new vector index, then compare it with the default BGE-small baseline. The upgrade code uses unprefixed BGE-M3 queries and validates collection dimensions at startup. [BGE-M3 model card](https://huggingface.co/BAAI/bge-m3)

The five-record trial verified the downloaded model checksum and used a separate in-memory Qdrant collection. Each of the five language and code-switching text queries retrieved the CNC manual or the matching ticket in its first three dense results. Spoken-language testing is part of the Gemini Live pilot.

[Cloud deployment configuration](../deploy/gke/README.md)
