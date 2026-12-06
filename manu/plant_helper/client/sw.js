// Service worker: the app shell loads with no network. The socket and the sync POST are never cached.
const SHELL = 'shell-v3', FIG = 'figures-v1';
const CORE = ["./", "./index.html", "./wake.js", "./voice.js", "./offline.js", "./lib/jsm/postprocessing/EffectComposer.js", "./lib/jsm/postprocessing/MaskPass.js", "./lib/jsm/postprocessing/OutputPass.js", "./lib/jsm/postprocessing/Pass.js", "./lib/jsm/postprocessing/RenderPass.js", "./lib/jsm/postprocessing/ShaderPass.js", "./lib/jsm/postprocessing/UnrealBloomPass.js", "./lib/jsm/shaders/CopyShader.js", "./lib/jsm/shaders/LuminosityHighPassShader.js", "./lib/jsm/shaders/OutputShader.js", "./lib/three.module.min.js"];
const HEAVY = ["./vendor/ort/ort-wasm-simd-threaded.jsep.mjs", "./vendor/ort/ort-wasm-simd-threaded.jsep.wasm", "./vendor/ort/ort.min.mjs", "./vendor/oww/WakeWordEngine.js", "./vendor/oww/index.js", "./vendor/oww/models/embedding_model.onnx", "./vendor/oww/models/hey_mycroft_v0.1.onnx", "./vendor/oww/models/melspectrogram.onnx", "./vendor/oww/models/silero_vad.onnx"];    // wake models + onnx runtime (~17 MB): fetched after activation, never blocking it

self.addEventListener('install', e => { e.waitUntil(caches.open(SHELL).then(c => Promise.all(CORE.map(a => c.add(a).catch(() => {})))).then(() => self.skipWaiting())); });
self.addEventListener('activate', e => { e.waitUntil(self.clients.claim().then(() => { caches.open(SHELL).then(c => HEAVY.forEach(a => c.add(a).catch(() => {}))); })); });
self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || u.pathname.startsWith('/offline/') || u.pathname.startsWith('/voice/') || u.pathname.startsWith('/console')) return;
  if (u.pathname.includes('/figures/')) { e.respondWith(caches.open(FIG).then(async c => (await c.match(r)) || fetch(r).catch(() => new Response('', { status: 504 })))); return; }
  if (u.origin !== location.origin) return;
  e.respondWith(caches.open(SHELL).then(async c => {                       // stale-while-revalidate for everything else of ours
    const nav = r.mode === 'navigate';                        // ?token=…&machine=… must not defeat the cache
    const hit = (await c.match(r, { ignoreSearch: nav })) || (nav ? await c.match('./index.html') : null), net = fetch(r).then(res => { if (res.ok) c.put(r, res.clone()); return res; }).catch(() => null);
    return hit || (await net) || new Response('offline', { status: 503 });
  }));
});