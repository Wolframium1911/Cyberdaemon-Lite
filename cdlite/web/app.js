import { initStage, setAvatarApi } from "./stage.js";
import { createListener } from "./duplex.js";
import { createHoldSession, spaceHoldAllowed } from "./holdtotalk.js";
import { SpeechVisemeSampler } from "./visemes.js";

let TOKEN = document.querySelector('meta[name="cdlite-token"]').content || "";
const $ = (id) => document.getElementById(id);
const stageApi = initStage($("stage"));

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function radioInput(name, value, onChange) {
  const input = document.createElement("input");
  input.type = "radio"; input.name = name; input.value = value;
  input.addEventListener("change", onChange);
  return input;
}

async function api(path, options = {}) {
  const headers = { "X-CDLite-Token": TOKEN };
  const init = { method: options.method || "GET", headers };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const resp = await fetch(path, init);
  let data = null;
  try { data = await resp.json(); } catch { data = null; }
  if (!resp.ok) {
    const detail = (data && (data.detail || data.message || data.error)) || `Request failed (${resp.status}).`;
    throw new Error(detail);
  }
  return data || {};
}

let settings = null;
// The persona in use, for the Settings sidebar ({ label }).
let personaState = { label: "" };
let providerList = [];
let providersById = {};
let detect = {};
let keyPersistent = true;
let brainEl, voiceEl, lookEl, nameEl, nameInput;
let sectionsBuilt = false;
const keyControls = []; // {providerId, input, status, note, remove}
const localDots = {}; // providerId -> {dot, text}

function showDialogError(message) {
  const setup = $("setupDialog"), settingsDlg = $("settingsDialog");
  const target = setup.open ? $("setupError") : settingsDlg.open ? $("settingsError") : null;
  if (target) { target.textContent = message; target.hidden = false; }
}

function companionNameValue() {
  const fromSettings = settings && typeof settings.companion_name === "string" ? settings.companion_name.trim() : "";
  if (fromSettings) return fromSettings.slice(0, 32);
  if (nameInput && nameInput.value.trim()) return nameInput.value.trim().slice(0, 32);
  return "CD";
}

let wsConnected = false;
// What the last real turn proved about the brain: true after a reply, false
// after a brain error, null before any turn. Evidence beats the probe.
let brainProven = null;

// Can this brain answer right now? Local apps must be running; cloud
// choices need a saved key. Never claims "ready" on a guess.
function brainReadiness(providerId = settings && settings.llm_provider) {
  const provider = providersById[providerId];
  if (!settings || !provider) return { ready: true, reason: "" };
  if (provider.hosting === "local") {
    const up = Boolean(provider.available || detect[provider.id]);
    return up ? { ready: true, reason: "" } : { ready: false, reason: `${provider.label} isn't running` };
  }
  if (provider.needs_key && !(provider.key && provider.key.set)) {
    return { ready: false, reason: `No ${provider.label} key yet` };
  }
  return { ready: true, reason: "" };
}

function brainIsReady() {
  if (brainProven !== null) return brainProven;
  return brainReadiness().ready;
}

let lastIdleText = "";
function idleStageText() {
  let text;
  if (!wsConnected) text = "Connecting...";
  else if (!brainIsReady()) {
    const reason = brainProven === false ? "Her last reply failed" : brainReadiness().reason || "No brain yet";
    text = `${reason} — check the brain in Settings`;
  } else if (handsFreeOn && !micMuted && !micBlocked && !sttUnavailable) text = `${companionNameValue()} is ready — just talk`;
  else text = `${companionNameValue()} is ready — type, or tap MIC to talk`;
  lastIdleText = text;
  return text;
}

// The empty chat says what to do next: talk when the brain can answer,
// otherwise one button straight to the fix.
function renderLogHint() {
  const hint = logEl && logEl.querySelector(".log-hint");
  if (!hint) return;
  hint.replaceChildren();
  if (!settings) {
    hint.append("Say something to get started.");
    return;
  }
  if (brainIsReady()) {
    const name = companionNameValue();
    hint.append(el("span", "log-hint-mark", name.slice(0, 1).toUpperCase()));
    hint.append(el("p", "log-hint-title", `Say hi to ${name}`));
    hint.append(el("span", "log-hint-text", "Talk out loud or type. Ask her to remember something and she keeps it, along with where she learned it."));
    const starters = el("div", "starters");
    for (const [label, prompt, send] of STARTERS) {
      const b = el("button", "starter", label);
      b.type = "button";
      b.addEventListener("click", () => useStarter(prompt, send));
      starters.append(b);
    }
    hint.append(starters);
    return;
  }
  const reason = brainProven === false ? "Her last reply failed." : `${brainReadiness().reason || "No brain yet"}.`;
  hint.append(el("span", "log-hint-text", `${reason} She needs a brain before she can answer.`));
  const btn = el("button", "primary log-hint-action", "Choose a brain");
  btn.type = "button";
  btn.addEventListener("click", () => { void openSettings("brain"); });
  hint.append(btn);
}

// Starter prompts: one tap from an empty chat to her first reply.
const STARTERS = [
  ["Introduce yourself", "Hi! Introduce yourself in two sentences.", true],
  ["Remember something", "Remember that ", false],
  ["What do you remember?", "What do you remember about me?", true],
  ["Surprise me", "Tell me something surprising, in one short paragraph.", true],
];
function useStarter(prompt, send) {
  if (send && wsConnected && brainIsReady() && !streaming) { sendText(prompt); return; }
  chatInput.value = prompt;
  autoGrowInput();
  chatInput.focus();
  chatInput.setSelectionRange(prompt.length, prompt.length);
}

// The brain in use, always visible in the chat header; one tap to change it.
function shortModelName(model) {
  const raw = String(model || "").trim();
  if (!raw) return "";
  const base = raw.includes("/") ? raw.slice(raw.lastIndexOf("/") + 1) : raw;
  return base.replace(/:free$/i, " (free)");
}
function syncBrainChip() {
  const text = $("brainChipText");
  const chip = $("brainChip");
  if (!text || !chip || !settings) return;
  const provider = providersById[settings.llm_provider];
  const label = provider ? provider.label : (settings.llm_provider || "No brain");
  const model = shortModelName(settings.llm_model);
  text.textContent = model ? `${label} · ${model}` : label;
  const ready = brainIsReady();
  chip.classList.toggle("is-ready", ready);
  chip.classList.toggle("is-down", !ready);
  chip.setAttribute("aria-label", `Brain: ${text.textContent}. ${ready ? "Ready" : brainReadiness().reason || "Not ready"}. Open brain settings`);
}

// One place to repaint everything that depends on brain readiness.
function refreshReadinessUI() {
  syncBrainChip();
  const status = $("stageStatus");
  if (status && !streaming && (!status.textContent || status.textContent === lastIdleText || /is ready|Connecting/.test(status.textContent))) {
    status.textContent = idleStageText();
  }
  renderLogHint();
}
function setPocketState(id, text) { const el = $("state-" + id); if (el) el.textContent = text; }
function setConnected(on) {
  wsConnected = Boolean(on);
  const send = $("sendBtn"); if (send) send.disabled = !wsConnected;
  syncEndCallBtn();
  const status = $("stageStatus"); if (status && !streaming && !avatarFileMissing) status.textContent = idleStageText();
  syncCdPocketState();
}

function syncCompanionNameUI() {
  const clean = companionNameValue();
  const brand = $("brandName");
  if (brand) brand.textContent = clean;
  const hasName = Boolean((settings && typeof settings.companion_name === "string" && settings.companion_name.trim()) || (nameInput && nameInput.value.trim()));
  document.title = hasName ? `${clean} - Cyberdaemon` : "Cyberdaemon";
  if (nameInput && document.activeElement !== nameInput) nameInput.value = clean;
  $("chatInput").placeholder = `Message ${clean}...`;
  const title = $("chatTitle");
  if (title) title.textContent = clean;
  const avatar = $("chatAvatar");
  if (avatar) avatar.textContent = clean.slice(0, 1).toUpperCase();
  for (const who of document.querySelectorAll(".msg.assistant .msg-who")) who.textContent = clean;
  paintPersonaNameNote();
  syncBrainChip();
  const status = $("stageStatus");
  if (status && (/is ready/.test(status.textContent || "") || status.textContent === "Ready" || (lastIdleText && status.textContent === lastIdleText))) {
    status.textContent = idleStageText();
  }
  return clean;
}

function collectCompanionName() {
  const raw = nameInput ? nameInput.value.trim().slice(0, 32) : "";
  return raw || "CD";
}

async function saveSettings(payload, sentSnapshot) {
  try {
    // Snapshot what is being sent, before the awaits, so re-baselining after
    // success marks exactly the sent values as saved, never later edits.
    if (!sentSnapshot && $("settingsDialog").open) sentSnapshot = settingsSnapshotNow();
    settings = await api("/api/settings", { method: "PUT", body: payload });
    if (payload && "stt_provider" in payload) { recheckSttUnavailable(); syncSttReadiness(); }
    if (payload && ("llm_provider" in payload || "llm_model" in payload)) brainProven = null;
    refreshReadinessUI();
    const typedName = nameInput && document.activeElement !== nameInput ? nameInput.value : null;
    syncCompanionNameUI();
    // A partial save must not erase a typed but unsaved companion name.
    if (typedName !== null && typedName.trim() && typedName.trim() !== companionNameValue()) {
      nameInput.value = typedName;
    }
    // Fields just saved are no longer unsaved changes. The full Save
    // payload is the only save that re-baselines everything.
    if (sentSnapshot) {
      if (payload && "companion_name" in payload) {
        settingsBaseline = JSON.stringify({
          payload: { ...sentSnapshot.payload, ...payload },
          persona: sentSnapshot.persona,
          // The Save handler flushed every typed key before calling us.
          pendingKey: false,
        });
        settingsEditedSinceOpen = false;
        hideUnsavedBar();
      } else {
        recaptureSettingsBaseline(payload);
      }
    }
    // Picking a voice turns the speaker on, unless the user has set the speaker themselves.
    if (payload && "tts_provider" in payload) initSpeakerFromSettings();
    return true;
  } catch (err) {
    showDialogError(err.message);
    return false;
  }
}

/* ---------- key controls (shared by Brain, Voice, Listening) ---------- */
function buildKeyControls(provider, prefix) {
  const wrap = el("div", "key-row");
  const controlsRow = el("div", "key-controls");
  const input = document.createElement("input");
  input.type = "password"; input.id = `${prefix}-${provider.id}`;
  input.autocomplete = "off"; input.placeholder = "Paste your key";
  const label = el("label", "sr-only", `${provider.label} API key`);
  label.htmlFor = input.id;
  const pasteBtn = el("button", null, "Paste"); pasteBtn.type = "button";
  const saveBtn = el("button", null, "Save"); saveBtn.type = "button";
  controlsRow.append(label, input, pasteBtn, saveBtn);
  if (provider.key_url) {
    const link = el("a", "get-key", provider.id === "groq_stt" ? "Get a free key" : "Get a key");
    link.href = provider.key_url;
    link.target = "_blank";
    link.rel = "noopener";
    wrap.append(link);
  }
  const status = el("p", "key-status", "");
  const note = el("p", "persistent-note", "This key is kept only until the app closes.");
  note.hidden = true;
  const removeBtn = el("button", "remove-key", "Remove key");
  removeBtn.type = "button";
  removeBtn.hidden = true;
  // Once a key is saved the row is one line: status, Replace, Remove.
  const replaceBtn = el("button", "replace-key", "Replace key");
  replaceBtn.type = "button";
  replaceBtn.hidden = true;
  const savedRow = el("div", "key-saved-row");
  savedRow.append(status, replaceBtn, removeBtn);
  wrap.append(controlsRow, savedRow, note);
  const entry = { providerId: provider.id, input, status, note, remove: removeBtn, replace: replaceBtn, controls: controlsRow, replacing: false };
  replaceBtn.addEventListener("click", () => {
    entry.replacing = true;
    controlsRow.hidden = false;
    replaceBtn.hidden = true;
    input.focus();
  });
  keyControls.push(entry);

  pasteBtn.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) { input.value = text; setKeyStatus(entry, "Pasted from the clipboard.", "ok"); }
      else setKeyStatus(entry, "The clipboard is empty. Click the field and paste with Ctrl+V.", "");
    } catch {
      input.focus();
      setKeyStatus(entry, "Clipboard unavailable. Click the field and paste with Ctrl+V.", "");
    }
  });
  saveBtn.addEventListener("click", async () => {
    saveBtn.disabled = true;
    try { await saveKeyEntry(entry); } finally { saveBtn.disabled = false; }
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); void saveKeyEntry(entry); }
  });
  removeBtn.addEventListener("click", async () => {
    removeBtn.disabled = true;
    try {
      const resp = await api(`/api/keys/${encodeURIComponent(provider.id)}`, { method: "DELETE" });
      updateKeyEverywhere(provider.id, resp);
      input.value = "";
      refreshKeyControls();
      setKeyStatus(entry, "Key removed.", "ok");
    } catch (err) {
      setKeyStatus(entry, err.message, "bad");
    } finally { removeBtn.disabled = false; }
  });
  return wrap;
}

const KEY_ALIASES = { openai_tts: "openai", openai_stt: "openai", groq_stt: "groq" };
function updateKeyEverywhere(providerId, resp) {
  const canonical = KEY_ALIASES[providerId] || providerId;
  for (const provider of providerList) {
    if ((KEY_ALIASES[provider.id] || provider.id) === canonical) {
      provider.key = { ...(provider.key || {}), set: resp.set, last4: resp.last4, persistent: keyPersistent };
      providersById[provider.id] = provider;
    }
  }
  // A new or removed brain key changes what the last turn proved.
  if (settings && (KEY_ALIASES[settings.llm_provider] || settings.llm_provider) === canonical) brainProven = null;
  if (settings && (KEY_ALIASES[settings.stt_provider] || settings.stt_provider) === canonical) { recheckSttUnavailable(); syncSttReadiness(); }
  refreshReadinessUI();
}

function setKeyStatus(entry, text, kind) {
  entry.status.textContent = text;
  entry.status.className = `key-status${kind ? " " + kind : ""}`;
}

function refreshKeyControls() {
  for (const entry of keyControls) {
    const provider = providersById[entry.providerId];
    const key = (provider && provider.key) || { set: false, last4: null, persistent: keyPersistent };
    if (key.set) {
      setKeyStatus(entry, key.last4 ? `Key saved, ends in ${key.last4}` : "Key saved.", "ok");
    } else {
      setKeyStatus(entry, "No key saved yet.", "");
    }
    entry.remove.hidden = !key.set;
    entry.note.hidden = !(key.set && key.persistent === false);
    if (!key.set) entry.replacing = false;
    if (entry.controls) entry.controls.hidden = key.set && !entry.replacing;
    if (entry.replace) entry.replace.hidden = !key.set || entry.replacing;
  }
}

async function saveKeyEntry(entry) {
  const value = entry.input.value.trim();
  if (!value) { setKeyStatus(entry, "Paste a key first.", "bad"); return false; }
  try {
    const resp = await api(`/api/keys/${encodeURIComponent(entry.providerId)}`, { method: "PUT", body: { key: value } });
    entry.input.value = "";
    entry.replacing = false;
    updateKeyEverywhere(entry.providerId, resp);
    refreshKeyControls();
    setKeyStatus(entry, resp.last4 ? `Key saved, ends in ${resp.last4}` : "Key saved.", "ok");
    // Saving already succeeded; now check the key with the provider test
    // and show the result next to it without blocking the save.
    try {
      const test = await api(`/api/test/${encodeURIComponent(entry.providerId)}`, { method: "POST" });
      if (test.ok) {
        setKeyStatus(entry, "Key saved and working", "ok");
      } else {
        const label = (providersById[entry.providerId] || {}).label || entry.providerId;
        setKeyStatus(entry, `Key saved, but ${test.message || `${label} rejected it`}`, "bad");
      }
    } catch (testErr) {
      setKeyStatus(entry, `Key saved, but ${testErr.message}`, "bad");
    }
    return true;
  } catch (err) {
    setKeyStatus(entry, err.message, "bad");
    return false;
  }
}

// Flush every typed-but-unsaved key. Onboarding Finish, Settings "Save
// changes", and Test all call this first, so a pasted key is never silently
// discarded just because its small per-card Save button was missed.
async function savePendingKeys() {
  let ok = true;
  for (const entry of keyControls) {
    if (entry.input.value.trim() && !(await saveKeyEntry(entry))) ok = false;
  }
  return ok;
}

function refreshLocalDots() {
  for (const [id, refs] of Object.entries(localDots)) {
    const provider = providersById[id];
    const up = provider ? Boolean(provider.available) : Boolean(detect[id]);
    refs.dot.className = `dot ${up ? "dot-on" : "dot-off"}`;
    refs.text.textContent = up ? "Found" : "Not running";
  }
  if (voiceRefs) {
    const ready = detect.whisper_status === "ready";
    voiceRefs.whisperDot.className = `dot ${ready ? "dot-on" : "dot-off"}`;
    const onCpu = ready && detect.whisper_device === "cpu";
    if (ready) voiceRefs.whisperText.textContent = onCpu ? "Ready · CPU" : "Ready";
    else if (detect.whisper_status === "not_installed") voiceRefs.whisperText.textContent = "Not installed";
    else voiceRefs.whisperText.textContent = "Not downloaded";
    // Measured on an 8-core desktop: ~10 s per sentence on the CPU. Say so,
    // rather than let a slow reply look like she is not listening.
    voiceRefs.whisperCpuNote.hidden = !onCpu;
  }
}

/* ---------- Brain section ---------- */
const brainRefs = {};
let selectedBrain = "llamacpp";
let brainModelSeq = 0;

function brainGroupOf(provider) {
  if (provider.badge === "Local") return "Local";
  if (provider.badge === "Paid") return "Paid";
  return "Free";
}

