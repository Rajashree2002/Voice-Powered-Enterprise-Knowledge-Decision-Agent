// Wake: three ways in, one signal out. Everything here runs on the device; nothing is sent
// to the cloud until `onWake` fires (the server opens its speech engine only on wake/tap).
//   1. openWakeWord (on-device ONNX)   2. tap anywhere   3. a Bluetooth/HID button (keys)
// A custom "Hey Mistri" model is NOT shipped. Until one is trained, KEYWORD defaults to a
// pretrained phrase; see TRAINING.md. Swap by changing `keyword` and dropping the .onnx in models/.
export const MODEL_FILES = { hey_mycroft: 'hey_mycroft_v0.1.onnx', hey_mistri: 'hey_mistri.onnx' };
export const BUTTON_KEYS = new Set(['MediaPlayPause', 'MediaTrackNext', 'AudioVolumeUp', 'Enter', ' ']);

export function createWake({ onWake, keyword = 'hey_mycroft', threshold = 0.6, cooldownMs = 2500,
                             base = new URL('./vendor/oww/models', import.meta.url).href,
                             ortPath = new URL('./vendor/ort/', import.meta.url).href,
                             tapTarget = document.body, keyTarget = window, detectorFactory = null } = {}) {
  let engine = null, off = [], last = -Infinity, mode = 'idle';
  const fire = (via, extra = {}) => {
    const now = performance.now();
    if (now - last < cooldownMs) return false;      // one wake per breath, never a double-open
    last = now; onWake({ via, ...extra }); return true;
  };
  const onTap = (e) => { if (e.target.closest && e.target.closest('input,button,form,a,.gatebar')) return; fire('tap'); };
  const onKey = (e) => { if (e.target && /INPUT|TEXTAREA/.test(e.target.tagName)) return;
                         if (BUTTON_KEYS.has(e.key) || BUTTON_KEYS.has(e.code)) { e.preventDefault(); fire('button', { key: e.key }); } };
  tapTarget.addEventListener('click', onTap); keyTarget.addEventListener('keydown', onKey);
  off.push(() => tapTarget.removeEventListener('click', onTap), () => keyTarget.removeEventListener('keydown', onKey));

  async function listen() {            // start on-device keyword spotting; resolves false if the mic/model is unavailable
    if (engine) return true;
    try {
      engine = detectorFactory ? detectorFactory() : await (async () => {
        const { WakeWordEngine } = await import('./vendor/oww/WakeWordEngine.js');
        return new WakeWordEngine({ keywords: [keyword], modelFiles: MODEL_FILES, baseAssetUrl: base, ortWasmPath: ortPath,
                                    detectionThreshold: threshold, cooldownMs });
      })();
      engine.on('detect', (d) => fire('word', { keyword: d.keyword, score: d.score }));
      engine.on('error', () => { mode = 'tap-only'; });
      await engine.load(); await engine.start(); mode = 'word'; return true;
    } catch (e) { engine = null; mode = 'tap-only'; return false; }   // tap and button still work
  }
  async function pause() { if (engine) { try { await engine.stop(); } catch (e) {} } mode = 'paused'; }   // while the agent is talking? no: echo-cancel instead; this is for explicit mute
  async function resume() { if (engine) { try { await engine.start(); mode = 'word'; } catch (e) { mode = 'tap-only'; } } }
  function close() { off.forEach(f => f()); off = []; if (engine) { try { engine.stop(); } catch (e) {} engine = null; } }
  return { listen, pause, resume, close, fire, get mode() { return mode; } };
}
