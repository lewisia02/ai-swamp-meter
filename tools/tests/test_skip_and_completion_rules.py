# Checklistを作業の正とするための検査の回帰テスト。
#
#   1. スキップ（not_applicable・Task中止）の理由は、技術的な理由だけを認める
#      （時間・工数・難しさ・後回しを拒否。新しくnot_applicableにするなら理由の種類も必須）
#   2. 必須Checklist項目にvalidなEvidenceが無い（Evidenceなし・staleのみ）Featureは、
#      レビューの登録（approved）と承認を通さない
#   3. 実装後の振り返りが無い、または【要記入】が残っているFeatureは、承認を通さない
#   4. 大きすぎるTaskは、計画の取り込み時に警告する
#
# 「何も起きない」が正常な検査は、反応する入力で反応することを先に確かめる
# （各テストの前半が拒否されることの確認、後半が通ることの確認）。
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
RETRO = "docs/05_Development/03_Notes/実装後の振り返り_FUNC-100.md"


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools, write_empty_decision_register

    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
    ledger(tmp_path, "init")
    return tmp_path


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
    )


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def snippet(root: Path, expr: str) -> object:
    script = textwrap.dedent(f"""
        import json, sys
        sys.path.insert(0, {str(root / 'tools')!r})
        sys.path.append({str(Path(__file__).resolve().parent)!r})
        import ledger
        from conftest import add_package_names
        add_package_names(ledger)
        print(json.dumps({expr}))  # ASCIIで出す（main()を通らないため、端末の文字コード（cp932等）に左右されないように）
    """)
    result = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True,
                            encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _feature(status: str) -> dict:
    return {"feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 1,
            "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"]}


def _task(items: list[dict], status: str = "completed", task_id: str = "DEV-100-01") -> dict:
    return {"id": task_id, "feature_id": "FUNC-100", "title": "テストTask", "objective": "テスト",
            "status": status, "execution_mode": "headless", "checklist": items}


def _item(item_id: str = "DEV-100-01-C01", required: bool = True) -> dict:
    return {"id": item_id, "required": required, "verified_by": ["review"]}


def _evidence(evd_id: str, validity: str, item_id: str = "DEV-100-01-C01") -> dict:
    return {"evidence_id": evd_id, "claim": item_id, "subject_revision": "abc1234", "method": "manual_review",
            "result": "passed", "artifact_refs": ["src/x.py"], "validity": validity,
            "related_checklist_id": item_id}


# --- 1. スキップの理由 -------------------------------------------------------------------------

def _na(reason: str, reason_type: str | None = None, tc_id: str = "UT-900") -> dict:
    tc = {"id": tc_id, "applicability": "not_applicable", "applicability_reason": reason}
    if reason_type:
        tc["applicability_reason_type"] = reason_type
    return tc


@pytest.mark.parametrize("reason", ["時間の都合でテストしない", "実装が難しいので後回し", "あとで対応する"])
def test_banned_phrases_are_rejected(repo, reason):
    errors = snippet(repo, f"ledger._not_applicable_test_case_errors({_na(reason, 'technically_infeasible')!r})")
    assert errors, reason
    assert "スキップの理由にできません" in errors[0]


def test_technical_reason_with_type_is_accepted(repo):
    tc = _na("ボタンが未実装の時点でも、表示されないという結果は成立するため（実装の有無によらない）",
             "holds_without_implementation")
    assert snippet(repo, f"ledger._not_applicable_test_case_errors({tc!r})") == []


def test_new_not_applicable_requires_reason_type(repo):
    errors = snippet(repo, f"ledger._not_applicable_test_case_errors({_na('技術的な理由がある')!r})")
    assert any("applicability_reason_type が必要" in e for e in errors)


def test_already_not_applicable_record_keeps_working_without_type(repo):
    write_yaml(repo / "ledger" / "test_cases" / "UT-900.yaml", _na("旧い記録の理由（技術的）"))
    assert snippet(repo, f"ledger._not_applicable_test_case_errors({_na('旧い記録の理由（技術的）')!r})") == []


def test_reason_types_require_their_evidence(repo):
    covered = snippet(repo, f"ledger._not_applicable_test_case_errors({_na('別で確認済み', 'covered_elsewhere')!r})")
    assert any("IDを書いてください" in e for e in covered)
    covered_ok = snippet(repo, f"ledger._not_applicable_test_case_errors({_na('UT-100で確認済み', 'covered_elsewhere')!r})")
    assert covered_ok == []
    removed = snippet(repo, f"ledger._not_applicable_test_case_errors({_na('対象外になった', 'removed_by_decision')!r})")
    assert any("DEC-*" in e for e in removed)
    removed_ok = snippet(repo, f"ledger._not_applicable_test_case_errors({_na('DEC-123で対象外', 'removed_by_decision')!r})")
    assert removed_ok == []