function buildBrainSection() {
  brainEl = el("div", "section");
  brainEl.append(slotHeader("brain", "Her brain", "The model she thinks with. Apps on this computer are private and free; cloud choices need a key, and some are free."));
  const cards = {};
  const GROUP_LABELS = { Local: "On this computer", Free: "Free in the cloud", Paid: "Paid cloud" };
  for (const group of ["Local", "Free", "Paid"]) {
    const members = providerList.filter((p) => p.kind === "llm" && brainGroupOf(p) === group);
    if (!members.length) continue;
    brainEl.append(el("h3", "group-title", GROUP_LABELS[group]));
    for (const provider of members) {
      const card = el("div", "provider-card");
      card.dataset.provider = provider.id;
      const head = el("label", "provider-head");
      const radio = radioInput("brainProvider", provider.id, () => selectBrain(provider.id));
      head.append(radio, el("span", "provider-name", provider.label), el("span", "badge", provider.badge));
      if (provider.badge === "Local") {
        const live = el("span", "live-dot");
        const dot = el("span", "dot dot-off");
        dot.setAttribute("aria-hidden", "true");
        const text = el("span", null, "Not running");
        live.append(dot, text);
        head.append(live);
        localDots[provider.id] = { dot, text };
      }
      card.append(head, el("p", "provider-summary", provider.summary || ""));
      // The key field shows only on the chosen card (see selectBrain).
      const keyRow = provider.needs_key ? buildKeyControls(provider, "brain-key") : null;
      if (keyRow) card.append(keyRow);
      brainEl.append(card);
      cards[provider.id] = { card, radio, keyRow };
    }
  }
  const freeRow = el("div", "switch-row");
  freeRow.hidden = true;
  const freeLabel = el("label", null, "Free models only");
  const freeOnly = document.createElement("input");
  freeOnly.type = "checkbox";
  freeOnly.id = "openrouterFreeOnly";
  freeOnly.setAttribute("role", "switch");
  freeLabel.prepend(freeOnly);
  freeRow.append(freeLabel);
  freeOnly.addEventListener("change", async () => {
    const ok = await saveSettings({ openrouter_free_only: freeOnly.checked });
    if (!ok) { freeOnly.checked = !freeOnly.checked; return; }
    if (selectedBrain === "openrouter") loadModels(selectedBrain);
  });

  const modelRow = el("div", "field-row");
  const modelLabel = el("label", null, "Model");
  modelLabel.htmlFor = "brainModel";
  const modelSelect = document.createElement("select");
  modelSelect.id = "brainModel";
  const modelText = document.createElement("input");
  modelText.type = "text"; modelText.id = "brainModelText"; modelText.hidden = true;
  const modelTextLabel = el("label", null, "Model name");
  modelTextLabel.htmlFor = "brainModelText";
  modelTextLabel.hidden = true;
  const modelStatus = el("p", "small-note", "");
  modelRow.append(modelLabel, modelSelect, modelTextLabel, modelText, modelStatus);

  const testRow = el("div", "test-row");
  const testBtn = el("button", null, "Test");
  testBtn.type = "button";
  const testMsg = el("p", "test-msg", "");
  testMsg.setAttribute("role", "status");
  testBtn.addEventListener("click", () => runTest(selectedBrain, testBtn, testMsg, { model: brainModelValue() }));
  testRow.append(testBtn, testMsg);
  const address = buildAddressRow("brainAddress", () => selectedBrain, (id) => { if (id === selectedBrain) loadModels(id); });

  // Address, model, free-only and Test sit inside the card you picked
  // (selectBrain moves them), not at the bottom of a long list.
  const config = el("div", "provider-config");
  config.append(freeRow, address.row, modelRow, testRow);
  brainEl.append(config);
  Object.assign(brainRefs, { cards, freeRow, freeOnly, modelSelect, modelText, modelTextLabel, modelStatus, config, address });
}

function selectBrain(id) {
  selectedBrain = id;
  for (const [pid, refs] of Object.entries(brainRefs.cards || {})) {
    refs.card.dataset.selected = String(pid === id);
    refs.radio.checked = pid === id;
    if (refs.keyRow) refs.keyRow.hidden = pid !== id;
  }
  if (finishWarned) {
    finishWarned = false;
    if (setupStep === 3) { document.getElementById("setupNext").textContent = "Finish"; document.getElementById("setupError").hidden = true; }
  }
  if (brainRefs.freeRow) brainRefs.freeRow.hidden = id !== "openrouter";
  if (brainRefs.address) paintAddressRow(brainRefs.address, id);
  const chosen = brainRefs.cards && brainRefs.cards[id];
  if (chosen && brainRefs.config) chosen.card.append(brainRefs.config);
  syncSettingsTabStatus();
  loadModels(id);
}

async function loadModels(providerId) {
  const refs = brainRefs;
  if (!refs.modelSelect) return;
  const seq = ++brainModelSeq;
  const saved = settings && settings.llm_provider === providerId ? settings.llm_model || "" : "";
  const fallback = (message) => {
    refs.modelSelect.hidden = true;
    refs.modelText.hidden = false;
    refs.modelTextLabel.hidden = false;
    refs.modelText.value = saved;
    refs.modelStatus.textContent = message;
    if (!settingsEditedSinceOpen) captureSettingsBaseline();
  };
  refs.modelStatus.textContent = "Loading models...";
  while (refs.modelSelect.firstChild) refs.modelSelect.firstChild.remove();
  try {
    const data = await api(`/api/models?provider=${encodeURIComponent(providerId)}`);
    if (seq !== brainModelSeq) return;
    const models = data.models || [];
    if (!models.length) {
      fallback(data.message || "No models listed yet. Type a model name, or pull one in your local app first.");
      return;
    }
    while (refs.modelSelect.firstChild) refs.modelSelect.firstChild.remove();
    for (const model of models) {
      const option = document.createElement("option");
      option.value = model;
      option.textContent = model;
      refs.modelSelect.append(option);
    }
    const def = (providersById[providerId] || {}).default_model;
    refs.modelSelect.value = models.includes(saved) ? saved : models.includes(def) ? def : models[0];
    if (saved && !models.includes(saved)) {
      const option = document.createElement("option");
      option.value = saved;
      option.textContent = saved;
      refs.modelSelect.prepend(option);
      refs.modelSelect.value = saved;
    }
    refs.modelSelect.hidden = false;
    refs.modelText.hidden = true;
    refs.modelTextLabel.hidden = true;
    refs.modelStatus.textContent = "";
    if (!settingsEditedSinceOpen) captureSettingsBaseline();
  } catch (err) {
    if (seq !== brainModelSeq) return;
    fallback(err.message);
  }
}

function brainModelValue() {
  const refs = brainRefs;
  if (!refs.modelSelect) return "";
  return refs.modelSelect.hidden ? refs.modelText.value.trim() : refs.modelSelect.value;
}

function collectBrain() {
  return {
    llm_provider: selectedBrain,
    llm_model: brainModelValue(),
    openrouter_free_only: Boolean(brainRefs.freeOnly && brainRefs.freeOnly.checked),
  };
}

/* ---------- Voice section ---------- */
let voiceRefs = null;
let selectedTTS = "none";
let selectedSTT = "whisper_local";

let whisperPollTimer = null;

function stopWhisperPoll() {
  if (whisperPollTimer) { clearInterval(whisperPollTimer); whisperPollTimer = null; }
}

function showWhisperProgress(job) {
  const refs = voiceRefs;
  if (!refs || !job) return;
  refs.downloadBar.hidden = false;
  const pct = job.total_mb > 0 ? Math.min(100, (job.done_mb / job.total_mb) * 100) : 0;
  refs.downloadFill.style.width = `${pct}%`;
  refs.whisperDownloadMsg.textContent = job.total_mb > 0
    ? `Downloading Whisper large-v3-turbo... ${job.done_mb} MB / ${job.total_mb} MB`
    : "Downloading Whisper large-v3-turbo...";
}

async function refreshWhisperDownload() {
  const refs = voiceRefs;
  if (!refs || !refs.whisperBox) return;
  refs.whisperBox.hidden = selectedSTT !== "whisper_local";
  if (selectedSTT !== "whisper_local") { stopWhisperPoll(); return; }
  if (detect.whisper_status === "not_installed") {
    stopWhisperPoll();
    refs.whisperDownloadMsg.textContent = 'Local Whisper needs the voice extra. Run install.bat --voice (or ./install.sh --voice), or pick Groq below for free cloud listening.';
    refs.whisperDownloadBtn.hidden = true;
    refs.downloadBar.hidden = true;
    return;
  }
  try {
    const info = await api("/api/models/whisper");
    if (info.present) {
      stopWhisperPoll();
      refs.whisperDownloadMsg.textContent = "Whisper is ready";
      refs.whisperDownloadBtn.hidden = true;
      refs.downloadBar.hidden = true;
      detect.whisper_status = "ready";
      refreshLocalDots();
      recheckSttUnavailable();
      return;
    }
    let job = null;
    try { job = await api("/api/models/whisper/download"); } catch { job = null; }
    if (job && job.state === "running") {
      refs.whisperDownloadBtn.hidden = true;
      showWhisperProgress(job);
      if (!whisperPollTimer) whisperPollTimer = setInterval(() => { void refreshWhisperDownload(); }, 1000);
    } else if (job && job.state === "done") {
      stopWhisperPoll();
      refs.whisperDownloadMsg.textContent = "Whisper is ready";
      refs.whisperDownloadBtn.hidden = true;
      refs.downloadBar.hidden = true;
      detect.whisper_status = "ready";
      refreshLocalDots();
      recheckSttUnavailable();
    } else if (job && job.state === "error") {
      stopWhisperPoll();
      refs.whisperDownloadMsg.textContent = job.message || "Download failed. Try again.";
      refs.whisperDownloadBtn.hidden = false;
      refs.downloadBar.hidden = true;
    } else {
      refs.whisperDownloadMsg.textContent = "";
      refs.whisperDownloadBtn.hidden = false;
      refs.downloadBar.hidden = true;
    }
  } catch (err) {
    refs.whisperDownloadMsg.textContent = err.message;
  }
}

async function startWhisperDownload() {
  const refs = voiceRefs;
  if (!refs) return;
  refs.whisperDownloadBtn.disabled = true;
  try {
    const job = await api("/api/models/whisper/download", { method: "POST" });
    if (job && job.state === "running") showWhisperProgress(job);
    await refreshWhisperDownload();
  } catch (err) {
    refs.whisperDownloadMsg.textContent = err.message;
  } finally {
    if (voiceRefs) voiceRefs.whisperDownloadBtn.disabled = false;
  }
}

let ttsTestRow = null;
let voiceSlot = "tts";
const SLOT_ICONS = {
  brain: [["path", { d: "M9.5 4.5a3 3 0 0 0-3 3v.2a3 3 0 0 0-2 5.3 3 3 0 0 0 2 5 3 3 0 0 0 5.5 1.5V6a2.5 2.5 0 0 0-2.5-1.5z" }], ["path", { d: "M14.5 4.5a3 3 0 0 1 3 3v.2a3 3 0 0 1 2 5.3 3 3 0 0 1-2 5 3 3 0 0 1-5.5 1.5" }]],
  tts: [["path", { d: "M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" }], ["path", { d: "M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" }]],
  asr: [["path", { d: "M12 4a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V7a3 3 0 0 0-3-3z" }], ["path", { d: "M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v2.5" }]],
  persona: [["path", { d: "M5 5.5h14v10H9l-4 3.5z" }], ["path", { d: "M9 9.5h6M9 12.5h4" }]],
};
function slotIcon(name) {
  const svg = document.createElementNS(SVG_NS, "svg");
  for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", "aria-hidden": "true", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round" })) svg.setAttribute(k, v);
  for (const [tag, shape] of SLOT_ICONS[name] || []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(shape)) node.setAttribute(k, String(v));
    svg.append(node);
  }
  return svg;
}
function slotHeader(icon, title, text) {
  const head = el("div", `slot-head slot-${icon}`);
  const badge = el("span", "slot-icon");
  badge.append(slotIcon(icon));
  const copy = el("div", "slot-copy");
  copy.append(el("h3", "slot-title", title), el("p", "slot-text", text));
  head.append(badge, copy);
  return head;
}
// TTS and ASR are two separate jobs, so they get two separate slots and a
// switch between them; each switch button shows what that slot is set to.
function showVoiceSlot(name) {
  voiceSlot = name === "asr" ? "asr" : "tts";
  const refs = voiceRefs;
  if (!refs) return;
  refs.ttsSlot.hidden = voiceSlot !== "tts";
  refs.asrSlot.hidden = voiceSlot !== "asr";
  refs.ttsSwitch.setAttribute("aria-selected", String(voiceSlot === "tts"));
  refs.asrSwitch.setAttribute("aria-selected", String(voiceSlot === "asr"));
}
function syncVoiceSwitch() {
  const refs = voiceRefs;
  if (!refs) return;
  const tts = providersById[selectedTTS];
  refs.ttsSwitchSub.textContent = selectedTTS === "none" ? "Off: text only" : (tts ? tts.label : selectedTTS);
  const sttLabels = { whisper_local: "Whisper on this computer", groq_stt: "Groq (free)", openai_stt: "OpenAI" };
  refs.asrSwitchSub.textContent = sttLabels[selectedSTT] || selectedSTT;
}
function buildVoiceSection() {
  voiceEl = el("div", "section voice-section");
  const switcher = el("div", "slot-switch");
  switcher.setAttribute("role", "tablist");
  switcher.setAttribute("aria-label", "Voice settings");
  const makeSwitch = (name, icon, label) => {
    const b = el("button", "slot-switch-btn");
    b.type = "button";
    b.setAttribute("role", "tab");
    const ic = el("span", "slot-switch-icon");
    ic.append(slotIcon(icon));
    const text = el("span", "slot-switch-text");
    const sub = el("span", "slot-switch-sub", "");
    text.append(el("span", "slot-switch-label", label), sub);
    b.append(ic, text);
    b.addEventListener("click", () => showVoiceSlot(name));
    switcher.append(b);
    return { b, sub };
  };
  const ttsSw = makeSwitch("tts", "tts", "Her voice · TTS");
  const asrSw = makeSwitch("asr", "asr", "Your voice · ASR");
  voiceEl.append(switcher);

  // ---- slot 1: her voice (text to speech)
  const ttsSlot = el("div", "slot");
  ttsSlot.append(slotHeader("tts", "Her voice", "Text to speech: how her replies sound. Text chat works either way."));
  const cards = {};
  for (const provider of providerList.filter((p) => p.kind === "tts")) {
    const card = el("div", "provider-card");
    card.dataset.provider = provider.id;
    const head = el("label", "provider-head");
    const radio = radioInput("ttsProvider", provider.id, () => selectTTS(provider.id, false));
    head.append(radio, el("span", "provider-name", provider.label));
    // "None" is not a place a voice runs, so it gets no hosting badge.
    if (provider.id !== "none") head.append(el("span", "badge", provider.badge));
    card.append(head, el("p", "provider-summary", provider.summary || ""));
    const keyRow = provider.needs_key ? buildKeyControls(provider, "voice-key") : null;
    if (keyRow) card.append(keyRow);
    ttsSlot.append(card);
    cards[provider.id] = { card, radio, keyRow };
  }

  const modelRow = el("div", "field-row");
  const modelLabel = el("label", null, "Voice model");
  modelLabel.htmlFor = "ttsModel";
  const modelSelect = document.createElement("select");
  modelSelect.id = "ttsModel";
  modelRow.append(modelLabel, modelSelect);

  const voiceRow = el("div", "field-row");
  const voiceLabel = el("label", null, "Voice");
  voiceLabel.htmlFor = "ttsVoice";
  const voiceInput = document.createElement("input");
  voiceInput.type = "text";
  voiceInput.id = "ttsVoice";
  voiceInput.placeholder = "af_heart, alloy, ash, echo, fable, nova...";
  // A local server that lists its voices gets a dropdown instead of a guess.
  const voiceSelect = document.createElement("select");
  voiceSelect.id = "ttsVoiceList";
  voiceSelect.hidden = true;
  voiceSelect.setAttribute("aria-label", "Voice");
  voiceSelect.addEventListener("change", () => { voiceInput.value = voiceSelect.value; });
  voiceRow.append(voiceLabel, voiceInput, voiceSelect);
  const ttsAddress = buildAddressRow("ttsAddress", () => selectedTTS, (id) => { if (id === selectedTTS) void loadVoices(id); });

  const testRow = el("div", "test-row");
  const testBtn = el("button", null, "Test");
  testBtn.type = "button";
  const testMsg = el("p", "test-msg", "");
  testMsg.setAttribute("role", "status");
  testBtn.addEventListener("click", async () => {
    const shown = { provider: selectedTTS, model: modelSelect.value, voice: voiceInput.value.trim() };
    if (await runTest(selectedTTS, testBtn, testMsg, shown)) await playTTSSample(shown);
  });
  testRow.append(testBtn, testMsg);
  const ttsConfig = el("div", "provider-config");
  ttsConfig.append(ttsAddress.row, modelRow, voiceRow, testRow);
  ttsSlot.append(ttsConfig);
  ttsTestRow = testRow;

  // ---- slot 2: your voice (speech to text)
  const asrSlot = el("div", "slot");
  asrSlot.hidden = true;
  asrSlot.append(slotHeader("asr", "Your voice", "Speech to text: how she hears you. Tap MIC on the stage to talk hands-free, or hold Space for push-to-talk."));
  const sttRadios = {};
  const sttCard = (id, name, badge, summary) => {
    const card = el("div", "provider-card");
    card.dataset.provider = id;
    const head = el("label", "provider-head radio-row");
    const radio = radioInput("sttProvider", id, () => selectSTT(id));
    head.append(radio, el("span", "provider-name", name), el("span", "badge", badge));
    card.append(head, el("p", "provider-summary", summary));
    sttRadios[id] = radio;
    asrSlot.append(card);
    return { card, head };
  };
  const whisper = sttCard("whisper_local", "Whisper large-v3-turbo (local)", "Local", "Runs on this computer and never leaves it. One download, about 1.6 GB.");
  const whisperDot = el("span", "dot dot-off");
  whisperDot.setAttribute("aria-hidden", "true");
  const whisperText = el("span", null, "Not downloaded");
  const whisperLive = el("span", "live-dot");
  whisperLive.append(whisperDot, whisperText);
  whisper.head.append(whisperLive);

  const groqProvider = providersById.groq_stt;
  const groq = sttCard("groq_stt", (groqProvider && groqProvider.label) || "Groq Whisper (cloud, free tier)", (groqProvider && groqProvider.badge) || "Free", "Fast cloud Whisper with a free tier. Needs a free Groq key.");
  const openai = sttCard("openai_stt", "OpenAI", "Paid", "OpenAI's transcription in the cloud. Needs an OpenAI key.");

  const sttKeyWrap = el("div");
  const sttProvider = providersById.openai_stt;
  if (sttProvider) sttKeyWrap.append(buildKeyControls(sttProvider, "voice-stt-key"));
  sttKeyWrap.hidden = true;
  openai.card.append(sttKeyWrap);

  const groqKeyWrap = el("div");
  if (groqProvider) groqKeyWrap.append(buildKeyControls(groqProvider, "voice-groq-key"));
  groqKeyWrap.hidden = true;
  groq.card.append(groqKeyWrap);

  const whisperBox = el("div", "whisper-download");
  const whisperDownloadMsg = el("p", "small-note", "");
  whisperDownloadMsg.setAttribute("role", "status");
  const whisperDownloadBtn = el("button", null, "Download Whisper large-v3-turbo (about 1.6 GB)");
  whisperDownloadBtn.type = "button";
  whisperDownloadBtn.addEventListener("click", () => { void startWhisperDownload(); });
  const downloadBar = el("div", "download-bar");
  const downloadFill = el("div", "download-fill");
  downloadBar.append(downloadFill);
  downloadBar.hidden = true;
  whisperBox.append(whisperDownloadMsg, whisperDownloadBtn, downloadBar);
  whisper.card.append(whisperBox);
  const whisperCpuNote = el("p", "small-note warn-note", "Whisper is running on the CPU here, so each sentence takes 10 to 15 seconds to hear on an 8-core desktop. With an NVIDIA GPU, run install.bat --voice-gpu. Without one, Groq's free tier is the fast way to talk to her.");
  whisperCpuNote.hidden = true;
  whisper.card.append(whisperCpuNote);
  const note = el("p", "small-note", "Just talk: she listens hands-free once listening is set up. Hold Space for push-to-talk instead.");
  asrSlot.append(note);

  voiceEl.append(ttsSlot, asrSlot);
  voiceRefs = { cards, modelRow, modelSelect, voiceRow, voiceInput, voiceSelect, ttsAddress, testRow: ttsTestRow, ttsConfig, sttRadios, sttCards: { whisper_local: whisper.card, groq_stt: groq.card, openai_stt: openai.card }, sttKeyWrap, groqKeyWrap, whisperDot, whisperText, whisperCpuNote, whisperBox, whisperDownloadMsg, whisperDownloadBtn, downloadBar, downloadFill, ttsSlot, asrSlot, ttsSwitch: ttsSw.b, asrSwitch: asrSw.b, ttsSwitchSub: ttsSw.sub, asrSwitchSub: asrSw.sub };
  showVoiceSlot(voiceSlot);
}

