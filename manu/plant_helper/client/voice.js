// Client voice. Two paths, chosen by the server's `config.voice` event. Neither decides anything;
// both only carry the worker's words up and (for 'browser') speak our captions out.
const LANGS = { en: 'en-IN', ta: 'ta-IN', hi: 'hi-IN' };

export function browserVoice({ send, lang = 'en', SR = window.SpeechRecognition || window.webkitSpeechRecognition,
                               synth = window.speechSynthesis, Utter = window.SpeechSynthesisUtterance } = {}) {
  let rec = null, on = false, speaking = false;
  const hasSR = !!SR;
  function start() {
    if (!hasSR || on) return hasSR;
    rec = new SR(); rec.lang = LANGS[lang] || lang; rec.interimResults = true; rec.continuous = true;
    rec.onresult = (ev) => {
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const r = ev.results[i], text = r[0].transcript.trim(); if (!text) continue;
        if (!r.isFinal && speaking) { speaking = false; try { synth.cancel(); } catch (e) {} send({ type: 'barge_in' }); }   // talking over it
        send({ type: 'transcript', text, partial: !r.isFinal });
      }
    };
    rec.onend = () => { if (on) { try { rec.start(); } catch (e) {} } };
    rec.onerror = () => {};
    on = true; try { rec.start(); } catch (e) {} return true;
  }
  function stop() { on = false; try { rec && rec.stop(); } catch (e) {} try { synth.cancel(); } catch (e) {} }
  function say(text) {
    if (!synth || !Utter || !text) return;
    const u = new Utter(text); u.lang = LANGS[lang] || lang; speaking = true; u.onend = () => { speaking = false; }; synth.speak(u);
  }
  return { kind: 'browser', start, stop, say, setLang(l) { lang = l; if (on) { stop(); start(); } }, get available() { return hasSR; } };
}

// Gemini path: mic -> 16 kHz PCM16 binary frames up; 0x01-prefixed PCM16 24 kHz frames down -> speakers.
const CAPTURE = `class C extends AudioWorkletProcessor{constructor(){super();this.b=new Int16Array(800);this.n=0;}
process(i){const x=i[0][0];if(x){for(let k=0;k<x.length;k++){const s=Math.max(-1,Math.min(1,x[k]));this.b[this.n++]=s<0?s*32768:s*32767;
if(this.n===800){const o=this.b.slice().buffer;this.port.postMessage(o,[o]);this.n=0;}}}return true;}}
registerProcessor('cap',C);`;

// Browsers keep audio muted until the person has touched the page. The wake word is spoken, not touched,
// so unlock the speaker on the first click, tap or key press and keep that one context for every reply.
let unlocked = null;
if (typeof window !== 'undefined' && window.AudioContext) {
  const unlock = () => {
    try { unlocked = unlocked || new window.AudioContext({ sampleRate: 24000 }); unlocked.resume(); } catch (e) {}
    if (unlocked && unlocked.state === 'running') for (const ev of ['pointerdown', 'keydown', 'touchstart']) window.removeEventListener(ev, unlock, true);
  };
  for (const ev of ['pointerdown', 'keydown', 'touchstart']) window.addEventListener(ev, unlock, true);
}

