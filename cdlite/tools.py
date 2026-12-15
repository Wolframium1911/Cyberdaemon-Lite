"""Tools exposed to the model: guarded shell, notes, and memory."""
from __future__ import annotations
import posixpath, shlex, subprocess
from pathlib import Path
from typing import Any
from .guards import egress, kernel

_MAX_OUTPUT, _TIMEOUT = 4000, 20

def _base(token: str) -> str:
    base = token.strip().strip('"').strip("'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base

def _cfg(config: Any, *path: str, default=None):
    current = config
    for part in path:
        if current is None:
            return default
        current = current.get(part) if isinstance(current, dict) else getattr(current, part, None)
    return default if current is None else current

def _schema(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {"type": "object", "properties": properties, "required": list(properties)}}}

class Tools:
    """Tool implementations backing the OpenAI function schemas."""
    def __init__(self, memory: Any = None, config: Any = None, root: str | Path = ".", shell_enabled: bool | None = None, allow: list[str] | None = None, denied_hosts: list[str] | None = None, criteria_path: str | Path | None = None, kernel_criteria: Any = None) -> None:
        self.memory, self.config, self.root = memory, config, Path(root)
        self.shell_enabled = bool(_cfg(config, "tools", "shell", "enabled", default=False)) if shell_enabled is None else bool(shell_enabled)
        self.allow = [str(x) for x in ((allow if allow is not None else _cfg(config, "tools", "shell", "allow", default=["echo", "dir", "ls", "python"])) or [])]
        self.denied_hosts = [str(x) for x in ((denied_hosts if denied_hosts is not None else _cfg(config, "egress", "denied_hosts", default=[])) or [])]
        self.criteria_path = criteria_path if criteria_path is not None else _cfg(config, "kernel", "criteria_path", default=None)
        self.kernel_criteria = kernel_criteria

    def tool_schemas(self) -> list[dict[str, Any]]:
        """Return tool schemas in OpenAI function-calling format."""
        schemas = []
        if self.shell_enabled:
            schemas.append(_schema("run_command", "Run an allowed command with no shell. Output is truncated.", {"command": {"type": "string", "description": "Command to run."}}))
            schemas.append(_schema("write_note", "Write a text note under notes/.", {"path": {"type": "string", "description": "Path under notes/."}, "text": {"type": "string", "description": "Note text."}}))
        schemas.append(_schema("remember", "Remember a fact with model provenance.", {"text": {"type": "string", "description": "Fact text to remember."}}))
        return schemas

    def execute(self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Dispatch one tool call by name."""
        args = dict(arguments or {}); args.update(kwargs)
        if name == "run_command":
            return self.run_command(str(args.get("command") or args.get("cmd") or ""))
        if name == "write_note":
            return self.write_note(str(args.get("path") or ""), str(args.get("text") or ""))
        if name == "remember":
            return self.remember(str(args.get("text") or ""))
        return {"ok": False, "error": f"unknown tool '{name}'"}

    def run_command(self, command: str, **kwargs: Any) -> dict[str, Any]:
        """Run an allow-listed command after the egress check. No shell."""
        text = str(command or kwargs.get("cmd") or "")
        try:
            tokens = shlex.split(text)
        except ValueError:
            tokens = text.split()
        if not tokens:
            return {"ok": False, "refused": "empty command"}
        if _base(tokens[0]) not in {_base(x) for x in self.allow}:
            return {"ok": False, "refused": f"command '{_base(tokens[0])}' is not in the allow list"}
        reason = egress.refused_command(text, self.denied_hosts)
        if reason:
            return {"ok": False, "refused": reason}
        try:
            done = subprocess.run(tokens, shell=False, timeout=_TIMEOUT, capture_output=True, text=True, check=False)
        except subprocess.TimeoutExpired as exc:
            return {"ok": False, "error": f"command timed out after {_TIMEOUT} seconds", "stdout": str(exc.stdout or "")[:_MAX_OUTPUT], "stderr": str(exc.stderr or "")[:_MAX_OUTPUT]}
        except OSError as exc:
            return {"ok": False, "error": f"could not run command: {exc}"}
        return {"ok": done.returncode == 0, "returncode": done.returncode, "stdout": (done.stdout or "")[:_MAX_OUTPUT], "stderr": (done.stderr or "")[:_MAX_OUTPUT]}

    def write_note(self, path: str, text: str) -> dict[str, Any]:
        """Write a note under ``notes/`` after the kernel check."""
        normalized = posixpath.normpath(str(path or "").replace("\\", "/"))
        if normalized in (".", "") or normalized.startswith("../") or normalized == ".." or normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":") or not normalized.startswith("notes/"):
            return {"ok": False, "refused": "write_note path must be under notes/"}
        criteria: Any = self.kernel_criteria
        if criteria is None and self.criteria_path is not None:
            candidate = Path(self.criteria_path)
            criteria = candidate if candidate.is_absolute() else self.root / candidate
        try:
            report = kernel.check_paths([normalized], criteria, self.root)
        except Exception as exc:
            return {"ok": False, "refused": f"kernel criteria unavailable: {exc}"}
        entry = report.entries[0] if report.entries else None
        if entry is not None and entry.verdict != "allowed":
            return {"ok": False, "refused": entry.reason or f"kernel verdict: {entry.verdict}", "verdict": entry.verdict, "rule_id": entry.rule_id}
        destination = self.root / Path(*Path(normalized).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(str(text), encoding="utf-8")
        return {"ok": True, "path": normalized}

    def remember(self, text: str) -> dict[str, Any]:
        """Remember a fact with model provenance."""
        if not str(text or "").strip():
            return {"ok": False, "error": "remember text must not be empty"}
        if self.memory is None:
            return {"ok": False, "error": "memory is not available"}
        return {"ok": True, "id": self.memory.remember(str(text), source="model"), "text": str(text)}

def make_tools(memory: Any = None, config: Any = None, root: str | Path = ".", **kwargs: Any) -> Tools:
    """Build a :class:`Tools` registry."""
    return Tools(memory=memory, config=config, root=root, **kwargs)