function selectTTS(id, fromSettings) {
  selectedTTS = id;
  const refs = voiceRefs;
  if (!refs) return;
  for (const [pid, entry] of Object.entries(refs.cards)) {
    entry.card.dataset.selected = String(pid === id);
    entry.radio.checked = pid === id;
    if (entry.keyRow) entry.keyRow.hidden = pid !== id;
  }
  const provider = providersById[id] || {};
  while (refs.modelSelect.firstChild) refs.modelSelect.firstChild.remove();
  for (const model of provider.models || []) {
    const option = document.createElement("option");
    option.value = model;
    option.textContent = model;
    refs.modelSelect.append(option);
  }
  const saved = fromSettings && settings && settings.tts_provider === id ? settings.tts_model || "" : "";
  refs.modelSelect.value = (provider.models || []).includes(saved) ? saved
    : (provider.models || []).includes(provider.default_model) ? provider.default_model
    : refs.modelSelect.value;
  const isNone = id === "none";
  const chosen = refs.cards[id];
  if (chosen && refs.ttsConfig) chosen.card.append(refs.ttsConfig);
  if (refs.ttsConfig) refs.ttsConfig.hidden = isNone;
  syncVoiceSwitch();
  syncSettingsTabStatus();
  refs.modelRow.hidden = isNone;
  refs.voiceRow.hidden = isNone;
  // Nothing to test when replies stay as text.
  if (refs.testRow) refs.testRow.hidden = isNone;
  if (fromSettings && settings) {
    refs.voiceInput.value = settings.tts_voice || provider.default_voice || "";
  } else if (!refs.voiceInput.value.trim() && provider.default_voice) {
    refs.voiceInput.value = provider.default_voice;
  }
  if (refs.ttsAddress) paintAddressRow(refs.ttsAddress, id);
  void loadVoices(id);
}

let voiceListSeq = 0;
async function loadVoices(id) {
  const refs = voiceRefs;
  if (!refs) return;
  const seq = ++voiceListSeq;
  const typeIt = () => { refs.voiceSelect.hidden = true; refs.voiceInput.hidden = false; };
  if (id !== "kokoro") { typeIt(); return; }
  let names = [];
  try { names = (await api(`/api/voices?provider=${encodeURIComponent(id)}`)).voices || []; } catch { names = []; }
  if (seq !== voiceListSeq || selectedTTS !== id) return;
  if (!names.length) { typeIt(); return; }
  while (refs.voiceSelect.firstChild) refs.voiceSelect.firstChild.remove();
  for (const name of names) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    refs.voiceSelect.append(option);
  }
  // A voice this server does not have would fail on her first reply, so a
  // listed one is picked; Save keeps it.
  const typed = refs.voiceInput.value.trim();
  refs.voiceSelect.value = names.includes(typed) ? typed : names[0];
  refs.voiceInput.value = refs.voiceSelect.value;
  refs.voiceSelect.hidden = false;
  refs.voiceInput.hidden = true;
}

function selectSTT(id) {
  selectedSTT = id;
  if (!voiceRefs) return;
  voiceRefs.sttRadios.whisper_local.checked = id === "whisper_local";
  voiceRefs.sttRadios.openai_stt.checked = id === "openai_stt";
  if (voiceRefs.sttRadios.groq_stt) voiceRefs.sttRadios.groq_stt.checked = id === "groq_stt";
  voiceRefs.sttKeyWrap.hidden = id !== "openai_stt";
  if (voiceRefs.groqKeyWrap) voiceRefs.groqKeyWrap.hidden = id !== "groq_stt";
  if (voiceRefs.whisperBox) voiceRefs.whisperBox.hidden = id !== "whisper_local";
  for (const [pid, card] of Object.entries(voiceRefs.sttCards || {})) card.dataset.selected = String(pid === id);
  syncVoiceSwitch();
  syncSettingsTabStatus();
  refreshLocalDots();
  if (id === "whisper_local") void refreshWhisperDownload();
}

function collectVoice() {
  const refs = voiceRefs;
  return {
    tts_provider: selectedTTS,
    tts_model: selectedTTS === "none" ? "" : refs.modelSelect.value,
    tts_voice: selectedTTS === "none" ? (settings ? settings.tts_voice : "af_heart") : refs.voiceInput.value.trim(),
    stt_provider: selectedSTT,
  };
}

/* ---------- Look section: CD face or a browser-only VRM ---------- */
let lookRefs = null;
let avatarModule = null;
let previewAvatar = null;
let avatarSeq = 0;
let avatarChoice = "cd";
try { avatarChoice = localStorage.getItem("cdlite-avatar-choice") === "vrm" ? "vrm" : "cd"; } catch { avatarChoice = "cd"; }
const AVATAR_MISSING_TEXT = "Your avatar file is missing. Drop a .vrm here to load it again.";
let avatarFileMissing = false;

function idbOpen() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("cdlite-avatar", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("files");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}
async function idbCall(mode, run) {
  const db = await idbOpen();
  return new Promise((resolve, reject) => {
    const req = run(db.transaction("files", mode).objectStore("files"));
    req.onsuccess = () => resolve(req.result || null);
    req.onerror = () => reject(req.error);
  });
}
const idbGet = () => idbCall("readonly", (store) => store.get("avatar"));
const idbPut = (record) => idbCall("readwrite", (store) => store.put(record, "avatar"));
const idbDelete = () => idbCall("readwrite", (store) => store.delete("avatar"));

async function ensureAvatarModule() {
  if (!avatarModule) avatarModule = await import("./avatar.js");
  return avatarModule;
}

function lookMsg(text) {
  if (!lookRefs) return;
  lookRefs.msg.textContent = text;
  lookRefs.msg.hidden = !text;
}

function syncLookRadios() {
  if (!lookRefs) return;
  lookRefs.cdRadio.checked = avatarChoice !== "vrm";
  lookRefs.vrmRadio.checked = avatarChoice === "vrm";
}

function storeAvatarChoice(choice) {
  avatarChoice = choice;
  try { localStorage.setItem("cdlite-avatar-choice", choice); } catch { /* preference only */ }
  syncLookRadios();
}

async function loadPreview(buffer) {
  if (!lookRefs || !buffer) return;
  try {
    const mod = await ensureAvatarModule();
    if (!previewAvatar) previewAvatar = mod.createAvatar(lookRefs.preview);
    await previewAvatar.loadVrm(buffer.slice(0));
    lookRefs.preview.classList.add("vrm-active");
  } catch {
    if (previewAvatar) previewAvatar.unloadVrm();
    lookRefs.preview.classList.remove("vrm-active");
  }
}

async function applyAvatarChoice(choice, bufferIn) {
  const seq = ++avatarSeq;
  if (choice !== "vrm") {
    avatarFileMissing = false;
    storeAvatarChoice("cd");
    if (avatarModule) avatarModule.unloadVrm();
    setAvatarApi(null);
    stageApi.setSpeaking(false);
    syncAvatarState();
    if (previewAvatar) { previewAvatar.unloadVrm(); previewAvatar = null; }
    if (lookRefs) {
      lookRefs.preview.classList.remove("vrm-active");
      lookRefs.removeBtn.hidden = true;
    }
    refreshDuplexState();
    return true;
  }
  let buffer = bufferIn;
  if (!buffer) {
    try { const rec = await idbGet(); buffer = rec && rec.data; } catch { buffer = null; }
  }
  if (seq !== avatarSeq) return false;
  if (!buffer) {
    avatarFileMissing = true;
    storeAvatarChoice("cd");
    lookMsg("Choose a .vrm file first, or stay with the CD face.");
    $("stageStatus").textContent = AVATAR_MISSING_TEXT;
    return false;
  }
  storeAvatarChoice("vrm");
  lookMsg("Loading your avatar...");
  $("stageStatus").textContent = "Loading your avatar...";
  try {
    const mod = await ensureAvatarModule();
    await mod.loadVrm(buffer.slice(0));
    // A newer choice owns the singleton now; never unload its avatar.
    if (seq !== avatarSeq) return false;
    avatarFileMissing = false;
    setAvatarApi(mod);
    stageApi.setSpeaking(false);
    syncAvatarState();
    $("stageStatus").textContent = idleStageText();
    if (lookRefs) lookRefs.removeBtn.hidden = false;
    lookMsg("Your VRM avatar is showing on the stage.");
    await loadPreview(buffer);
    if (lookRefs) lookRefs.removeBtn.hidden = false;
    return true;
  } catch (err) {
    if (seq !== avatarSeq) return false;
    avatarFileMissing = false;
    setAvatarApi(null);
    if (avatarModule) avatarModule.unloadVrm();
    storeAvatarChoice("cd");
    lookMsg(err.message || "That avatar could not be loaded. Keeping the CD face.");
    $("stageStatus").textContent = err.message || "That avatar could not be loaded. Keeping the CD face.";
    if (lookRefs) lookRefs.removeBtn.hidden = false;
    return false;
  }
}

function vrmFileError(text) {
  lookMsg(text);
  $("stageStatus").textContent = text;
}

async function handleVrmFile(file) {
  if (!file) return;
  if (!/\.vrm$/i.test(file.name || "")) { vrmFileError("Please choose a file ending in .vrm."); return; }
  if (file.size > 200 * 1024 * 1024) { vrmFileError("That file is over 200 MB. Choose a smaller VRM avatar."); return; }
  lookMsg("Reading your avatar file...");
  let buffer;
  try { buffer = await file.arrayBuffer(); } catch { vrmFileError("That file could not be read. Keeping the CD face."); return; }
  const head = new TextDecoder().decode(buffer.slice(0, 4));
  if (head !== "glTF") { vrmFileError("That file is not a VRM avatar. Keeping the CD face."); return; }
  try { await idbPut({ data: buffer, name: file.name, size: file.size }); }
  catch { vrmFileError("Your browser could not store that file here. Keeping the CD face."); return; }
  if (lookRefs) lookRefs.removeBtn.hidden = false;
  await applyAvatarChoice("vrm", buffer);
}

// Dropping a .vrm on the stage loads and saves it exactly like the setup
// drop zone above (handleVrmFile stores it, then applies it).
const stageEl = $("stage");
if (stageEl) {
  stageEl.addEventListener("dragover", (event) => {
    event.preventDefault();
    stageEl.classList.add("drag");
  });
  stageEl.addEventListener("dragleave", () => stageEl.classList.remove("drag"));
  stageEl.addEventListener("drop", (event) => {
    event.preventDefault();
    stageEl.classList.remove("drag");
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) void handleVrmFile(file);
  });
}

// Who she is: start from a preset, make it yours. Her name comes from the
// Look tab; prompts write {name} where it goes.
let personaPresets = [];
let personaPresetId = "";
const CUSTOM_PERSONA = {
  id: "custom", title: "Write your own", tagline: "Start from a blank page.", name: "CD",
  system_prompt: "You are {name}. Describe who she is, how she talks and what she cares about.\n\nShe speaks out loud, so keep replies short: one to three sentences. When she does not know something, she says so.",
  greeting: "Hi, I'm {name}.", style: ["Answer in the language the user writes or speaks."],
};
function personaPresetById(id) {
  return personaPresets.find((p) => p.id === id) || (id === "custom" ? CUSTOM_PERSONA : null);
}
function paintPersonaState() {
  const preset = personaPresetById(personaPresetId);
  const fields = personaFieldsNow();
  const edited = Boolean(preset && fields && preset.id !== "custom" && (fields.system_prompt.trim() !== String(preset.system_prompt).trim()));
  personaState = { label: preset ? `${preset.id === "custom" ? "Custom" : preset.title}${edited ? " · edited" : ""}` : "Custom" };
  for (const card of document.querySelectorAll(".persona-card")) {
    const on = card.dataset.preset === personaPresetId;
    card.setAttribute("aria-pressed", String(on));
  }
  syncSettingsTabStatus();
}
function usePersonaPreset(id) {
  const preset = personaPresetById(id);
  if (!preset) return;
  personaPresetId = preset.id;
  applyPersonaFields({ name: preset.name, system_prompt: preset.system_prompt, greeting: preset.greeting, style: preset.style });
  settingsEditedSinceOpen = true;
  paintPersonaState();
  const prompt = document.getElementById("personaPrompt");
  if (prompt) prompt.focus();
}
async function savePersonaFields() {
  const sentPersona = personaFieldsNow();
  if (!sentPersona) return true;
  const preset = personaPresetById(personaPresetId);
  await api("/api/persona", { method: "PUT", body: {
    name: sentPersona.name || "CD", system_prompt: sentPersona.system_prompt, greeting: sentPersona.greeting,
    style: sentPersona.style.split("\n").map((s) => s.trim()).filter(Boolean),
    preset: personaPresetId, title: preset ? preset.title : "",
  } });
  recapturePersonaBaseline(sentPersona);
  return true;
}
function personaIsDirty() {
  if (settingsBaseline === null) return false;
  const now = personaFieldsNow();
  if (!now) return false;
  return JSON.stringify(now) !== JSON.stringify(JSON.parse(settingsBaseline).persona);
}
// Her name as Settings shows it right now: what is typed on the Look tab,
// saved or not, else the saved name.
function personaNameNow() {
  const typed = nameInput ? nameInput.value.trim().slice(0, 32) : "";
  return typed || companionNameValue();
}
function paintPersonaNameNote() {
  const note = document.getElementById("personaNameNote");
  if (!note) return;
  const current = personaNameNow();
  note.textContent = `She is called ${current}. In her instructions, {name} becomes "${current}". Rename her on the Look tab.`;
}
function buildPersonaSection() {
  const panel = $("tabPersona"); if (!panel || panel.dataset.built) return; panel.dataset.built = "1";
  panel.append(slotHeader("persona", "Who she is", "Pick a personality to start from, then make it yours. It applies from her next reply."));
  const gallery = el("div", "persona-gallery");
  gallery.setAttribute("role", "group");
  gallery.setAttribute("aria-label", "Persona presets");
  const name = document.createElement("input"); name.id = "personaName"; name.placeholder = "Name";
  const prompt = document.createElement("textarea"); prompt.id = "personaPrompt"; prompt.className = "persona-prompt"; prompt.placeholder = "You are {name}...";
  const greeting = document.createElement("input"); greeting.id = "personaGreeting"; greeting.placeholder = "Greeting";
  const style = document.createElement("textarea"); style.id = "personaStyle"; style.placeholder = "Style rules, one per line";
  const msg = el("p", "test-msg", "");
  // Her name comes from one place, the Look tab. The persona file keeps its own
  // name only as a placeholder: the server swaps it (and {name}) for her name.
  name.hidden = true;
  const nameNote = el("p", "small-note persona-name-note", "");
  nameNote.id = "personaNameNote";
  const paintNameNote = () => paintPersonaNameNote();
  paintNameNote();
  const renderGallery = () => {
    gallery.replaceChildren();
    for (const preset of [...personaPresets, CUSTOM_PERSONA]) {
      const card = el("button", "persona-card");
      card.type = "button";
      card.dataset.preset = preset.id;
      card.setAttribute("aria-pressed", "false");
      card.append(el("span", "persona-card-title", preset.title), el("span", "persona-card-tagline", preset.tagline || ""));
      card.addEventListener("click", () => usePersonaPreset(preset.id));
      gallery.append(card);
    }
    paintPersonaState();
  };
  const editor = el("div", "persona-editor");
  editor.append(el("h3", "group-title", "Her instructions"), nameNote, name, el("label", "", "System prompt"), prompt, el("label", "", "Greeting"), greeting, el("label", "", "Style rules, one per line"), style, msg);
  panel.append(gallery, editor);
  prompt.addEventListener("input", () => paintPersonaState());
  Promise.all([api("/api/personas").catch(() => ({ presets: [] })), api("/api/persona")])
    .then(([list, d]) => {
      personaPresets = Array.isArray(list.presets) ? list.presets : [];
      personaPresetId = d.preset || "";
      applyPersonaFields(d); paintNameNote(); renderGallery();
      if (!settingsEditedSinceOpen) captureSettingsBaseline();
    })
    .catch((e) => { msg.textContent = e.message; msg.className = "test-msg bad"; });
}

