# Built With Gemini submission checklist

Implementation status for `Built_With_Gemini_Idea_Submission.pptx` in the active `repo/codebase` checkout. The original Gemini project reported depleted prepaid credits. The app now uses an existing Gemini project with billing disabled. Both text generation and a Live audio exchange passed on that project using fictional pilot data.

## Voice and multilingual retrieval

- [ ] **Live native audio acceptance.** Verified synthetic 16 kHz speech input, transcription, spoken output, and deliberate barge-in against Gemini Live. A browser microphone run still needs verification. Slides 2–5, 7–9. [Gateway](../api/voice.py) · [Voice console](../ui-react/src/pages/Voice.jsx)
- [ ] **Multilingual query bridge acceptance.** A real Gemini Live session handled synthetic English speech and preserved E-204 in its cited answer. Verify Hindi, Tamil, Hinglish, and Tanglish in the live pilot. Slides 2–5, 8–9. [Voice instructions and tools](../api/voice.py)
- [x] **Function-calling bridge.** Connected the signed-in Plant voice session to the app’s chat, ticket lookup, and maintenance services. Verified real Gemini Live knowledge search, work-order drafting, and submission. Verified the four-call budget with simulated Live events. Slides 7–9. [Voice tools](../api/voice.py) · [Regression tests](../tests/test_plant_voice.py)
- [x] **Voice console.** Added microphone controls, transcripts, source links, confidence, pipeline trace, timing, and the Confirm, Edit, and Cancel card. Verified the frontend build. Slides 6 and 11. [Voice console](../ui-react/src/pages/Voice.jsx)
- [x] **Direct Gemini text generation acceptance.** Added Gemini to the model selector and chat provider. Verified a generation request through the app’s provider on the project with billing disabled. Slide 8. [Model service](../api/model_service.py)

## Manufacturing pilot and actions

- [x] **Plant demo corpus and access.** Added and ingested a fictional CNC manual, triage SOP, safety rules, and two maintenance tickets. Verified access control and Plant ticket search on the local stack. Slides 2–5, 7, 11. [Plant files](../input/Plant) · [Seeder](../scripts/seed_plant_pilot.py)
- [x] **Fault logs and mock work orders.** Added the draft and submit endpoints and PostgreSQL persistence for both action types. Verified one database row on retry and one audit event for the fault log. The voice tool returns the ID for spoken playback. Slides 2–7, 9, 11. [Maintenance actions](../api/plant_actions.py) · [Schema migration](../ingestion/migration_v10.sql)
- [x] **Spare-part stock check.** Added `GET /spares`, a mocked PostgreSQL catalog, and the voice lookup tool. Verified both in-stock and zero-stock results. Slides 2–4, 7–9. [Maintenance actions](../api/plant_actions.py)
- [x] **Read-back confirmation gate.** Added an explicit-confirmation gate for draft audio and a subsequent standalone yes, plus console confirmation, editing, and cancellation. Verified locally that an early, negative, or ambiguous response cannot submit the draft. Gemini Live read back the mock draft, accepted a separate synthetic “Yes, confirm,” and spoke the ID of the single persisted PostgreSQL row. Slides 2–7, 9. [Gateway](../api/voice.py) · [Regression tests](../tests/test_plant_voice.py)
- [x] **Live troubleshooting and escalation acceptance.** Gemini Live called the knowledge tool and spoke a grounded response for the E-204 demo with two Plant-only citations and HIGH confidence. An unsupported alarm returned `NO_SOURCES` and a spoken offer to draft a mock work order. Slides 3 and 5. [Voice tools](../api/voice.py)

## Demo and pilot metrics

- [ ] **Shop-floor demo run.** Separate synthetic English tests verified live interruption against recorded industrial noise, spoken citations, and a spoken read-back and confirmation that created a single mock work order. Record the full browser demo with a mixed-language operator report. Slides 4–6, 11. [Recording](demo/industrial-workshop-ambience.mp3) · [Demo walkthrough](plant-voice-pilot.md)
- [x] **Voice latency instrumentation.** Added first-audio and voice-turn p50 and p95 reporting alongside backend `latency_ms`. The gateway starts timing from Google’s activity-start event when available, or the first input transcript. Verified samples from live work-order and interruption tests. Aggregate results remain part of the pilot report. Slides 6 and 11. [Voice console](../ui-react/src/pages/Voice.jsx) · [Report script](../scripts/plant_pilot_report.py)
- [ ] **Measured pilot outcomes.** Added export and reporting for language coverage, outcome, time to outcome, Precision@5, Recall@5, MRR, and cost per resolved query. Verified report calculations on sample input. Actual pilot results and billed costs are pending. Slide 11. [Metrics workflow](plant-voice-pilot.md) · [Report script](../scripts/plant_pilot_report.py)

## Planned upgrades and bonus

- [x] **BGE-M3 trial.** Added unprefixed query support and a startup check that prevents reusing incompatible Qdrant vector dimensions. Indexed the five Plant demo records in an isolated 1,024-dimensional Qdrant collection. English, Hindi, Tamil, Hinglish, and Tanglish test queries each found the CNC manual or matching ticket among the first three dense results. The upgrade is opt-in. Slide 8. [Upgrade steps](plant-voice-pilot.md)
- [x] **Google Cloud deployment configuration.** Added a Docker build and GKE Autopilot manifests for the Cloud SQL proxy, Memorystore settings, persistent Qdrant, and the authenticated voice gateway. Documented Cloud Monitoring and validated manifest structure locally. The cloud environment still needs provisioning and deployment validation. Slides 8 and 10. [GKE deployment](../deploy/gke/README.md)
- [x] **Spoken knowledge draft and admin review.** Added the voice tool and PostgreSQL queue for machine, symptom, and steps. Verified role checks, review, and export of an approved draft for normal ingestion. The live capture uses the same Gemini session as the rest of the pilot. Slide 11. [Review service](../api/plant_knowledge.py) · [Admin panel](../ui-react/src/components/PlantKnowledgeAdmin.jsx)
