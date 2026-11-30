# 1ページの「判断してほしいこと」（`ledger.py brief <FEATURE>`。1' の 4-2）のテスト。
#
# 読み取りだけのコマンド：台帳を変えず、runs/reports/brief-<FEATURE>.md を作る。中身は4つの節：
# 何の承認か・前回承認した版からの差分（4-1 の表示と同じ処理）・承認の前提（plan-gate --check と同じ検査）・選択肢と承認のコマンド。
# 承認の前提を、brief と plan-gate が別々に持つと食い違うので、同じ検査の結果が両方に出ることを確かめる。
import argparse
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, decision_register_path, load_ledger, patch_ledger, write_empty_decision_register

REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 要確認を付けたら結果を未選択に戻す | 細部 | 2026-10-01 | メインセッション | 担当判断（細部） | 要（細部の確認。事後にユーザーへ報告） | REQ-001、SCR-005 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
"""
BRIEF = Path("runs/reports/brief-FUNC-100.md")


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def feature_path(root: Path) -> Path:
    return root / "ledger" / "features" / "FUNC-100.yaml"


def seed(root: Path, status: str = "planning", checked: bool = True, refs: bool = False) -> None:
    feature = {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"], "design_elements": ["SCR-005"],
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
        "adversary": {"checked_version": 1} if checked else {},
    }
    write_yaml(feature_path(root), feature)
    fu = {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "テスト", "source_requirements": ["REQ-001"]}
    tc = {"id": "UT-901", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable",
          "condition": "要確認を付ける", "expected_result": "結果が未選択になる"}
    if refs:
        fu["source_decisions"] = ["DEC-001"]
        tc["decision_refs"] = ["DEC-001"]
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", fu)
    write_yaml(root / "ledger" / "test_cases" / "UT-901.yaml", tc)
    for task_id in ("TST-100-01", "DEV-100-01"):
        write_yaml(root / "ledger" / "tasks" / f"{task_id}.yaml", {
            "id": task_id, "feature_id": "FUNC-100", "title": "Task", "objective": "テスト", "status": "ready",
            "execution_mode": "headless", "functional_units": ["FU-100-01"],
            "checklist": [{"id": f"{task_id}-C01", "required": True, "verified_by": ["review"]}]})


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
    ledger(tmp_path, "init")
    seed(tmp_path)
    return tmp_path


def sections(text: str) -> dict[str, list[str]]:
    """「## N. 見出し」ごとの行（見出しの番号を除いた見出し→行）。"""
    found: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].split(". ", 1)[1]
            found[current] = []
        elif current is not None:
            found[current].append(line)
    return found


def ledger_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted((root / "ledger").rglob("*")) if p.is_file()}


def make(root: Path) -> str:
    result = ledger(root, "brief", "FUNC-100")
    assert result.returncode == 0, result.stderr
    return (root / BRIEF).read_text(encoding="utf-8")


# ---------- 読み取りだけ・対象 ----------


def test_brief_writes_the_file_and_changes_nothing_in_the_ledger(repo: Path):
    before = ledger_bytes(repo)

    result = ledger(repo, "brief", "FUNC-100")

    assert result.returncode == 0, result.stderr
    assert (repo / BRIEF).is_file()
    assert str(BRIEF).replace("\\", "/") in result.stdout.replace("\\", "/")
    assert ledger_bytes(repo) == before  # 台帳は1バイトも変わらない
    assert not (repo / "docs" / "06_Testing").exists()  # 仕様書も作らない


def test_brief_prints_the_body_so_it_can_be_shown(repo: Path):
    result = ledger(repo, "brief", "FUNC-100")

    assert "# 判断してほしいこと　FUNC-100　テスト機能" in result.stdout


@pytest.mark.parametrize("status", ["executing", "rework", "closed"])
def test_brief_without_a_kind_is_only_for_a_feature_in_planning_or_awaiting_approval(repo: Path, status: str):
    seed(repo, status=status)

    result = ledger(repo, "brief", "FUNC-100")

    assert result.returncode == 1
    assert "計画中（planning）" in result.stderr
    assert not (repo / BRIEF).exists()


def test_brief_for_an_unknown_feature_fails(repo: Path):
    result = ledger(repo, "brief", "FUNC-999")

    assert result.returncode == 1
    assert "FUNC-999" in result.stderr and "Ledgerに存在しません" in result.stderr


# ---------- 4つの節 ----------


def test_brief_has_the_sections_in_order(repo: Path):
    body = make(repo)

    assert list(sections(body)) == ["何の承認か", "前回承認した版からの差分", "承認の前提", "判断軸", "軸が割れる点", "選択肢と承認のコマンド"]