function buildLookSection() {
  lookEl = el("div", "section");
  lookEl.append(el("p", "small-note", "Pick the face shown on the stage. The CD face is the default."));
  const cdRadio = radioInput("lookChoice", "cd", () => { applyAvatarChoice("cd"); });
  const cdHead = el("label", "radio-row look-secondary-choice");
  cdHead.append(cdRadio, el("span", "provider-name", "Use the CD face for now"));
  const vrmRadio = radioInput("lookChoice", "vrm", () => { applyAvatarChoice("vrm"); });
  const vrmHead = el("label", "radio-row");
  vrmHead.append(vrmRadio, el("span", "provider-name", "My VRM"));
  const preview = el("div", "vrm-preview");
  const img = document.createElement("img");
  img.className = "look-img"; img.src = "/static/cdorganic.png";
  img.alt = "CDorganic, the default avatar"; img.width = 768; img.height = 768;
  preview.append(img);
  const drop = el("div", "dropzone dropzone-primary", "Drop your .vrm here, or click to choose");
  drop.tabIndex = 0;
  drop.setAttribute("role", "button");
  drop.setAttribute("aria-label", "Drop your .vrm here, or click to choose");
  const fileInput = document.createElement("input");
  fileInput.type = "file"; fileInput.accept = ".vrm"; fileInput.hidden = true;
  fileInput.setAttribute("aria-label", "Choose a VRM avatar file");
  const msg = el("p", "small-note", "");
  msg.setAttribute("role", "status");
  msg.hidden = true;
  const removeBtn = el("button", null, "Remove avatar");
  removeBtn.type = "button";
  removeBtn.hidden = true;
  removeBtn.addEventListener("click", async () => {
    try { await idbDelete(); } catch { /* still clear the stage below */ }
    await applyAvatarChoice("cd");
    lookMsg("Avatar removed. Using the CD face.");
  });
  drop.addEventListener("click", () => fileInput.click());
  drop.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); fileInput.click(); }
  });
  fileInput.addEventListener("change", () => {
    const file = fileInput.files && fileInput.files[0];
    fileInput.value = "";
    handleVrmFile(file);
  });
  for (const type of ["dragenter", "dragover"]) {
    drop.addEventListener(type, (event) => { event.preventDefault(); drop.classList.add("drag"); });
  }
  drop.addEventListener("dragleave", () => drop.classList.remove("drag"));
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    drop.classList.remove("drag");
    handleVrmFile(event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0]);
  });
  lookEl.append(vrmHead, drop,
    el("p", "small-note", "No VRM yet? Make one free in VRoid Studio or pick one on VRoid Hub."),
    preview, cdHead,
    el("p", "small-note", "Your avatar stays in this browser and is never uploaded."), msg, removeBtn, fileInput);
  lookRefs = { cdRadio, vrmRadio, preview, img, drop, msg, removeBtn, fileInput };
  syncLookRadios();
  idbGet().then((rec) => { if (rec && lookRefs) lookRefs.removeBtn.hidden = false; }).catch(() => {});
}

/* ---------- Name section ---------- */
function buildNameSection() {
  nameEl = el("div", "section");
  const row = el("div", "field-row");
  const label = el("label", null, "What should she be called?");
  label.htmlFor = "companionName";
  nameInput = document.createElement("input");
  nameInput.type = "text";
  nameInput.id = "companionName";
  nameInput.maxLength = 32;
  nameInput.value = "CD";
  nameInput.autocomplete = "off";
  nameInput.addEventListener("input", () => { syncCompanionNameUI(); });
  row.append(label, nameInput);
  nameSetupNote = el("p", "small-note", "You can change it later in Settings.");
  nameEl.append(row, nameSetupNote);
}
let nameSetupNote = null;

/* ---------- shared test button ---------- */
// `shown` is what the card shows right now (model, voice), saved or not, so
// Test tries the choice on screen rather than the last saved one.
async function runTest(providerId, btn, msgEl, shown) {
  await savePendingKeys();
  btn.disabled = true;
  msgEl.textContent = "Testing...";
  msgEl.className = "test-msg";
  try {
    const resp = await api(`/api/test/${encodeURIComponent(providerId)}`, shown ? { method: "POST", body: shown } : { method: "POST" });
    let message = resp.message || (resp.ok ? "Working." : "Not working yet.");
    if (/402/.test(message)) message = "402 Payment Required — this key has no credits/billing for this model. Free models may work elsewhere; check billing or pick another provider. (" + new Date().toLocaleTimeString() + ")";
    msgEl.textContent = message;
    msgEl.className = `test-msg ${resp.ok ? "ok" : "bad"}`;
    return Boolean(resp.ok);
  } catch (err) {
    msgEl.textContent = err.message;
    msgEl.className = "test-msg bad";
    return false;
  } finally { btn.disabled = false; }
}

/* ---------- a local app's server address ---------- */
const ADDRESS_PROVIDERS = ["ollama", "lmstudio", "llamacpp", "kokoro"];
// Saved the moment it changes (like Free-only), so the card can re-check the
// server at its new place: the status dot, then its models or voices.
function buildAddressRow(inputId, currentId, after) {
  const row = el("div", "field-row address-row");
  const label = el("label", null, "Server address");
  label.htmlFor = inputId;
  const input = document.createElement("input");
  input.type = "text";
  input.id = inputId;
  input.inputMode = "url";
  input.spellcheck = false;
  input.autocomplete = "off";
  const note = el("p", "small-note", "");
  const refs = { row, input, note };
  input.addEventListener("change", async () => {
    const id = currentId();
    const provider = providersById[id];
    if (!provider) return;
    const urls = { ...((settings && settings.local_urls) || {}) };
    const typed = input.value.trim().replace(/\/+$/, "");
    if (!typed || typed === provider.default_base_url) delete urls[id]; else urls[id] = typed;
    if (!(await saveSettings({ local_urls: urls }))) return;
    provider.base_url = ((settings && settings.local_urls) || {})[id] || provider.default_base_url;
    paintAddressRow(refs, id);
    await refreshBrainDetect();
    after(id);
  });
  row.append(label, input, note);
  return refs;
}
function paintAddressRow(refs, id) {
  const provider = providersById[id] || {};
  refs.row.hidden = !ADDRESS_PROVIDERS.includes(id);
  if (refs.row.hidden) return;
  refs.input.value = provider.base_url || "";
  refs.input.placeholder = provider.default_base_url || "";
  const moved = provider.default_base_url && provider.base_url !== provider.default_base_url;
  refs.note.textContent = moved ? `Usually ${provider.default_base_url}. Clear the field to go back to it.` : "Change it if your server runs on another port or another computer.";
}

/* ---------- data loading / applying ---------- */
async function loadData() {
  const [freshSettings, providersResp, freshDetect] = await Promise.all([
    api("/api/settings"), api("/api/providers"), api("/api/local/detect"),
  ]);
  settings = freshSettings;
  providerList = providersResp.providers || [];
  providersById = {};
  for (const provider of providerList) providersById[provider.id] = provider;
  detect = freshDetect || {};
  keyPersistent = providerList.length ? Boolean(providerList[0].key && providerList[0].key.persistent) : true;
  if (!sectionsBuilt) {
    buildNameSection();
    buildBrainSection();
    buildVoiceSection();
    buildLookSection();
    buildPersonaSection();
    sectionsBuilt = true;
  }
  refreshKeyControls();
  refreshLocalDots();
}

let dataPromise = null;
function loadDataOnce() {
  if (!dataPromise) dataPromise = loadData().finally(() => { dataPromise = null; });
  return dataPromise;
}

// Before setup is finished, preselect a brain that can answer: the saved
// one if it works, else a local app that is running, else OpenRouter, whose
// free models need only a free key. Once onboarded, the saved choice stands.
function suggestedBrain() {
  const saved = settings.llm_provider || "llamacpp";
  if (settings.onboarded || brainReadiness(saved).ready) return saved;
  for (const id of ["ollama", "lmstudio", "llamacpp"]) {
    if (providersById[id] && brainReadiness(id).ready) return id;
  }
  return providersById.openrouter ? "openrouter" : saved;
}

// Re-probe the local apps (cheap, loopback only). If the saved brain just
// came up, forget the failure the last turn proved.
async function refreshBrainDetect() {
  const before = brainReadiness().ready;
  try {
    const fresh = await api("/api/local/detect");
    detect = { ...detect, ...fresh };
    for (const id of ["ollama", "lmstudio", "llamacpp", "kokoro"]) {
      if (providersById[id] && id in fresh) providersById[id].available = Boolean(fresh[id]);
    }
    refreshLocalDots();
  } catch { return; }
  if (!before && brainReadiness().ready) brainProven = null;
  refreshReadinessUI();
}

function applySettings() {
  if (!settings) return;
  recheckSttUnavailable();
  syncSttReadiness();
  if (brainRefs.freeOnly) brainRefs.freeOnly.checked = Boolean(settings.openrouter_free_only);
  selectBrain(suggestedBrain());
  selectTTS(settings.tts_provider || "none", true);
  selectSTT(settings.stt_provider || "whisper_local");
  syncCompanionNameUI();
  initSpeakerFromSettings();
  applyHandsFreeFromSettings();
}

/* ---------- setup dialog ---------- */
let setupStep = 1;
// Finish with a brain that cannot answer warns once; a second press goes on.
let finishWarned = false;
function brainFixHint(providerId) {
  const provider = providersById[providerId] || {};
  return provider.hosting === "local"
    ? "Start it, or pick OpenRouter above: its free models need only a free key."
    : "Paste a key above, or pick a local app that is running.";
}
const STEP_TITLES = ["Name", "Avatar", "Providers"];

function moveSectionsToSetup() {
  if (nameSetupNote) nameSetupNote.hidden = false;
  $("setupStep1").append(nameEl);
  $("setupStep2").append(lookEl);
  $("setupStep3").append(brainEl, voiceEl);
}
function moveSectionsToSettings() {
  // "Later in Settings" is wrong once you are in Settings.
  if (nameSetupNote) nameSetupNote.hidden = true;
  $("tabBrain").append(brainEl);
  $("tabVoice").append(voiceEl);
  $("tabLook").append(nameEl, lookEl);
}
function setSetupStep(step) {
  setupStep = step;
  $("setupStepLabel").textContent = `${step} OF 3`;
  $("setupTitle").textContent = STEP_TITLES[step - 1];
  for (let i = 1; i <= 3; i += 1) $(`setupStep${i}`).hidden = i !== step;
  $("setupBack").disabled = step === 1;
  // Steps 1-2 only advance, so say so; step 3 Skip finishes setup.
  $("setupSkip").textContent = step < 3 ? "Skip this step" : "Skip";
  $("setupNext").textContent = step === 3 ? "Finish" : "Next";
  $("setupError").hidden = true;
  finishWarned = false;
}
function openSetup(step = 1) {
  syncCompanionNameUI();
  moveSectionsToSetup();
  setSetupStep(step);
  const dialog = $("setupDialog");
  if (!dialog.open) dialog.showModal();
  $("setupTitle").focus();
}
function closeSetup() {
  $("setupDialog").close();
  applyHandsFreeFromSettings();
  refreshDuplexState();
  $("chatInput").focus();
}

$("setupBack").addEventListener("click", () => { if (setupStep > 1) setSetupStep(setupStep - 1); });
$("setupSkip").addEventListener("click", async () => {
  if (setupStep < 3) { setSetupStep(setupStep + 1); return; }
  $("setupSkip").disabled = true;
  try {
    if (!(await savePendingKeys())) return;
    if (await saveSettings({ onboarded: true })) closeSetup();
  } finally { $("setupSkip").disabled = false; }
});
$("setupNext").addEventListener("click", async () => {
  const btn = $("setupNext");
  btn.disabled = true;
  try {
    if (setupStep === 3 && !(await savePendingKeys())) return;
    if (setupStep === 3 && !finishWarned) {
      await refreshBrainDetect();
      const check = brainReadiness(selectedBrain);
      if (!check.ready) {
        finishWarned = true;
        showDialogError(`${check.reason}, so she can't answer. ${brainFixHint(selectedBrain)} Press Finish anyway to continue.`);
        btn.textContent = "Finish anyway";
        return;
      }
    }
    const payload = setupStep === 1
      ? { companion_name: collectCompanionName() }
      : setupStep === 3
        ? { ...collectBrain(), ...collectVoice(), onboarded: true }
        : null;
    if (payload && !(await saveSettings(payload))) return;
    if (setupStep < 3) setSetupStep(setupStep + 1);
    else closeSetup();
  } finally { btn.disabled = false; }
});
$("setupDialog").addEventListener("cancel", (event) => event.preventDefault());
// Enter in the name field on step 1 acts like Next.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !nameInput || event.target !== nameInput) return;
  const dlg = $("setupDialog");
  if (!dlg || !dlg.open || setupStep !== 1) return;
  event.preventDefault();
  $("setupNext").click();
});

/* ---------- settings dialog ---------- */
// Unsaved-changes guard: closing Settings (X, Escape, or a click outside)
// with edits still in the fields shows an inline bar instead of dropping
// them silently. Dirty means the Save payload differs from the values
// captured when Settings opened, or a key is typed but not yet saved.
let settingsBaseline = null;
let settingsEditedSinceOpen = false;
function settingsPayloadNow() {
  return { companion_name: collectCompanionName(), ...collectBrain(), ...collectVoice() };
}
function personaFieldsNow() {
  const name = document.getElementById("personaName");
  if (!name) return null;
  const prompt = document.getElementById("personaPrompt");
  const greeting = document.getElementById("personaGreeting");
  const style = document.getElementById("personaStyle");
  return {
    name: name.value,
    system_prompt: prompt ? prompt.value : "",
    greeting: greeting ? greeting.value : "",
    style: style ? style.value : "",
  };
}
function applyPersonaFields(data) {
  const name = document.getElementById("personaName");
  const prompt = document.getElementById("personaPrompt");
  const greeting = document.getElementById("personaGreeting");
  const style = document.getElementById("personaStyle");
  if (name) name.value = data.name || "";
  if (prompt) prompt.value = data.system_prompt || "";
  if (greeting) greeting.value = data.greeting || "";
  if (style) style.value = (data.style || []).join("\n");
}
function settingsSnapshotNow() {
  return {
    payload: settingsPayloadNow(),
    persona: personaFieldsNow(),
    pendingKey: keyControls.some((entry) => Boolean(entry.input.value.trim())),
  };
}
function captureSettingsBaseline() {
  settingsBaseline = JSON.stringify(settingsSnapshotNow());
  settingsEditedSinceOpen = false;
  hideUnsavedBar();
}
// Re-baseline only what a save actually wrote, so an auto-save (the
// Free-only toggle) cannot quietly mark other unsaved edits as saved.
function recaptureSettingsBaseline(payload) {
  if (settingsBaseline === null) { captureSettingsBaseline(); return; }
  const baseline = JSON.parse(settingsBaseline);
  // Only the values actually sent become saved. Everything else (including
  // a typed, unsaved key) keeps its old baseline and stays dirty.
  for (const key of Object.keys(payload || {})) {
    if (key in baseline.payload) baseline.payload[key] = payload[key];
  }
  settingsBaseline = JSON.stringify(baseline);
}
function recapturePersonaBaseline(sentPersona) {
  if (settingsBaseline === null) return;
  const baseline = JSON.parse(settingsBaseline);
  baseline.persona = sentPersona || personaFieldsNow();
  settingsBaseline = JSON.stringify(baseline);
}
function settingsIsDirty() {
  if (settingsBaseline === null) return false;
  return JSON.stringify(settingsSnapshotNow()) !== settingsBaseline;
}
function showUnsavedBar() { const bar = $("settingsUnsaved"); if (bar) bar.hidden = false; }
function hideUnsavedBar() { const bar = $("settingsUnsaved"); if (bar) bar.hidden = true; }
function requestSettingsClose() {
  if (!settingsIsDirty()) { hideUnsavedBar(); $("settingsDialog").close(); return; }
  showUnsavedBar();
}
async function discardSettingsChanges() {
  hideUnsavedBar();
  for (const entry of keyControls) entry.input.value = "";
  try { applyPersonaFields(await api("/api/persona")); } catch { showUnsavedBar(); return; }
  await applySettings();
  refreshKeyControls();
  captureSettingsBaseline();
  $("settingsDialog").close();
}
let currentTab = "brain";
const SETTINGS_TABS = ["brain", "voice", "look", "persona"];
// Each section's current choice, under its name in the sidebar.
function syncSettingsTabStatus() {
  const set = (id, text) => { const node = $(id); if (node) node.textContent = text; };
  if (selectedBrain) {
    const p = providersById[selectedBrain];
    set("tabStatusBrain", p ? p.label : selectedBrain);
  }
  const tts = providersById[selectedTTS];
  const sttShort = { whisper_local: "Whisper", groq_stt: "Groq", openai_stt: "OpenAI" }[selectedSTT] || "";
  set("tabStatusVoice", `${selectedTTS === "none" ? "Text only" : (tts ? tts.label : selectedTTS)} · ${sttShort}`);
  set("tabStatusLook", `${companionNameValue()} · ${avatarChoice === "vrm" ? "your VRM" : "CD face"}`);
  set("tabStatusPersona", personaStatusText());
}
function personaStatusText() {
  return (personaState && personaState.label) || "";
}

