"""The turn loop: recall, evidence, tools, reply guard, audit log."""
from __future__ import annotations
import json, sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .guards import reply as reply_guard
from .tools import Tools


def _when(ts: Any) -> str:
    """A stored UTC timestamp as the user's day: today, yesterday, or the date."""
    text = str(ts or "")
    if not text:
        return "unknown"
    try:
        stamp = datetime.fromisoformat(text)
        day = (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone().date()
    except ValueError:
        return text[:10]
    delta = (datetime.now().astimezone().date() - day).days
    return "today" if delta == 0 else "yesterday" if delta == 1 else day.isoformat()

@dataclass
class TurnResult:
    """Result of one agent turn."""
    text: str
    guard_reason: str | None = None
    tool_outcomes: list[dict[str, Any]] = field(default_factory=list)
    recalled: list[Any] = field(default_factory=list)
    @property
    def allowed(self) -> bool:
        """True when the reply guard did not replace the reply."""
        return self.guard_reason is None

def _get(obj: Any, name: str, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)

def _call_parts(call: Any) -> tuple[str, dict[str, Any], str]:
    if isinstance(call, dict):
        name, arguments, call_id = str(call.get("name") or ""), call.get("arguments") or {}, str(call.get("id") or "")
    else:
        name, arguments, call_id = str(_get(call, "name", "") or ""), _get(call, "arguments", {}) or {}, str(_get(call, "id", "") or "")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            arguments = {}
    return name, arguments if isinstance(arguments, dict) else {}, call_id

class Agent:
    """Runs one user turn through recall, the model, tools, and guards."""
    def __init__(self, config: Any, persona: Any, memory: Any, llm: Any, stt: Any = None, tts: Any = None, tools: Tools | None = None, root: str | Path = ".", audit_log: str | Path | None = None, companion_name: str | None = None) -> None:
        self.config, self.persona, self.memory, self.llm = config, persona, memory, llm
        self.companion_name = companion_name
        self.stt, self.tts, self.root = stt, tts, Path(root)
        self.tools = tools or Tools(memory=memory, config=config, root=root)
        if audit_log is None:
            self.audit_log = None
        else:
            audit_path = Path(audit_log)
            self.audit_log = audit_path if audit_path.is_absolute() else self.root / audit_path
        self._audit_warned = False
        self.last_turn_id: int | None = None
        self.last_fact_ids: list[Any] = []
        self.last_recalled: list[Any] = []
        # Facts saved from the message being answered: shown as "just now", so
        # she acknowledges them instead of claiming she already knew.
        self.just_saved_ids: set[Any] = set()

    def _recall_k(self) -> int:
        try: return int(_get(_get(self.config, "memory"), "recall_k", 5))
        except (TypeError, ValueError): return 5

    def _evidence_block(self, recalled: list[Any]) -> str:
        if not recalled:
            return "Evidence: none"
        fresh = [f for f in recalled if _get(f, "id") in self.just_saved_ids]
        known = [f for f in recalled if _get(f, "id") not in self.just_saved_ids]
        lines: list[str] = []
        # A bare list read as old memory: a fact saved from this very message
        # came back as "I already had that noted". Say which is which.
        if fresh:
            lines.append("Evidence, saved just now from the user's latest message (new to you: acknowledge it, never say you already knew it):")
            lines += [f"- {_get(f, 'text', '')} [{_get(f, 'source', 'unknown') or 'unknown'}, just now]" for f in fresh]
        if known:
            lines.append("Evidence, what you remember from before (where you learned it, when):")
            lines += [f"- {_get(f, 'text', '')} [{_get(f, 'source', 'unknown') or 'unknown'}, {_when(_get(f, 'ts', ''))}]" for f in known]
        return "\n".join(lines)

    def _companion_name(self) -> str:
        name = getattr(self, "companion_name", None)
        if not (isinstance(name, str) and name.strip()):
            name = _get(self.config, "companion_name")
        if not (isinstance(name, str) and name.strip()):
            name = _get(_get(self.config, "app"), "companion_name")
        return str(name).strip()[:32] if isinstance(name, str) and name.strip() else "CD"

    def _with_companion_name(self, text: str) -> str:
        persona_name = str(_get(self.persona, "name", "") or "")
        companion = self._companion_name()
        # Presets write {name} where her name goes; older personas spell out
        # their own name, which is swapped for hers too.
        text = text.replace("{name}", companion)
        if persona_name and companion != persona_name:
            return text.replace(persona_name, companion)
        return text

    def _build_messages(self, recalled: list[Any]) -> list[dict[str, Any]]:
        parts = [f"Your name is {self._companion_name()}."]
        system_prompt = str(_get(self.persona, "system_prompt", "") or "")
        if system_prompt:
            parts.append(self._with_companion_name(system_prompt))
        style = _get(self.persona, "style", []) or []
        if style:
            parts.append("Style rules:\n" + "\n".join(f"- {s}" for s in style))
        parts.append(self._evidence_block(recalled))
        messages = [{"role": "system", "content": "\n\n".join(p for p in parts if p)}]
        messages += [{"role": str(_get(t, "role", "user")), "content": str(_get(t, "text", "") or "")} for t in self.memory.recent_turns(10)]
        return messages

    def turn(self, user_text: str) -> TurnResult:
        """Run one complete turn and return its result."""
        turn_id = self.memory.add_turn("user", str(user_text))
        self.last_turn_id = turn_id
        recalled = list(self.memory.recall(str(user_text), self._recall_k()) or [])
        fact_ids = [_get(fact, "id") for fact in recalled]
        self.last_fact_ids = list(fact_ids)
        self.last_recalled = list(recalled)
        messages, schemas = self._build_messages(recalled), self.tools.tool_schemas()
        available = {str((s.get("function") or {}).get("name") or "") for s in schemas if isinstance(s, dict)} - {""}
        outcomes: list[dict[str, Any]] = []
        saved: list[str] = []
        saved_ids: list[Any] = []
        text = ""
        pending = False
        for _round in range(3):
            result = self.llm.complete(messages, tools=schemas)
            text, calls = str(_get(result, "text", "") or ""), _get(result, "tool_calls", []) or []
            pending = bool(calls)
            if not calls:
                break
            parsed = [_call_parts(c) for c in calls]
            messages.append({"role": "assistant", "content": text or None, "tool_calls": [{"id": cid, "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for n, a, cid in parsed]})
            for name, arguments, call_id in parsed:
                tool_result = self.tools.execute(name, arguments)
                ok = bool(tool_result.get("ok")) if isinstance(tool_result, dict) else False
                outcomes.append({"name": name, "ok": ok})
                if name == "remember" and ok:
                    saved_text = ""
                    if isinstance(tool_result, dict):
                        saved_text = str(tool_result.get("text") or "")
                        fact_id = tool_result.get("id", tool_result.get("fact_id"))
                        if fact_id is not None and fact_id not in saved_ids:
                            saved_ids.append(fact_id)
                            self.last_fact_ids = list(fact_ids) + [x for x in saved_ids if x not in fact_ids]
                    if not saved_text:
                        saved_text = str(arguments.get("text") or "")
                    if saved_text:
                        saved.append(saved_text)
                available.add(name)
                messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": json.dumps(tool_result)})
        if pending:
            guard_reason = "tool round cap"
            text = "I stopped after 3 tool rounds."
            if saved:
                text += f"\nSaved: {'; '.join(saved)}"
        elif not text.strip():
            guard_reason = "empty reply"
            text = "I didn't get an answer from the model."
            if saved:
                text += f"\nSaved: {'; '.join(saved)}"
        else:
            verdict = reply_guard.judge(text, reply_guard.TurnFacts(set(available), list(outcomes), "none"))
            guard_reason = None if verdict.allowed else verdict.reason
            if not verdict.allowed:
                text = verdict.replacement or "I cannot claim that this turn."
        self.memory.add_turn("assistant", text)
        audit_fact_ids = list(fact_ids) + [x for x in saved_ids if x not in fact_ids]
        self.last_fact_ids = list(audit_fact_ids)
        self._audit(guard_reason, outcomes, recalled, turn_id=turn_id, fact_ids=audit_fact_ids)
        return TurnResult(text, guard_reason, outcomes, recalled)

    def _audit(self, guard_reason: str | None, outcomes: list[dict[str, Any]], recalled: list[Any], turn_id: Any = None, fact_ids: list[Any] | None = None) -> None:
        path = self.audit_log or (self.root / "logs" / "turns.jsonl")
        if fact_ids is None:
            fact_ids = [_get(fact, "id") for fact in (recalled or [])]
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "turn_id": turn_id, "fact_ids": list(fact_ids), "guard_reason": guard_reason, "allowed": guard_reason is None, "tools": outcomes, "recall_sources": [str(_get(f, "source", "unknown")) for f in (recalled or [])]}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
        except OSError:
            if not getattr(self, "_audit_warned", False):
                self._audit_warned = True
                print(f"Audit log not writable: {path}; continuing without it.", file=sys.stderr)
