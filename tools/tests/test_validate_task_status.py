# validate が、Task の状態を確かめてから検証することの回帰テスト。
#
# 背景：validate は Task の状態を確かめず、Evidence・Test Case の結果を保存した後で状態の遷移が拒否され、
# Traceback で止まって台帳が中途半端に残っていた（ready・blocked・running）。completed では Evidence が
# 新しい番号で重ねて登録された。受け付けるのは、run の後（verification）と、不合格の後の再検証（failed）だけ。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    ledger(tmp_path, "init")
    return tmp_path


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
    )


def task_path(root: Path) -> Path:
    return root / "ledger" / "tasks" / "DEV-100-01.yaml"


def seed(root: Path, status: str) -> Path:
    task_path(root).write_text(yaml.safe_dump({
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": status,
        "execution_mode": "headless", "checklist": [{"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]}],
    }, allow_unicode=True), encoding="utf-8")
    report = root / "report.yaml"
    report.write_text(yaml.safe_dump({"task_id": "DEV-100-01"}), encoding="utf-8")   # 形の合わない報告（検証に進めば不合格）
    return report


@pytest.mark.parametrize("status, hint", [
    ("ready", "先に run"),
    ("blocked", "依存するTask"),
    ("running", "recover"),
    ("completed", "重ねて登録"),
    ("cancelled", "中止したTask"),
])
def test_validate_refuses_a_task_that_is_not_waiting_for_verification(repo, status, hint):
    report = seed(repo, status)

    result = ledger(repo, "validate", "DEV-100-01", str(report))

    assert result.returncode == 1
    assert f"status={status} のため検証しません" in result.stderr and hint in result.stderr
    assert "Traceback" not in result.stderr
    assert yaml.safe_load(task_path(repo).read_text(encoding="utf-8"))["status"] == status
    assert list((repo / "ledger" / "evidence").glob("*.yaml")) == []


@pytest.mark.parametrize("status", ["verification", "failed"])
def test_validate_goes_on_for_a_task_waiting_for_verification(repo, status):
    report = seed(repo, status)

    result = ledger(repo, "validate", "DEV-100-01", str(report))

    # 検証に進み、報告の形の誤りで不合格になる（状態の確認では止めない）
    assert "のため検証しません" not in result.stderr
    assert "完了報告のSchema検証エラー" in result.stderr
    assert yaml.safe_load(task_path(repo).read_text(encoding="utf-8"))["status"] == "failed"