function selectTab(name, focus = false) {
  // A new section starts at its top, not wherever the last one was scrolled.
  const panels = document.querySelector(".settings-panels");
  if (panels && currentTab !== name) panels.scrollTop = 0;
  currentTab = name;
  for (const tab of SETTINGS_TABS) {
    const cap = tab[0].toUpperCase() + tab.slice(1);
    if (!$(`tabBtn${cap}`) || !$(`tab${cap}`)) continue;
    $(`tabBtn${cap}`).setAttribute("aria-selected", String(tab === name));
    $(`tabBtn${cap}`).tabIndex = tab === name ? 0 : -1;
    $(`tab${cap}`).hidden = tab !== name;
    if (focus && tab === name) $(`tabBtn${cap}`).focus();
  }
  if (name === "persona") paintPersonaNameNote();
}
for (const btn of document.querySelectorAll(".tabs button")) {
  btn.addEventListener("click", () => selectTab(btn.dataset.tab));
}
document.querySelector(".tabs").addEventListener("keydown", (event) => {
  const order = SETTINGS_TABS;
  const index = order.indexOf(currentTab);
  if (event.key === "ArrowRight" || event.key === "ArrowDown") { event.preventDefault(); selectTab(order[(index + 1) % order.length], true); }
  if (event.key === "ArrowLeft" || event.key === "ArrowUp") { event.preventDefault(); selectTab(order[(index + order.length - 1) % order.length], true); }
});

async function openSettings(tab, slot) {
  // Also bound as a click handler, so tab may be an Event.
  const startTab = typeof tab === "string" && SETTINGS_TABS.includes(tab) ? tab : "brain";
  if (slot === "asr" || slot === "tts") voiceSlot = slot;
  const dialog = $("settingsDialog");
  const btn = $("settingsBtn");
  const label = btn.querySelector("span:last-child");
  const oldLabel = label ? label.textContent : "";
  $("settingsError").hidden = true;
  $("settingsMsg").hidden = true;
  if (label) label.textContent = "Loading...";
  btn.disabled = true;
  let loadError = null;
  try {
    await loadDataOnce();
    moveSectionsToSettings();
    applySettings();
    refreshKeyControls();
    refreshLocalDots();
  } catch (err) {
    loadError = err;
    if (sectionsBuilt) moveSectionsToSettings();
  } finally {
    if (label) label.textContent = oldLabel;
    btn.disabled = false;
    $("settingsLoading").hidden = true;
  }
  captureSettingsBaseline();
  if (!dialog.open) dialog.showModal();
  selectTab(startTab);
  showVoiceSlot(voiceSlot);
  syncVoiceSwitch();
  syncSettingsTabStatus();
  // Open on what is chosen now, not on the top of a long list.
  const chosenCard = startTab === "brain" && brainRefs.cards && brainRefs.cards[selectedBrain];
  if (chosenCard) chosenCard.card.scrollIntoView({ block: "center" });
  if (loadError) {
    $("settingsError").textContent = loadError.message;
    $("settingsError").hidden = false;
  }
  $("settingsTitle").focus();
}
$("settingsBtn").addEventListener("click", openSettings);
$("settingsClose").addEventListener("click", requestSettingsClose);
$("settingsDialog").addEventListener("cancel", (event) => {
  if (settingsIsDirty()) { event.preventDefault(); showUnsavedBar(); }
});
$("settingsDialog").addEventListener("click", (event) => {
  if (event.target !== $("settingsDialog")) return;
  const rect = event.currentTarget.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
    requestSettingsClose();
  }
});
$("settingsDialog").addEventListener("input", (event) => {
  if (event.target && event.target.name === "lookChoice") return;
  settingsEditedSinceOpen = true;
});
$("settingsDialog").addEventListener("change", (event) => {
  if (event.target && event.target.name === "lookChoice") return;
  settingsEditedSinceOpen = true;
});
$("settingsKeepEditing").addEventListener("click", () => { hideUnsavedBar(); $("settingsTitle").focus(); });
$("settingsDiscard").addEventListener("click", () => { void discardSettingsChanges(); });
$("settingsSave").addEventListener("click", async () => {
  $("settingsError").hidden = true;
  $("settingsMsg").hidden = true;
  const sentSnapshot = settingsSnapshotNow();
  const payload = sentSnapshot.payload;
  $("settingsSave").disabled = true;
  try {
    if (!(await savePendingKeys())) return;
    // One Save for everything, the persona included.
    if (personaIsDirty()) {
      try { await savePersonaFields(); } catch (err) {
        $("settingsError").textContent = err.message || "Could not save the persona.";
        $("settingsError").hidden = false;
        return;
      }
    }
    if (await saveSettings(payload, sentSnapshot)) {
      $("settingsMsg").textContent = "Saved.";
      $("settingsMsg").hidden = false;
    }
  } finally { $("settingsSave").disabled = false; }
});
$("runSetupAgain").addEventListener("click", async () => {
  if (!(await savePendingKeys())) return;
  if (!(await saveSettings({ onboarded: false }))) return;
  clearChatHistory();
  $("settingsDialog").close();
  openSetup(1);
});

/* ---------- chat panel ---------- */
const logEl = $("log");
const chatInput = $("chatInput");
const sendBtn = $("sendBtn");
let socket = null;
let reconnectDelay = 500;
let streaming = false;
let assistantBubble = null;
let lastAssistantBubble = null;
let assistantText = "";

function scrollLog() { logEl.scrollTop = logEl.scrollHeight; }

/* ---------- message rows: who, when, and what you can do with it ---------- */
// Icons are built as SVG nodes (no HTML strings anywhere in the page).
const ICONS = {
  copy: [["rect", { x: 8, y: 8, width: 12, height: 12, rx: 2.5 }], ["path", { d: "M16 8V6.5A2.5 2.5 0 0 0 13.5 4h-7A2.5 2.5 0 0 0 4 6.5v7A2.5 2.5 0 0 0 6.5 16H8" }]],
  check: [["path", { d: "M5 12.5l4.5 4.5L19 7.5" }]],
  play: [["path", { d: "M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" }], ["path", { d: "M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" }]],
  pin: [["path", { d: "M9.5 4.5a3 3 0 0 0-3 3v.2a3 3 0 0 0-2 5.3 3 3 0 0 0 2 5 3 3 0 0 0 5.5 1.5V6a2.5 2.5 0 0 0-2.5-1.5z" }], ["path", { d: "M14.5 4.5a3 3 0 0 1 3 3v.2a3 3 0 0 1 2 5.3 3 3 0 0 1-2 5 3 3 0 0 1-5.5 1.5" }]],
};
const SVG_NS = "http://www.w3.org/2000/svg";
function iconSvg(name) {
  const span = document.createElement("span");
  span.className = "msg-tool-icon";
  const svg = document.createElementNS(SVG_NS, "svg");
  const attrs = { viewBox: "0 0 24 24", "aria-hidden": "true", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round" };
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  for (const [tag, shape] of ICONS[name] || []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(shape)) node.setAttribute(k, String(v));
    svg.append(node);
  }
  span.append(svg);
  return span;
}
function timeLabel(ts) {
  const d = ts ? new Date(ts) : new Date();
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function toolButton(label, icon, onClick) {
  const b = el("button", "msg-tool");
  b.type = "button";
  b.title = label;
  b.setAttribute("aria-label", label);
  b.append(iconSvg(icon));
  b.addEventListener("click", () => onClick(b));
  return b;
}
function flashTool(button, label) {
  const icon = button.querySelector(".msg-tool-icon");
  if (icon) icon.replaceWith(iconSvg("check"));
  button.classList.add("done");
  button.setAttribute("aria-label", label);
  button.title = label;
}
function messageText(bubble) {
  const row = bubble && bubble.closest(".msg");
  return (row && row.dataset.text) || (bubble ? bubble.textContent : "");
}
function setMessageText(bubble, text) {
  const row = bubble && bubble.closest(".msg");
  if (row) row.dataset.text = String(text || "");
}
function removeMessage(bubble) {
  const row = bubble && bubble.closest(".msg");
  (row || bubble).remove();
}
function makeMessage(role, text, ts) {
  const row = el("div", `msg ${role}`);
  const meta = el("div", "msg-meta");
  if (role === "assistant") meta.append(el("span", "msg-who", companionNameValue()));
  const when = el("time", "msg-time", timeLabel(ts));
  when.dateTime = new Date(ts || Date.now()).toISOString();
  meta.append(when);
  const bubble = el("div", `bubble ${role}`, role === "user" ? text : "");
  row.dataset.text = String(text || "");
  const tools = el("div", "msg-tools");
  tools.append(toolButton("Copy", "copy", (b) => {
    const value = messageText(bubble);
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(value).then(() => flashTool(b, "Copied"), () => {});
    }
  }));
  if (role === "assistant") {
    tools.append(toolButton("Say it again", "play", () => replayVoice(messageText(bubble))));
  } else {
    tools.append(toolButton("Remember this", "pin", (b) => { void rememberFromChat(messageText(bubble), b); }));
  }
  row.append(meta, bubble, tools);
  logEl.append(row);
  return bubble;
}

// "Say it again": her voice for one past reply, through the same queue.
function replayVoice(text) {
  if (!text || !voiceWillPlay()) {
    appendSystem("Her voice is off. Pick a voice in Settings > Voice.", "", { label: "Open voice settings", run: () => { void openSettings("voice", "tts"); } });
    return;
  }
  stopSpeechPlayback();
  speechState.voiceOffForReply = false;
  speechState.buffer = text;
  speechState.replyDone = true;
  extractSpeechSentences(true);
  void pumpSpeech();
}

/* ---------- memory: visible, sourced, forgettable ---------- */
let memoryFacts = [];
function provenanceLabel(fact) {
  const d = fact && fact.ts ? new Date(fact.ts) : null;
  const when = d && !Number.isNaN(d.getTime()) ? d.toLocaleDateString([], { month: "short", day: "numeric" }) : "";
  const source = String((fact && fact.source) || "unknown");
  return when ? `${source} · ${when}` : source;
}
function syncMemoryCount() {
  const count = $("memoryCount");
  if (count) count.textContent = String(memoryFacts.length);
  const btn = $("memoryBtn");
  if (btn) btn.setAttribute("aria-label", `What she remembers: ${memoryFacts.length} ${memoryFacts.length === 1 ? "memory" : "memories"}`);
}
function renderMemoryList() {
  const list = $("memoryList");
  if (!list) return;
  list.replaceChildren();
  for (const fact of memoryFacts) {
    const item = el("li", "memory-item");
    const body = el("div", "memory-body");
    body.append(el("span", "memory-text", fact.text), el("span", "memory-prov", provenanceLabel(fact)));
    const forget = el("button", "memory-forget", "Forget");
    forget.type = "button";
    forget.setAttribute("aria-label", `Forget: ${fact.text}`);
    forget.addEventListener("click", () => { void forgetMemory(fact.id); });
    item.append(body, forget);
    list.append(item);
  }
  const empty = $("memoryEmpty");
  if (empty) empty.hidden = memoryFacts.length > 0;
  syncMemoryCount();
}
async function loadMemory() {
  try {
    const data = await api("/api/memory");
    memoryFacts = Array.isArray(data.facts) ? data.facts : [];
  } catch { memoryFacts = []; }
  renderMemoryList();
}
async function forgetMemory(id) {
  try { await api(`/api/memory/${encodeURIComponent(id)}`, { method: "DELETE" }); } catch { /* already gone */ }
  memoryFacts = memoryFacts.filter((f) => f.id !== id);
  renderMemoryList();
  return true;
}
async function rememberFromChat(text, button) {
  const value = String(text || "").trim();
  if (!value) return;
  try {
    const data = await api("/api/memory", { method: "POST", body: { text: value.slice(0, 500), from: "chat" } });
    if (data.fact) memoryFacts.unshift(data.fact);
    renderMemoryList();
    if (button) flashTool(button, "Remembered");
  } catch (err) {
    appendSystem(err.message || "Could not save that memory.", "error");
  }
}
function openMemory(open) {
  const drawer = $("memoryDrawer");
  const btn = $("memoryBtn");
  if (!drawer || !btn) return;
  drawer.hidden = !open;
  btn.setAttribute("aria-expanded", String(open));
  if (open) { void loadMemory(); const input = $("memoryInput"); if (input) input.focus(); }
  else btn.focus();
}
// A memory saved from "remember that ..." shows up in the conversation,
// with an undo, right where it was said.
function appendMemoryNote(fact) {
  if (!fact || !fact.text) return;
  memoryFacts.unshift({ source: "you said", ts: new Date().toISOString(), ...fact });
  syncMemoryCount();
  const note = el("div", "memory-note");
  note.append(iconSvg("pin"), el("span", "memory-note-text", `Remembered: ${fact.text}`));
  const undo = el("button", "memory-undo", "Undo");
  undo.type = "button";
  undo.addEventListener("click", async () => {
    undo.disabled = true;
    await forgetMemory(fact.id);
    note.classList.add("undone");
    note.querySelector(".memory-note-text").textContent = `Forgotten: ${fact.text}`;
    undo.remove();
  });
  note.append(undo);
  const pendingRow = assistantBubble && assistantBubble.closest(".msg");
  if (pendingRow && pendingRow.parentNode === logEl) logEl.insertBefore(note, pendingRow);
  else logEl.append(note);
  scrollLog();
}
// Under a reply: which memories it drew on, and where each came from.
function attachRecalled(bubble, recalled) {
  const row = bubble && bubble.closest(".msg");
  if (!row || !Array.isArray(recalled) || !recalled.length) return;
  const box = el("details", "msg-memories");
  box.append(el("summary", "", `Used ${recalled.length} ${recalled.length === 1 ? "memory" : "memories"}`));
  const list = el("ul");
  for (const fact of recalled) {
    const item = el("li");
    item.append(el("span", "memory-text", fact.text), el("span", "memory-prov", provenanceLabel(fact)));
    list.append(item);
  }
  box.append(list);
  row.insertBefore(box, row.querySelector(".msg-tools"));
}

function autoGrowInput() {
  chatInput.style.height = "auto";
  chatInput.style.height = `${Math.min(168, chatInput.scrollHeight)}px`;
}
function removeLogHint() {
  const hint = logEl.querySelector(".log-hint");
  if (hint) hint.remove();
}
/* ---------- chat history (last 50 visible messages, never keys) ---------- */
const CHAT_HISTORY_KEY = "cdlite-chat-history";
let chatHistory = [];
function saveChatHistory() {
  try { localStorage.setItem(CHAT_HISTORY_KEY, JSON.stringify(chatHistory.slice(-50))); } catch { /* storage unavailable */ }
}
function rememberChatMessage(role, text) {
  const value = String(text || "");
  if (!value.trim()) return;
  chatHistory.push({ role, text: value, ts: Date.now() });
  chatHistory = chatHistory.slice(-50);
  saveChatHistory();
}
function clearChatHistory() {
  chatHistory = [];
  try { localStorage.removeItem(CHAT_HISTORY_KEY); } catch { /* storage unavailable */ }
}
function restoreChatHistory() {
  let stored = null;
  try { stored = JSON.parse(localStorage.getItem(CHAT_HISTORY_KEY) || "[]"); } catch { stored = null; }
  if (!Array.isArray(stored)) return;
  const valid = stored.filter((m) => m && (m.role === "user" || m.role === "assistant") && typeof m.text === "string" && m.text.trim());
  if (!valid.length) return;
  chatHistory = valid.slice(-50);
  removeLogHint();
  for (const message of chatHistory) {
    if (message.role === "user") {
      makeMessage("user", message.text, message.ts);
    } else {
      const bubble = makeMessage("assistant", "", message.ts);
      renderMarkdownInto(bubble, message.text);
      setMessageText(bubble, message.text);
    }
  }
  scrollLog();
}

