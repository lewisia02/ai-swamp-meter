# 決定を承認した後に、計画に対応が無くなる Feature（[gap]）を知らせる読み取りのコマンド（`ledger.py gaps [--decision DEC-XXX]`。1' の 4-3 (b)）のテスト。
#
# 判定は plan-gate・run-review・human-gate が使う `_decision_gaps` そのもの（ここに判定は持たない）。台帳は変えない。
# 「何も出ない」が正常な検査なので、出るべき入力で出ることを先に確かめる。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, decision_register_path

HEADER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
"""
TAIL = """
## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
"""
ROWS = {
    "DEC-001": "| DEC-001 | 一覧の並びは締切日の昇順 | 選択 | 2026-10-05 | STK-004 | ユーザー選択（STK-004） | 不要（ユーザーが選択） | SCR-005 |",
    "DEC-002": "| DEC-002 | (1)進行中は太字。(2)期限超過は赤 | 見やすさ | 2026-10-05 | STK-004 | ユーザー選択（STK-004） | 不要（ユーザーが選択） | SCR-005 |",
    "DEC-003": "| DEC-003 | 着手より前の決定 | 設計 | 2026-09-01 | STK-004 | 個別承認 | 承認済み（2026-09-01・STK-004） | SCR-005 |",
    "DEC-004": "| DEC-004 | ~~撤回した決定~~ | 撤回 | 2026-10-05 | STK-004 | 個別承認 | 承認済み（2026-10-05・STK-004） | SCR-005 |",
    "DEC-005": "| DEC-005 | 別の機能の決定 | 別 | 2026-10-05 | STK-004 | 個別承認 | 承認済み（2026-10-05・STK-004） | API-999 |",
}


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def write_register(root: Path, *ids: str) -> None:
    path = decision_register_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + "\n".join(ROWS[i] for i in ids) + "\n" + TAIL, encoding="utf-8", newline="\n")


def seed_feature(root: Path, feature_id: str = "FUNC-100", status: str = "planning", design: str = "SCR-005",
                 fu_refs: tuple[str, ...] = (), tc_refs: tuple[str, ...] = (), selected: str = "2026-10-01") -> None:
    fu_id = f"FU-{feature_id[5:]}-01"
    write_yaml(root / "ledger" / "features" / f"{feature_id}.yaml", {
        "feature_id": feature_id, "title": f"機能{feature_id}", "status": status, "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": [fu_id], "design_elements": [design],
        "selection": {"selected_by": "STK-004", "selected_at": f"{selected}T00:00:00+09:00"},
    })
    fu = {"id": fu_id, "feature_id": feature_id, "name": "画面", "objective": "テスト", "source_requirements": ["REQ-001"]}
    if fu_refs:
        fu["source_decisions"] = list(fu_refs)
    write_yaml(root / "ledger" / "functional_units" / f"{fu_id}.yaml", fu)
    tc = {"id": f"UT-{feature_id[5:]}", "functional_unit_id": fu_id, "viewpoint": "正常系", "applicability": "applicable",
          "condition": "操作", "expected_result": "結果"}
    if tc_refs:
        tc["decision_refs"] = list(tc_refs)
    write_yaml(root / "ledger" / "test_cases" / f"{tc['id']}.yaml", tc)


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    copy_tools(tools_dst)
    write_register(tmp_path, "DEC-001")
    ledger(tmp_path, "init")
    seed_feature(tmp_path)
    return tmp_path


def ledger_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted((root / "ledger").rglob("*")) if p.is_file()}


def block(out: str, feature_id: str) -> list[str]:
    """Feature の見出し行（`FUNC-100（…`）から、次の見出しまでの行。"""
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{feature_id}（"))
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i].startswith(" ")), len(lines))
    return lines[start:end]


# ---------- 反応する入力で出す ----------


def test_a_decision_with_no_reference_is_reported_with_the_missing_sides_and_where_to_add(repo: Path):
    result = ledger(repo, "gaps")

    assert result.returncode == 0, result.stderr
    lines = block(result.stdout, "FUNC-100")
    gap = [line for line in lines if "DEC-001" in line]
    assert len(gap) == 1
    assert "Functional Unit（source_decisions）" in gap[0] and "Test Case（decision_refs）" in gap[0]
    assert "一覧の並びは締切日の昇順" in gap[0]
    assert any("FU-100-01" in line for line in lines)  # 足す先の Functional Unit


def test_the_command_changes_nothing(repo: Path):
    before = ledger_bytes(repo)
    register = (decision_register_path(repo)).read_bytes()

    ledger(repo, "gaps")
    ledger(repo, "gaps", "--decision", "DEC-001")

    assert ledger_bytes(repo) == before
    assert (decision_register_path(repo)).read_bytes() == register
    assert not (repo / "runs").exists()


def test_it_is_the_same_judgement_as_plan_gate(repo: Path):
    check = ledger(repo, "plan-gate", "FUNC-100", "--check").stdout
    assert "[gap] DEC-001" in check  # plan-gate も同じ決定を [gap] にする（反応することを先に確かめる）

    assert "DEC-001" in ledger(repo, "gaps").stdout

    seed_feature(repo, fu_refs=("DEC-001",), tc_refs=("DEC-001",))
    assert "[gap] DEC-001" not in ledger(repo, "plan-gate", "FUNC-100", "--check").stdout
    out = ledger(repo, "gaps").stdout
    assert "DEC-001" not in out
    assert "対応が無い決定はありません" in out


# ---------- 片側だけ・項目・対象の絞り込み ----------


def test_only_the_missing_side_is_named(repo: Path):
    seed_feature(repo, fu_refs=("DEC-001",))  # FU にはある。Test Case に無い

    gap = next(line for line in ledger(repo, "gaps").stdout.splitlines() if "DEC-001" in line)

    assert "Test Case（decision_refs）" in gap and "Functional Unit（source_decisions）" not in gap


def test_a_decision_split_into_items_is_reported_per_item(repo: Path):
    write_register(repo, "DEC-002")

    out = ledger(repo, "gaps").stdout

    assert "DEC-002(1)" in out and "DEC-002(2)" in out


def test_a_decision_before_the_selection_a_struck_one_and_another_feature_are_not_reported(repo: Path):
    write_register(repo, "DEC-001", "DEC-003", "DEC-004", "DEC-005")

    out = ledger(repo, "gaps").stdout

    assert "DEC-001" in out
    assert "DEC-003" not in out and "DEC-004" not in out and "DEC-005" not in out


def test_an_exempted_decision_is_not_reported(repo: Path):
    feature_path = repo / "ledger" / "features" / "FUNC-100.yaml"
    feature = yaml.safe_load(feature_path.read_text(encoding="utf-8"))
    feature["decision_exemptions"] = [{"id": "DEC-001", "reason": "対応不要", "approved_by": "STK-004", "approved_at": "2026-10-06"}]
    write_yaml(feature_path, feature)

    assert "DEC-001" not in ledger(repo, "gaps").stdout


def test_closed_features_are_not_listed(repo: Path):
    seed_feature(repo, status="closed")

    out = ledger(repo, "gaps").stdout

    assert "FUNC-100（" not in out
    assert "対応が無い決定はありません" in out


@pytest.mark.parametrize("status", ["planning", "executing", "human_review", "rework"])
def test_every_state_with_a_plan_is_listed(repo: Path, status: str):
    seed_feature(repo, status=status)

    assert f"FUNC-100（{status}）" in ledger(repo, "gaps").stdout


def test_a_feature_that_has_no_plan_yet_is_not_listed(repo: Path):
    seed_feature(repo, status="ready")

    out = ledger(repo, "gaps").stdout

    assert "FUNC-100（" not in out
    assert "対応が無い決定はありません" in out


def test_each_open_feature_is_listed_with_its_status(repo: Path):
    seed_feature(repo, "FUNC-200", status="executing", design="SCR-005")

    out = ledger(repo, "gaps").stdout

    assert "FUNC-100（planning）" in out and "FUNC-200（executing）" in out
    assert any("FU-200-01" in line for line in block(out, "FUNC-200"))


def test_features_are_listed_in_id_order(repo: Path):
    seed_feature(repo, "FUNC-300", status="executing")
    seed_feature(repo, "FUNC-200", status="planning")

    heads = [line.split("（")[0] for line in ledger(repo, "gaps").stdout.splitlines() if line.startswith("FUNC-")]

    assert heads == ["FUNC-100", "FUNC-200", "FUNC-300"]


def test_a_decision_related_only_to_closed_features_says_no_feature_is_related(repo: Path):
    seed_feature(repo, status="closed")

    out = ledger(repo, "gaps", "--decision", "DEC-001").stdout

    assert "関係する Feature はありません" in out


def test_a_decision_related_to_an_open_feature_that_is_covered_does_not_say_no_feature_is_related(repo: Path):
    seed_feature(repo, fu_refs=("DEC-001",), tc_refs=("DEC-001",))

    out = ledger(repo, "gaps", "--decision", "DEC-001").stdout

    assert "対応が無い決定はありません" in out
    assert "関係する Feature はありません" not in out


def test_the_decision_option_narrows_to_that_decision(repo: Path):
    write_register(repo, "DEC-001", "DEC-002")

    out = ledger(repo, "gaps", "--decision", "DEC-002").stdout

    assert "DEC-002(1)" in out and "DEC-001" not in out


def test_the_decision_option_accepts_an_item_id_only_by_its_decision(repo: Path):
    write_register(repo, "DEC-002")

    result = ledger(repo, "gaps", "--decision", "dec-002")

    assert result.returncode == 0
    assert "DEC-002(1)" in result.stdout  # 小文字でも受ける


def test_a_decision_that_is_not_in_the_register_is_an_error(repo: Path):
    result = ledger(repo, "gaps", "--decision", "DEC-999")

    assert result.returncode == 1
    assert "DEC-999" in result.stderr and "管理表にありません" in result.stderr


def test_a_struck_decision_says_it_is_withdrawn_instead_of_saying_there_is_no_gap(repo: Path):
    write_register(repo, "DEC-004")

    result = ledger(repo, "gaps", "--decision", "DEC-004")

    assert result.returncode == 0
    assert "撤回" in result.stdout


def test_a_decision_related_to_no_feature_is_said_so(repo: Path):
    write_register(repo, "DEC-001", "DEC-005")

    out = ledger(repo, "gaps", "--decision", "DEC-005").stdout

    assert "関係する Feature はありません" in out


# ---------- 管理表が読めないとき：「無い」と読まない ----------


def test_a_missing_register_stops_instead_of_saying_there_are_no_gaps(repo: Path):
    (decision_register_path(repo)).unlink()

    result = ledger(repo, "gaps")

    assert result.returncode == 1
    assert "意思決定管理表がありません" in result.stderr
    assert "対応が無い決定はありません" not in result.stdout


def test_a_broken_register_stops_too(repo: Path):
    (decision_register_path(repo)).write_text("# 管理表\n\n表が無い\n", encoding="utf-8")

    result = ledger(repo, "gaps")

    assert result.returncode == 1
    assert "対応が無い決定はありません" not in result.stdout
