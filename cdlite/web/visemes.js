// Speech visemes from analyser data: RMS gate plus formant resonance scoring.
// Pure and DOM-free so the same module runs in the browser and under Node tests.

const clamp01 = (v) => Math.min(1, Math.max(0, Number(v) || 0));

export const VISEME_NAMES = ["aa", "ee", "ih", "oh", "ou"];
export const FORMANTS = {
  aa: [750, 1200],
  ee: [500, 2000],
  ih: [300, 2500],
  oh: [500, 900],
  ou: [350, 700],
};

const RMS_GATE = 0.007;
const LEVEL_GAIN = 9;
const SUM_CAP = 0.85;
const HISS_REDUCTION = 0.75;
const HISS_HZ = 3500;
const ATTACK_TAU_S = 0.045;
const RELEASE_TAU_S = 0.09;

export class SpeechVisemeSampler {
  constructor() {
    this.reset();
  }

  reset() {
    this._visemes = { aa: 0, ee: 0, ih: 0, oh: 0, ou: 0 };
  }

  sample(timeDomain, freqDb, sampleRate, fftSize, dt) {
    const dtSec = Number.isFinite(dt) && dt > 0 ? Math.min(dt, 0.5) : 1 / 60;

    let rms = 0;
    if (timeDomain && timeDomain.length) {
      let sum = 0;
      for (let i = 0; i < timeDomain.length; i += 1) {
        const v = Number(timeDomain[i]) || 0;
        sum += v * v;
      }
      rms = Math.sqrt(sum / timeDomain.length);
    }

    const targets = { aa: 0, ee: 0, ih: 0, oh: 0, ou: 0 };
    let level = 0;

    if (rms > RMS_GATE) {
      level = clamp01((rms - RMS_GATE) * LEVEL_GAIN);

      let hissRatio = 0;
      const shares = {};
      let cubedSum = 0;

      if (freqDb && freqDb.length && sampleRate > 0 && fftSize > 0) {
        const binWidth = sampleRate / fftSize;
        const magAt = (bin) => {
          const db = Number(freqDb[bin]);
          return Number.isFinite(db) ? Math.pow(10, db / 20) : 0;
        };
        const resonance = (freq) => {
          const center = Math.round(freq / binWidth);
          const radius = Math.max(2, Math.round((0.1 * freq) / binWidth));
          let peak = 0;
          const lo = Math.max(0, center - radius);
          const hi = Math.min(freqDb.length - 1, center + radius);
          for (let bin = lo; bin <= hi; bin += 1) peak = Math.max(peak, magAt(bin));
          return peak;
        };

        for (const name of VISEME_NAMES) {
          const [f1, f2] = FORMANTS[name];
          const score = Math.sqrt(resonance(f1) * resonance(f2));
          const cubed = score * score * score;
          shares[name] = cubed;
          cubedSum += cubed;
        }

        let total = 0;
        let high = 0;
        for (let bin = 0; bin < freqDb.length; bin += 1) {
          const freq = bin * binWidth;
          if (freq < 100) continue;
          const mag = magAt(bin);
          total += mag;
          if (freq >= HISS_HZ) high += mag;
        }
        hissRatio = total > 0 ? clamp01(high / total) : 0;
      }

      if (cubedSum > 0) {
        for (const name of VISEME_NAMES) shares[name] /= cubedSum;
      } else {
        for (const name of VISEME_NAMES) shares[name] = 1 / VISEME_NAMES.length;
      }

      const voicedOpening = level * (1 - HISS_REDUCTION * hissRatio);
      const opening = Math.min(voicedOpening, level * SUM_CAP);
      for (const name of VISEME_NAMES) targets[name] = shares[name] * opening;
    }

    for (const name of VISEME_NAMES) {
      const cur = this._visemes[name];
      const target = targets[name];
      const tau = target > cur ? ATTACK_TAU_S : RELEASE_TAU_S;
      const alpha = 1 - Math.exp(-dtSec / tau);
      let next = cur + (target - cur) * alpha;
      if (Math.abs(target - next) < 1e-6) next = target;
      this._visemes[name] = clamp01(next);
    }

    return { level, visemes: { ...this._visemes } };
  }
}