/* ---------- safe markdown subset for assistant replies ---------- */
function appendInlineMarkdown(parent, text) {
  const pattern = /(`[^`\n]+`)|(\*\*[\s\S]+?\*\*)|(\*[^*\n]+?\*)|(\[([^\]]+)\]\(([^)\s]+)\))/g;
  let last = 0;
  let match;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) parent.append(document.createTextNode(text.slice(last, match.index)));
    const token = match[0], code = match[1], bold = match[2], italic = match[3], link = match[4], linkText = match[5], linkUrl = match[6];
    if (code) {
      parent.append(el("code", null, code.slice(1, -1)));
    } else if (bold) {
      const node = el("strong");
      appendInlineMarkdown(node, bold.slice(2, -2));
      parent.append(node);
    } else if (italic) {
      const node = el("em");
      appendInlineMarkdown(node, italic.slice(1, -1));
      parent.append(node);
    } else if (link) {
      if (/^https?:\/\//i.test(linkUrl)) {
        const node = el("a", null, linkText);
        node.href = linkUrl;
        node.target = "_blank";
        node.rel = "noopener noreferrer";
        parent.append(node);
      } else {
        parent.append(document.createTextNode(token));
      }
    }
    last = match.index + token.length;
  }
  if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
}

function renderMarkdownInto(container, text) {
  while (container.firstChild) container.firstChild.remove();
  const lines = String(text || "").split(/\r?\n/);
  const isBlank = (line) => !line.trim();
  const isFence = (line) => /^\s*```/.test(line);
  const isBullet = (line) => /^\s*[-*+]\s+/.test(line);
  const isNumbered = (line) => /^\s*\d+[.)]\s+/.test(line);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (isBlank(line)) { i += 1; continue; }
    if (isFence(line)) {
      i += 1;
      const codeLines = [];
      while (i < lines.length && !isFence(lines[i])) { codeLines.push(lines[i]); i += 1; }
      if (i < lines.length) i += 1;
      const pre = el("pre");
      pre.append(el("code", null, codeLines.join("\n")));
      container.append(pre);
      continue;
    }
    if (isBullet(line) || isNumbered(line)) {
      const ordered = isNumbered(line);
      const list = el(ordered ? "ol" : "ul");
      const itemPattern = ordered ? /^\s*\d+[.)]\s+/ : /^\s*[-*+]\s+/;
      while (i < lines.length && (ordered ? isNumbered(lines[i]) : isBullet(lines[i]))) {
        const item = el("li");
        appendInlineMarkdown(item, lines[i].replace(itemPattern, ""));
        list.append(item);
        i += 1;
      }
      container.append(list);
      continue;
    }
    const paragraphLines = [];
    while (i < lines.length && !isBlank(lines[i]) && !isFence(lines[i]) && !isBullet(lines[i]) && !isNumbered(lines[i])) {
      paragraphLines.push(lines[i]);
      i += 1;
    }
    const p = el("p");
    paragraphLines.forEach((paraLine, idx) => {
      if (idx) p.append(document.createElement("br"));
      appendInlineMarkdown(p, paraLine);
    });
    container.append(p);
  }
}

let lastSystemText = "";
function appendSystem(text, kind, action) {
  if (text === lastSystemText && /Reconnecting|Not connected/.test(text)) return;
  lastSystemText = text;
  removeLogHint();
  const line = el("div", `system-line${kind === "error" ? " error" : ""}`, text);
  // An error that has one known fix carries a button to it, not a dead end.
  if (action) {
    const btn = el("button", "system-action", action.label);
    btn.type = "button";
    btn.addEventListener("click", action.run);
    line.append(btn);
  }
  logEl.append(line);
  scrollLog();
}
function ensureAssistantBubble() {
  if (!assistantBubble) {
    removeLogHint();
    // Empty until the first word arrives; CSS shows typing dots meanwhile.
    assistantBubble = makeMessage("assistant", "");
    lastAssistantBubble = assistantBubble;
  }
  return assistantBubble;
}
function finishStream(keepSpeech = false) {
  if (streaming && assistantText) rememberChatMessage("assistant", assistantText);
  streaming = false;
  assistantBubble = null;
  assistantText = "";
  sendBtn.textContent = "Send";
  sendBtn.classList.remove("stopping");
  if (!keepSpeech) {
    stopSpeechPlayback();
  } else if (!speechIsActive()) {
    stageApi.setSpeaking(false);
    stageApi.setLevel(0);
  }
  $("stageStatus").textContent = keepSpeech && speechIsActive() ? "Speaking..." : idleStageText();
  refreshDuplexState();
}

function handleSocketMessage(event) {
  let msg;
  try { msg = JSON.parse(event.data); } catch { return; }
  if (msg.type === "delta") {
    const bubble = ensureAssistantBubble();
    assistantText += msg.text || "";
    renderMarkdownInto(bubble, assistantText);
    scrollLog();
    // With a voice on the way, the audio alone moves the mouth (it used to
    // flap from text for the 1-3 s the voice took to arrive). Text drives
    // the mouth only when no voice will play.
    if (!voiceWillPlay()) {
      stageApi.setSpeaking(true);
      stageApi.setGlow(Math.min(1, 0.45 + Math.min(0.55, (msg.text || "").length / 30)));
      $("stageStatus").textContent = "Speaking...";
    }
    feedSpeech(msg.text || "");
    refreshDuplexState();
  } else if (msg.type === "replace") {
    const bubble = ensureAssistantBubble();
    assistantText = msg.text || "";
    renderMarkdownInto(bubble, assistantText);
    scrollLog();
    resetSpeechBuffer(msg.text || "");
  } else if (msg.type === "remembered") {
    appendMemoryNote(msg.fact);
  } else if (msg.type === "done") {
    if (msg.text || assistantText) brainProven = true;
    if (msg.text || assistantText) {
      const bubble = ensureAssistantBubble();
      if (msg.text) { assistantText = msg.text; renderMarkdownInto(bubble, assistantText); }
      setMessageText(bubble, assistantText);
      attachRecalled(bubble, msg.recalled);
      scrollLog();
    }
    flushSpeechRemainder();
    finishStream(true);
  } else if (msg.type === "error") {
    if (assistantBubble && !assistantText) removeMessage(assistantBubble);
    const brainFix = msg.fix === "brain";
    if (brainFix) brainProven = false;
    appendSystem(msg.message || "Something went wrong.", "error",
      brainFix ? { label: "Fix the brain", run: () => { void openSettings("brain"); } } : null);
    finishStream();
  } else if (msg.type === "cancelled") {
    if (assistantBubble && !assistantText) removeMessage(assistantBubble);
    else if (assistantBubble) setMessageText(assistantBubble, assistantText);
    appendSystem("Stopped");
    finishStream();
  }
}

let consecutiveFailedAttempts = 0;

async function refreshToken() {
  try {
    const resp = await fetch("/", { headers: { Accept: "text/html" } });
    if (!resp.ok) return false;
    const html = await resp.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const fresh = doc.querySelector('meta[name="cdlite-token"]')?.content || "";
    if (!fresh) return false;
    TOKEN = fresh;
    return true;
  } catch { return false; }
}

function connect() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const current = new WebSocket(`${proto}//${window.location.host}/ws?token=${encodeURIComponent(TOKEN)}`);
  socket = current;
  let opened = false;
  current.addEventListener("open", () => {
    opened = true;
    consecutiveFailedAttempts = 0;
    reconnectDelay = 500;
    $("reconnectDot").hidden = true;
    lastSystemText = "";
    setConnected(true);
    void loadMemory();
  });
  current.addEventListener("message", handleSocketMessage);
  current.addEventListener("close", () => {
    if (socket !== current) return;
    $("reconnectDot").hidden = false;
    setConnected(false);
    const st = $("stageStatus"); if (st) st.textContent = `Reconnecting in ${Math.round(reconnectDelay / 100) / 10}s...`;
    if (streaming) finishStream();
    if (!opened) consecutiveFailedAttempts += 1;
    else consecutiveFailedAttempts = 0;
    const shouldRefreshToken = !opened || consecutiveFailedAttempts >= 2;
    const delay = reconnectDelay;
    reconnectDelay = Math.min(5000, reconnectDelay * 2);
    window.setTimeout(() => {
      if (shouldRefreshToken) void refreshToken().finally(() => connect());
      else connect();
    }, delay);
  });
  current.addEventListener("error", () => {
    try { current.close(); } catch { /* already closing */ }
  });
}

function cancelReply() {
  stopSpeechPlayback();
  if (!streaming) return;
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "cancel" }));
  } else {
    appendSystem("Stopped");
    finishStream();
  }
}

function sendText(text) {
  if (!socket || socket.readyState !== WebSocket.OPEN) {
    appendSystem("Not connected yet. Reconnecting...", "error");
    return false;
  }
  removeLogHint();
  // While sharing, each message carries one snapshot of the screen.
  const frame = captureShareFrame();
  const userBubble = makeMessage("user", text);
  const userMeta = userBubble.parentElement && userBubble.parentElement.querySelector(".msg-meta");
  if (frame && userMeta) userMeta.prepend(el("span", "msg-seen", "with your screen"));
  rememberChatMessage("user", text);
  if (chatInput.value.trim() === text) { chatInput.value = ""; autoGrowInput(); }
  streaming = true;
  assistantText = "";
  ensureAssistantBubble();
  scrollLog();
  sendBtn.textContent = "Stop";
  sendBtn.classList.add("stopping");
  // Thinking is not speaking: the mouth stays shut until there is a reply.
  $("stageStatus").textContent = "Thinking...";
  socket.send(JSON.stringify(frame ? { type: "user_text", text, image: frame } : { type: "user_text", text }));
  refreshDuplexState();
  return true;
}

// One frame of the shared screen, scaled to at most 1280 px wide, as JPEG.
// Nothing is captured unless sharing is on and a message is being sent.
const SHARE_FRAME_MAX_W = 1280;
function captureShareFrame() {
  const video = $("sharePreview");
  if (!shareStream || !video || !video.videoWidth || !video.videoHeight) return null;
  const scale = Math.min(1, SHARE_FRAME_MAX_W / video.videoWidth);
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(video.videoWidth * scale);
  canvas.height = Math.round(video.videoHeight * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  try {
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", 0.72);
  } catch { return null; }
}

function sendCurrent() {
  const text = chatInput.value.trim();
  if (streaming) {
    // Cut-in: stop the current reply and send the typed message in one press.
    // With an empty box, this is just Stop (Escape only stops too).
    cancelReply();
    if (!text) return;
    void (async () => {
      await waitForStreamEnd();
      if (streaming) finishStream();
      sendText(text);
    })();
    return;
  }
  if (!text) return;
  sendText(text);
}

$("chatForm").addEventListener("submit", (event) => {
  event.preventDefault();
  sendCurrent();
});
chatInput.addEventListener("input", autoGrowInput);
$("brainChip").addEventListener("click", () => { void openSettings("brain"); });
$("memoryBtn").addEventListener("click", () => openMemory($("memoryDrawer").hidden));
$("memoryClose").addEventListener("click", () => openMemory(false));
$("memoryDrawer").addEventListener("keydown", (event) => {
  if (event.key === "Escape") { event.stopPropagation(); openMemory(false); }
});
$("memoryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("memoryInput");
  const value = input.value.trim();
  if (!value) return;
  try {
    const data = await api("/api/memory", { method: "POST", body: { text: value } });
    if (data.fact) memoryFacts.unshift(data.fact);
    input.value = "";
    renderMemoryList();
  } catch (err) {
    appendSystem(err.message || "Could not save that memory.", "error");
  }
});
chatInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendCurrent();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if ($("setupDialog").open || $("settingsDialog").open) return;
  if (cancelMic()) return;
  if (streaming) cancelReply();
  else if (speechIsActive()) stopSpeechPlayback();
});

/* ---------- voice: push-to-talk and spoken replies ---------- */
function readSpeakerStored() {
  try { return localStorage.getItem("cdlite-speaker"); } catch { return null; }
}

const speakerStored = readSpeakerStored();
const speechState = {
  enabled: speakerStored === null ? true : speakerStored === "true",
  buffer: "",
  queue: [],
  ahead: null,
  playing: false,
  pumping: false,
  replyDone: true,
  voiceOffForReply: false,
  generation: 0,
  ctx: null,
  analyser: null,
  source: null,
  raf: 0,
  timeData: null,
  sampler: new SpeechVisemeSampler(),
  floatTimeData: null,
  freqData: null,
  lastLipTs: 0,
};

let micMuted = false;
let shareStream = null;

const micState = {
  recorder: null,
  stream: null,
  cachedStream: null,
  borrowedStream: false,
  pendingStop: false,
  starting: false,
  holdStartedAt: 0,
  releasedAt: 0,
  chunks: [],
  startedAt: 0,
  raf: 0,
  ctx: null,
  analyser: null,
  source: null,
  timeData: null,
  holding: false,
  discarded: false,
};

// Live hold lifecycle (release sends, Escape cancels, 60 s auto-stop). The
// session forwards the outcome here; stopMic does the recorder work.
const holdSession = createHoldSession({
  onFinish(mode) {
    if (mode === "cancel") micState.discarded = true;
    stopMic();
  },
});

function liveStream(stream) {
  return Boolean(stream && stream.getTracks && stream.getTracks().some((track) => track.readyState === "live"));
}

function releaseCachedMicStream() {
  // cachedStream only ever holds our own stream, never a borrowed one.
  const stream = micState.cachedStream;
  micState.cachedStream = null;
  if (stream) {
    stream.getTracks().forEach((track) => { try { track.stop(); } catch { /* already stopped */ } });
  }
}

function syncSpeakerBtn() {
  const btn = $("speakerBtn");
  if (btn) {
    btn.setAttribute("aria-pressed", String(speechState.enabled));
    btn.classList.toggle("is-off", !speechState.enabled);
    setPocketState("speakerBtn", speechState.enabled ? "ON" : "OFF");
  }
}

function initSpeakerFromSettings() {
  const stored = readSpeakerStored();
  if (stored !== null && stored !== "") {
    speechState.enabled = stored === "true";
  } else if (settings) {
    speechState.enabled = settings.tts_provider !== "none";
  }
  syncSpeakerBtn();
}

function toggleSpeaker() {
  speechState.enabled = !speechState.enabled;
  try { localStorage.setItem("cdlite-speaker", String(speechState.enabled)); } catch { /* preference only */ }
  syncSpeakerBtn();
  if (!speechState.enabled) {
    stopSpeechPlayback();
  } else {
    speechState.voiceOffForReply = false;
    void pumpSpeech();
  }
}

function speechIsActive() {
  return Boolean(speechState.playing || speechState.pumping || speechState.source || speechState.queue.length || speechState.ahead);
}

function ensureAudioContext() {
  if (!speechState.ctx) {
    const AudioCtor = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtor({ latencyHint: "interactive" });
    speechState.ctx = ctx;
    // Speakers get the voice directly. The lip-sync analyser hears it
    // through a delay equal to the output latency, so the mouth moves with
    // what you hear, not with samples still on their way to the speakers.
    speechState.output = ctx.createGain();
    speechState.output.connect(ctx.destination);
    speechState.analysisDelay = ctx.createDelay(1);
    speechState.analyser = ctx.createAnalyser();
    // 1024 samples (about 21 ms at 48 kHz) and light smoothing: the viseme
    // sampler smooths on its own, so the analyser should not add lag.
    speechState.analyser.fftSize = 1024;
    speechState.analyser.smoothingTimeConstant = 0.2;
    speechState.analysisDelay.connect(speechState.analyser);
    // A silent sink keeps the analysis branch pulled by the graph.
    const sink = ctx.createGain();
    sink.gain.value = 0;
    speechState.analyser.connect(sink);
    sink.connect(ctx.destination);
  }
  syncAnalysisDelay();
  if (speechState.ctx.state === "suspended") speechState.ctx.resume().catch(() => {});
  return speechState.ctx;
}

// Audio leads the picture by baseLatency + outputLatency (Bluetooth can be
// 200 ms+); the frame or two the avatar takes to draw is taken back off.
const VISUAL_PIPELINE_S = 0.025;
function syncAnalysisDelay() {
  const ctx = speechState.ctx;
  if (!ctx || !speechState.analysisDelay) return;
  const latency = (Number(ctx.baseLatency) || 0) + (Number(ctx.outputLatency) || 0);
  speechState.analysisDelay.delayTime.value = Math.min(0.5, Math.max(0, latency - VISUAL_PIPELINE_S));
}

function voiceWillPlay() {
  return Boolean(speechState.enabled && !speechState.voiceOffForReply && settings && settings.tts_provider && settings.tts_provider !== "none");
}

function rmsFromAnalyser(analyser, data) {
  analyser.getByteTimeDomainData(data);
  let sum = 0;
  for (let i = 0; i < data.length; i += 1) {
    const value = (data[i] - 128) / 128;
    sum += value * value;
  }
  return Math.sqrt(sum / data.length);
}

function stopLipSyncRaf() {
  if (speechState.raf) {
    cancelAnimationFrame(speechState.raf);
    speechState.raf = 0;
  }
  speechState.sampler.reset();
  speechState.lastLipTs = 0;
  if (stageApi.setVisemes) stageApi.setVisemes({ aa: 0, ee: 0, ih: 0, oh: 0, ou: 0 });
}

function startLipSyncRaf() {
  stopLipSyncRaf();
  stageApi.setSpeaking(true);
  const tick = (ts) => {
    const analyser = speechState.analyser;
    if (!analyser) { speechState.raf = 0; return; }
    if (!speechState.floatTimeData || speechState.floatTimeData.length !== analyser.fftSize) {
      speechState.floatTimeData = new Float32Array(analyser.fftSize);
    }
    if (!speechState.freqData || speechState.freqData.length !== analyser.frequencyBinCount) {
      speechState.freqData = new Float32Array(analyser.frequencyBinCount);
    }
    if (!speechState.timeData || speechState.timeData.length !== analyser.fftSize) {
      speechState.timeData = new Uint8Array(analyser.fftSize);
    }
    analyser.getFloatTimeDomainData(speechState.floatTimeData);
    analyser.getFloatFrequencyData(speechState.freqData);
    const now = Number.isFinite(ts) ? ts : performance.now();
    const dt = speechState.lastLipTs ? Math.min(0.5, Math.max(0.001, (now - speechState.lastLipTs) / 1000)) : 1 / 60;
    speechState.lastLipTs = now;
    const sampled = speechState.sampler.sample(
      speechState.floatTimeData, speechState.freqData,
      speechState.ctx.sampleRate, analyser.fftSize, dt,
    );
    const level = Math.min(1, Math.max(0, rmsFromAnalyser(analyser, speechState.timeData) * 6));
    stageApi.setLevel(level);
    if (stageApi.setVisemes) stageApi.setVisemes(sampled.visemes);
    speechState.raf = requestAnimationFrame(tick);
  };
  speechState.raf = requestAnimationFrame(tick);
}

function extractSpeechSentences(flush) {
  let buffer = speechState.buffer;
  let from = 0;
  for (;;) {
    let end = -1;
    for (let i = from; i < buffer.length; i += 1) {
      const ch = buffer[i];
      if (ch === "." || ch === "!" || ch === "?" || ch === "\n") { end = i; break; }
    }
    if (end === -1) break;
    const candidate = buffer.slice(0, end + 1).trim();
    // A short sentence ("Sure thing.") rides along with the next one instead of being dropped.
    if (candidate.length < 12) { from = end + 1; continue; }
    speechState.queue.push(candidate);
    buffer = buffer.slice(end + 1);
    from = 0;
  }
  speechState.buffer = buffer;
  if (flush) {
    const rest = buffer.trim();
    speechState.buffer = "";
    if (rest) speechState.queue.push(rest);
  }
}

