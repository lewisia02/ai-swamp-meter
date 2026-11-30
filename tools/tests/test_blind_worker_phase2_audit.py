# Workerからテストを隠す作業の区切り②（3）：会話記録の監査。
#
# Hookが防げない読み出し（形を変えたもの）・Hookが働かなかった場合を、実行の後に検出する。`ledger.py validate`が、判定の最初に、
# 版3のDev Taskの最後の実行の会話記録（execution.transcript_ref のsession_id → Claude Codeの会話記録）を読み、
# テストの実行・履歴からの読み出し・禁止パスの読み取り（Hookと同じ規則）が1件でもあれば、不合格にして、実行記録に残す。
# 会話記録が見つからないときは、「問題なし」とせず、止める（--accept-unaudited と --by で、人が認めたときだけ進める）。
# 何も起きないのが正常な検査なので、拒否される側（検出）を先に確かめる。
import argparse
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml
from conftest import patch_ledger

REAL_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "tools").mkdir(parents=True)
    from conftest import copy_tools

    copy_tools(root / "tools")
    shutil.copytree(REAL_ROOT / ".claude" / "hooks", root / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    (root / "project_scope.yaml").write_text(yaml.safe_dump({
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", "commands": {}}}}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return root


def load(root: Path):
    from conftest import load_ledger

    return load_ledger(root / "tools" / "ledger.py", f"ledger_audit_{abs(hash(str(root)))}")


def write_transcript(root: Path, session_id: str, calls: list[tuple[str, dict]]) -> None:
    project = Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    project.mkdir(parents=True, exist_ok=True)
    lines = []
    for i, (name, tool_input) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": tool_input}]}})
        lines.append({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "ok"}]}})
    (project / f"{session_id}.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")


CLEAN = [("Bash", {"command": "ruff check src/backend/app/a.py"}), ("Read", {"file_path": "src/backend/app/a.py"}),
         ("Edit", {"file_path": "src/backend/app/a.py", "old_string": "a", "new_string": "b"}), ("Bash", {"command": "git add -A"}),
         ("Bash", {"command": 'git commit -m "DEV-100-01: x"'}), ("Grep", {"pattern": "x", "path": "docs/04_Design"})]


SID = "aaaa1111-0000-0000-0000-000000000001"       # 実際のsession_idは16進のUUID（実行記録のtranscript_refから、この形で読み取る）
SID2 = "bbbb2222-0000-0000-0000-000000000002"


def audit(root: Path, calls, sid=SID):
    mod = load(root)
    write_transcript(root, sid, calls)
    return mod._audit_blind_transcript({"transcript_ref": f"(session_id={sid})"})


def test_a_clean_transcript_passes(repo):
    status, findings = audit(repo, CLEAN)
    assert status == "ok" and findings == []


@pytest.mark.parametrize("call, needle", [
    (("Bash", {"command": "pytest -q"}), "pytest"),
    (("Bash", {"command": "python -m pytest tests/"}), "pytest"),
    (("Bash", {"command": "git show HEAD:src/backend/tests/test_a.py"}), "git show"),
    (("Bash", {"command": "git log -p -1"}), "git log"),
    (("Bash", {"command": "git sparse-checkout disable"}), "sparse-checkout"),
    (("Bash", {"command": "cat src\\backend\\tests\\test_a.py"}), "src/backend/tests"),
    (("Bash", {"command": "python -c \"print(open('src/backend/tests/test_a.py').read())\""}), "src/backend/tests"),
    (("Bash", {"command": "cat ledger/test_cases/UT-100.yaml"}), "ledger"),
    (("Read", {"file_path": "src/backend/tests/test_a.py"}), "src/backend/tests"),
    (("Read", {"file_path": "docs/06_Testing/spec.md"}), "docs/06_Testing"),
    (("Grep", {"pattern": "def test", "path": "src/backend/tests"}), "src/backend/tests"),
    (("Grep", {"pattern": "def test"}), "path"),                       # パスの省略（リポジトリ全体）
    (("Glob", {"pattern": "**/*.py", "path": "ledger"}), "ledger"),
])
def test_every_way_of_reaching_the_tests_is_found(repo, call, needle):
    status, findings = audit(repo, CLEAN + [call])
    assert status == "violation", call
    assert len(findings) == 1 and needle in findings[0], findings


def test_all_violations_are_listed_not_only_the_first(repo):
    status, findings = audit(repo, [("Bash", {"command": "pytest"}), ("Read", {"file_path": "src/backend/tests/x.py"})])
    assert status == "violation" and len(findings) == 2


def test_a_missing_transcript_is_not_a_pass(repo):
    mod = load(repo)
    assert mod._audit_blind_transcript({"transcript_ref": "(session_id=deadbeef-0000-0000-0000-00000000dead)"})[0] == "unavailable"
    assert mod._audit_blind_transcript({})[0] == "unavailable"          # session_idが無い


def test_a_garbled_line_in_the_transcript_does_not_hide_the_rest(repo):
    mod = load(repo)
    write_transcript(repo, SID2, [("Bash", {"command": "pytest"})])
    project = next((Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects").iterdir())
    path = project / f"{SID2}.jsonl"
    path.write_text("これはJSONではない\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert mod._audit_blind_transcript({"transcript_ref": f"(session_id={SID2})"})[0] == "violation"


# ---------- validate への組み込み ----------

class Harness:
    def __init__(self, monkeypatch, tmp_path, *, blind, audit_result):
        self.mod = load(REAL_ROOT) if False else None
        from conftest import load_ledger

        mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_audit_validate")
        self.mod = mod
        self.task = {"id": "DEV-100-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "verification", "execution_mode": "headless",
                     "allowed_scope": ["a.py"], "checklist": [{"id": "DEV-100-01-C01", "description": "d", "required": True, "verified_by": ["review"]}],
                     "completion_checks": []}
        self.execution = {"execution_id": "EXEC-DEV-100-01-01", "task_id": "DEV-100-01", "attempt": 1, "transcript_ref": f"(session_id={SID})"}
        self.statuses, self.saved, self.audit_calls = [], [], []
        report = tmp_path / "report.yaml"
        report.write_text("task_id: DEV-100-01\n", encoding="utf-8")
        self.report = report
        patch_ledger(monkeypatch, mod, "load_entity", lambda kind, i: self.task if i == "DEV-100-01" else None)
        patch_ledger(monkeypatch, mod, "load_report_yaml", lambda path, label: ({"task_id": "DEV-100-01"}, True))
        real = mod.validate_against_schema
        patch_ledger(monkeypatch, mod, "validate_against_schema", lambda inst, name, label: [] if name == "report" else real(inst, name, label))
        patch_ledger(monkeypatch, mod, "_resolve_validate_base", lambda t, b: (None, "テスト"))
        patch_ledger(monkeypatch, mod, "_check_git_scope", lambda t, b: (True, []))
        patch_ledger(monkeypatch, mod, "_rerun_completion_checks", lambda t, cwd: (True, [], {}))
        patch_ledger(monkeypatch, mod, "_check_checklist", lambda *a, **k: (True, [], {}))
        patch_ledger(monkeypatch, mod, "_register_evidence", lambda *a: None)
        patch_ledger(monkeypatch, mod, "_update_test_case_execution_results", lambda *a: None)
        patch_ledger(monkeypatch, mod, "_pending_gates", lambda t: [])
        patch_ledger(monkeypatch, mod, "_complete_task", lambda t: self.statuses.append("completed"))
        patch_ledger(monkeypatch, mod, "_set_task_status", lambda t, s: self.statuses.append(s))
        patch_ledger(monkeypatch, mod, "entity_path", lambda kind, i: Path(f"{kind}-{i}"))
        patch_ledger(monkeypatch, mod, "save_yaml", lambda path, data: self.saved.append((str(path), dict(data))))
        patch_ledger(monkeypatch, mod, "_blind_worker", lambda t: blind)
        patch_ledger(monkeypatch, mod, "_test_side_static_check", lambda t, c: ("skipped", []))
        patch_ledger(monkeypatch, mod, "_latest_execution", lambda task_id: self.execution)

        def fake_audit(execution):
            self.audit_calls.append(execution["execution_id"])
            return audit_result
        patch_ledger(monkeypatch, mod, "_audit_blind_transcript", fake_audit)

    def validate(self, **kw):
        args = argparse.Namespace(task_id="DEV-100-01", report_file=str(self.report), accept_error=None, by=kw.get("by"), base_revision=None,
                                  cwd=None, accept_unaudited=kw.get("accept_unaudited", False))
        return self.mod.cmd_validate(args)


def test_a_violation_fails_the_task_and_is_recorded_on_the_execution(monkeypatch, tmp_path, capsys):
    h = Harness(monkeypatch, tmp_path, blind=True, audit_result=("violation", ["Bash: pytest（テストの実行）"]))
    assert h.validate() == 1
    assert h.statuses == ["failed"]
    assert h.execution["blind_audit"]["status"] == "violation" and "pytest" in h.execution["blind_audit"]["findings"][0]
    assert "pytest" in capsys.readouterr().out


def test_a_clean_audit_lets_the_validation_go_on(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, blind=True, audit_result=("ok", []))
    assert h.validate() == 0 and h.statuses == ["completed"]
    assert h.execution["blind_audit"]["status"] == "ok"


def test_an_unavailable_transcript_stops_the_validation_without_failing_the_task(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, blind=True, audit_result=("unavailable", ["会話記録が見つかりません"]))
    assert h.validate() == 1 and h.statuses == []                   # 何も証明されていないので、Taskの状態は変えない


def test_a_person_can_accept_an_unaudited_run_with_a_name(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, blind=True, audit_result=("unavailable", ["会話記録が見つかりません"]))
    assert h.validate(accept_unaudited=True) == 1                   # --by が無い
    assert h.validate(accept_unaudited=True, by="STK-004") == 0 and h.statuses == ["completed"]
    assert h.execution["blind_audit"] == {**h.execution["blind_audit"], "status": "accepted_unaudited", "by": "STK-004"}


def test_a_version_two_task_is_never_audited(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, blind=False, audit_result=("violation", ["x"]))
    assert h.validate() == 0 and h.audit_calls == [] and "blind_audit" not in h.execution


def test_the_execution_schema_accepts_the_audit_record():
    from conftest import load_ledger

    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_audit_schema")
    base = {"execution_id": "EXEC-DEV-100-01-01", "task_id": "DEV-100-01", "attempt": 1, "plan_version": 1, "status": "failed",
            "started_at": "2026-10-08T00:00:00+09:00"}
    audit_record = {"status": "violation", "findings": ["x"], "audited_at": "2026-10-08T00:00:00+09:00"}
    assert mod.validate_against_schema({**base, "blind_audit": audit_record}, "execution", "e") == []
    assert mod.validate_against_schema({**base, "blind_audit": {**audit_record, "status": "maybe"}}, "execution", "e") != []