def test_the_first_section_says_what_is_being_approved(repo: Path):
    first = "\n".join(sections(make(repo))["何の承認か"])

    assert "FUNC-100" in first and "計画版 1" in first
    assert "単体テスト仕様書" in first
    assert "これまでの承認：0回" in first


def test_the_diff_section_is_the_same_as_the_spec_section(repo: Path):
    ledger(repo, "unit-spec", "FUNC-100")
    spec = (repo / "docs" / "06_Testing" / "01_Unit" / "単体テスト仕様書_FUNC-100.md").read_text(encoding="utf-8")
    spec_lines = spec.split("### 5.1 前回承認した版からの差分\n", 1)[1].split("\n## ", 1)[0].strip().splitlines()

    brief_lines = [line for line in sections(make(repo))["前回承認した版からの差分"] if line.strip()]

    assert brief_lines == [line for line in spec_lines if line.strip()]
    assert any("初回の承認" in line for line in brief_lines)


def test_a_rejection_is_not_counted_as_an_approval(repo: Path):
    ledger(repo, "unit-spec", "FUNC-100")
    assert ledger(repo, "plan-gate", "FUNC-100", "--reject", "--by", "STK-004").returncode == 0

    first = "\n".join(sections(make(repo))["何の承認か"])

    assert "これまでの承認：0回" in first


def test_a_render_failure_is_reported_without_writing_the_file(monkeypatch, tmp_path, capsys):
    # 差分の計算は、要素が辞書でないと ValueError で止める。brief は例外を出さず、メッセージを出して終了コード1にし、ファイルも作らない
    mod = load_ledger(Path(__file__).resolve().parents[2] / "tools" / "ledger.py", "ledger_brief_under_test")
    patch_ledger(monkeypatch, mod, "load_entity", lambda kind, entity_id: {"status": "planning"})
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)

    def fail(feature_id, feature):
        raise ValueError("要素 X が辞書ではありません")

    patch_ledger(monkeypatch, mod, "_render_brief", fail)

    assert mod.cmd_brief(argparse.Namespace(feature_id="FUNC-100")) == 1

    assert "要素 X が辞書ではありません" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


def test_the_diff_section_lists_what_changed_since_the_last_approval(repo: Path):
    ledger(repo, "unit-spec", "FUNC-100")
    assert ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004").returncode == 0
    tc = read_yaml(repo / "ledger" / "test_cases" / "UT-901.yaml")
    write_yaml(repo / "ledger" / "test_cases" / "UT-901.yaml", {**tc, "condition": "変えた条件"})
    feature = read_yaml(feature_path(repo))
    write_yaml(feature_path(repo), {**feature, "status": "planning", "plan_version": 2, "adversary": {"checked_version": 2}})

    rows = [line for line in sections(make(repo))["前回承認した版からの差分"] if line.startswith("| ") and "---" not in line]

    assert rows == ["| 区分 | 要素 | 変わった項目 |", "| 変わった | UT-901 | condition |"]
    assert "これまでの承認：1回" in "\n".join(sections(make(repo))["何の承認か"])


# ---------- 承認の前提は plan-gate --check と同じ ----------


def check_problems(root: Path) -> list[str]:
    out = ledger(root, "plan-gate", "FUNC-100", "--check").stdout
    return [line[len("  - "):] for line in out.splitlines() if line.startswith("  - ")]


def test_the_premises_are_exactly_the_plan_gate_check_problems(repo: Path):
    seed(repo, checked=False)  # 敵対検証が無い・仕様書が未生成
    expected = check_problems(repo)
    assert len(expected) == 2  # 仕様書が最新でない・敵対検証が無い。反応する入力であることを先に確かめる

    premises = "\n".join(sections(make(repo))["承認の前提"])

    for problem in expected:
        assert problem in premises
    assert "満たしています" not in premises


