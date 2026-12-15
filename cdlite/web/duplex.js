export function createListener({ onSpeechStart, onSpeechEnd, onUtterance, onLevel, isOutputActive }) {
  let running = false;
  let starting = false;
  let paused = false;
  let stream = null;
  let ctx = null;
  let source = null;
  let processor = null;
  let floor = 0.002;
  let inSpeech = false;
  let candidateSince = null;
  let silenceSince = null;
  let speechStartedAt = 0;
  let lastLevelAt = 0;
  let preRoll = [];
  let preRollSamples = 0;
  let utterance = [];
  let resumeOnGesture = null;

  function resetDetection() {
    inSpeech = false;
    candidateSince = null;
    silenceSince = null;
    speechStartedAt = 0;
    preRoll = [];
    preRollSamples = 0;
    utterance = [];
  }

  function outputActive() {
    try {
      return Boolean(isOutputActive && isOutputActive());
    } catch {
      return false;
    }
  }

  function pushPreRoll(chunk) {
    preRoll.push(chunk);
    preRollSamples += chunk.length;
    const maxSamples = Math.round((ctx ? ctx.sampleRate : 48000) * 400 / 1000);
    while (preRollSamples > maxSamples && preRoll.length > 1) {
      preRollSamples -= preRoll.shift().length;
    }
  }

  function downsample(samples, fromRate, toRate = 16000) {
    if (fromRate === toRate) return samples;
    const ratio = fromRate / toRate;
    const outLength = Math.floor(samples.length / ratio);
    const out = new Float32Array(outLength);
    for (let i = 0; i < outLength; i += 1) {
      const pos = i * ratio;
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const next = idx + 1 < samples.length ? samples[idx + 1] : samples[idx];
      out[i] = samples[idx] * (1 - frac) + next * frac;
    }
    return out;
  }

  function encodeWav(samples, sampleRate = 16000) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const text = (offset, value) => {
      for (let i = 0; i < value.length; i += 1) view.setUint8(offset + i, value.charCodeAt(i));
    };
    text(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    text(8, "WAVE");
    text(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    text(36, "data");
    view.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i += 1) {
      const clamped = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(44 + i * 2, Math.round(clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff), true);
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  function finishUtterance(endMs) {
    const startedAt = speechStartedAt;
    const chunks = utterance;
    inSpeech = false;
    candidateSince = null;
    silenceSince = null;
    speechStartedAt = 0;
    utterance = [];
    if (onSpeechEnd) onSpeechEnd();
    if (endMs - startedAt < 350) return;
    let total = 0;
    for (const chunk of chunks) total += chunk.length;
    if (!total) return;
    const merged = new Float32Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }
    const blob = encodeWav(downsample(merged, ctx ? ctx.sampleRate : 48000));
    if (onUtterance) onUtterance(blob, (endMs - startedAt) / 1000);
  }

  function handleBuffer(data) {
    const at = performance.now();
    let sum = 0;
    for (let i = 0; i < data.length; i += 1) sum += data[i] * data[i];
    const rms = Math.sqrt(sum / data.length);
    if (at - lastLevelAt >= 40) {
      lastLevelAt = at;
      if (onLevel) onLevel(Math.min(1, rms * 6));
    }
    const chunk = data.slice();
    const output = outputActive();
    if (!inSpeech) {
      const startThreshold = output ? Math.max(floor * 6, 0.04) : Math.max(floor * 3, 0.012);
      if (rms >= startThreshold) {
        if (candidateSince === null) candidateSince = at;
        pushPreRoll(chunk);
        const neededMs = output ? 300 : 150;
        if (at - candidateSince >= neededMs) {
          inSpeech = true;
          speechStartedAt = candidateSince;
          silenceSince = null;
          utterance = preRoll.slice();
          preRoll = [];
          preRollSamples = 0;
          if (onSpeechStart) onSpeechStart();
        }
      } else {
        candidateSince = null;
        pushPreRoll(chunk);
        floor = Math.max(0.002, floor + (rms - floor) * 0.02);
      }
      return;
    }
    utterance.push(chunk);
    const endThreshold = Math.max(floor * 2, 0.008);
    if (rms < endThreshold) {
      if (silenceSince === null) silenceSince = at;
      if (at - silenceSince >= 700) {
        finishUtterance(silenceSince);
        return;
      }
    } else {
      silenceSince = null;
    }
    if (at - speechStartedAt >= 30000) finishUtterance(at);
  }

  function removeGestureResume() {
    if (resumeOnGesture && typeof document !== "undefined") {
      document.removeEventListener("pointerdown", resumeOnGesture);
      document.removeEventListener("keydown", resumeOnGesture);
    }
    resumeOnGesture = null;
  }

  function teardown() {
    removeGestureResume();
    if (processor) {
      processor.onaudioprocess = null;
      try { processor.disconnect(); } catch { /* already disconnected */ }
      processor = null;
    }
    if (source) {
      try { source.disconnect(); } catch { /* already disconnected */ }
      source = null;
    }
    if (stream) {
      stream.getTracks().forEach((track) => { try { track.stop(); } catch { /* already stopped */ } });
      stream = null;
    }
    if (ctx) {
      const closing = ctx;
      ctx = null;
      closing.close().catch(() => {});
    }
  }

  async function start() {
    if (running || starting) return;
    starting = true;
    running = true;
    paused = false;
    floor = 0.002;
    resetDetection();
    lastLevelAt = 0;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
      if (!running) {
        stream.getTracks().forEach((track) => { try { track.stop(); } catch { /* already stopped */ } });
        stream = null;
        return;
      }
      const AudioCtor = window.AudioContext || window.webkitAudioContext;
      ctx = new AudioCtor();
      source = ctx.createMediaStreamSource(stream);
      processor = ctx.createScriptProcessor(2048, 1, 1);
      processor.onaudioprocess = (event) => {
        if (running && !paused) handleBuffer(event.inputBuffer.getChannelData(0));
      };
      source.connect(processor);
      processor.connect(ctx.destination);
      if (ctx.state === "suspended") await ctx.resume().catch(() => {});
      if (ctx.state === "suspended" && typeof document !== "undefined") {
        resumeOnGesture = () => { if (ctx) ctx.resume().catch(() => {}); };
        document.addEventListener("pointerdown", resumeOnGesture);
        document.addEventListener("keydown", resumeOnGesture);
      }
    } catch (err) {
      running = false;
      teardown();
      throw err;
    } finally {
      starting = false;
    }
  }

  function stop() {
    running = false;
    paused = false;
    resetDetection();
    teardown();
  }

  // Pause detection without giving up the mic stream, so push-to-talk can
  // record from the same live stream instead of waiting for a new one.
  function pause() {
    if (!running) return;
    paused = true;
    resetDetection();
  }

  function resume() {
    if (!running) return;
    paused = false;
    resetDetection();
  }

  return {
    start,
    stop,
    pause,
    resume,
    get running() {
      return running;
    },
    get paused() {
      return paused;
    },
    get stream() {
      return stream;
    },
  };
}
