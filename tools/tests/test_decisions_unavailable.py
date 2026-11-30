# 意思決定管理表が無い・読めないときに、承認の前提と決定の実在の検査が黙って通らないことの回帰テスト。
#
# 背景：管理表を読めない（表・列が壊れている）ときも、ファイルが無いときも、決定を空として扱っていたため、
# 確認待ちの決定・計画への対応の抜けがあっても plan-gate・human-gate が通り、import-plan は参照をすべて
# 「管理表に無い」と誤っていた。
# - 壊れているときは、すべての経路で止める。
# - 無いときは、承認の前提・計画の参照の検査で止め、依頼文には本文を載せられないことを書く。
# - DEC-*の表の見出しだけがあり行が無い（決定がまだ無い）ときは、決定なしとして扱う。
#
# 何も起きないのが正常な検査（承認の拒否）なので、「止まる」側を先に確かめる。
import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import EMPTY_DECISION_REGISTER as EMPTY_REGISTER
from test_decision_gates import FULLY_MAPPED, REGISTER, REGISTER_PATH, ledger, read_yaml, repo, seed, write_yaml  # noqa: F401

BROKEN_REGISTER = REGISTER.replace("| 最終判断者の承認 |", "| 承認 |")


def set_register(root: Path, text: str | None) -> None:
    path = root / REGISTER_PATH
    if text is None:
        path.unlink()
    else:
        path.write_text(text, encoding="utf-8", newline="\n")


def feature_status(root: Path) -> str:
    return read_yaml(root / "ledger" / "features" / "FUNC-100.yaml")["status"]


# ---------- 承認の前提（plan-gate・human-gate・run-review） ----------


def test_plan_gate_stops_when_the_register_is_missing(repo: Path):
    seed(repo, "planning", *FULLY_MAPPED)
    set_register(repo, None)

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert "意思決定管理表がありません" in result.stderr and "Traceback" not in result.stderr
    assert feature_status(repo) == "planning"


def test_plan_gate_stops_when_the_register_cannot_be_read(repo: Path):
    seed(repo, "planning", *FULLY_MAPPED)
    set_register(repo, BROKEN_REGISTER)

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--confirm-decision", "DEC-001")

    assert result.returncode == 1
    assert "意思決定管理表を読めません" in result.stderr and "最終判断者の承認" in result.stderr
    assert "Traceback" not in result.stderr
    assert feature_status(repo) == "planning"


def test_human_gate_stops_when_the_register_is_missing(repo: Path):
    seed(repo, "human_review", *FULLY_MAPPED)
    set_register(repo, None)

    result = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert "意思決定管理表がありません" in result.stderr
    assert feature_status(repo) == "human_review"


def test_run_review_stops_when_the_register_cannot_be_read(repo: Path):
    seed(repo, "executing", *FULLY_MAPPED)
    set_register(repo, BROKEN_REGISTER)

    result = ledger(repo, "run-review", "FUNC-100")

    assert result.returncode == 1
    assert "意思決定管理表を読めません" in result.stderr and "Traceback" not in result.stderr


def test_an_empty_decision_table_means_no_decisions(repo: Path):
    # 決定がまだ無い案件：見出しだけの表は「壊れている」ではなく、決定なし
    seed(repo, "planning", fu_decisions=[], tc_decisions=[])
    set_register(repo, EMPTY_REGISTER)

    result = ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 0, result.stderr
    assert feature_status(repo) != "planning"


# ---------- 計画の取り込み（import-plan） ----------


def plan_with_refs(source_decisions: list[str]) -> dict:
    fu = {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト",
          "source_requirements": ["REQ-001"]}
    if source_decisions:
        fu["source_decisions"] = source_decisions
    return {"feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
            "functional_units": [fu], "dev_tasks": [], "test_tasks": [], "test_cases": []}


def test_import_plan_stops_when_the_register_is_missing_and_the_plan_refers_to_decisions(repo: Path):
    set_register(repo, None)
    write_yaml(repo / "plan.yaml", plan_with_refs(["DEC-001"]))

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 1
    assert "意思決定管理表がありません" in result.stderr
    assert "意思決定管理表に無い決定を参照しています" not in result.stderr  # 「無い決定」と誤らない
    assert not (repo / "ledger" / "functional_units" / "FU-100-01.yaml").exists()


def test_import_plan_stops_when_the_register_cannot_be_read(repo: Path):
    set_register(repo, BROKEN_REGISTER)
    write_yaml(repo / "plan.yaml", plan_with_refs(["DEC-001"]))

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert result.returncode == 1
    assert "意思決定管理表を読めません" in result.stderr


def test_import_plan_does_not_need_the_register_when_the_plan_refers_to_no_decision(repo: Path):
    set_register(repo, None)
    write_yaml(repo / "plan.yaml", plan_with_refs([]))

    result = ledger(repo, "import-plan", str(repo / "plan.yaml"))

    assert "意思決定管理表" not in result.stderr
    assert (repo / "ledger" / "functional_units" / "FU-100-01.yaml").exists(), result.stderr


# ---------- 依頼文（Context Pack） ----------


def context_pack(root: Path) -> subprocess.CompletedProcess:
    code = (
        f"import sys, json; sys.path.insert(0, 'tools'); sys.path.append({str(Path(__file__).resolve().parent)!r}); "
        "import ledger as L; from conftest import add_package_names; add_package_names(L); "
        "t = L.load_entity('task', 'TST-100-01'); fu = L.load_entity('functional_unit', 'FU-100-01'); "
        "tc = L.load_entity('test_case', 'UT-901'); "
        "print(json.dumps(L._build_context_pack(t, [fu], 'tester', [tc]), ensure_ascii=False))"
    )
    return subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, encoding="utf-8",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def test_context_pack_says_the_decisions_cannot_be_shown_when_the_register_is_missing(repo: Path):
    seed(repo, "executing", *FULLY_MAPPED)
    set_register(repo, None)

    result = context_pack(repo)

    assert result.returncode == 0, result.stderr
    section = json.loads(result.stdout).split("## 参照されている決定")[1].split("## 出力先")[0]
    assert "DEC-001, DEC-002, DEC-006" in section and "意思決定管理表が無いため本文を載せられません" in section


def test_context_pack_stops_when_the_register_cannot_be_read(repo: Path):
    seed(repo, "executing", *FULLY_MAPPED)
    set_register(repo, BROKEN_REGISTER)

    result = context_pack(repo)

    assert result.returncode != 0
    assert "DecisionsUnavailable" in result.stderr and "意思決定管理表を読めません" in result.stderr
