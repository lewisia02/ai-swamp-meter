"""結合テストの前提の構造化と、実行可能になった時点の判定・通知（it-board・env-ready）。"""
import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 何かを決めた | 理由 | 2026-10-01 | STK-001 | ユーザー選択（STK-001） | 不要（ユーザーが選択） | API-001 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 認証の接続先 | STK-001 | 結合テスト | Open | API-001 |
| TBD-002 | 決着した件 | STK-001 | 結合テスト | 決着（DEC-001） | API-001 |
"""

# FUNC-101がAPI-001を作り、FUNC-102がSCR-001を作る。FUNC-101は、SCR-001に後から足す
CATALOG = {
    "design_elements": [
        {"id": "API-001", "title": "API A", "scope": "in_scope"},
        {"id": "SCR-001", "title": "画面A", "scope": "in_scope"},
    ],
    "features": [
        {"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1, "order_reason": "x",
         "source_requirements": ["REQ-001"], "implements": ["API-001"], "uses": [], "extends": ["SCR-001"]},
        {"feature_id": "FUNC-102", "title": "画面の機能", "scope": "in_scope", "order": 2, "order_reason": "x",
         "source_requirements": ["REQ-001"], "implements": ["SCR-001"], "uses": ["API-001"]},
    ],
}


def tc(tid, level, kind, elements, env, decisions=None):
    d = {"id": tid, "functional_unit_id": "FU-INT-001-01", "viewpoint": "副作用", "applicability": "applicable",
         "risk_level": "medium", "generation_reason": "x", "test_level": level,
         "condition": "条件", "expected_result": "期待", "requires_elements": elements, "requires_env": env,
         "verification_method": "automated"}
    if kind:
        d["integration_kind"] = kind
    if decisions:
        d["requires_decisions"] = decisions
    return d


PLAN = {
    "feature_id": "INT-001", "feature_title": "結合テスト計画", "source_requirements": ["REQ-001"],
    "environments": [{"id": "ENV-DB", "title": "結合テスト専用のDB", "setup_ref": "環境構築・実行手順（結合テストの環境）"},
                     {"id": "ENV-OIDC", "title": "OIDCのモック"}],
    "functional_units": [{"id": "FU-INT-001-01", "feature_id": "INT-001", "name": "つなぎ目",
                          "objective": "x", "source_requirements": ["REQ-001"]}],
    "test_tasks": [{"id": "TST-INT-001-01", "feature_id": "INT-001", "title": "t", "objective": "o", "status": "draft",
                    "execution_mode": "headless", "test_mode": "retrofit", "completion_checks": ["integration_test", "lint"],
                    "checklist": [{"id": "TST-INT-001-01-C01", "description": "d", "required": True,
                                   "verified_by": ["IT-901", "IT-902", "IT-903"]}]}],
    "test_cases": [
        tc("IT-901", "integration", "seam", ["API-001"], ["ENV-DB"]),
        tc("IT-902", "integration", "seam", ["SCR-001"], ["ENV-DB", "ENV-OIDC"]),
        tc("IT-903", "integration", "real", ["API-001"], ["ENV-DB"], ["TBD-001"]),
        tc("ST-901", "system", None, ["SCR-001"], ["ENV-OIDC"]),
    ],
}


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    (tmp_path / REGISTER_PATH).parent.mkdir(parents=True)
    (tmp_path / REGISTER_PATH).write_text(REGISTER, encoding="utf-8")
    ledger(tmp_path, "init")
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(CATALOG, allow_unicode=True), encoding="utf-8")
    assert ledger(tmp_path, "import-catalog", str(path), "--by", "STK-001").returncode == 0
    return tmp_path


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    from conftest import with_pattern_choice
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *with_pattern_choice(args)],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def import_plan(root: Path, plan: dict) -> subprocess.CompletedProcess:
    path = root / "plan-int.yaml"
    path.write_text(yaml.safe_dump(plan, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return ledger(root, "import-plan", str(path))


def put_feature(root: Path, fid: str, **fields) -> None:
    data = {"feature_id": fid, "title": "t", "plan_version": 1, "source_requirements": ["REQ-001"],
            "functional_units": [], "process_version": 2, **fields}
    (root / "ledger" / "features" / f"{fid}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def approve(root: Path) -> None:
    assert ledger(root, "unit-spec", "INT-001").returncode == 0
    r = ledger(root, "plan-gate", "INT-001", "--approve", "--by", "STK-001")
    assert r.returncode == 0, r.stderr


def board(root: Path) -> str:
    r = ledger(root, "it-board")
    assert r.returncode == 0, r.stderr
    return r.stdout


def line_of(text: str, tid: str) -> str:
    return next(ln for ln in text.splitlines() if tid in ln)


def section(text: str, title: str) -> str:
    return text.split("## " + title)[1].split("\n## ")[0]


# ---- 取り込みで拒否するもの（先に「反応する」ことを確かめる） ----


@pytest.mark.parametrize("mutate,needle", [
    (lambda p: p["test_cases"][0].pop("integration_kind"), "integration_kind"),
    (lambda p: p["test_cases"][0].pop("requires_elements"), "requires_elements"),
    (lambda p: p["test_cases"][0].pop("requires_env"), "requires_env"),
    (lambda p: p["test_cases"][0].__setitem__("requires_elements", ["API-999"]), "API-999"),
    (lambda p: p["test_cases"][0].__setitem__("requires_env", ["ENV-NONE"]), "ENV-NONE"),
    (lambda p: p["test_cases"][0].__setitem__("requires_decisions", ["TBD-999"]), "TBD-999"),
    (lambda p: p["test_cases"][0].__setitem__("integration_kind", "つなぎ目"), "つなぎ目"),
])
def test_integration_plan_rejects_unstructured_or_unknown_prerequisites(repo, mutate, needle):
    plan = copy.deepcopy(PLAN)
    mutate(plan)
    r = import_plan(repo, plan)
    assert r.returncode == 1
    assert needle in r.stderr


def test_integration_plan_registers_environments_as_not_ready(repo):
    r = import_plan(repo, PLAN)
    assert r.returncode == 0, r.stderr
    env = yaml.safe_load((repo / "ledger" / "environments" / "ENV-DB.yaml").read_text(encoding="utf-8"))
    assert env["status"] == "not_ready" and env["title"] == "結合テスト専用のDB"


# ---- 判定 ----


def test_unapproved_plan_waits_for_approval(repo):
    assert import_plan(repo, PLAN).returncode == 0
    out = board(repo)
    assert "着手できる（0）" in out
    assert "テストケースが未承認" in line_of(section(out, "前提待ち"), "IT-901")


def test_readiness_follows_elements_env_and_decisions(repo):
    assert import_plan(repo, PLAN).returncode == 0
    approve(repo)
    out = board(repo)
    # 何も揃っていない：要素（FUNC-101が未完了）と環境（未用意）を待つ
    l901 = line_of(section(out, "前提待ち"), "IT-901")
    assert "API-001" in l901 and "FUNC-101" in l901 and "ENV-DB" in l901
    # FUNC-101・FUNC-102を閉じる。FUNC-101はSCR-001に足す作業が残る
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    out = board(repo)
    l902 = line_of(section(out, "前提待ち"), "IT-902")
    assert "SCR-001" in l902 and "後から足す作業" in l902
    assert "API-001" not in line_of(section(out, "前提待ち"), "IT-901")
    # 環境を用意すると、要素も揃っているIT-901だけが新たに着手できる。IT-903は未決事項を待つ
    r = ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert "IT-901" in r.stdout and "IT-903" not in r.stdout and "IT-902" not in r.stdout
    out = board(repo)
    assert "IT-901" in section(out, "着手できる")
    assert "TBD-001" in line_of(section(out, "前提待ち"), "IT-903")
    # 業務シナリオ（ST）も同じ前提で待つ
    assert "ENV-OIDC" in line_of(section(out, "前提待ち"), "ST-901")


def test_run_uses_integration_tester_and_refuses_without_its_definition(repo):
    # 結合テスト計画のTest Taskは、テスト先行が前提のtesterではなくintegration-testerで起動する。
    # その定義（.claude/agents/integration-tester.md）が無い案件では、別のエージェントで代わりに動かさず止める
    (repo / "project_scope.yaml").write_text(yaml.safe_dump({"product_code_paths": ["src/**"]}), encoding="utf-8")
    assert import_plan(repo, PLAN).returncode == 0
    approve(repo)
    r = ledger(repo, "run", "TST-INT-001-01")
    assert r.returncode == 1
    assert "integration-tester" in r.stderr and ".claude/agents/integration-tester.md" in r.stderr


def test_env_ready_rejects_unknown_environment(repo):
    assert import_plan(repo, PLAN).returncode == 0
    r = ledger(repo, "env-ready", "ENV-NONE", "--by", "STK-001")
    assert r.returncode == 1 and "ENV-NONE" in r.stderr


def test_result_is_reflected_after_prerequisites(repo):
    assert import_plan(repo, PLAN).returncode == 0
    approve(repo)
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001", "SCR-001"])
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    p = repo / "ledger" / "test_cases" / "IT-901.yaml"
    d = yaml.safe_load(p.read_text(encoding="utf-8"))
    d["execution_result"] = "failed"
    p.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    out = board(repo)
    assert "IT-901" in section(out, "失敗")
