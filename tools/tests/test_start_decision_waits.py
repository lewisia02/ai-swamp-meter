# 機能一覧の決定待ちの線（decision_wait）の先の未決事項が決まっていないとき、ledger.py start が着手を止める（FB-21(c)）。
# 実物で確かめる前提の確かめも、未決事項（TBD-*）に登録して決定待ちの線で指す。必須（required）の線だけを止め、
# --reason で越えられる（依存先の Feature が閉じていないときと同じ）。
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

CATALOG = {"design_elements": [{"id": "TBL-001", "title": "表A", "scope": "in_scope"},
                               {"id": "TBL-002", "title": "表B", "scope": "in_scope"}],
           "features": [{"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1, "order_reason": "最初",
                         "source_requirements": ["REQ-001"], "implements": ["TBL-001"], "uses": []},
                        {"feature_id": "FUNC-102", "title": "別の機能", "scope": "in_scope", "order": 2, "order_reason": "次",
                         "source_requirements": ["REQ-001"], "implements": ["TBL-002"], "uses": []}]}

REGISTER = """\
# 管理表

## 意思決定

| ID | 決定内容 | 理由 | 検討した他の案 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 | 状態 | 置き換え先／元 |
|---|---|---|---|---|---|---|---|---|---|---|
| DEC-001 | 決めたこと | 理由 | — | 2026-12-01 | STK-001 | 担当判断 | 不要 |  | 有効 |  |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 記録の形を実物で確かめる | STK-001 | コーディング工程 | Open |  |
| TBD-002 | 済んだ確かめ | STK-001 | コーディング工程 | Closed（2026-12-01） |  |
"""


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    assert run(tmp_path, "init").returncode == 0
    (tmp_path / "catalog.yaml").write_text(yaml.safe_dump(CATALOG, allow_unicode=True), encoding="utf-8")
    assert run(tmp_path, "import-catalog", str(tmp_path / "catalog.yaml"), "--by", "STK-001").returncode == 0
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace")


def write_register(root: Path, text: str = REGISTER) -> None:
    d = root / "docs" / "01_Management" / "01_ScheduleProgress"
    d.mkdir(parents=True, exist_ok=True)
    (d / "未決事項・意思決定管理表.md").write_text(textwrap.dedent(text), encoding="utf-8")


def write_links(root: Path, *links: tuple[str, str, str, str], version: int | None = None) -> None:
    """承認した線の写し（import-catalog --by --links が書くもの）を置く。links は (from, to, kind, strength)。"""
    catalog = yaml.safe_load((root / "ledger" / "catalog.yaml").read_text(encoding="utf-8"))
    (root / "ledger" / "catalog_links.yaml").write_text(yaml.safe_dump({
        "catalog_version": catalog["catalog_version"] if version is None else version, "source": "links.yaml",
        "links": [{"from": f, "to": t, "kind": k, "strength": s} for f, t, k, s in links]}, allow_unicode=True), encoding="utf-8")


def feature(root: Path, fid: str = "FUNC-101") -> dict | None:
    path = root / "ledger" / "features" / f"{fid}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None


# ---------- 止まる ----------

def test_start_stops_when_a_required_decision_wait_points_to_an_open_tbd(repo):
    write_register(repo)
    write_links(repo, ("TBL-001", "TBD-001", "decision_wait", "required"))
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 1
    assert "TBD-001（状態：Open）" in result.stderr
    assert "--reason" in result.stderr
    assert feature(repo) is None


def test_start_stops_when_the_tbd_is_not_in_the_register(repo):
    write_register(repo)
    write_links(repo, ("TBL-001", "TBD-009", "decision_wait", "required"))
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 1
    assert "TBD-009（管理表に無い）" in result.stderr


def test_start_stops_when_the_register_is_missing(repo):
    # 管理表が無い：決まったと確かめられないので、無いと読まずに止める
    write_links(repo, ("TBL-001", "TBD-002", "decision_wait", "required"))
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 1
    assert "TBD-002（管理表に無い）" in result.stderr


def test_start_stops_for_a_wait_from_an_extended_element(repo):
    catalog = yaml.safe_load((repo / "ledger" / "catalog.yaml").read_text(encoding="utf-8"))
    catalog["features"][0]["extends"] = ["TBL-002"]
    (repo / "ledger" / "catalog.yaml").write_text(yaml.safe_dump(catalog, allow_unicode=True), encoding="utf-8")
    write_register(repo)
    write_links(repo, ("TBL-002", "TBD-001", "decision_wait", "required"))
    assert run(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 1


# ---------- --reason で越える ----------

def test_start_with_a_reason_records_the_open_decisions(repo):
    write_register(repo)
    write_links(repo, ("TBL-001", "TBD-001", "decision_wait", "required"))
    result = run(repo, "start", "FUNC-101", "--by", "STK-001", "--reason", "崩れたら直す前提で進める")
    assert result.returncode == 0, result.stderr
    assert "未決事項・決定が決まる前に着手：TBD-001" in result.stdout
    selection = feature(repo)["selection"]
    assert selection["unmet_decisions"] == ["TBD-001"]
    assert selection["reason"] == "崩れたら直す前提で進める"
    assert "unmet_dependencies" not in selection


# ---------- 止めない ----------

@pytest.mark.parametrize("link", [
    ("TBL-001", "TBD-002", "decision_wait", "required"),      # 閉じた未決事項
    ("TBL-001", "DEC-001", "decision_wait", "required"),      # 決定
    ("TBL-001", "TBD-001", "decision_wait", "replaceable"),   # 仮の値で進められる線
    ("TBL-002", "TBD-001", "decision_wait", "required"),      # ほかの Feature の要素からの線
])
def test_start_proceeds_when_no_required_wait_of_this_feature_is_open(repo, link):
    write_register(repo)
    write_links(repo, link)
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 0, result.stderr
    assert "unmet_decisions" not in feature(repo)["selection"]


def test_start_ignores_links_copied_for_another_catalog_version(repo):
    write_register(repo)
    write_links(repo, ("TBL-001", "TBD-001", "decision_wait", "required"), version=99)
    assert run(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0


def test_start_without_a_links_copy_does_not_read_the_register(repo):
    # --links なしで取り込んだ案件：線が無いので今までどおり（管理表が無くても止めない）
    assert run(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0


def test_the_feature_schema_rejects_a_non_decision_in_unmet_decisions():
    from conftest import load_ledger

    mod = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py", "ledger_under_test_start_waits")
    base = {"feature_id": "FUNC-101", "title": "t", "status": "ready", "plan_version": 0, "source_requirements": ["REQ-001"],
            "functional_units": [], "scope": "in_scope",
            "selection": {"selected_by": "STK-001", "selected_at": "2026-12-09T00:00:00", "reason": "r"}}
    ok = {**base, "selection": {**base["selection"], "unmet_decisions": ["TBD-001", "DEC-001"]}}
    bad = {**base, "selection": {**base["selection"], "unmet_decisions": ["BD-10"]}}
    assert mod.validate_against_schema(ok, "feature", "f") == []
    assert mod.validate_against_schema(bad, "feature", "f") != []
