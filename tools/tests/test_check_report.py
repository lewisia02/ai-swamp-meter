# ledger.py check-report（報告・計画を、取り込む前にSchemaで検査する読み取りのコマンド）の検査。
import json
import types
from pathlib import Path

import pytest
import yaml
from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test_check_report")

REPORT = {
    "task_id": "DEV-100-01", "status": "completed",
    "checklist_results": [{"checklist_id": "DEV-100-01-C01", "status": "satisfied",
                           "evidence": [{"type": "code_symbol", "path": "src/a.py", "symbol": "f"}]}],
    "problems": [], "findings": [], "skills_reported": ["task-execution"], "commands": [],
}


def run(tmp_path, data, kind, name="r.yaml"):
    path = tmp_path / name
    path.write_text(data if isinstance(data, str) else yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return ledger.cmd_check_report(types.SimpleNamespace(file=str(path), kind=kind))


def test_a_valid_report_passes(tmp_path, capsys):
    assert run(tmp_path, REPORT, "report") == 0
    assert "OK" in capsys.readouterr().out


def test_a_word_outside_the_fixed_vocabulary_is_reported(tmp_path, capsys):
    bad = {**REPORT, "problems": [{"type": "design_gap", "description": "x", "severity": "high"}]}
    assert run(tmp_path, bad, "report") == 1
    out = capsys.readouterr().out
    assert "NG" in out and "high" in out


def test_a_plan_is_checked_part_by_part(tmp_path, capsys):
    plan = {"feature_id": "FUNC-100", "test_cases": [{"id": "UT-001", "viewpoint": "形式"}]}
    assert run(tmp_path, plan, "plan") == 1
    assert "test_case UT-001" in capsys.readouterr().out


def test_unreadable_yaml_and_wrong_shapes_are_refused(tmp_path, capsys):
    assert run(tmp_path, "note: a: b\n", "report") == 1          # 引用符なしの「: 」
    assert "YAMLとして読めません" in capsys.readouterr().err
    assert run(tmp_path, "- a\n- b\n", "report") == 1            # 最上位がマッピングでない
    assert ledger.cmd_check_report(types.SimpleNamespace(file=str(tmp_path / "none.yaml"), kind="report")) == 1


def test_it_does_not_touch_the_ledger(tmp_path, monkeypatch):
    writes = []
    patch_ledger(monkeypatch, ledger, "save_yaml", lambda *a: writes.append(a))
    run(tmp_path, REPORT, "report")
    assert writes == []


def test_every_kind_points_to_an_existing_schema():
    for kind, schema in ledger.CHECK_REPORT_KINDS.items():
        if schema:
            assert (ROOT / "tools" / "schemas" / f"{schema}.schema.json").exists(), kind


# --- 定義書の下書き（/00-project-draft が置く JSON） -------------------------------------------------

DRAFT = {
    "version": 1,
    "fields": {
        "pjName": {"value": "点検の記録", "basis": "背景情報「何をしたいか」"},
        "kindMain": {"value": "新規開発", "basis": "背景情報「今はどうしているか」：紙で、システムが無い"},
        "targets": {"value": ["web", "db"], "basis": "背景情報「使われる場面」：管理者が画面で見る"},
    },
    "stakeholders": [{"name": "現場の点検員", "kind": "利用者", "role": "点検の結果を入れる", "basis": "背景情報「使う人・使うもの」"}],
    "notes": [{"section": "1.5", "text": "過去の紙の点検表を取り込むか"}],
}


def draft_with(**change) -> dict:
    d: dict = json.loads(json.dumps(DRAFT))          # 深い写し（元の DRAFT を変えない）
    for path, value in change.items():
        obj, *keys = path.split("__")
        if not keys:
            d[obj] = value
            continue
        target = d[obj]
        for k in keys[:-1]:
            target = target[int(k)] if isinstance(target, list) else target[k]
        target[keys[-1]] = value
    return d


def test_a_valid_draft_passes_and_says_the_form_checks_the_content(tmp_path, capsys):
    """下書きは JSON で置く（YAML の読み込みで読める）。内容の検査は、取り込みでなくフォームが行う。"""
    assert run(tmp_path, json.dumps(DRAFT, ensure_ascii=False), "definition-draft", "d.json") == 0
    assert "フォームが読み込むとき" in capsys.readouterr().out


@pytest.mark.parametrize("bad, word", [
    (draft_with(stakeholders__0__kind="意思決定者"), "意思決定者"),          # 意思決定者は人が決める
    (draft_with(fields__mainBranch={"value": "main", "basis": "x"}), "mainBranch"),  # 1.12 は書けない
    (draft_with(fields__components={"value": "api", "basis": "x"}), "components"),  # 1.7 のコンポーネントは書けない
    (draft_with(fields__pjName={"value": "点検"}), "basis"),                 # 根拠の無い案
    (draft_with(fields__pjName={"value": "  ", "basis": "x"}), "pjName"),    # 空の案
    (draft_with(fields__targets={"value": ["website"], "basis": "x"}), "website"),  # 開発対象の値でない
    (draft_with(fields__targets={"value": [], "basis": "x"}), "targets"),
    (draft_with(fields__kindMain={"value": "新規", "basis": "x"}), "新規"),
    (draft_with(notes__0__section="1.11"), "1.11"),                         # 1.11 はフォームが作る
    (draft_with(version=2), "version"),
], ids=["decision-maker", "foundation", "components", "no-basis", "blank", "target", "no-target", "kind", "note-1.11",
        "version"])
def test_a_draft_outside_what_the_draft_may_write_is_refused(tmp_path, capsys, bad, word):
    assert run(tmp_path, bad, "definition-draft") == 1
    assert word in capsys.readouterr().out
