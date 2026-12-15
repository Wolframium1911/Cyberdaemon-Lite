"""Kernel guard: core rules the agent cannot edit.

Criteria live in ``kernel/criteria.toml``. On Python 3.10 a tiny built-in
parser handles that file's restricted TOML subset; on 3.11+ ``tomllib`` is
used. Missing or invalid criteria fail closed (exit code 3).
"""
from __future__ import annotations
import argparse, fnmatch, hashlib, json, os, re, subprocess, sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None  # Python 3.10

RECORD_RELATIVE_PATH = "kernel/KERNEL_DIGEST"
_RANK = {"allowed": 0, "requires_path": 1, "refused": 2}
_EXIT = {"allowed": 0, "requires_path": 1, "refused": 2}
_VERIFY_EXIT = {"intact": 0, "modified": 4, "unrecorded": 5, "unavailable": 3}

class CriteriaError(ValueError):
    """The criteria file is missing or invalid."""

@dataclass
class Rule:
    """One criteria rule."""
    id: str
    verdict: str
    patterns: list[str] = field(default_factory=list)
    reason: str = ""
    invariants: list[str] = field(default_factory=list)

@dataclass
class Criteria:
    """Parsed criteria: invariants table plus rules."""
    invariants: dict[str, str] = field(default_factory=dict)
    rules: list[Rule] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> Criteria:
        """Build validated criteria from parsed TOML/YAML data."""
        if isinstance(data, list):
            raw_rules, raw_invariants = data, {}
        elif isinstance(data, dict):
            raw_rules, raw_invariants = data.get("rules") or data.get("rule") or [], data.get("invariants") or {}
        else:
            raise CriteriaError("criteria must be a table with 'rules' and 'invariants'")
        if not isinstance(raw_invariants, dict) or not isinstance(raw_rules, list):
            raise CriteriaError("criteria 'invariants' must be a mapping and 'rules' a list")
        rules = []
        for raw in raw_rules:
            if not isinstance(raw, dict):
                raise CriteriaError("each criteria rule must be a mapping")
            rule_id, verdict = str(raw.get("id") or ""), str(raw.get("verdict") or "")
            if not rule_id:
                raise CriteriaError("criteria rule missing required field: id")
            if verdict not in _RANK:
                raise CriteriaError(f"criteria rule {rule_id}: invalid verdict '{verdict}'")
            patterns = raw.get("patterns") or []
            patterns = [patterns] if isinstance(patterns, str) else patterns
            if not isinstance(patterns, list):
                raise CriteriaError(f"criteria rule {rule_id}: 'patterns' must be a list")
            inv = raw.get("invariants") or []
            inv = [inv] if isinstance(inv, str) else inv
            rules.append(Rule(rule_id, verdict, [str(p) for p in patterns], str(raw.get("reason") or ""), [str(i) for i in inv]))
        return cls({str(k): str(v) for k, v in raw_invariants.items()}, rules)

@dataclass
class PathVerdict:
    """Verdict for one path."""
    path: str
    verdict: str
    rule_id: str | None = None
    reason: str = ""

@dataclass
class Report:
    """Verdicts for a set of paths. The strictest verdict wins overall."""
    entries: list[PathVerdict] = field(default_factory=list)
    @property
    def results(self) -> list[PathVerdict]:
        """Alias for ``entries``."""
        return self.entries
    @property
    def overall(self) -> str:
        """Strictest verdict among entries (allowed when empty)."""
        return max((e.verdict for e in self.entries), key=lambda v: _RANK.get(v, 0), default="allowed")
    @property
    def exit_code(self) -> int:
        """CLI exit code for this report."""
        return _EXIT.get(self.overall, 3)

def _parse_toml_value(raw: str) -> Any:
    value = raw.strip()
    if value.startswith("["):
        return [d or s for d, s in re.findall(r'"([^"]*)"|\'([^\']*)\'', value)]
    if value.startswith('"') and value.endswith('"') and len(value) >= 2:
        try:
            return str(json.loads(value))
        except json.JSONDecodeError:
            return value[1:-1]
    return value[1:-1] if value.startswith("'") and value.endswith("'") and len(value) >= 2 else value