function feedSpeech(text) {
  if (!text) return;
  if (speechState.replyDone) speechState.voiceOffForReply = false;
  speechState.replyDone = false;
  if (!speechState.enabled || speechState.voiceOffForReply) return;
  speechState.buffer += text;
  extractSpeechSentences(false);
  void pumpSpeech();
}

function resetSpeechBuffer(text) {
  speechState.buffer = text || "";
  speechState.replyDone = false;
  if (!speechState.enabled || speechState.voiceOffForReply) return;
  extractSpeechSentences(false);
  void pumpSpeech();
}

function flushSpeechRemainder() {
  speechState.replyDone = true;
  if (!speechState.enabled || speechState.voiceOffForReply) {
    speechState.buffer = "";
    return;
  }
  extractSpeechSentences(true);
  void pumpSpeech();
}

function stopSpeechPlayback() {
  speechState.generation += 1;
  speechState.queue = [];
  speechState.ahead = null;
  speechState.buffer = "";
  speechState.replyDone = true;
  speechState.playing = false;
  const source = speechState.source;
  speechState.source = null;
  if (source) {
    try { source.stop(); } catch { /* already ended */ }
    try { source.disconnect(); } catch { /* already disconnected */ }
  }
  stopLipSyncRaf();
  stageApi.setSpeaking(false);
  stageApi.setLevel(0);
  refreshDuplexState();
}

// Her next sentence is made while this one plays. Fetching it only after
// playback left a 14 s silence between two sentences on a local voice server
// that needs ~10 s a sentence. One ahead, not all: a local server works
// through requests one at a time anyway.
function fetchSpeech(sentence) {
  return fetch("/api/tts", {
    method: "POST",
    headers: { "X-CDLite-Token": TOKEN, "Content-Type": "application/json" },
    body: JSON.stringify({ text: sentence }),
  }).then(async (resp) => {
    if (resp.status === 204) return { off: true };
    return resp.ok ? { bytes: await resp.arrayBuffer() } : {};
  }).catch(() => ({}));
}
function speechAhead() {
  if (!speechState.ahead && speechState.queue.length) {
    speechState.ahead = { generation: speechState.generation, made: fetchSpeech(speechState.queue.shift()) };
  }
}
function takeSpeech() {
  speechAhead();
  const next = speechState.ahead;
  speechState.ahead = null;
  return next && next.generation === speechState.generation ? next.made : null;
}

function playAudioBuffer(buffer) {
  return new Promise((resolve) => {
    const ctx = ensureAudioContext();
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(speechState.output);
    source.connect(speechState.analysisDelay);
    syncAnalysisDelay();
    speechState.source = source;
    stageApi.setSpeaking(true);
    startLipSyncRaf();
    refreshDuplexState();
    source.onended = () => {
      if (speechState.source === source) speechState.source = null;
      refreshDuplexState();
      resolve();
    };
    try {
      source.start();
    } catch {
      if (speechState.source === source) speechState.source = null;
      refreshDuplexState();
      resolve();
    }
  });
}

async function pumpSpeech() {
  if (!speechState.enabled || speechState.voiceOffForReply) return;
  // Already speaking: a sentence that just arrived starts being made now.
  if (speechState.pumping) { speechAhead(); return; }
  speechState.pumping = true;
  const generation = speechState.generation;
  try {
    while (generation === speechState.generation && speechState.enabled && !speechState.voiceOffForReply) {
      const made = takeSpeech();
      if (!made) break;
      speechState.playing = true;
      refreshDuplexState();
      const got = await made;
      if (generation !== speechState.generation || !speechState.enabled) break;
      if (got.off) {
        speechState.voiceOffForReply = true;
        speechState.queue = [];
        speechState.ahead = null;
        break;
      }
      if (!got.bytes) continue;
      let audioBuffer = null;
      try {
        audioBuffer = await ensureAudioContext().decodeAudioData(got.bytes);
      } catch { audioBuffer = null; }
      if (generation !== speechState.generation || !speechState.enabled) break;
      if (!audioBuffer) continue;
      speechAhead();
      await playAudioBuffer(audioBuffer);
      if (generation !== speechState.generation) break;
    }
  } finally {
    speechState.playing = false;
    speechState.pumping = false;
    if (generation === speechState.generation && !speechState.queue.length && !speechState.ahead && !speechState.source) {
      stopLipSyncRaf();
      stageApi.setLevel(0);
      if (speechState.replyDone) stageApi.setSpeaking(false);
    }
    refreshDuplexState();
  }
}