export function geminiVoice({ ws, AC = window.AudioContext } = {}) {
  let ctx = null, node = null, stream = null, playCtx = (AC === window.AudioContext ? unlocked : null), t = 0, sources = [];
  async function start() {
    if (ctx) return true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
      playCtx = playCtx || new AC({ sampleRate: 24000 });          // created here, inside the wake/tap gesture, or the browser keeps it muted
      try { await playCtx.resume(); } catch (e) {}
      ctx = new AC({ sampleRate: 16000 });
      await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([CAPTURE], { type: 'application/javascript' })));
      node = new AudioWorkletNode(ctx, 'cap'); ctx.createMediaStreamSource(stream).connect(node);
      node.port.onmessage = (e) => { if (ws.readyState === 1) ws.send(e.data); };
      return true;
    } catch (e) { return false; }
  }
  function play(buf) {                       // buf: ArrayBuffer without the 0x01 prefix
    playCtx = playCtx || new AC({ sampleRate: 24000 });
    if (playCtx.state === 'suspended') playCtx.resume();
    const i16 = new Int16Array(buf.slice(0, buf.byteLength - (buf.byteLength % 2))), f = new Float32Array(i16.length);
    for (let k = 0; k < i16.length; k++) f[k] = i16[k] / 32768;
    const ab = playCtx.createBuffer(1, f.length, 24000); ab.copyToChannel(f, 0);
    const s = playCtx.createBufferSource(); s.buffer = ab; s.connect(playCtx.destination);
    t = Math.max(t, playCtx.currentTime); s.start(t); t += ab.duration; sources.push(s); s.onended = () => { sources = sources.filter(x => x !== s); };
  }
  function flush() { sources.forEach(s => { try { s.stop(); } catch (e) {} }); sources = []; t = 0; }   // barge-in
  function stop() { flush(); try { node && node.disconnect(); } catch (e) {} stream && stream.getTracks().forEach(x => x.stop()); try { ctx && ctx.close(); } catch (e) {} ctx = node = stream = null; }
  return { kind: 'gemini', start, stop, play, flush, say() {} };
}

// Direct path: this browser talks to Gemini Live itself with a short-lived token from our server (POST /voice/token).
// Gemini is still only ears and mouth. Its transcript of the worker goes to OUR server as an ordinary `transcript`;
// our server's reply caption comes back and is handed to Gemini to read out. Gemini's own answers are never played.
const b64ToBuf = (b) => { const bin = atob(b), u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u.buffer; };
const bufToB64 = (buf) => { let s = ''; const u = new Uint8Array(buf); for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000)); return btoa(s); };
const SDK = 'https://cdn.jsdelivr.net/npm/@google/genai/+esm';

