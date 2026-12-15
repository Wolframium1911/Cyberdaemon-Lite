"""Viseme sampler behavior, exercised through Node against the real visemes.js.

The Python tests never reimplement the sampler. They copy visemes.js verbatim
to a ``.mjs`` sibling (only the extension changes, so Node versions without
ES-module syntax detection still load it) and run scenarios in that module.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "cdlite" / "web"
VISEME_JS = WEB_DIR / "visemes.js"

RUNNER_JS = r"""
import { SpeechVisemeSampler } from "./visemes.mjs";

const SR = 48000, FFT = 2048, BINS = FFT / 2 + 1, DT = 1 / 60;
const scenario = process.argv[2];

function freqDb(peaks = [], extra = null) {
  const a = new Float32Array(BINS).fill(-90);
  for (let b = 0; b < BINS; b += 1) {
    const f = (b * SR) / FFT;
    for (const c of peaks) {
      const d = (f - c) / 120;
      a[b] = Math.max(a[b], -28 - 40 * d * d);
    }
    if (extra) a[b] = Math.max(a[b], extra(f, a[b]));
  }
  return a;
}
function timeDb(rms) {
  const a = new Float32Array(FFT);
  const amp = rms * Math.SQRT2;
  for (let i = 0; i < FFT; i += 1) a[i] = amp * Math.sin((2 * Math.PI * 120 * i) / SR);
  return a;
}
function settle(td, fd, frames = 60) {
  const s = new SpeechVisemeSampler();
  let last = null;
  for (let i = 0; i < frames; i += 1) last = s.sample(td, fd, SR, FFT, DT);
  return { level: last.level, visemes: last.visemes };
}
const sumOf = (v) => Object.values(v).reduce((a, b) => a + b, 0);
const withSum = (r) => ({ level: r.level, visemes: r.visemes, sum: sumOf(r.visemes) });

let out;
if (scenario === "silence") {
  out = settle(new Float32Array(FFT), freqDb([]), 5);
} else if (scenario === "aa") {
  out = settle(timeDb(0.12), freqDb([750, 1200]));
} else if (scenario === "ou") {
  out = settle(timeDb(0.12), freqDb([350, 700]));
} else if (scenario === "hiss") {
  const voiced = withSum(settle(timeDb(0.12), freqDb([750, 1200])));
  const hissFd = freqDb([750, 1200], (f, b) => (f >= 3500 && f <= 10000 ? -28 : b));
  const hiss = withSum(settle(timeDb(0.12), hissFd));
  const pureFd = freqDb([], (f, b) => (f >= 3500 ? -28 : b));
  const pureHiss = withSum(settle(timeDb(0.12), pureFd));
  out = { voiced, hiss, pureHiss };
} else if (scenario === "attack") {
  const s = new SpeechVisemeSampler();
  const td = timeDb(0.12), fd = freqDb([750, 1200]);
  const series = [];
  for (let i = 0; i < 10; i += 1) series.push(s.sample(td, fd, SR, FFT, DT).visemes.aa);
  for (let i = 0; i < 50; i += 1) s.sample(td, fd, SR, FFT, DT);
  const release = [];
  const silence = new Float32Array(FFT);
  for (let i = 0; i < 10; i += 1) release.push(s.sample(silence, freqDb([]), SR, FFT, DT).visemes.aa);
  out = { series, release };
} else {
  throw new Error(`unknown scenario ${scenario}`);
}
console.log(JSON.stringify(out));
"""


def run_scenario(name):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required to exercise visemes.js")
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        (base / "visemes.mjs").write_text(VISEME_JS.read_text(encoding="utf-8"), encoding="utf-8")
        (base / "runner.mjs").write_text(RUNNER_JS, encoding="utf-8")
        proc = subprocess.run(
            [node, str(base / "runner.mjs"), name],
            capture_output=True, text=True, timeout=30,
        )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_visemes_silence_all_zero():
    result = run_scenario("silence")
    assert result["level"] == 0
    assert result["visemes"] == {"aa": 0, "ee": 0, "ih": 0, "oh": 0, "ou": 0}


def test_visemes_aa_formants_make_aa_dominant():
    result = run_scenario("aa")
    visemes = result["visemes"]
    assert visemes["aa"] == max(visemes.values())
    assert visemes["aa"] > 0.7
    second = max(v for k, v in visemes.items() if k != "aa")
    assert visemes["aa"] > 10 * second
    assert sum(visemes.values()) <= 0.85 * result["level"] + 1e-6


def test_visemes_ou_formants_make_ou_dominant():
    result = run_scenario("ou")
    visemes = result["visemes"]
    assert visemes["ou"] == max(visemes.values())
    assert visemes["ou"] > 0.7
    second = max(v for k, v in visemes.items() if k != "ou")
    assert visemes["ou"] > 10 * second
    assert sum(visemes.values()) <= 0.85 * result["level"] + 1e-6


def test_visemes_loud_hiss_reduces_opening():
    result = run_scenario("hiss")
    voiced, hiss, pure = result["voiced"], result["hiss"], result["pureHiss"]
    # Same time-domain RMS gate in every case; only the spectrum changes.
    assert hiss["level"] == voiced["level"] == pure["level"]
    assert voiced["sum"] > 0.8
    assert hiss["sum"] < 0.6 * voiced["sum"]
    assert pure["sum"] < 0.5 * voiced["sum"]


def test_visemes_attack_is_monotonic_and_release_decays():
    result = run_scenario("attack")
    series, release = result["series"], result["release"]
    assert all(b > a for a, b in zip(series, series[1:]))
    assert 0 < series[0] < series[-1] <= 0.85 + 1e-6
    assert all(b < a for a, b in zip(release, release[1:]))


def test_viseme_wiring_in_web_js():
    app = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'from "./visemes.js"' in app
    assert "getFloatFrequencyData" in app
    assert "getFloatTimeDomainData" in app
    assert "sampler.sample(" in app
    assert "setVisemes(sampled.visemes)" in app
    # Legacy loudness path stays for compatibility.
    assert "stageApi.setLevel(level)" in app

    stage = (WEB_DIR / "stage.js").read_text(encoding="utf-8")
    assert "export function setVisemes" in stage
    assert "setVisemes: routedVisemes" in stage

    avatar = (WEB_DIR / "avatar.js").read_text(encoding="utf-8")
    assert "export function setVisemes" in avatar
    assert "this.visemePresets" in avatar
    assert "this.lipPeak" in avatar

    module_js = VISEME_JS.read_text(encoding="utf-8")
    assert "document" not in module_js
    assert "window" not in module_js