def _parse_toml_subset(text: str) -> dict[str, Any]:
    """Parse the restricted TOML subset used by kernel/criteria.toml (3.10 fallback)."""
    invariants: dict[str, str] = {}
    rules: list[dict[str, Any]] = []
    section, current = None, None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line in ("[[rules]]", "[[rule]]"):
            current, section = {}, "rules"
            rules.append(current)
            continue
        if line == "[invariants]":
            section, current = "invariants", None
            continue
        if line.startswith("["):
            section, current = None, None
            continue
        if "=" not in line:
            raise CriteriaError(f"invalid criteria line: {line}")
        key, raw_value = line.split("=", 1)
        key, value = key.strip().strip('"').strip("'"), _parse_toml_value(raw_value)
        if section == "invariants":
            invariants[key] = str(value)
        elif section == "rules" and current is not None:
            current[key] = value
        else:
            raise CriteriaError(f"criteria entry outside a known section: {key}")
    return {"invariants": invariants, "rules": rules}

def _load_toml(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
        except Exception as exc:
            raise CriteriaError(f"invalid criteria file {path}: {exc}") from exc
        return parsed if isinstance(parsed, dict) else {"rules": parsed}
    return _parse_toml_subset(text)

def load_criteria(source: Any = None, root: str | Path = ".") -> Criteria:
    """Load criteria from a path, dict, list, or the default location under root."""
    if isinstance(source, Criteria):
        return source
    if isinstance(source, (dict, list)):
        return Criteria.from_dict(source)
    path = Path(source) if source is not None else Path(root) / "kernel" / "criteria.toml"
    if not path.is_file():
        raise CriteriaError(f"criteria file not found: {path}")
    if path.suffix.lower() in (".yaml", ".yml"):
        import yaml
        return Criteria.from_dict(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return Criteria.from_dict(_load_toml(path))

def _match(pattern: str, relative_path: str) -> bool:
    pat = pattern.replace("\\", "/")
    if fnmatch.fnmatchcase(relative_path, pat):
        return True
    if pat.endswith("/**"):
        prefix = pat[:-3]
        return relative_path == prefix or relative_path.startswith(prefix + "/")
    return False

def _relative(path: str | Path, root_absolute: Path) -> str | None:
    candidate = Path(path)
    joined = candidate if candidate.is_absolute() else root_absolute / candidate
    normalized, root_norm = Path(os.path.normpath(str(joined))), Path(os.path.normpath(str(root_absolute)))
    try:
        return normalized.relative_to(root_norm).as_posix()
    except ValueError:
        return None

def check_paths(paths: Any, criteria: Any = None, root: str | Path = ".") -> Report:
    """Return per-path verdicts. Strictest match wins per path and overall."""
    root_absolute = Path(root).absolute()
    crit = load_criteria(criteria, root=root_absolute)
    path_list = [paths] if isinstance(paths, (str, Path)) else list(paths or [])
    entries = []
    for path in path_list:
        relative = _relative(path, root_absolute)
        if relative is None:
            entries.append(PathVerdict(str(path), "refused", "R-outside", "path is outside the project root"))
            continue
        best_verdict, best_rule, best_rank = "allowed", None, -1
        for rule in crit.rules:
            if any(_match(p, relative) for p in rule.patterns) and _RANK.get(rule.verdict, 0) > best_rank:
                best_rank, best_verdict, best_rule = _RANK.get(rule.verdict, 0), rule.verdict, rule
        entries.append(PathVerdict(str(path), best_verdict, best_rule.id if best_rule else None, best_rule.reason if best_rule else ""))
    return Report(entries)

def _matched_files(root_absolute: Path, crit: Criteria) -> list[str]:
    patterns = [p for r in crit.rules if r.verdict == "refused" for p in r.patterns]
    matched = []
    for dirpath, dirnames, filenames in os.walk(root_absolute):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for filename in sorted(filenames):
            relative = (Path(dirpath) / filename).relative_to(root_absolute).as_posix()
            if relative != RECORD_RELATIVE_PATH and any(_match(p, relative) for p in patterns):
                matched.append(relative)
    return sorted(matched)

def kernel_digest(root: str | Path = ".", criteria: Any = None) -> str:
    """Hash sorted (relative path, file bytes) for refused-rule files."""
    root_absolute = Path(root).absolute()
    if not root_absolute.is_dir():
        raise CriteriaError(f"kernel root not found: {root}")
    crit, digest = load_criteria(criteria, root=root_absolute), hashlib.sha256()
    for relative in _matched_files(root_absolute, crit):
        digest.update(relative.encode("utf-8")); digest.update(b"\0"); digest.update((root_absolute / relative).read_bytes()); digest.update(b"\0")
    return digest.hexdigest()

def record_digest(root: str | Path = ".", criteria: Any = None) -> str:
    """Compute the kernel digest and record it in ``kernel/KERNEL_DIGEST``."""
    root_absolute = Path(root).absolute()
    digest = kernel_digest(root_absolute, criteria)
    record_path = root_absolute / RECORD_RELATIVE_PATH
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(digest + "\n", encoding="utf-8")
    return digest

def verify(root: str | Path = ".", criteria: Any = None) -> str:
    """Return ``intact``, ``modified``, ``unrecorded``, or ``unavailable``."""
    root_absolute = Path(root).absolute()
    record_path = root_absolute / RECORD_RELATIVE_PATH
    try:
        current = kernel_digest(root_absolute, criteria)
        if not record_path.is_file():
            return "unrecorded"
        recorded = record_path.read_text(encoding="utf-8").strip().lower()
    except Exception:
        return "unavailable"
    return "unavailable" if not recorded else ("intact" if recorded == current.lower() else "modified")

def _staged_paths(root: Path) -> list[str]:
    completed = subprocess.run(["git", "diff", "--cached", "--name-only", "-M"], cwd=str(root), capture_output=True, text=True, timeout=30, check=False)
    if completed.returncode != 0:
        raise CriteriaError(f"could not list staged files: {(completed.stderr or completed.stdout or '').strip()}")
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]

def main(argv: list[str] | None = None) -> int:
    """Kernel guard CLI. Exit codes per the task spec."""
    parser = argparse.ArgumentParser(prog="cdlite.guards.kernel", description="Kernel path guard")
    parser.add_argument("--paths", nargs="*", default=None, help="paths to check")
    for flag, help_text in [("--staged", "check staged git paths"), ("--digest", "print the kernel digest"), ("--verify", "verify the recorded digest"), ("--record", "record the current digest"), ("--json", "emit JSON")]:
        parser.add_argument(flag, action="store_true", help=help_text)
    parser.add_argument("--root", default=".", help="project root (default: .)")
    parser.add_argument("--criteria", default=None, help="criteria file path")
    parser.add_argument("positional", nargs="*", help="paths to check")
    args = parser.parse_args(argv)
    root = Path(args.root)
    criteria_source: Any = Path(args.criteria) if args.criteria else None
    if args.verify:
        status = verify(root, criteria_source)
        if args.json:
            try:
                digest: str | None = kernel_digest(root, criteria_source)
            except Exception:
                digest = None
            print(json.dumps({"status": status, "digest": digest}))
        else:
            print(status)
        return _VERIFY_EXIT.get(status, 3)
    if args.digest or args.record:
        try:
            digest = record_digest(root, criteria_source) if args.record else kernel_digest(root, criteria_source)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr); return 3
        print(json.dumps({"digest": digest}) if args.json else digest); return 0
    if args.staged:
        try:
            paths = _staged_paths(root)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr); return 3
    else:
        paths = list(args.paths or []) + list(args.positional or [])
    if not paths and not args.staged:
        print("error: no paths given (use --paths, --staged, --digest, --verify, or --record)", file=sys.stderr); return 3
    try:
        report = check_paths(paths, criteria_source, root)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr); return 3
    if args.json:
        print(json.dumps({"overall": report.overall, "exit_code": report.exit_code, "entries": [{"path": e.path, "verdict": e.verdict, "rule_id": e.rule_id, "reason": e.reason} for e in report.entries]}))
    else:
        for entry in report.entries:
            line = f"{entry.path}: {entry.verdict}"
            if entry.rule_id: line += f" ({entry.rule_id})"
            if entry.reason: line += f" - {entry.reason}"
            print(line)
        print(f"overall: {report.overall}")
    return report.exit_code

if __name__ == "__main__":
    sys.exit(main())
