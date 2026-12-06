# Training "Hey Mistri"

No custom model ships here. The default is the pretrained `hey_mycroft`, so the wake path can be tested end to end today.

1. Follow the openWakeWord training notebook (github.com/dscripka/openWakeWord, "automatic model training"). It synthesises the phrase with many voices, adds room impulse responses and noise, and trains a small classifier on top of the same frozen embedding model the client already loads.
2. For this plant, add real material: the phrase said by your actual workers (Tamil, Hindi and English accents, with and without ear protection) and recordings of the floor with nobody saying it as negatives. Synthetic voices alone will not match your people.
3. Export `hey_mistri.onnx`, drop it into `client/vendor/oww/models/`, and open the app with `?wake=hey_mistri`. `wake.js` already maps that name.
4. Measure before trusting it: `python -m plant_helper.tools.false_accept <recordings> --keyword hey_mistri`. Choose the threshold from the false-accepts-per-hour you can live with, then check the miss rate with live attempts at the machine. A cold start must not wake the app; the engine is patched for that, and `tests/test_m7_wake.py` checks it.
