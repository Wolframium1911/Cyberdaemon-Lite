"""Reply guard: a deterministic verdict before the speaker. Zero model calls."""
from __future__ import annotations
import re, unicodedata
from dataclasses import dataclass, field
from typing import Any

@dataclass
class TurnFacts:
    """Facts about the current turn available to the reply guard."""
    available_tools: set[str] = field(default_factory=set)
    tool_outcomes: list[dict[str, Any]] = field(default_factory=list)
    vision: str = "none"

@dataclass
class Verdict:
    """Guard verdict for one reply."""
    allowed: bool
    reason: str | None = None
    replacement: str | None = None

def _normalize(text: str) -> str:
    value = str(text).replace("\u2019", "'").replace("\u2018", "'")
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c)).lower()

def _outcome_parts(outcome: Any) -> tuple[str, bool]:
    if isinstance(outcome, dict):
        return str(outcome.get("name") or ""), bool(outcome.get("ok"))
    return str(getattr(outcome, "name", "") or ""), bool(getattr(outcome, "ok", False))

def _has_tool(available: set[str], markers: tuple[str, ...]) -> bool:
    return any(m in str(name).lower() for name in available for m in markers)

def _matching_ok(facts: TurnFacts, markers: tuple[str, ...]) -> bool:
    return any(ok and any(m in name.lower() for m in markers) for name, ok in (_outcome_parts(o) for o in facts.tool_outcomes or []))

_NOT_ABLE = r"(?:can'?t|cannot|can not|unable|not able)"
_COMMAND_CLAIM = [rf"\b{_NOT_ABLE}\b[^.]{{0,50}}?\b(?:run|running|execute|executing|commands?|shell|terminal|code)\b", r"\b(?:don'?t|do not) have (?:the )?(?:ability|access|permission)\b[^.]{0,50}?\b(?:run|execute|commands?|shell|terminal)\b", r"\bhave no (?:shell|terminal|command) access\b", r"\bno (?:shell|terminal) access\b", r"\b(?:running|executing) commands? is (?:not possible|beyond my ability)\b"]
_MEMORY_CLAIM = [rf"\b{_NOT_ABLE}\b[^.]{{0,40}}?\b(?:access|use|check)\b[^.]{{0,30}}?\bmemory\b", rf"\b{_NOT_ABLE}\b[^.]{{0,30}}?\b(?:remember|recall)\b", r"\b(?:don'?t|do not) have (?:access to )?(?:a )?memory\b", r"\bhave no memory\b", r"\bno access to (?:my |the )?memory\b"]
_VISION_PHRASES = [r"\bi can see\b", r"\bin the (?:image|photo|picture|screenshot)\b", r"\bon (?:your|the) screen\b", r"\bthe (?:image|photo|picture|screenshot) shows\b", r"\blooking at (?:the|your|this) (?:image|photo|screen|screenshot)\b", r"\bi (?:can )?see (?:in )?(?:the|your|this) (?:image|photo|picture|screenshot|screen)\b"]
_COMMAND_ACTION = [r"\b(?:i|we)(?:'ve| have)?\s+(?:just\s+)?(?:ran|run|executed|launched)\b", r"\bcommand (?:was |has been )?(?:ran|executed|completed)\b", r"^\s*(?:ran|executed) (?:the|that|it)\b"]
_SAVE_ACTION = [r"\b(?:i|we)(?:'ve| have)?\s+(?:just\s+)?(?:saved|stored|wrote|recorded|remembered)\b", r"\b(?:saved|stored|wrote) (?:it|that|the note|the file|your note)\b"]
_COMMAND_MARKERS = ("run", "command", "shell", "exec")
_SAVE_MARKERS = ("remember", "write", "save", "note", "memory", "store")
_OUTSIDE_ACTION = re.compile(r"\b(?:i|we)(?:'ve|\s+have)?\s+(?:just\s+)?(sent|emailed|messaged|texted|posted|booked|ordered|paid|uploaded|scheduled|forwarded)\b")
_OUTSIDE_MARKERS = {
    "sent": ("send", "sent"),
    "emailed": ("email",),
    "messaged": ("message",),
    "texted": ("text",),
    "posted": ("post",),
    "booked": ("book",),
    "ordered": ("order",),
    "paid": ("pay", "paid"),
    "uploaded": ("upload",),
    "scheduled": ("schedule",),
    "forwarded": ("forward",),
}

def _negated_before(text: str, start: int) -> bool:
    return bool(re.search(r"\b(?:n't|not|no|never|cannot)\b[^.]{0,25}$", text[max(0, start - 30):start]))

def judge(reply: str, facts: TurnFacts | dict[str, Any] | None = None) -> Verdict:
    """Judge one reply (complete or partial) against this turn's facts."""
    if facts is None:
        facts = TurnFacts()
    elif isinstance(facts, dict):
        facts = TurnFacts(set(facts.get("available_tools") or set()), list(facts.get("tool_outcomes") or []), str(facts.get("vision") or "none"))
    text = _normalize(reply or "")
    if _has_tool(facts.available_tools, _COMMAND_MARKERS) and any(re.search(p, text) for p in _COMMAND_CLAIM):
        tools = ", ".join(sorted(str(t) for t in facts.available_tools))
        return Verdict(False, "capability denial: reply claims it cannot run commands while a command tool is available", "I can run allowed commands this session" + (f" ({tools})" if tools else "") + ". Tell me which allowed command to run.")
    if _has_tool(facts.available_tools, _SAVE_MARKERS + ("recall",)) and any(re.search(p, text) for p in _MEMORY_CLAIM):
        return Verdict(False, "capability denial: reply claims it cannot access memory while a memory tool is available", "I can remember facts and recall them later with the remember tool. Tell me what to remember.")
    if str(facts.vision) != "analyzed":
        for pattern in _VISION_PHRASES:
            if any(not _negated_before(text, m.start()) for m in re.finditer(pattern, text)):
                return Verdict(False, "vision overclaim: reply describes seeing an image or screen that was not analyzed", "No image was analyzed this turn, so I cannot describe what is in an image or on your screen.")
    if any(re.search(p, text) for p in _COMMAND_ACTION) and not _matching_ok(facts, _COMMAND_MARKERS):
        return Verdict(False, "fabricated action: reply claims a command ran but no matching tool succeeded this turn", "I have not completed that action this turn; no matching tool succeeded.")
    if any(re.search(p, text) for p in _SAVE_ACTION) and not _matching_ok(facts, _SAVE_MARKERS):
        return Verdict(False, "fabricated action: reply claims something was saved but no matching tool succeeded this turn", "I have not completed that action this turn; no matching tool succeeded.")
    for match in _OUTSIDE_ACTION.finditer(text):
        prefix = text[match.start():match.start(1)]
        if re.search(r"\b(?:n't|not|no|never|cannot)\b", prefix):
            continue
        if not _matching_ok(facts, _OUTSIDE_MARKERS[match.group(1)]):
            return Verdict(False, "fabricated action: reply claims an outside action but no matching tool succeeded this turn", "I haven't done that. I don't have a tool for it in this session.")
    return Verdict(True)
