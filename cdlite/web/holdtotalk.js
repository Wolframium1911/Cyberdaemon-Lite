// Hold-to-talk (Space) decisions, split from app.js so they can be tested
// in Node without a DOM or a microphone. app.js owns the recorder; this
// module owns only where Space may start a hold and how a live hold ends:
// released (keyup, window blur, hidden tab, auto-stop) sends the audio,
// Escape cancels it and nothing is sent.

export const HOLD_AUTO_STOP_MS = 60000;

function closestOrNull(target, selector) {
  if (!target || typeof target.closest !== "function") return null;
  try {
    return target.closest(selector);
  } catch {
    return null;
  }
}

// Space may start a hold only from the page body or the stage. It never
// starts one from a text entry, a button, or a link, where Space already
// means typing or activating that control.
export function spaceHoldAllowed(target) {
  if (!target) return false;
  const tag = String(target.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return false;
  if (tag === "BUTTON" || tag === "A") return false;
  if (target.isContentEditable) return false;
  if (closestOrNull(target, "[contenteditable]")) return false;
  if (closestOrNull(target, "button, a, [role='button']")) return false;
  if (tag === "BODY" || tag === "HTML") return true;
  if (target.id === "stage") return true;
  if (closestOrNull(target, "#stage")) return true;
  return false;
}

// One live hold at a time. stop() is the release path used by keyup, blur,
// visibilitychange and the auto-stop timer; cancel() is Escape. onFinish
// receives "send" or "cancel" exactly once per started hold.
export function createHoldSession({ onFinish, setTimeoutFn, clearTimeoutFn, autoStopMs } = {}) {
  const schedule = setTimeoutFn || ((fn, ms) => setTimeout(fn, ms));
  const unschedule = clearTimeoutFn || ((id) => clearTimeout(id));
  const delay = typeof autoStopMs === "number" && autoStopMs > 0 ? autoStopMs : HOLD_AUTO_STOP_MS;
  let active = false;
  let cancelled = false;
  let timer = null;

  function clearTimer() {
    if (timer !== null) {
      try { unschedule(timer); } catch { /* already fired */ }
      timer = null;
    }
  }

  function finish(mode) {
    if (!active) return false;
    active = false;
    clearTimer();
    const outcome = mode === "cancel" || cancelled ? "cancel" : "send";
    cancelled = false;
    if (onFinish) onFinish(outcome);
    return true;
  }

  return {
    start() {
      if (active) return false;
      active = true;
      cancelled = false;
      clearTimer();
      timer = schedule(() => {
        timer = null;
        finish("send");
      }, delay);
      return true;
    },
    stop() { return finish("send"); },
    cancel() {
      cancelled = true;
      return finish("cancel");
    },
    // Drop the session without finishing: the start failed, or stopMic was
    // reached directly (mute, end call) instead of through the session.
    abort() {
      active = false;
      cancelled = false;
      clearTimer();
    },
    isActive() { return active; },
    isCancelled() { return cancelled; },
  };
}