def test_a_missing_test_task_is_a_premise_in_both_plan_gate_and_brief(repo: Path):
    ledger(repo, "unit-spec", "FUNC-100")
    (repo / "ledger" / "tasks" / "TST-100-01.yaml").unlink()
    expected = [p for p in check_problems(repo) if "Test Taskがありません" in p]
    assert len(expected) == 1  # plan-gate --check が止める（反応する入力であることを先に確かめる）

    premises = "\n".join(sections(make(repo))["承認の前提"])

    assert expected[0] in premises
    assert ledger(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004").returncode == 1  # 承認も同じ検査で止まる


def test_the_premises_say_so_when_all_are_met(repo: Path):
    ledger(repo, "unit-spec", "FUNC-100")
    assert check_problems(repo) == []

    premises = "\n".join(sections(make(repo))["承認の前提"])

    assert "満たしています" in premises


def test_an_unconfirmed_decision_is_listed_and_its_confirmation_goes_into_the_command(repo: Path):
    register = decision_register_path(repo)
    register.write_text(REGISTER, encoding="utf-8", newline="\n")
    seed(repo, refs=True)
    ledger(repo, "unit-spec", "FUNC-100")
    expected = check_problems(repo)
    assert any("DEC-001" in p for p in expected)

    body = make(repo)

    assert any("DEC-001" in line and "要確認を付けたら結果を未選択に戻す" in line for line in sections(body)["承認の前提"])
    commands = [line for line in sections(body)["選択肢と承認のコマンド"] if "--approve" in line]
    assert len(commands) == 1 and "--confirm-decision DEC-001" in commands[0]
    assert any("確認待ちの決定（DEC-001）" in line for line in sections(body)["選択肢と承認のコマンド"])


def test_long_decision_bodies_are_shortened_but_the_instruction_line_is_not(repo: Path):
    long_body = "要確認を付けたら結果を未選択に戻す。" + "詳細な説明が続く。" * 40
    register = decision_register_path(repo)
    register.write_text(REGISTER.replace("要確認を付けたら結果を未選択に戻す", long_body), encoding="utf-8", newline="\n")
    seed(repo, refs=True)
    ledger(repo, "unit-spec", "FUNC-100")
    check = ledger(repo, "plan-gate", "FUNC-100", "--check").stdout
    assert long_body in check  # plan-gate --check には全文がある（反応する入力であることを先に確かめる）

    premises = "\n".join(sections(make(repo))["承認の前提"])

    assert long_body not in premises
    assert "DEC-001" in premises and "全文は `plan-gate --check`" in premises
    assert "--confirm-decision DEC-001" in premises  # 1行目（何をすればよいか）は縮めない
    assert max(len(line) for line in premises.splitlines()) < 300


# ---------- 選択肢 ----------


def test_the_options_have_approve_reject_and_fix(repo: Path):
    ledger(repo, "unit-spec", "FUNC-100")

    options = [line for line in sections(make(repo))["選択肢と承認のコマンド"] if line.strip()]
    text = "\n".join(options)

    approve = [line for line in options if "plan-gate FUNC-100 --approve" in line]
    reject = [line for line in options if "plan-gate FUNC-100 --reject" in line]
    assert len(approve) == 1 and "--by" in approve[0] and "--confirm-decision" not in approve[0]
    assert len(reject) == 1 and "--by" in reject[0]
    assert "import-plan" in text  # 計画を直す
    assert "人が明言した場合に限" in text  # AI が承認しない


def test_the_options_say_to_fix_first_when_the_premises_are_not_met(repo: Path):
    seed(repo, checked=False)

    options = "\n".join(sections(make(repo))["選択肢と承認のコマンド"])

    assert "前提が満たされていない" in options
    assert "plan-gate FUNC-100 --approve" in options  # 前提が満たされたあとに使うコマンドとして示す


# ---------- 結合テスト計画 ----------


def test_brief_works_for_an_integration_plan(repo: Path):
    write_yaml(repo / "ledger" / "features" / "INT-001.yaml", {
        "feature_id": "INT-001", "title": "結合", "status": "planning", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-INT-001-01"], "design_elements": [],
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
    })
    write_yaml(repo / "ledger" / "functional_units" / "FU-INT-001-01.yaml", {
        "id": "FU-INT-001-01", "feature_id": "INT-001", "name": "つなぎ目", "objective": "テスト", "source_requirements": ["REQ-001"]})

    result = ledger(repo, "brief", "INT-001")

    assert result.returncode == 0, result.stderr
    body = (repo / "runs" / "reports" / "brief-INT-001.md").read_text(encoding="utf-8")
    assert "結合テスト仕様書" in "\n".join(sections(body)["何の承認か"])
    assert "plan-gate INT-001 --approve" in body


def test_the_plan_brief_shows_the_fact_check_of_each_adversary_finding(repo: Path):
    from conftest import seed_fact_check

    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", {
        "id": "RVF-001", "feature_id": "FUNC-100", "review_point": "plan_adversary", "type": "passing_mutant", "severity": "major",
        "status": "rejected", "description": "UT-901 を通る誤った実装", "counterexample": "結果を消さない実装", "targets": ["UT-901"],
        "reject_check": "pending", "triage": {"action": "reject", "reason": "手順4"}})
    assert "- RVF-001（major・reject・reject_check pending）：事実確認の記録が無いまま仕分けた" in make(repo)
    fck = seed_fact_check(repo, "RVF-001", "holds")
    triage = read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")
    triage["triage"]["fact_check"] = fck
    write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", triage)
    body = make(repo)
    assert "指摘の事実確認" in body
    assert f"- RVF-001（major・reject・reject_check pending）：反例は成り立つ（{fck}）" in body   # 仕分けと判定が逆向き
