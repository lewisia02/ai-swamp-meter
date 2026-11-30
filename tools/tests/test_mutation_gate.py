# 変異の待ち行列（MT-02 手順5）：Human Gate の止め方、生き残りの受け入れ（--accept-survivor）、等価の裁定（resolve-mutant）、表示。
#
# - 待ち行列の指摘は、指摘の状態でなく、変異の状態で Human Gate を止める。止めないのは次のときだけ：
#   変異が killed で指摘が解消済み、または人が裁定した（等価・生き残りの受け入れ）。どちらも、結果の後に製品コード・テストコードが
#   変わっていない（古ければ apply-mutants をやり直す。読めなければ古いとみなす）。
# - 生き残りの受け入れは、ユーザーだけが、未決事項（TBD-*）に登録してから human-gate --approve --accept-survivor で行う。
# - 等価の裁定は、ユーザーだけが resolve-mutant --equivalent で行う（settings.json の ask）。
# - 待ち行列の件数と変異の結果を、1ページ（brief）・仕様書・提出物に出す。
# 何も起きないのが正常な検査なので、止める側を先に確かめる。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

FEATURE = "FUNC-100"
REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 生き残った変異の扱い | STK-004 | 次の工程 | Open（2026-10-18） | FUNC-100 |
"""


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, encoding="utf-8").stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "tools").mkdir()
    from conftest import copy_tools

    copy_tools(tmp_path / "tools")
    run(tmp_path, "init")
    (tmp_path / REGISTER_PATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / REGISTER_PATH).write_text(REGISTER, encoding="utf-8")
    write_yaml(tmp_path / "project_scope.yaml", {
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", "mutation": True, "commands": {}}}}})
    L = tmp_path / "ledger"
    write_yaml(L / "features" / f"{FEATURE}.yaml", {"feature_id": FEATURE, "title": "テスト機能", "status": "human_review",
                                                   "plan_version": 3, "source_requirements": ["REQ-001"]})
    write_yaml(L / "tasks" / "DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": FEATURE, "title": "t", "objective": "t", "status": "completed", "execution_mode": "headless",
        "component": "backend", "checklist": [{"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]}]})
    write_yaml(L / "evidence" / "EVD-001.yaml", {
        "evidence_id": "EVD-001", "claim": "DEV-100-01-C01", "subject_revision": "abc1234", "method": "manual_review",
        "result": "passed", "artifact_refs": ["src/x.py"], "validity": "valid", "related_checklist_id": "DEV-100-01-C01"})
    retro = tmp_path / "docs" / "05_Development" / "03_Notes" / f"実装後の振り返り_{FEATURE}.md"
    retro.parent.mkdir(parents=True, exist_ok=True)
    retro.write_text("記入済みの振り返り", encoding="utf-8")
    (tmp_path / "src" / "backend" / "app").mkdir(parents=True)
    (tmp_path / "src" / "backend" / "app" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("tools/\nledger/\ndocs/\nruns/\n", encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def finding(root: Path, status: str = "open", fid: str = "RVF-010", **extra) -> None:
    data = {"id": fid, "feature_id": FEATURE, "review_point": "plan_adversary", "type": "passing_mutant", "severity": "major",
            "description": "当日をUTCで求めても通る", "status": status, "targets": ["DEV-100-01"],
            "triage": {"action": "queue_mutation", "reason": "x", "at": "2026-10-18T00:00:00+09:00"}}
    data.update(extra)
    write_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml", data)


def mutant(root: Path, status: str, mid: str = "MUT-001", fid: str = "RVF-010", base: str | None = None, attempt: int = 1, **extra) -> None:
    data = {"id": mid, "feature_id": FEATURE, "finding_id": fid, "plan_version": 3, "attempt": attempt,
            "summary": "当日をUTCで求める", "scope_check": "一致",
            "edits": [{"file": "src/backend/app/calc.py", "old_string": "a + b", "new_string": "a - b"}], "status": status}
    if status not in ("queued", "not_applicable"):
        data["result"] = {"base_revision": base or git(root, "rev-parse", "--short", "HEAD"), "tests": ["component:backend"],
                          "failed": [], "ran_at": "2026-10-18T00:00:00+09:00", "note": "x"}
    if status == "not_applicable":
        data.update(edits=[], not_applicable_reason="設計だけの問題")
    data.update(extra)
    write_yaml(root / "ledger" / "mutants" / f"{mid}.yaml", data)


def approve(root: Path, *extra: str) -> subprocess.CompletedProcess:
    return run(root, "human-gate", FEATURE, "--approve", "--by", "STK-004", *extra)


def feature_status(root: Path) -> str:
    return read_yaml(root / "ledger" / "features" / f"{FEATURE}.yaml")["status"]


# ---------- Human Gate を止める ----------

@pytest.mark.parametrize("setup, hint", [
    (lambda r: None, "run-mutants"),                                                    # 変異がまだ無い
    (lambda r: mutant(r, "queued"), "apply-mutants"),
    (lambda r: mutant(r, "survived"), "--accept-survivor"),
    (lambda r: mutant(r, "equivalent_suspected", equivalent_reason="同じ"), "resolve-mutant"),
    (lambda r: mutant(r, "broken"), "run-mutants"),
    (lambda r: mutant(r, "apply_failed"), "run-mutants"),
    (lambda r: mutant(r, "not_applicable"), "仕分け"),
    (lambda r: mutant(r, "baseline_failed"), "apply-mutants"),
    (lambda r: mutant(r, "killed", scope_check="広い：両方の分岐"), "resolve-finding"),   # 指摘は未解決のまま
])
def test_an_unclosed_mutation_queue_stops_the_human_gate(repo, setup, hint):
    finding(repo)
    setup(repo)
    result = approve(repo)
    assert result.returncode == 1 and feature_status(repo) == "human_review"
    assert "RVF-010" in result.stderr and hint in result.stderr, result.stderr
    # 一般の「未解決の致命的・重要」とは別の、変異の待ち行列の知らせとして出す（同じ指摘を2回数えない）
    assert "未解決のcritical/high/major Finding" not in result.stderr


def test_a_result_older_than_the_code_stops_the_human_gate(repo):
    finding(repo, status="resolved", resolved_by_mutant="MUT-001")
    mutant(repo, "killed")
    (repo / "src" / "backend" / "app" / "calc.py").write_text("def add(a, b):\n    return b + a\n", encoding="utf-8")
    git(repo, "commit", "-qam", "製品コードを変えた")
    result = approve(repo)
    assert result.returncode == 1 and "apply-mutants" in result.stderr and "古い" in result.stderr


def test_a_result_whose_revision_cannot_be_read_is_old(repo):
    finding(repo, status="resolved", resolved_by_mutant="MUT-001")
    mutant(repo, "killed", base="0000000")
    result = approve(repo)
    assert result.returncode == 1 and "古い" in result.stderr


def test_a_change_outside_the_code_does_not_make_the_result_old(repo):
    finding(repo, status="resolved", resolved_by_mutant="MUT-001")
    mutant(repo, "killed")
    (repo / "README.md").write_text("x", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-qm", "文書だけ")
    assert approve(repo).returncode == 0


def test_only_the_latest_attempt_counts(repo):
    finding(repo, status="resolved", resolved_by_mutant="MUT-002")
    mutant(repo, "broken", "MUT-001")
    mutant(repo, "killed", "MUT-002", attempt=2)
    assert approve(repo).returncode == 0


def test_a_killed_mutant_with_a_resolved_finding_lets_the_gate_pass(repo):
    finding(repo, status="resolved", resolved_by_mutant="MUT-001")
    mutant(repo, "killed")
    result = approve(repo)
    assert result.returncode == 0, result.stderr
    assert feature_status(repo) == "closed"


# ---------- 生き残りの受け入れ ----------

@pytest.mark.parametrize("extra", [
    ["--accept-survivor", "MUT-001"],                                                # 参照が無い
    ["--accept-survivor", "MUT-001", "--accept-survivor-ref", "TBD-999"],            # 登録されていない
    ["--accept-survivor", "MUT-001", "--accept-survivor-ref", "DEC-001"],            # 未決事項でない
    ["--accept-survivor", "MUT-002", "--accept-survivor-ref", "TBD-001"],            # 生き残りでない（無い）
])
def test_accepting_a_survivor_needs_a_registered_tbd_and_a_survivor(repo, extra):
    finding(repo)
    mutant(repo, "survived")
    result = approve(repo, *extra)
    assert result.returncode == 1 and feature_status(repo) == "human_review"
    assert "resolution" not in read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")


def test_a_mutant_that_is_not_a_survivor_cannot_be_accepted(repo):
    # ほかの前提は満たしている（killed で指摘は解消済み）。生き残りでない変異の受け入れの指定だけで止まる
    finding(repo, status="resolved", resolved_by_mutant="MUT-001")
    mutant(repo, "killed")
    result = approve(repo, "--accept-survivor", "MUT-001", "--accept-survivor-ref", "TBD-001")
    assert result.returncode == 1 and feature_status(repo) == "human_review"
    assert "--accept-survivorに指定されたID" in result.stderr and "Traceback" not in result.stderr
    assert "resolution" not in read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")


def test_accept_survivor_needs_approve(repo):
    finding(repo)
    mutant(repo, "survived")
    result = run(repo, "human-gate", FEATURE, "--reject", "--by", "STK-004", "--accept-survivor", "MUT-001",
                 "--accept-survivor-ref", "TBD-001")
    assert result.returncode == 1


def test_an_accepted_survivor_is_recorded_and_the_gate_passes(repo):
    finding(repo)
    mutant(repo, "survived")
    result = approve(repo, "--accept-survivor", "MUT-001", "--accept-survivor-ref", "TBD-001")
    assert result.returncode == 0, result.stderr
    res = read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")["resolution"]
    assert (res["kind"], res["by"], res["ref"]) == ("accepted_survivor", "STK-004", "TBD-001")
    f = read_yaml(repo / "ledger" / "review_findings" / "RVF-010.yaml")
    assert (f["status"], f["accepted_ref"], f["resolved_by_mutant"]) == ("accepted", "TBD-001", "MUT-001")


# ---------- 等価の裁定 ----------

@pytest.mark.parametrize("status", ["queued", "killed", "broken", "not_applicable"])
def test_resolve_mutant_is_refused_unless_the_mutant_passed_the_tests(repo, status):
    finding(repo)
    mutant(repo, status)
    result = run(repo, "resolve-mutant", "MUT-001", "--equivalent", "--reason", "同じ振る舞い", "--by", "STK-004")
    assert result.returncode == 1
    assert "resolution" not in read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")


def test_resolve_mutant_is_refused_for_an_older_attempt(repo):
    finding(repo)
    mutant(repo, "survived", "MUT-001")
    mutant(repo, "queued", "MUT-002", attempt=2)
    assert run(repo, "resolve-mutant", "MUT-001", "--equivalent", "--reason", "同じ", "--by", "STK-004").returncode == 1


@pytest.mark.parametrize("status", ["equivalent_suspected", "survived"])
def test_an_equivalent_ruling_closes_the_finding_and_the_gate_passes(repo, status):
    finding(repo)
    mutant(repo, status)
    result = run(repo, "resolve-mutant", "MUT-001", "--equivalent", "--reason", "引数の順が違うだけで同じ値", "--by", "STK-004")
    assert result.returncode == 0, result.stderr
    res = read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")["resolution"]
    assert (res["kind"], res["by"], res["reason"]) == ("equivalent", "STK-004", "引数の順が違うだけで同じ値")
    f = read_yaml(repo / "ledger" / "review_findings" / "RVF-010.yaml")
    assert (f["status"], f["resolved_by_mutant"]) == ("resolved", "MUT-001")
    assert approve(repo).returncode == 0


# ---------- 表示 ----------

def test_the_brief_shows_the_queue_without_blocking(repo):
    finding(repo)
    feature = read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")
    feature.update(status="planning", unit_spec={"path": "x.md", "plan_version": 3}, adversary={"checked_version": 3})
    write_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml", feature)
    result = run(repo, "brief", FEATURE)
    assert result.returncode == 0, result.stderr
    text = (repo / "runs" / "reports" / f"brief-{FEATURE}.md").read_text(encoding="utf-8")
    assert "待ち行列" in text and "RVF-010" in text
    assert "未解決の致命的・重要" not in text


def test_the_spec_and_the_report_show_each_mutant(repo):
    finding(repo, status="open")
    mutant(repo, "killed", scope_check="広い：両方の分岐", summary="共通の呼び出しを同期にする")
    from conftest import load_ledger

    mod = load_ledger(repo / "tools" / "ledger.py", f"ledger_mgate_{abs(hash(str(repo)))}")
    for text in ("\n".join(mod._render_mutation_rows(FEATURE)), mod._render_feature_report(FEATURE)):
        for needle in ("MUT-001", "RVF-010", "killed", "広い：両方の分岐", "共通の呼び出しを同期にする"):
            assert needle in text, needle