async function playTTSSample(preview) {
  if (speechIsActive()) return;
  try {
    const resp = await fetch("/api/tts", {
      method: "POST",
      headers: { "X-CDLite-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify(preview ? { text: "Hi, I'm ready.", preview } : { text: "Hi, I'm ready." }),
    });
    if (resp.status === 204 || !resp.ok) return;
    const ctx = ensureAudioContext();
    const audioBuffer = await ctx.decodeAudioData(await resp.arrayBuffer());
    await playAudioBuffer(audioBuffer);
    if (!speechIsActive()) {
      stopLipSyncRaf();
      stageApi.setLevel(0);
      stageApi.setSpeaking(false);
      refreshDuplexState();
    }
  } catch { /* the provider test message already explains the result */ }
}

/* ---------- hands-free duplex listening ---------- */
let handsFreeOn = false;
let handsFreeHearing = false;
let handsFreeProcessing = false;
let handsFreeBlocked = false;
let handsFreePausedForPTT = false;
let handsFreeListener = null;
let handsFreeQueue = Promise.resolve();
let sttUnavailable = false;
let sttUnavailableMessage = "";
let sttMissingWarnedInChat = false;
let groqRateLimited = false;
let groqRateLimitMessage = "";
let micBlocked = false;
let micBlockedHandsFree = false;

function noteSttUnavailable(message) {
  sttUnavailable = true;
  sttUnavailableMessage = message || "Download the Whisper model in Settings > Voice first.";
  const statusEl = $("stageStatus");
  if (statusEl) statusEl.textContent = sttUnavailableMessage;
  if (!sttMissingWarnedInChat) {
    sttMissingWarnedInChat = true;
    appendSystem(sttUnavailableMessage, "error");
  }
  refreshDuplexState();
}

function groqSegmentTooShort(blob, speechSeconds) {
  if (!settings || settings.stt_provider !== "groq_stt") return false;
  let seconds = typeof speechSeconds === "number" && Number.isFinite(speechSeconds) ? speechSeconds : null;
  if (seconds === null && blob && typeof blob.size === "number") seconds = Math.max(0, blob.size - 44) / 32000;
  return seconds !== null && seconds < 0.4;
}

function noteGroqRateLimited(message) {
  groqRateLimitMessage = message || "Groq's free limit was reached. Try again in a minute, or switch to local Whisper.";
  const alreadyShown = groqRateLimited;
  groqRateLimited = true;
  const statusEl = $("stageStatus");
  if (statusEl) statusEl.textContent = groqRateLimitMessage;
  if (!alreadyShown) refreshDuplexState();
}

function clearGroqRateLimit() {
  groqRateLimited = false;
  groqRateLimitMessage = "";
}

// Say up front when listening cannot work, instead of letting the first
// spoken sentence fail: no local Whisper yet, or a cloud choice with no key.
function syncSttReadiness() {
  if (!settings) return;
  let message = "";
  if (settings.stt_provider === "whisper_local") {
    const status = detect.whisper_status;
    if (status === "not_installed") message = "Typing only: voice input needs the voice extra (install.bat --voice), or Groq in Settings > Voice.";
    else if (status && status !== "ready") message = "Typing only: download Whisper in Settings > Voice to talk.";
  } else {
    const provider = providersById[settings.stt_provider];
    if (provider && provider.needs_key && !(provider.key && provider.key.set)) message = `Typing only: add a ${provider.label} key in Settings > Voice to talk.`;
  }
  if (!message) {
    if (handsFreeOn && !sttUnavailable) void startHandsFreeListener();
    return;
  }
  sttUnavailable = true;
  sttUnavailableMessage = message;
  refreshDuplexState();
}

function recheckSttUnavailable() {
  if (!sttUnavailable && !groqRateLimited) return;
  sttUnavailable = false;
  sttUnavailableMessage = "";
  groqRateLimited = false;
  groqRateLimitMessage = "";
  refreshDuplexState();
  // Re-assert what still blocks listening, or start listening if nothing does.
  syncSttReadiness();
}

function setMicBlocked(blocked) {
  micBlocked = Boolean(blocked);
  syncMicMuteBtn();
}

function syncAvatarState() {
  let next = "idle";
  if (speechIsActive()) next = "speaking";
  else if (streaming || handsFreeProcessing) next = "thinking";
  else if (handsFreeHearing || micState.holding) next = "hearing";
  else if (handsFreeOn && !micMuted && handsFreeListener && handsFreeListener.running) next = "listening";
  // Stage first: it forwards to a loaded VRM, or drives the CD face glow.
  if (stageApi.setState) stageApi.setState(next);
  else if (avatarModule && avatarModule.setState) avatarModule.setState(next);
  return next;
}

function syncCdPocketState() {
  const muteBtn = $("micMuteBtn");
  if (muteBtn) muteBtn.classList.toggle("is-live", Boolean(!micMuted && (handsFreeHearing || micState.holding || (handsFreeListener && handsFreeListener.running))));
  syncAvatarState();
}

// END is red only while there is something to hang up: listening, a reply,
// her voice, or a shared screen. It used to stay red and live at idle.
function syncEndCallBtn() {
  const b = $("endCallBtn");
  if (!b) return;
  const listening = handsFreeOn && !micMuted && !micBlocked && !sttUnavailable;
  const live = Boolean(listening || streaming || speechIsActive() || shareStream || (micState && micState.holding));
  b.disabled = !wsConnected || !live;
}

function refreshDuplexState() {
  syncEndCallBtn();
  const statusEl = $("stageStatus");
  if (statusEl) {
    if (micMuted) statusEl.textContent = "Mic muted";
    else if (micBlocked) statusEl.textContent = "Mic blocked. Allow it in the browser's site settings, then tap MIC.";
    else if (wsConnected && settings && !streaming && !brainIsReady()) statusEl.textContent = idleStageText();
    else if (sttUnavailable) statusEl.textContent = sttUnavailableMessage || "Download the Whisper model in Settings > Voice first.";
    else if (groqRateLimited) statusEl.textContent = groqRateLimitMessage || "Groq's free limit was reached. Try again in a minute, or switch to local Whisper.";
    else if (handsFreeHearing || micState.holding) statusEl.textContent = "Hearing you";
    else if (speechIsActive()) statusEl.textContent = "Speaking";
    else if (streaming || handsFreeProcessing) statusEl.textContent = "Thinking";
    else if (handsFreeOn && handsFreeBlocked) statusEl.textContent = "Tap the mic to start";
    else if (handsFreeOn && handsFreeListener && handsFreeListener.running) statusEl.textContent = "Listening";
    else if (handsFreeOn) statusEl.textContent = "Starting the mic";
    else if (avatarFileMissing) statusEl.textContent = AVATAR_MISSING_TEXT;
    else statusEl.textContent = idleStageText();
  }
  syncMicMuteBtn();
  syncCdPocketState();
}

function syncHandsFreeBtn() {
  syncMicMuteBtn();
  syncCdPocketState();
}

function hideHandsFreeMeter() {
  const meter = $("micMeter");
  if (meter) meter.hidden = true;
  const fill = $("micMeterFill");
  if (fill) fill.style.width = "0%";
}

function handleHandsFreeSpeechStart() {
  handsFreeHearing = true;
  if (speechIsActive() || streaming) {
    const bubble = assistantBubble || lastAssistantBubble;
    if (bubble) bubble.classList.add("interrupted");
    if (streaming) cancelReply();
    else stopSpeechPlayback();
  }
  refreshDuplexState();
}

function handleHandsFreeLevel(level) {
  if (micState.holding) return;
  const meter = $("micMeter");
  if (meter) meter.hidden = false;
  const fill = $("micMeterFill");
  if (fill) fill.style.width = `${Math.round(level * 100)}%`;
}

async function waitForStreamEnd() {
  for (let i = 0; i < 40 && streaming; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

async function processHandsFreeUtterance(blob, speechSeconds) {
  if (sttUnavailable) {
    handsFreeHearing = false;
    handsFreeProcessing = false;
    refreshDuplexState();
    return;
  }
  if (groqSegmentTooShort(blob, speechSeconds)) {
    handsFreeHearing = false;
    handsFreeProcessing = false;
    refreshDuplexState();
    return;
  }
  handsFreeHearing = false;
  handsFreeProcessing = true;
  refreshDuplexState();
  let data = null;
  let ok = false;
  let status = 0;
  try {
    const resp = await fetch("/api/stt", {
      method: "POST",
      headers: { "X-CDLite-Token": TOKEN, "Content-Type": "audio/wav" },
      body: blob,
    });
    try { data = await resp.json(); } catch { data = null; }
    ok = resp.ok;
    status = resp.status;
  } catch { ok = false; data = null; }
  const text = data && data.text ? String(data.text).trim() : "";
  if (status === 409) {
    noteSttUnavailable((data && data.message) || undefined);
    handsFreeProcessing = false;
    refreshDuplexState();
    return;
  }
  const errorDetail = (data && (data.detail || data.message)) || "";
  if (status === 429 || errorDetail.includes("Groq's free limit was reached")) {
    noteGroqRateLimited(errorDetail.includes("Groq's free limit was reached") ? errorDetail : undefined);
    handsFreeProcessing = false;
    refreshDuplexState();
    return;
  }
  if (!ok && !text) {
    appendSystem((data && (data.detail || data.message)) || "Could not transcribe that audio. Try again.", "error");
    handsFreeProcessing = false;
    refreshDuplexState();
    return;
  }
  if (text.length < 2) {
    handsFreeProcessing = false;
    refreshDuplexState();
    return;
  }
  clearGroqRateLimit();
  chatInput.value = text;
  if (streaming) {
    cancelReply();
    await waitForStreamEnd();
  }
  handsFreeProcessing = false;
  if (!streaming) sendCurrent();
  refreshDuplexState();
}

function enqueueHandsFreeUtterance(blob, speechSeconds) {
  if (sttUnavailable) return;
  if (groqSegmentTooShort(blob, speechSeconds)) return;
  handsFreeQueue = handsFreeQueue
    .then(() => processHandsFreeUtterance(blob, speechSeconds))
    .catch(() => {
      handsFreeHearing = false;
      handsFreeProcessing = false;
      refreshDuplexState();
    });
}

function getHandsFreeListener() {
  if (!handsFreeListener) {
    handsFreeListener = createListener({
      onSpeechStart: handleHandsFreeSpeechStart,
      onSpeechEnd: () => {
        handsFreeHearing = false;
        refreshDuplexState();
      },
      onUtterance: enqueueHandsFreeUtterance,
      onLevel: handleHandsFreeLevel,
      isOutputActive: () => speechIsActive(),
    });
  }
  return handsFreeListener;
}

async function startHandsFreeListener() {
  if (!handsFreeOn || micState.holding || micMuted) return;
  if (!(settings && settings.onboarded)) return;
  // No microphone prompt while nothing could turn the speech into text;
  // syncSttReadiness starts listening once something can.
  if (sttUnavailable) return;
  const listener = getHandsFreeListener();
  if (listener.running) return;
  try {
    await listener.start();
    handsFreeBlocked = false;
    setMicBlocked(false);
  } catch (err) {
    const errorName = err && err.name ? err.name : "";
    if (errorName === "NotAllowedError" || errorName === "SecurityError") {
      micBlockedHandsFree = true;
      setMicBlocked(true);
      appendSystem("Microphone blocked. Allow it in the browser's site settings, then tap MIC.", "error");
      handsFreeOn = false;
      handsFreeHearing = false;
      handsFreeBlocked = true;
      syncHandsFreeBtn();
    } else {
      if (!handsFreeBlocked) appendSystem("Tap the mic to start listening.");
      handsFreeBlocked = true;
    }
  }
  refreshDuplexState();
}

function startHandsFreeAfterGesture() {
  if (handsFreeOn && !micState.holding) void startHandsFreeListener();
}

document.addEventListener("pointerdown", startHandsFreeAfterGesture);
document.addEventListener("keydown", startHandsFreeAfterGesture);

function pauseHandsFreeForPTT() {
  if (!handsFreeOn) return;
  handsFreePausedForPTT = true;
  handsFreeHearing = false;
  // Pause detection only: the listener keeps its live mic stream, so a
  // hold-to-talk recording can start on it right away.
  if (handsFreeListener && handsFreeListener.running) handsFreeListener.pause();
  refreshDuplexState();
}

function resumeHandsFreeAfterPTT() {
  if (!handsFreeOn || !handsFreePausedForPTT) return;
  handsFreePausedForPTT = false;
  if (handsFreeListener && handsFreeListener.running) {
    handsFreeListener.resume();
    refreshDuplexState();
    return;
  }
  void startHandsFreeListener();
}

async function setHandsFree(on) {
  if (on && !(settings && settings.onboarded)) { handsFreeOn = false; syncHandsFreeBtn(); return; }
  if (on && micMuted) {
    appendSystem("Microphone is muted. Unmute the mic, then turn on hands-free.", "error");
    syncHandsFreeBtn();
    return;
  }
  if (!(await saveSettings({ duplex: on ? "full" : "half" }))) {
    syncHandsFreeBtn();
    return;
  }
  handsFreeOn = on;
  handsFreePausedForPTT = false;
  syncHandsFreeBtn();
  if (on) {
    await startHandsFreeListener();
  } else {
    handsFreeHearing = false;
    if (handsFreeListener) handsFreeListener.stop();
    if (!micState.holding) hideHandsFreeMeter();
    refreshDuplexState();
  }
}

function applyHandsFreeFromSettings() {
  handsFreeOn = Boolean(settings && settings.onboarded && settings.duplex === "full");
  syncHandsFreeBtn();
  if (handsFreeOn) void startHandsFreeListener();
  refreshDuplexState();
}

/* ---------- push-to-talk ---------- */
function focusIsTextField() {
  const active = document.activeElement;
  if (!active) return false;
  const tag = (active.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (active.isContentEditable) return true;
  return Boolean(active.closest && active.closest("[contenteditable]"));
}

function voiceDialogOpen() {
  return $("setupDialog").open || $("settingsDialog").open;
}

function restoreMicBtn() {
  const meter = $("micMeter");
  if (meter) meter.hidden = true;
  const fill = $("micMeterFill");
  if (fill) fill.style.width = "0%";
}

function stopMicMeter() {
  if (micState.raf) {
    cancelAnimationFrame(micState.raf);
    micState.raf = 0;
  }
  if (micState.source) {
    try { micState.source.disconnect(); } catch { /* already disconnected */ }
    micState.source = null;
  }
}

function startMicMeter(stream) {
  try {
    if (!micState.ctx) {
      const AudioCtor = window.AudioContext || window.webkitAudioContext;
      micState.ctx = new AudioCtor();
      micState.analyser = micState.ctx.createAnalyser();
      micState.analyser.fftSize = 2048;
    }
    if (micState.ctx.state === "suspended") micState.ctx.resume().catch(() => {});
    micState.source = micState.ctx.createMediaStreamSource(stream);
    micState.source.connect(micState.analyser);
    micState.timeData = new Uint8Array(micState.analyser.fftSize);
    const fill = $("micMeterFill");
    const tick = () => {
      if (!micState.analyser || !fill) { micState.raf = 0; return; }
      const level = Math.min(1, Math.max(0, rmsFromAnalyser(micState.analyser, micState.timeData) * 6));
      fill.style.width = `${Math.round(level * 100)}%`;
      micState.raf = requestAnimationFrame(tick);
    };
    micState.raf = requestAnimationFrame(tick);
  } catch { /* the level meter is a nicety, not required to record */ }
}

async function handleMicStopped() {
  const startedAt = micState.startedAt;
  if (!startedAt) return;
  // A hold released while getUserMedia was in flight is judged by how long
  // the user actually held, not by the near-zero tail the late recorder got.
  const heldMs = micState.releasedAt && micState.holdStartedAt ? micState.releasedAt - micState.holdStartedAt : 0;
  const recordedMs = Date.now() - startedAt;
  const effectiveMs = micState.pendingStop ? heldMs : recordedMs;
  const discarded = micState.discarded;
  micState.startedAt = 0;
  micState.holding = false;
  const stream = micState.stream;
  const chunks = micState.chunks.slice();
  micState.recorder = null;
  micState.stream = null;
  micState.borrowedStream = false;
  micState.pendingStop = false;
  micState.starting = false;
  micState.holdStartedAt = 0;
  micState.releasedAt = 0;
  micState.discarded = false;
  holdSession.abort();
  micState.chunks = [];
  stopMicMeter();
  restoreMicBtn();
  // The stream stays open for the next hold (it is either the hands-free
  // listener's own stream or our cached one); tracks are only released
  // when the mic is muted or the call ends.
  resumeHandsFreeAfterPTT();
  refreshDuplexState();
  if (discarded) return;
  if (effectiveMs < 250 || !chunks.length) return;
  const blob = new Blob(chunks, { type: (chunks[0] && chunks[0].type) || "audio/webm" });
  let data = null;
  let ok = false;
  let status = 0;
  try {
    const resp = await fetch("/api/stt", {
      method: "POST",
      headers: { "X-CDLite-Token": TOKEN, "Content-Type": blob.type || "audio/webm" },
      body: blob,
    });
    try { data = await resp.json(); } catch { data = null; }
    ok = resp.ok;
    status = resp.status;
  } catch { ok = false; data = null; }
  const text = data && data.text ? String(data.text).trim() : "";
  if (status === 409) {
    noteSttUnavailable((data && data.message) || undefined);
    return;
  }
  if (!ok && !text) {
    appendSystem((data && (data.detail || data.message)) || "Could not transcribe that audio. Try again.", "error");
    return;
  }
  if (!text) {
    appendSystem("I didn't catch that.");
    return;
  }
  chatInput.value = text;
  sendCurrent();
}

async function startMic() {
  if (micMuted || micState.holding || micState.recorder || micState.starting) return;
  holdSession.abort();
  holdSession.start();
  micState.discarded = false;
  micState.starting = true;
  pauseHandsFreeForPTT();
  micState.holding = true;
  micState.pendingStop = false;
  micState.releasedAt = 0;
  micState.holdStartedAt = Date.now();
  micState.startedAt = micState.holdStartedAt;
  refreshDuplexState();
  let stream = null;
  let borrowed = false;
  const listenerStream = handsFreeListener && handsFreeListener.running ? handsFreeListener.stream : null;
  if (liveStream(listenerStream)) {
    // The hands-free listener already holds the mic open; record from that
    // stream now instead of waiting for a fresh getUserMedia round trip,
    // which used to swallow the first hold while the device warmed up.
    stream = listenerStream;
    borrowed = true;
  } else if (liveStream(micState.cachedStream)) {
    stream = micState.cachedStream;
  } else {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      holdSession.abort();
      micState.starting = false;
      micState.holding = false;
      micState.pendingStop = false;
      micState.startedAt = 0;
      const errorName = err && err.name ? err.name : "";
      if (errorName === "NotAllowedError" || errorName === "SecurityError") {
        micBlockedHandsFree = false;
        setMicBlocked(true);
        appendSystem("Microphone blocked. Allow it in the browser's site settings.", "error");
      } else {
        appendSystem("Could not access the microphone.", "error");
      }
      resumeHandsFreeAfterPTT();
      refreshDuplexState();
      return;
    }
    if (micMuted) {
      stream.getTracks().forEach((track) => { try { track.stop(); } catch { /* already stopped */ } });
      holdSession.abort();
      micState.starting = false;
      micState.holding = false;
      micState.pendingStop = false;
      micState.startedAt = 0;
      resumeHandsFreeAfterPTT();
      refreshDuplexState();
      return;
    }
    // Released while getUserMedia was in flight? Keep going: start the
    // recorder on the stream that just arrived, then stop it below so
    // whatever speech it captured is sent instead of thrown away.
  }
  setMicBlocked(false);
  micState.stream = stream;
  micState.borrowedStream = borrowed;
  if (!borrowed) micState.cachedStream = stream;
  micState.chunks = [];
  let mimeType = "";
  for (const candidate of ["audio/webm;codecs=opus", "audio/webm"]) {
    try {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported(candidate)) { mimeType = candidate; break; }
    } catch { /* try the next candidate */ }
  }
  let recorder = null;
  try {
    recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
  } catch {
    try {
      recorder = new MediaRecorder(stream);
    } catch {
      holdSession.abort();
      micState.starting = false;
      micState.holding = false;
      micState.pendingStop = false;
      micState.stream = null;
      micState.borrowedStream = false;
      micState.startedAt = 0;
      micState.holdStartedAt = 0;
      micState.releasedAt = 0;
      restoreMicBtn();
      appendSystem("Could not start the microphone.", "error");
      resumeHandsFreeAfterPTT();
      refreshDuplexState();
      return;
    }
  }
  micState.recorder = recorder;
  recorder.addEventListener("dataavailable", (event) => {
    if (event.data && event.data.size) micState.chunks.push(event.data);
  });
  recorder.addEventListener("stop", () => { void handleMicStopped(); });
  const meter = $("micMeter");
  if (meter) meter.hidden = false;
  const fill = $("micMeterFill");
  if (fill) fill.style.width = "0%";
  try {
    // startedAt marks when audio actually starts arriving, and a 250 ms
    // timeslice streams chunks in as they are recorded instead of leaving
    // everything to one final chunk at stop.
    micState.startedAt = Date.now();
    recorder.start(250);
  } catch {
    holdSession.abort();
    micState.starting = false;
    micState.holding = false;
    micState.pendingStop = false;
    micState.recorder = null;
    micState.stream = null;
    micState.borrowedStream = false;
    micState.startedAt = 0;
    micState.holdStartedAt = 0;
    micState.releasedAt = 0;
    restoreMicBtn();
    appendSystem("Could not start the microphone.", "error");
    resumeHandsFreeAfterPTT();
    refreshDuplexState();
    return;
  }
  micState.starting = false;
  startMicMeter(stream);
  if (micState.pendingStop || !micState.holding) stopMic();
}

function stopMic() {
  if (!micState.holding && !micState.recorder) return;
  holdSession.abort();
  micState.holding = false;
  if (!micState.releasedAt) micState.releasedAt = Date.now();
  const recorder = micState.recorder;
  if (!recorder) {
    // getUserMedia is still in flight; startMic notices on arrival and
    // stops the recorder it creates instead of discarding the hold.
    micState.pendingStop = true;
  }
  refreshDuplexState();
  if (recorder && recorder.state !== "inactive") {
    try { recorder.stop(); } catch { void handleMicStopped(); }
  }
}

// Escape during a hold: stop the recorder and discard the audio. The
// discarded flag makes handleMicStopped send nothing and restore the bar.
function cancelMic() {
  return holdSession.cancel();
}

const speakerBtnEl = $("speakerBtn");
if (speakerBtnEl) {
  speakerBtnEl.addEventListener("click", () => toggleSpeaker());
  syncSpeakerBtn();
}

document.addEventListener("keydown", (event) => {
  if (event.key !== " " && event.code !== "Space") return;
  if (event.repeat || voiceDialogOpen()) return;
  if (!spaceHoldAllowed(event.target || document.activeElement)) return;
  event.preventDefault();
  void startMic();
});
document.addEventListener("keyup", (event) => {
  if (event.key !== " " && event.code !== "Space") return;
  // A live hold always releases, wherever focus has moved since keydown.
  if (!holdSession.isActive()) return;
  event.preventDefault();
  holdSession.stop();
});
// Losing the keyup must not wedge the mic: releasing the window or hiding
// the tab ends the hold the same way keyup does.
window.addEventListener("blur", () => holdSession.stop());
document.addEventListener("visibilitychange", () => {
  if (document.hidden) holdSession.stop();
});

/* ---------- call controls: mute, share, end, chat collapse ---------- */
function syncMicMuteBtn() {
  const btn = $("micMuteBtn");
  if (!btn) return;
  const blocked = micBlocked && !micMuted;
  // Grey OFF, never a red ON, while nothing can turn speech into text.
  const deaf = sttUnavailable && !micMuted && !blocked;
  // ON only while she is actually listening hands-free.
  const listening = handsFreeOn && !micMuted && !blocked && !deaf;
  btn.setAttribute("aria-pressed", String(!micMuted && !blocked && !deaf && listening));
  btn.setAttribute("aria-label", blocked ? "Microphone blocked. Tap to try again" : deaf ? "Voice input is not set up. Tap to set it up" : micMuted ? "Unmute microphone" : listening ? "Stop listening" : "Start listening hands-free");
  setPocketState("micMuteBtn", blocked ? "BLOCKED" : micMuted ? "MUTED" : deaf ? "OFF" : listening ? "ON" : "OFF");
  btn.classList.toggle("is-blocked", blocked);
  btn.classList.toggle("is-off", micMuted || deaf || (!listening && !blocked));
}

async function toggleMicMute() {
  if (!micMuted && micBlocked && !micBlockedHandsFree) {
    // Blocked by a push-to-talk attempt: one probe, kept as the cached
    // stream for the next hold. Hands-free is not turned on by this tap.
    micBlocked = false;
    syncMicMuteBtn();
    try {
      micState.cachedStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micBlockedHandsFree = false;
      setMicBlocked(false);
    } catch (err) {
      const errorName = err && err.name ? err.name : "";
      if (errorName === "NotAllowedError" || errorName === "SecurityError") setMicBlocked(true);
      else appendSystem("Could not access the microphone.", "error");
    }
    refreshDuplexState();
    return;
  }
  if (!micMuted && micBlocked) {
    // One tap, one fresh getUserMedia attempt through the listener.
    micBlocked = false;
    handsFreeBlocked = false;
    syncMicMuteBtn();
    if (!(settings && settings.onboarded)) { refreshDuplexState(); return; }
    handsFreeOn = true;
    syncHandsFreeBtn();
    if (settings.duplex !== "full") void saveSettings({ duplex: "full" });
    await startHandsFreeListener();
    refreshDuplexState();
    return;
  }
  if (!micMuted && handsFreeOn && handsFreeBlocked && !(handsFreeListener && handsFreeListener.running)) {
    void startHandsFreeListener();
    refreshDuplexState();
    return;
  }
  // MIC is the one listening switch, saved as duplex: ON = she listens
  // hands-free, OFF = she hears you only while you hold Space. (It used to
  // toggle a mute that, in half duplex, could never start listening.)
  micMuted = false;
  if (handsFreeOn) {
    await setHandsFree(false);
    releaseCachedMicStream();
  } else {
    await setHandsFree(true);
  }
  syncMicMuteBtn();
  refreshDuplexState();
}

function stopShare() {
  if (shareStream) {
    shareStream.getTracks().forEach((track) => { try { track.stop(); } catch { /* already stopped */ } });
    shareStream = null;
  }
  const preview = $("sharePreview");
  if (preview) preview.srcObject = null;
  const chip = $("shareChip");
  if (chip) chip.hidden = true;
  syncShareBtn(false);
  syncEndCallBtn();
}

// VISION says what it is doing, like MIC and VOICE: ON while sharing.
function syncShareBtn(on) {
  const btn = $("shareBtn");
  if (btn) btn.setAttribute("aria-pressed", String(on));
  const state = $("state-shareBtn");
  if (state) state.textContent = on ? "ON" : "OFF";
}

async function toggleShare() {
  if (shareStream) { stopShare(); return; }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
    appendSystem("Screen sharing is not available in this browser.", "error");
    return;
  }
  try {
    shareStream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
  } catch {
    appendSystem("Screen sharing was cancelled or blocked.", "error");
    return;
  }
  const preview = $("sharePreview");
  if (preview) {
    preview.srcObject = shareStream;
    try { await preview.play(); } catch { /* preview is a nicety */ }
  }
  // A small corner chip, not a picture-in-picture over her: the thumbnail
  // only grows while the pointer is on it.
  const chip = $("shareChip");
  if (chip) chip.hidden = false;
  syncShareBtn(true);
  const track = shareStream.getVideoTracks()[0];
  if (track) track.addEventListener("ended", () => stopShare());
  syncEndCallBtn();
}

function endCall() {
  stopShare();
  stopMic();
  releaseCachedMicStream();
  // Hanging up stops listening now without saving duplex: half, which used
  // to leave hands-free off for good with no button to bring it back.
  if (handsFreeOn) {
    handsFreeOn = false;
    handsFreeHearing = false;
    if (handsFreeListener) handsFreeListener.stop();
    hideHandsFreeMeter();
    syncMicMuteBtn();
  }
  if (streaming) cancelReply();
  else stopSpeechPlayback();
  refreshDuplexState();
  const input = $("chatInput");
  if (input) input.focus();
}

let chatCollapsed = false;
function applyChatCollapsed(collapsed, save = false) {
  chatCollapsed = Boolean(collapsed);
  const layout = $("layout");
  if (layout) layout.classList.toggle("chat-collapsed", chatCollapsed);
  const btn = $("chatToggleBtn");
  if (btn) {
    btn.setAttribute("aria-expanded", String(!chatCollapsed));
    btn.setAttribute("aria-label", chatCollapsed ? "Expand chat panel" : "Collapse chat panel");
  }
  if (save) {
    try { localStorage.setItem("cdlite-chat-collapsed", chatCollapsed ? "true" : "false"); } catch { /* preference only */ }
  }
}

function initCallControls() {
  syncMicMuteBtn();
  const muteBtn = $("micMuteBtn");
  if (muteBtn) muteBtn.addEventListener("click", () => {
    // A mic with no speech-to-text behind it opens the setup, not a mute.
    if (sttUnavailable && !micMuted && !micBlocked) { void openSettings("voice", "asr"); return; }
    void toggleMicMute();
  });
  const shareBtn = $("shareBtn");
  if (shareBtn) shareBtn.addEventListener("click", () => { void toggleShare(); });
  const endBtn = $("endCallBtn");
  if (endBtn) endBtn.addEventListener("click", () => endCall());
  const toggleBtn = $("chatToggleBtn");
  if (toggleBtn) toggleBtn.addEventListener("click", () => applyChatCollapsed(!chatCollapsed, true));
  let stored = null;
  try { stored = localStorage.getItem("cdlite-chat-collapsed"); } catch { stored = null; }
  applyChatCollapsed(stored === "true");
}

document.addEventListener("keydown", (event) => {
  if (event.repeat || focusIsTextField() || voiceDialogOpen()) return;
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key.toLowerCase() === "m") { event.preventDefault(); void toggleMicMute(); }
});

// Back from starting Ollama or llama.cpp: look again instead of going stale.
window.addEventListener("focus", () => {
  if (settings && brainProven !== true && !brainReadiness().ready) void refreshBrainDetect();
});

/* ---------- init ---------- */
restoreChatHistory();
initCallControls();
connect();
loadDataOnce()
  .then(() => {
    applySettings();
    refreshKeyControls();
    refreshLocalDots();
    if (settings && !settings.onboarded) openSetup(1);
    else if (sectionsBuilt) moveSectionsToSettings();
    if (avatarChoice === "vrm") applyAvatarChoice("vrm");
    refreshReadinessUI();
  })
  .catch((err) => {
    appendSystem(`Could not load your settings: ${err.message}`, "error");
  });
