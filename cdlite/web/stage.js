// Stage: CDorganic face with a pulsing glitch glow, or a VRM avatar
// when app.js has loaded one (setAvatarApi). The setSpeaking / setLevel
// surface stays the same either way.
let active = null;
let avatarApi = null;
let stageRoot = null;

export function setAvatarApi(api) {
  avatarApi = api || null;
  if (stageRoot) {
    stageRoot.classList.toggle("vrm-active", Boolean(avatarApi));
    stageRoot.classList.toggle("cd-face", !avatarApi);
  }
  if (avatarApi) stageRoot && stageRoot.classList.remove("glitching");
}

export function setSpeaking(speaking) {
  if (avatarApi) avatarApi.setSpeaking(Boolean(speaking));
  else if (active) active.setSpeaking(Boolean(speaking));
}

export function setLevel(level) {
  if (avatarApi) avatarApi.setLevel(level);
  else if (active) active.setLevel(level);
}

export function setVisemes(visemes) {
  if (avatarApi && avatarApi.setVisemes) avatarApi.setVisemes(visemes);
  else if (active && active.setVisemes) active.setVisemes(visemes);
  else if (active) {
    const sum = visemes ? Object.values(visemes).reduce((a, b) => a + (Number(b) || 0), 0) : 0;
    active.setLevel(sum);
  }
}

export function initStage(root) {
  stageRoot = root;
  let speaking = false;
  let level = 0;
  let target = 0;
  let mode = "idle";
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  root.dataset.cdState = mode;
  root.classList.add("cd-face");

  function cdSetLevel(value) {
    const n = Number(value);
    target = Number.isFinite(n) ? Math.min(1, Math.max(0, n)) : 0;
  }

  function cdSetState(value) {
    const states = ["idle", "listening", "hearing", "thinking", "speaking"];
    mode = states.includes(value) ? value : "idle";
    root.dataset.cdState = mode;
    root.classList.toggle("thinking", mode === "thinking");
  }

  function cdSetSpeaking(value) {
    speaking = Boolean(value);
    root.classList.toggle("speaking", speaking);
    if (!speaking) target = 0;
  }

  function routedSpeaking(value) {
    root.classList.toggle("speaking", Boolean(value));
    if (avatarApi) avatarApi.setSpeaking(Boolean(value));
    else cdSetSpeaking(value);
  }

  function routedLevel(value) {
    if (avatarApi) avatarApi.setLevel(value);
    else cdSetLevel(value);
  }

  function routedVisemes(visemes) {
    if (avatarApi && avatarApi.setVisemes) avatarApi.setVisemes(visemes);
    else if (avatarApi) avatarApi.setLevel(visemes ? Object.values(visemes).reduce((a, b) => a + (Number(b) || 0), 0) : 0);
    else {
      const sum = visemes ? Object.values(visemes).reduce((a, b) => a + (Number(b) || 0), 0) : 0;
      cdSetLevel(sum);
    }
  }

  function routedState(value) {
    if (avatarApi && avatarApi.setState) avatarApi.setState(value);
    else cdSetState(value);
  }

  // Ease the glow toward its goal: speech-level pulse while speaking, a
  // steady glow while thinking, and a slow breathing glow otherwise.
  // Reduced motion flattens every goal to a steady value.
  function tick(ts) {
    if (!document.hidden) {
      const now = Number.isFinite(ts) ? ts : performance.now();
      let goal;
      if (avatarApi) goal = 0;
      else if (speaking || mode === "speaking") goal = reduced ? 0.3 : 0.35 + target * 0.65;
      else if (mode === "thinking") goal = reduced ? 0.2 : 0.22;
      else goal = reduced ? 0.14 : 0.16 + 0.09 * (0.5 + 0.5 * Math.sin(now * 0.0013));
      level += (goal - level) * 0.12;
      if (Math.abs(goal - level) < 0.001) level = goal;
      root.style.setProperty("--glow", level.toFixed(3));
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);

  // Short RGB-split glitch every few seconds, about 150 ms.
  function scheduleGlitch() {
    window.setTimeout(() => {
      if (!avatarApi) {
        root.classList.add("glitching");
        window.setTimeout(() => root.classList.remove("glitching"), 150);
      }
      scheduleGlitch();
    }, 2600 + Math.random() * 3400);
  }
  scheduleGlitch();
  root.classList.toggle("reduced", reduced);

  active = { setSpeaking: cdSetSpeaking, setLevel: cdSetLevel, setState: cdSetState };
  // Text streaming only brightens the CD face; a VRM flaps on its own until real audio levels arrive.
  return { setSpeaking: routedSpeaking, setLevel: routedLevel, setVisemes: routedVisemes, setState: routedState, setGlow: cdSetLevel };
}