export function geminiDirectVoice({ send, base, token, bargeIn = false, AC = window.AudioContext, onStatus = () => {} } = {}) {
  let session = null, ctx = null, node = null, stream = null, playCtx = unlocked, t = 0, sources = [];
  let buf = '', finalH = null, speaking = false, autoActive = false, expectInterrupt = false, speakTimer = null, ready = null;

  const flushPlayback = () => { sources.forEach(s => { try { s.stop(); } catch (e) {} }); sources = []; t = 0; };
  const endSpeaking = () => { speaking = false; clearTimeout(speakTimer); };
  function play(b64) {
    playCtx = playCtx || new AC({ sampleRate: 24000 });
    if (playCtx.state === 'suspended') playCtx.resume();
    const raw = b64ToBuf(b64), i16 = new Int16Array(raw.slice(0, raw.byteLength - (raw.byteLength % 2))), f = new Float32Array(i16.length);
    for (let k = 0; k < i16.length; k++) f[k] = i16[k] / 32768;
    const ab = playCtx.createBuffer(1, f.length, 24000); ab.copyToChannel(f, 0);
    const s = playCtx.createBufferSource(); s.buffer = ab; s.connect(playCtx.destination);
    t = Math.max(t, playCtx.currentTime); s.start(t); t += ab.duration; sources.push(s); s.onended = () => { sources = sources.filter(x => x !== s); };
  }
  const finalNow = () => { const text = buf.trim(); buf = ''; if (text) send({ type: 'transcript', text, partial: false }); };

  function onMessage(m) {
    if (m.setupComplete && ready) { ready.resolve(true); ready = null; }
    const sc = m.serverContent; if (!sc) return;
    if (sc.inputTranscription && sc.inputTranscription.text) {
      buf += sc.inputTranscription.text; send({ type: 'transcript', text: buf.trim(), partial: true });
      clearTimeout(finalH); finalH = setTimeout(finalNow, 450);                       // the words stop arriving well before Gemini starts its own reply
    }
    const modelOut = !!sc.modelTurn || !!(sc.outputTranscription && sc.outputTranscription.text);
    if (modelOut && !speaking) { autoActive = true; clearTimeout(finalH); finalNow(); }  // Gemini's own reply: never voiced
    if (sc.modelTurn && speaking && !expectInterrupt) for (const p of sc.modelTurn.parts || []) if (p.inlineData && p.inlineData.data) play(p.inlineData.data);
    if (sc.interrupted) {
      if (expectInterrupt) expectInterrupt = false;                                    // our line cut off Gemini's own reply
      else if (speaking) { flushPlayback(); endSpeaking(); send({ type: 'barge_in' }); }  // the worker spoke over us
      autoActive = false;
    }
    if (sc.turnComplete) {
      if (speaking && expectInterrupt) expectInterrupt = false;                        // Gemini's own reply ended; ours follows
      else if (speaking) endSpeaking();
      else autoActive = false;
    }
  }

  async function connect() {
    const r = await fetch(base + '/voice/token', { method: 'POST', headers: { authorization: 'Bearer ' + token } });
    if (!r.ok) throw new Error('token ' + r.status + ' ' + (await r.text()).slice(0, 200));
    const cfg = await r.json();
    const { GoogleGenAI } = await import(SDK);
    const ai = new GoogleGenAI({ apiKey: cfg.token, httpOptions: { apiVersion: cfg.api } });
    ready = {}; const up = new Promise((res, rej) => { ready.resolve = res; ready.reject = rej; });
    session = await ai.live.connect({ model: cfg.model, callbacks: {
      onmessage: onMessage,
      onerror: (e) => { onStatus('Gemini voice error: ' + (e && e.message || e)); if (ready) { ready.reject(e); ready = null; } },
      onclose: () => { session = null; endSpeaking(); } },
      config: { responseModalities: ['AUDIO'], systemInstruction: cfg.system,
        speechConfig: { voiceConfig: { prebuiltVoiceConfig: { voiceName: cfg.voice } } },
        inputAudioTranscription: {}, outputAudioTranscription: {},
        realtimeInputConfig: { automaticActivityDetection: { silenceDurationMs: 500 } } } });
    await Promise.race([up, new Promise((_, rej) => setTimeout(() => rej(new Error('Gemini did not answer the setup in 8 s')), 8000))]);
  }

  async function start() {
    if (ctx) return true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    } catch (e) { onStatus('No microphone: ' + (e && e.message || e)); return false; }
    try {
      playCtx = playCtx || new AC({ sampleRate: 24000 }); try { await playCtx.resume(); } catch (e) {}
      await connect();
      ctx = new AC({ sampleRate: 16000 });
      await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([CAPTURE], { type: 'application/javascript' })));
      node = new AudioWorkletNode(ctx, 'cap'); ctx.createMediaStreamSource(stream).connect(node);
      node.port.onmessage = (e) => {
        if (!session || (speaking && !bargeIn)) return;                                 // mute the mic while we talk unless voice barge-in is on: stops it hearing itself
        try { session.sendRealtimeInput({ audio: { data: bufToB64(e.data), mimeType: 'audio/pcm;rate=16000' } }); } catch (err) {}
      };
      return true;
    } catch (e) { onStatus('Gemini voice unavailable: ' + (e && e.message || e)); stop(); return false; }
  }
  async function say(text, verbatim = true) {
    if (!text) return;
    if (!session) { try { await connect(); } catch (e) { onStatus('Gemini voice dropped: ' + (e && e.message || e)); return; } }
    speaking = true; expectInterrupt = autoActive; clearTimeout(speakTimer); speakTimer = setTimeout(endSpeaking, 25000);   // never leave the mic muted
    const mode = verbatim ? 'VERBATIM, in English, exactly:' : "Say, in the worker's language:";
    try { session.sendClientContent({ turns: [{ role: 'user', parts: [{ text: mode + ' ' + text }] }], turnComplete: true }); }
    catch (e) { endSpeaking(); onStatus('Gemini voice dropped: ' + (e && e.message || e)); }
  }
  function stop() {
    clearTimeout(finalH); endSpeaking(); flushPlayback(); buf = '';
    try { node && node.disconnect(); } catch (e) {} stream && stream.getTracks().forEach(x => x.stop()); try { ctx && ctx.close(); } catch (e) {}
    try { session && session.close(); } catch (e) {} ctx = node = stream = session = null;
  }
  return { kind: 'gemini-direct', start, stop, say, flush: flushPlayback };
}