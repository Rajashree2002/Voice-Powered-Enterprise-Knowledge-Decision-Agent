// Gemini Live voice <-> plant brain <-> worker UI.
// The browser talks straight to Gemini (one-time token); every plant fact and every Yes goes through our server's brain.
// The UI only renders: this file turns voice activity and brain events into the same events the old UI already understood.
const WS = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained?access_token=";
const SILENCE_MS = 400, IDLE_MS = 45000;
const b64 = buf => { let s = ""; const a = new Uint8Array(buf); for (let i = 0; i < a.length; i += 0x8000) s += String.fromCharCode.apply(null, a.subarray(i, i + 0x8000)); return btoa(s); };
const post = async (base, path, body) => { const r = await fetch(base + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); const j = await r.json(); if (!r.ok) throw new Error(j.error || path + " failed"); return j; };

export function createBridge({ apply, base, machine, foot }) {
  const sid = sessionStorage.getItem("manu_sid") || "";
  let S = { sid, ws: null, micCtx: null, outCtx: null, stream: null, node: null, nextTime: 0, playing: new Set(), cfg: null,
            heard: "", workerLine: "", agentLine: "", firstAudio: false, calls: 0, settle: "listening", pendingConfirm: null,
            idle: null, live: false, starting: null };
  const ui = ev => apply(ev, base, null);
  const state = st => ui({ type: "state", state: st });
  const closeViewSoon = ms => { clearTimeout(S.viewTimer); S.viewTimer = setTimeout(() => { if (S.viewShown && !S.busy) { S.viewShown = false; ui({ type: "manual_close" }); } }, ms); };
  const touch = () => { clearTimeout(S.idle); S.idle = setTimeout(() => { if (S.settle !== "confirming") stop(); }, IDLE_MS); };

  function playPcm(data) {
    if (!S.outCtx) return;
    const bin = atob(data), n = bin.length >> 1, f = new Float32Array(n);
    for (let i = 0; i < n; i++) { let v = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8); if (v >= 0x8000) v -= 0x10000; f[i] = v / 0x8000; }
    const buf = S.outCtx.createBuffer(1, n, 24000); buf.copyToChannel(f, 0);
    const src = S.outCtx.createBufferSource(); src.buffer = buf; src.connect(S.outCtx.destination);
    S.nextTime = Math.max(S.nextTime, S.outCtx.currentTime + 0.02); src.start(S.nextTime); S.nextTime += buf.duration;
    S.playing.add(src); src.onended = () => S.playing.delete(src);
  }
  const stopPlayback = () => { S.playing.forEach(s => { try { s.stop(); } catch {} }); S.playing.clear(); S.nextTime = 0; };

  // Brain events -> the UI's own renderer (step / figure / gate / work order). State and captions are driven by the voice instead.
  function brainEvents(list) {
    for (const e of list || []) {
      if (e.type === "state") { if (["showing", "confirming", "listening"].includes(e.state)) S.settle = e.state; continue; }
      if (e.type === "caption") continue;
      if (e.type === "figure") S.keepFigure = !!e.figure_id;
      if (e.type === "confirm_required") S.pendingConfirm = e;
      if (e.type === "action_result") { S.pendingConfirm = null; S.settle = "listening"; }
      if (e.type === "manual_view") { S.keepFigure = true; S.viewShown = true; clearTimeout(S.viewTimer); }   // e.g. the spares-below-minimum table
      ui(e);
    }
  }
  function finish() {
    clearTimeout(S.endTimer); S.ending = false; S.viewShown = false;
    ui({ type: "manual_close" }); S.keepFigure = false; S.pendingConfirm = null; S.busy = false;
    const sidNow = sessionStorage.getItem("manu_sid") || (S.cfg && S.cfg.sid) || "";
    post(base, "/event", { sid: sidNow, type: "end", machine }).catch(() => {});
    stop();                                              // closes the microphone and the Gemini session, then the orb rests
  }
  function settleNow() {
    if (S.ending) { finish(); return; }
    // after the turn: showing (manual figure on screen), confirming (waiting for yes), or just listening
    if (S.pendingConfirm) { state("confirming"); if (S.pendingConfirm) ui({ ...S.pendingConfirm }); }
    else if (S.keepFigure) state("showing");
    else state("listening");
  }
  const speakingState = () => S.pendingConfirm ? "confirming" : S.keepFigure ? "speakshow" : "speaking";

  function caption(whose, text, partial) { ui({ type: "caption", whose, text, partial }); }

  async function onToolCall(tc) {
    const out = [];
    state("thinking");
    for (const fc of tc.functionCalls || []) {
      if (fc.name === "end_conversation") {                  // the voice says goodbye, then everything closes: pictures, microphone, session
        S.ending = true; clearTimeout(S.endTimer); S.endTimer = setTimeout(() => finish(), 9000);
        out.push({ id: fc.id, name: fc.name, response: { ok: true, note: "Say your short goodbye now; the screen closes after it." } });
        continue;
      }
      if (fc.name === "show_manual") {                       // read-only: put a table / figure / page on the screen
        try {
          const j = await post(base, "/show", { sid: (S.cfg && S.cfg.sid) || "", query: (fc.args && fc.args.query) || "", want: (fc.args && fc.args.want) || "" });
          if (j.items && j.items.length) { S.keepFigure = true; S.viewShown = true; clearTimeout(S.viewTimer); ui({ type: "manual_view", items: j.items }); }
          out.push({ id: fc.id, name: fc.name, response: { found: j.found, on_screen: (j.items || []).map(i => i.kind + ": " + i.title), note: j.found ? "It is now on the worker's screen." : "Nothing matching exists in the manuals; do not claim anything is on screen." } });
        } catch { out.push({ id: fc.id, name: fc.name, response: { found: false, error: "display unavailable" } }); }
        continue;
      }
      if (fc.name === "search_manuals") {
        try { const j = await post(base, "/search", { query: (fc.args && fc.args.query) || "" }); out.push({ id: fc.id, name: fc.name, response: { passages: j.passages || [], parts: j.parts || [] } }); }
        catch { out.push({ id: fc.id, name: fc.name, response: { passages: [], error: "search unavailable" } }); }
        continue;
      }
      const text = (fc.args && fc.args.text) || "";
      // Safety: a call counts only if Gemini's own transcript (or the typed box) shows NEW worker speech since the last accepted call.
      const t0 = performance.now(); while (!S.heard.trim() && performance.now() - t0 < 700) await new Promise(r => setTimeout(r, 50));
      if (!S.heard.trim()) {
        out.push({ id: fc.id, name: fc.name, response: { say: "", ignored: true, note: "No new worker speech, so this call was ignored. Do not call ask_plant again. If you were answering a question, answer it now from the result you already have, or use search_manuals for a follow-up lookup. If the worker said nothing, say nothing." } });
        continue;
      }
      const spoken = S.heard.trim(); S.heard = "";
      try {
        const j = await post(base, "/turn", { sid: S.cfg.sid, text, english: (fc.args && fc.args.english) || "", heard: spoken, machine });
        brainEvents(j.ui_events); S.busy = !!j.in_progress; if (S.viewShown && !S.busy) closeViewSoon(8000);
        if (j.confirm) S.pendingConfirm = S.pendingConfirm || { type: "confirm_required", ...j.confirm };
        else if (!(j.ui_events || []).some(e => e.type === "confirm_required")) S.pendingConfirm = null;
        out.push({ id: fc.id, name: fc.name, response: { say: j.say, verbatim: j.verbatim, in_progress: j.in_progress, passages: j.passages || [], parts: j.parts || [] } });
      } catch (e) {
        out.push({ id: fc.id, name: fc.name, response: { say: "I cannot reach the plant system right now. Please try again.", verbatim: true } });
      }
    }
    if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ toolResponse: { functionResponses: out } }));
  }

  function onMsg(m) {
    if (m.setupComplete) { S.live = true; state(S.settle === "confirming" ? "confirming" : "listening"); touch(); return; }
    if (m.toolCall) { onToolCall(m.toolCall); return; }
    const sc = m.serverContent; if (!sc) return;
    if (sc.interrupted) { stopPlayback(); S.firstAudio = false; }
    if (sc.inputTranscription?.text) {
      if (S.agentLine) { S.agentLine = ""; }
      if (S.viewShown && !S.busy && !S.workerLine) { S.viewShown = false; ui({ type: "manual_close" }); }
      S.heard += sc.inputTranscription.text; S.workerLine += sc.inputTranscription.text;
      caption("worker", S.workerLine, true); if (!S.firstAudio) state("listening"); touch();
    }
    for (const p of sc.modelTurn?.parts || []) if (p.inlineData?.data) {
      if (!S.firstAudio) { S.firstAudio = true; state(speakingState()); }
      playPcm(p.inlineData.data);
    }
    if (sc.outputTranscription?.text) { S.workerLine = ""; S.agentLine += sc.outputTranscription.text; caption("agent", S.agentLine, true); }
    if (sc.turnComplete) {
      if (S.agentLine) caption("agent", S.agentLine, false);
      S.agentLine = ""; S.workerLine = ""; S.firstAudio = false;
      const wait = Math.max(0, (S.nextTime - (S.outCtx ? S.outCtx.currentTime : 0)) * 1000);   // let the last audio finish before the orb settles
      setTimeout(() => { if (!S.firstAudio) settleNow(); }, wait + 150); touch();
      if (S.viewShown && !S.busy) closeViewSoon(wait + 25000);        // the ask is over: the picture goes away by itself
    }
  }

  async function start({ mic = true } = {}) {
    if (S.live) return true;
    if (S.starting) return S.starting;
    S.starting = (async () => {
      try {
        const cfg = await post(base, "/token", { sid: sessionStorage.getItem("manu_sid") || "", machine });
        sessionStorage.setItem("manu_sid", cfg.sid); S.cfg = cfg;
        S.outCtx = new AudioContext({ sampleRate: 24000 });
        let micOk = false;
        if (mic) {
          try {
            S.micCtx = new AudioContext({ sampleRate: 16000 });
            S.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
            await S.micCtx.audioWorklet.addModule("capture-worklet.js"); micOk = true;
          } catch { if (foot) foot("No microphone — you can type below"); }
        }
        await new Promise((resolve, reject) => {
          const ws = new WebSocket(WS + encodeURIComponent(cfg.token)); S.ws = ws;
          ws.onopen = () => ws.send(JSON.stringify({ setup: {
            model: "models/" + cfg.model,
            generationConfig: { responseModalities: ["AUDIO"], speechConfig: { voiceConfig: { prebuiltVoiceConfig: { voiceName: "Kore" } } } },
            systemInstruction: { parts: [{ text: cfg.systemInstruction }] },
            tools: cfg.tools.map(t => ({ functionDeclarations: t.function_declarations })),
            realtimeInputConfig: { automaticActivityDetection: { endOfSpeechSensitivity: "END_SENSITIVITY_HIGH", silenceDurationMs: SILENCE_MS, prefixPaddingMs: 100 } },
            inputAudioTranscription: {}, outputAudioTranscription: {} } }));
          ws.onmessage = async e => {
            const m = JSON.parse(typeof e.data === "string" ? e.data : await e.data.text());
            if (m.setupComplete) {
              if (micOk) {
                const src = S.micCtx.createMediaStreamSource(S.stream); S.node = new AudioWorkletNode(S.micCtx, "capture"); src.connect(S.node);
                S.node.port.onmessage = ev => { if (ws.readyState === 1) ws.send(JSON.stringify({ realtimeInput: { audio: { data: b64(ev.data), mimeType: "audio/pcm;rate=16000" } } })); };
              }
              resolve();
            }
            onMsg(m);
          };
          ws.onerror = () => reject(new Error("Connection error"));
          ws.onclose = () => { const was = S.live; cleanup(); if (was) state("resting"); };
        });
        post(base, "/event", { sid: cfg.sid, type: "wake", machine }).catch(() => {});
        return micOk || true;
      } catch (e) { if (foot) foot("Could not start voice: " + e.message); cleanup(); return false; }
      finally { S.starting = null; }
    })();
    return S.starting;
  }

  function cleanup() {
    clearTimeout(S.idle);
    try { S.node && S.node.disconnect(); } catch {} S.stream && S.stream.getTracks().forEach(t => t.stop());
    try { S.micCtx && S.micCtx.close(); } catch {} try { S.outCtx && S.outCtx.close(); } catch {}
    stopPlayback(); try { S.ws && S.ws.readyState <= 1 && S.ws.close(1000); } catch {}
    S.ws = S.node = S.stream = S.micCtx = S.outCtx = null; S.live = false; S.heard = ""; S.workerLine = ""; S.agentLine = "";
  }
  function stop() { const was = S.live; cleanup(); if (was) state("resting"); }

  // typed words: same path as speech (the box stands in for the microphone)
  async function sendText(t) {
    if (!(await start({ mic: false }))) return;
    S.heard = (S.heard + " " + t).trim(); S.workerLine = t; caption("worker", t, false); state("thinking");
    S.ws.send(JSON.stringify({ realtimeInput: { text: t } })); touch();
  }

  // the on-screen Yes / Not yet: through the same gate as a spoken yes, then the voice tells the outcome
  async function button(kind, token) {
    try {
      const sidNow = sessionStorage.getItem("manu_sid") || (S.cfg && S.cfg.sid) || "";
      const j = await post(base, "/event", { sid: sidNow, type: kind, draft_token: token, machine });
      S.pendingConfirm = null; brainEvents(j.ui_events);
      state(S.settle === "confirming" ? "confirming" : "listening");
      if (j.say) {
        caption("agent", j.say, false);
        if (await start({ mic: false })) S.ws.send(JSON.stringify({ realtimeInput: { text: "[The worker pressed " + (kind === "ui_confirm" ? "Yes" : "Not yet") + " on the screen. Say this to the worker now, faithfully and in their language, nothing added: " + j.say + "]" } }));
      }
      settleNow();
    } catch (e) { if (foot) foot("Could not reach the plant system"); }
  }

  const clearView = () => { S.keepFigure = false; S.viewShown = false; clearTimeout(S.viewTimer); };
  // the End button: same as the worker saying they are done. The brain forgets the walkthrough and cancels (never confirms) an open draft.
  function end() {
    if (S.live || S.starting) { finish(); return; }
    S.keepFigure = false; S.pendingConfirm = null; S.busy = false; S.viewShown = false; S.settle = "listening";
    const sidNow = sessionStorage.getItem("manu_sid") || (S.cfg && S.cfg.sid) || "";
    if (sidNow) post(base, "/event", { sid: sidNow, type: "end", machine }).catch(() => {});
    ui({ type: "manual_close" }); state("resting");
  }
  return { start, stop, end, sendText, button, clearView, get live() { return S.live; } };
}
