import json
from pathlib import Path
import pytest
from cdlite.guards import kernel

REPO_ROOT = Path(__file__).resolve().parent.parent

def write_criteria(root: Path) -> Path:
    criteria = root / "kernel" / "criteria.toml"
    criteria.parent.mkdir(parents=True, exist_ok=True)
    criteria.write_text((REPO_ROOT / "kernel" / "criteria.toml").read_text(encoding="utf-8"), encoding="utf-8")
    return criteria

@pytest.fixture()
def root(tmp_path):
    write_criteria(tmp_path)
    (tmp_path / "kernel" / "keep.txt").write_text("keep\n", encoding="utf-8")
    (tmp_path / "cdlite" / "guards").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cdlite" / "guards" / "kernel.py").write_text("# guard\n", encoding="utf-8")
    (tmp_path / "personas").mkdir(parents=True, exist_ok=True)
    (tmp_path / "personas" / "sample.yaml").write_text("name: Ada\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    return tmp_path

def test_allowed_requires_and_refused(root):
    report = kernel.check_paths(["README.md", "personas/sample.yaml", "kernel/criteria.toml", "cdlite/guards/kernel.py", ".githooks/pre-commit"], None, root)
    verdicts = {e.path: (e.verdict, e.rule_id) for e in report.entries}
    assert verdicts["README.md"] == ("allowed", None)
    assert verdicts["personas/sample.yaml"] == ("requires_path", "R-personas")
    assert verdicts["kernel/criteria.toml"] == ("refused", "R-kernel")
    assert verdicts["cdlite/guards/kernel.py"] == ("refused", "R-guards")
    assert verdicts[".githooks/pre-commit"] == ("refused", "R-githooks")
    assert report.overall == "refused" and report.exit_code == 2

def test_outside_root_is_refused(root):
    report = kernel.check_paths([str(root.parent / "outside.txt"), "../outside.txt"], None, root)
    assert all(e.verdict == "refused" and e.rule_id == "R-outside" for e in report.entries)

def test_strictest_wins(root):
    criteria = {"invariants": {}, "rules": [{"id": "R-all", "verdict": "allowed", "patterns": ["docs/**"], "reason": ""}, {"id": "R-guide", "verdict": "requires_path", "patterns": ["docs/guide.md"], "reason": "owner"}, {"id": "R-secret", "verdict": "refused", "patterns": ["docs/secret.md"], "reason": "no"}]}
    report = kernel.check_paths(["docs/guide.md", "docs/secret.md", "docs/other.md"], criteria, root)
    assert {e.path: e.verdict for e in report.entries} == {"docs/guide.md": "requires_path", "docs/secret.md": "refused", "docs/other.md": "allowed"}
    assert report.overall == "refused"

def test_missing_criteria_cli_exit_3(tmp_path, capsys):
    assert kernel.main(["--root", str(tmp_path), "--paths", "README.md"]) == 3
    captured = capsys.readouterr()
    assert "overall: allowed" not in captured.out + captured.err

def test_cli_exit_codes(root, capsys):
    assert kernel.main(["--root", str(root), "--paths", "README.md"]) == 0; capsys.readouterr()
    assert kernel.main(["--root", str(root), "--paths", "personas/sample.yaml"]) == 1
    assert "overall: requires_path" in capsys.readouterr().out
    assert kernel.main(["--root", str(root), "--paths", "kernel/criteria.toml"]) == 2
    assert "overall: refused" in capsys.readouterr().out

def test_cli_json(root, capsys):
    assert kernel.main(["--root", str(root), "--paths", "README.md", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["overall"] == "allowed" and payload["entries"][0]["path"] == "README.md"

def test_digest_record_verify_and_modify(root, capsys):
    assert kernel.verify(root) == "unrecorded"
    assert kernel.main(["--root", str(root), "--verify"]) == 5; capsys.readouterr()
    digest = kernel.record_digest(root)
    assert (root / "kernel" / "KERNEL_DIGEST").read_text(encoding="utf-8").strip() == digest
    assert kernel.verify(root) == "intact"
    assert kernel.main(["--root", str(root), "--verify"]) == 0
    assert "intact" in capsys.readouterr().out
    keep = root / "kernel" / "keep.txt"; keep.write_bytes(keep.read_bytes() + b"changed")
    assert kernel.verify(root) == "modified"
    assert kernel.main(["--root", str(root), "--verify"]) == 4; capsys.readouterr()

def test_abs_path_inside_root(root):
    report = kernel.check_paths([str(root / "kernel" / "x.txt")], None, root)
    assert report.entries[0].verdict == "refused" and report.entries[0].rule_id == "R-kernel"

def test_shipped_criteria_and_subset_parser():
    crit = kernel.Criteria.from_dict(kernel._parse_toml_subset((REPO_ROOT / "kernel" / "criteria.toml").read_text(encoding="utf-8")))
    assert {"R-kernel", "R-guards", "R-personas", "R-githooks"} <= {r.id for r in crit.rules}
    assert "I-1" in crit.invariants and "I-2" in crit.invariants
    assert kernel.check_paths(["personas/sample.yaml"], None, REPO_ROOT).overall == "requires_path"
