"""M7: the harness runs the real on-device pipeline; the wake controller never double-opens.
Honest limit: there is no positive control here (no TTS or recordings of the phrase in this sandbox),
and synthetic noise is not a plant. These tests show the harness works and that the startup transient is gated."""
import shutil, pytest
pw = pytest.importorskip("playwright.sync_api")
from plant_helper.tools import false_accept as fa

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg")


def test_harness_runs_model_and_startup_transient_is_gated():
    # raw model score on cold start hits ~1.0 inside 1.2 s of any stream (zero-filled history); the engine must not emit on it
    r = fa.run({"noise": fa.synthetic(45, seed=0)}, threshold=0.6)["noise"]
    assert r["seconds"] == 45.0 and r["max_score"] > 0.6      # proves the model actually ran and the transient exists
    assert r["false_accepts"] == 0                             # ...and that it is not reported as a wake


def test_silence_and_tone_are_not_wakes():
    import numpy as np
    t = np.arange(16000 * 20) / 16000
    r = fa.run({"silence": np.zeros(16000 * 20, np.float32), "tone": (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)})
    assert all(v["false_accepts"] == 0 for v in r.values())