@pytest.mark.parametrize("reason", ["UT-1427で確認済み", "IT-1001・ST-1002で確認済み", "確認はUT-12345"])
def test_covered_elsewhere_accepts_test_case_ids_of_four_or_more_digits(repo, reason):
    # Test Caseの番号は3桁を超えて増える（UT-1424以降）。4桁以上のIDだけを書いた理由も受け付ける
    assert snippet(repo, f"ledger._not_applicable_test_case_errors({_na(reason, 'covered_elsewhere')!r})") == []


@pytest.mark.parametrize("reason", ["UT-12で確認済み", "XUT-1427で確認済み"])
def test_covered_elsewhere_rejects_malformed_test_case_ids(repo, reason):
    errors = snippet(repo, f"ledger._not_applicable_test_case_errors({_na(reason, 'covered_elsewhere')!r})")
    assert any("IDを書いてください" in e for e in errors), reason


def test_cancel_rejects_banned_reason_and_accepts_technical_one(repo):
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task([_item()], status="ready"))
    bad = ledger(repo, "cancel", "DEV-100-01", "--by", "STK-004", "--reason", "難しいので後回しにする")
    assert bad.returncode == 1 and "スキップの理由にできません" in bad.stderr
    ok = ledger(repo, "cancel", "DEV-100-01", "--by", "STK-004", "--reason", "DEC-100で機能がスコープ外になったため")
    assert ok.returncode == 0, ok.stderr


# --- 4. Taskの大きさ ---------------------------------------------------------------------------

def test_oversized_task_is_warned(repo):
    big = _task([_item(f"DEV-100-01-C{i:02d}") for i in range(1, 14)])
    big["allowed_scope"] = [f"src/f{i}.py" for i in range(9)]
    small = _task([_item()], task_id="DEV-100-02")
    warnings = snippet(repo, f"ledger._oversized_task_warnings({[big, small]!r})")
    assert len(warnings) == 1 and warnings[0].startswith("DEV-100-01") and "13件" in warnings[0] and "9件" in warnings[0]


# --- 2. Evidenceの欠落 -------------------------------------------------------------------------

def _approve(repo: Path) -> subprocess.CompletedProcess:
    return ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")


def test_human_gate_blocks_required_item_without_any_evidence(repo):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("human_review"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task([_item(), _item("DEV-100-01-C02")]))
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "valid"))
    result = _approve(repo)
    assert result.returncode == 1
    assert "DEV-100-01-C02（Evidenceなし）" in result.stderr
    assert "DEV-100-01-C01" not in result.stderr


def test_optional_item_without_evidence_does_not_block(repo):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("human_review"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task([_item(), _item("DEV-100-01-C02", required=False)]))
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "valid"))
    (repo / RETRO).parent.mkdir(parents=True, exist_ok=True)
    (repo / RETRO).write_text("記入済み\n", encoding="utf-8")
    assert _approve(repo).returncode == 0


def test_import_review_approved_is_refused_while_evidence_is_missing(repo):
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("executing"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task([_item()]))
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "stale"))
    report = {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "findings": [],
              "overall_judgment": "approved"}
    write_yaml(repo / "runs" / "review.yaml", report)
    refused = ledger(repo, "import-review", "runs/review.yaml")
    assert refused.returncode == 1
    assert "DEV-100-01-C01（staleのみ: EVD-001）" in refused.stderr
    write_yaml(repo / "ledger" / "evidence" / "EVD-002.yaml", _evidence("EVD-002", "valid"))
    accepted = ledger(repo, "import-review", "runs/review.yaml")
    assert accepted.returncode == 0, accepted.stderr


# --- 3. 実装後の振り返り -----------------------------------------------------------------------

def _ready_to_approve(repo: Path) -> None:
    write_yaml(repo / "ledger" / "features" / "FUNC-100.yaml", _feature("human_review"))
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", _task([_item()]))
    write_yaml(repo / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "valid"))


def test_human_gate_requires_a_filled_retrospective(repo):
    _ready_to_approve(repo)
    missing = _approve(repo)
    assert missing.returncode == 1 and "実装後の振り返りがありません" in missing.stderr

    created = ledger(repo, "retro", "FUNC-100")
    assert created.returncode == 0, created.stderr
    text = (repo / RETRO).read_text(encoding="utf-8")
    assert "【要記入】" in text and "## 1. 完了の確認（自動）" in text and "スクリプト化可能" in text
    unfilled = _approve(repo)
    assert unfilled.returncode == 1 and "未記入（【要記入】）" in unfilled.stderr

    (repo / RETRO).write_text(text.replace("【要記入】", "記入済み"), encoding="utf-8")
    assert _approve(repo).returncode == 0


def test_retro_does_not_overwrite_a_written_retrospective(repo):
    _ready_to_approve(repo)
    assert ledger(repo, "retro", "FUNC-100").returncode == 0
    (repo / RETRO).write_text("人が書いた内容", encoding="utf-8")
    again = ledger(repo, "retro", "FUNC-100")
    assert again.returncode == 1 and "--force" in again.stderr
    assert (repo / RETRO).read_text(encoding="utf-8") == "人が書いた内容"
