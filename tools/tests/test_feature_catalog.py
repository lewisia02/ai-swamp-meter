# ledger.py の機能一覧（import-catalog・board・start）の回帰テスト。
#
# 機能一覧は、設計要素ごとに実装を担うFeatureを1つに決め、推奨の着手順を持つ。
# 担当の抜け・重複、依存と逆の推奨順、依存の循環、対象外の要素の利用を取り込み時に拒否し、
# 一覧から着手を記録した（start）Featureだけを計画できる（import-plan）ことを確かめる。
#
# REPO_ROOT はledger.py内で`__file__`から固定されるため、tools/一式を一時ディレクトリへ複写し、
# 独立したLedgerで検証する（実データを汚さない）。
import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]

# FUNC-101がTBL-001を作り、FUNC-102がそれを使う。FUNC-103は対象外。
BASE_CATALOG = {
    "design_elements": [
        {"id": "TBL-001", "title": "表A", "scope": "in_scope"},
        {"id": "API-001", "title": "API A", "scope": "in_scope"},
        {"id": "API-002", "title": "API B", "scope": "in_scope"},
        {"id": "API-003", "title": "API C", "scope": "deferred", "deferred_reason": "DEC-001"},
    ],
    "features": [
        {"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1,
         "order_reason": "全層を最初に通す", "source_requirements": ["REQ-001"],
         "implements": ["TBL-001", "API-001"], "uses": []},
        {"feature_id": "FUNC-102", "title": "使う機能", "scope": "in_scope", "order": 2,
         "order_reason": "FUNC-101のデータを使う", "source_requirements": ["REQ-002"],
         "implements": ["API-002"], "uses": ["TBL-001"]},
        {"feature_id": "FUNC-103", "title": "次期の機能", "scope": "deferred",
         "deferred_reason": "DEC-001", "implements": ["API-003"], "uses": []},
    ],
}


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


def write_catalog(root: Path, catalog: dict) -> str:
    path = root / "catalog.yaml"
    path.write_text(yaml.safe_dump(catalog, allow_unicode=True), encoding="utf-8")
    return str(path)


def import_catalog(root: Path, catalog: dict, *extra: str) -> subprocess.CompletedProcess:
    return ledger(root, "import-catalog", write_catalog(root, catalog), *extra)


def feature(catalog: dict, fid: str) -> dict:
    return next(f for f in catalog["features"] if f["feature_id"] == fid)


# ---- 取り込みを拒否すべきもの（先に「反応する」ことを確かめる） ----


def test_element_without_owner_is_rejected(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-102")["implements"] = []
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1
    assert "API-002" in r.stderr and "実装を担うFeatureがありません" in r.stderr


def test_element_with_two_owners_is_rejected(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-102")["implements"].append("API-001")
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1
    assert "複数あります" in r.stderr


def test_order_before_dependency_is_rejected(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-101")["order"], feature(c, "FUNC-102")["order"] = 2, 1
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1
    assert "依存先より推奨順が前" in r.stderr


def test_dependency_cycle_is_rejected(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-101")["uses"] = ["API-002"]
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1
    assert "循環" in r.stderr


def test_in_scope_feature_using_deferred_element_is_rejected(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-102")["uses"].append("API-003")
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1
    assert "対象外" in r.stderr


def test_import_without_by_is_rejected(repo):
    r = import_catalog(repo, BASE_CATALOG)
    assert r.returncode == 1
    assert not (repo / "ledger" / "catalog.yaml").exists()


# ---- 通すべきもの ----


def test_dry_run_shows_board_without_saving(repo):
    r = import_catalog(repo, BASE_CATALOG, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "（案。未承認）" in r.stdout
    assert "▶ FUNC-101" in r.stdout          # 依存の無い先頭は着手可
    assert "▶ FUNC-102" not in r.stdout      # 依存先が未完了
    assert not (repo / "ledger" / "catalog.yaml").exists()


def test_import_records_approval_and_version(repo):
    assert import_catalog(repo, BASE_CATALOG, "--by", "STK-001").returncode == 0
    saved = yaml.safe_load((repo / "ledger" / "catalog.yaml").read_text(encoding="utf-8"))
    assert saved["catalog_version"] == 1 and saved["approved_by"] == "STK-001"
    assert import_catalog(repo, BASE_CATALOG, "--by", "STK-001").returncode == 0
    saved = yaml.safe_load((repo / "ledger" / "catalog.yaml").read_text(encoding="utf-8"))
    assert saved["catalog_version"] == 2


# ---- 着手（start）と計画（import-plan） ----


def write_plan(root: Path, fid: str) -> str:
    path = root / f"plan-{fid}.yaml"
    path.write_text(yaml.safe_dump({"feature_id": fid}), encoding="utf-8")
    return str(path)


def test_import_plan_requires_start_when_catalog_exists(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    r = ledger(repo, "import-plan", write_plan(repo, "FUNC-101"))
    assert r.returncode == 1
    assert "start" in r.stderr


def test_start_then_first_import_plan_needs_no_reason_ref(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    r = ledger(repo, "start", "FUNC-101", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    r = ledger(repo, "import-plan", write_plan(repo, "FUNC-101"))
    assert r.returncode == 0, r.stderr
    f = yaml.safe_load((repo / "ledger" / "features" / "FUNC-101.yaml").read_text(encoding="utf-8"))
    assert f["status"] == "planning" and f["plan_version"] == 1
    assert f["selection"]["selected_by"] == "STK-001"


def test_start_with_unmet_dependency_needs_reason(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    r = ledger(repo, "start", "FUNC-102", "--by", "STK-001")
    assert r.returncode == 1
    assert "FUNC-101" in r.stderr and "--reason" in r.stderr
    r = ledger(repo, "start", "FUNC-102", "--by", "STK-001", "--reason", "テストデータで先行する")
    assert r.returncode == 0, r.stderr
    assert "推奨順でこれより前の未着手" in r.stdout
    f = yaml.safe_load((repo / "ledger" / "features" / "FUNC-102.yaml").read_text(encoding="utf-8"))
    assert f["selection"]["unmet_dependencies"] == ["FUNC-101"]


def test_start_deferred_or_twice_is_rejected(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    assert ledger(repo, "start", "FUNC-103", "--by", "STK-001").returncode == 1
    assert ledger(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0
    assert ledger(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 1


def test_board_reflects_closed_dependency(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    (repo / "ledger" / "features" / "FUNC-101.yaml").write_text(yaml.safe_dump({
        "feature_id": "FUNC-101", "title": "作る機能", "status": "closed", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": [], "process_version": 2,
        "design_elements": ["TBL-001", "API-001"],
    }, allow_unicode=True), encoding="utf-8")
    r = ledger(repo, "board")
    assert r.returncode == 0, r.stderr
    assert "完了 1/2" in r.stdout
    assert "▶ FUNC-102" in r.stdout and "FUNC-101✓" in r.stdout
    assert (repo / "runs" / "reports" / "feature-board.md").exists()


# ---- 担当の設計要素と計画の突き合わせ ----


def test_closed_feature_missing_its_elements_is_not_done(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    # 範囲を絞って閉じた（API-001だけを計画した）Feature
    (repo / "ledger" / "features" / "FUNC-101.yaml").write_text(yaml.safe_dump({
        "feature_id": "FUNC-101", "title": "作る機能", "status": "closed", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": [], "process_version": 2,
        "design_elements": ["API-001"],
    }, allow_unicode=True), encoding="utf-8")
    r = ledger(repo, "board")
    assert r.returncode == 0, r.stderr
    assert "完了 0/2" in r.stdout
    assert "未実装の担当要素：TBL-001" in r.stdout
    assert "FUNC-101⚠" in r.stdout


def test_import_plan_rejects_elements_owned_by_other_feature(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    ledger(repo, "start", "FUNC-101", "--by", "STK-001")
    path = repo / "plan-foreign.yaml"
    path.write_text(yaml.safe_dump({"feature_id": "FUNC-101", "design_elements": ["API-001", "API-002"]}), encoding="utf-8")
    r = ledger(repo, "import-plan", str(path))
    assert r.returncode == 1
    assert "API-002" in r.stderr and "担当ではない" in r.stderr


def test_import_plan_records_elements_and_warns_missing(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    ledger(repo, "start", "FUNC-101", "--by", "STK-001")
    path = repo / "plan-partial.yaml"
    path.write_text(yaml.safe_dump({"feature_id": "FUNC-101", "design_elements": ["API-001"]}), encoding="utf-8")
    r = ledger(repo, "import-plan", str(path))
    assert r.returncode == 0, r.stderr
    assert "TBL-001" in r.stdout and "含まれていない" in r.stdout
    f = yaml.safe_load((repo / "ledger" / "features" / "FUNC-101.yaml").read_text(encoding="utf-8"))
    assert f["design_elements"] == ["API-001"]


def test_human_gate_blocks_approval_with_uncovered_elements(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    (repo / "ledger" / "features" / "FUNC-101.yaml").write_text(yaml.safe_dump({
        "feature_id": "FUNC-101", "title": "作る機能", "status": "human_review", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": [], "design_elements": ["API-001"],
    }, allow_unicode=True), encoding="utf-8")
    r = ledger(repo, "human-gate", "FUNC-101", "--approve", "--by", "STK-001")
    assert r.returncode == 1
    assert "TBL-001" in r.stderr


# ---- 設計要素のIDの種類を固定しない（案件の構成によって要素の種類が違うため） ----


def test_reference_to_unlisted_element_is_rejected(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-102")["uses"].append("CMD-001")
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1
    assert "CMD-001" in r.stderr and "design_elementsに無い" in r.stderr


def test_other_element_kinds_are_accepted_when_listed(repo):
    c = copy.deepcopy(BASE_CATALOG)
    c["design_elements"].append({"id": "CMD-001", "title": "コマンドA", "scope": "in_scope"})
    feature(c, "FUNC-102")["implements"].append("CMD-001")
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "CMD-001" in r.stdout


# ---- 機能一覧の導入前に計画・実装したFeatureの記録（record-elements） ----


def put_feature(root: Path, fid: str, **fields) -> None:
    data = {"feature_id": fid, "title": "t", "plan_version": 1, "source_requirements": ["REQ-001"],
            "functional_units": [], **fields}
    (root / "ledger" / "features" / f"{fid}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def test_record_elements_rejects_foreign_and_unplanned(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    put_feature(repo, "FUNC-101", status="executing")
    r = ledger(repo, "record-elements", "FUNC-101", "--elements", "API-002", "--by", "STK-001", "--reason", "x")
    assert r.returncode == 1 and "担当ではない" in r.stderr
    r = ledger(repo, "record-elements", "FUNC-102", "--elements", "API-002", "--by", "STK-001", "--reason", "x")
    assert r.returncode == 1 and "まだ計画されていません" in r.stderr


def test_record_elements_marks_closed_feature_done(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    put_feature(repo, "FUNC-101", status="closed", process_version=2)
    assert "記録なし" in ledger(repo, "board").stdout
    r = ledger(repo, "record-elements", "FUNC-101", "--elements", "TBL-001,API-001", "--by", "STK-001",
               "--reason", "導入前のTaskで実装済み")
    assert r.returncode == 0, r.stderr
    f = yaml.safe_load((repo / "ledger" / "features" / "FUNC-101.yaml").read_text(encoding="utf-8"))
    assert f["status"] == "closed" and f["design_elements"] == ["API-001", "TBL-001"]
    assert f["element_records"][0]["recorded_by"] == "STK-001"
    assert "完了 1/2" in ledger(repo, "board").stdout


# ---- 他のFeatureの要素に後から足す（extends） ----


def catalog_with_extends() -> dict:
    # FUNC-101がAPI-001を作り、FUNC-102がそれを使ってAPI-002を作る。
    # FUNC-101は、FUNC-102が作るAPI-002に後から足す（段階的に作る形）。usesなら循環になる組み合わせ
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-102")["uses"] = ["TBL-001", "API-001"]
    feature(c, "FUNC-101")["extends"] = ["API-002"]
    return c


def test_uses_in_both_directions_is_a_cycle(repo):
    c = catalog_with_extends()
    feature(c, "FUNC-101").pop("extends")
    feature(c, "FUNC-101")["uses"] = ["API-002"]
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1 and "循環" in r.stderr


def test_extends_does_not_create_cycle(repo):
    r = import_catalog(repo, catalog_with_extends(), "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "＋足す：API-002" in r.stdout


def test_extends_overlapping_implements_is_rejected(repo):
    c = catalog_with_extends()
    feature(c, "FUNC-101")["extends"] = ["API-001"]
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1 and "extends" in r.stderr


def test_pending_extends_blocks_done_but_not_dependents(repo):
    import_catalog(repo, catalog_with_extends(), "--by", "STK-001")
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001", "TBL-001"])
    out = ledger(repo, "board").stdout
    assert "完了 0/2" in out                    # 後から足す作業が残っている
    assert "後から足す作業が残っている：API-002" in out
    assert "▶ FUNC-102" in out                  # 依存（FUNC-101の担当分）は満たしている
    # 足す作業は、FUNC-101自身の計画・記録として受け付ける（担当外として拒否しない）
    r = ledger(repo, "record-elements", "FUNC-101", "--elements", "API-002", "--by", "STK-001", "--reason", "x")
    assert r.returncode == 0, r.stderr
    assert "完了 1/2" in ledger(repo, "board").stdout


def catalog_with_extends_only_feature() -> dict:
    """自分の要素を持たず、FUNC-102 が作る API-002 に足すだけの FUNC-104（EX-01 の形）。"""
    c = copy.deepcopy(BASE_CATALOG)
    c["features"].append({"feature_id": "FUNC-104", "title": "足すだけの機能", "scope": "in_scope", "order": 3,
                          "order_reason": "API-002 の後", "source_requirements": ["REQ-002"],
                          "implements": [], "uses": [], "extends": ["API-002"]})
    return c


def import_plan_of(root: Path, fid: str, elements: list[str]) -> subprocess.CompletedProcess:
    path = root / f"plan-{fid}-elements.yaml"
    path.write_text(yaml.safe_dump({"feature_id": fid, "design_elements": elements}), encoding="utf-8")
    return ledger(root, "import-plan", str(path))


def test_import_plan_warns_when_extends_are_left_out(repo):
    import_catalog(repo, catalog_with_extends_only_feature(), "--by", "STK-001")
    ledger(repo, "start", "FUNC-104", "--by", "STK-001", "--reason", "x")
    r = import_plan_of(repo, "FUNC-104", [])
    assert r.returncode == 0, r.stderr
    notice = [line for line in r.stdout.splitlines() if "後から足す（extends）" in line]
    assert len(notice) == 1 and "API-002" in notice[0]


def test_extends_in_the_plan_are_recorded_and_count_as_done(repo):
    import_catalog(repo, catalog_with_extends_only_feature(), "--by", "STK-001")
    ledger(repo, "start", "FUNC-104", "--by", "STK-001", "--reason", "x")
    r = import_plan_of(repo, "FUNC-104", ["API-002"])
    assert r.returncode == 0, r.stderr
    assert "後から足す（extends）" not in r.stdout
    f = yaml.safe_load((repo / "ledger" / "features" / "FUNC-104.yaml").read_text(encoding="utf-8"))
    assert f["design_elements"] == ["API-002"]
    f["status"] = "closed"
    f["process_version"] = 2
    (repo / "ledger" / "features" / "FUNC-104.yaml").write_text(yaml.safe_dump(f, allow_unicode=True), encoding="utf-8")
    out = ledger(repo, "board").stdout
    assert "完了 1/3" in out, out


# ---- 節目（stages） ----


def catalog_with_stages() -> dict:
    c = copy.deepcopy(BASE_CATALOG)
    c["stages"] = [{"id": "STG-01", "name": "土台", "goal": "全層が1本通る", "check": "最初の画面が開く"},
                   {"id": "STG-02", "name": "使う側", "goal": "使う機能が動く", "check": "使う機能の受入条件"}]
    feature(c, "FUNC-101")["stage"] = "STG-01"
    feature(c, "FUNC-102")["stage"] = "STG-02"
    return c


def test_stages_are_accepted_and_shown_on_the_board(repo):
    r = import_catalog(repo, catalog_with_stages(), "--dry-run")
    assert r.returncode == 0, r.stderr
    rows = [line for line in r.stdout.splitlines() if line.startswith("| STG-")]
    assert [row.split("|")[1].strip() for row in rows] == ["STG-01 土台", "STG-02 使う側"]
    assert rows[0].split("|")[4].strip() == "FUNC-101" and rows[1].split("|")[4].strip() == "FUNC-102"


@pytest.mark.parametrize("breaks, expected", [
    (lambda c: feature(c, "FUNC-102").update(stage="STG-09"), "節目（stages）に無い節目"),
    (lambda c: feature(c, "FUNC-102").pop("stage"), "節目（stage）の無いFeature"),
    (lambda c: c["stages"].append(dict(c["stages"][0])), "節目のIDが重複"),
    # 推奨順は FUNC-101 → FUNC-102 のまま、節目を入れ替える：後の節目の Feature が先に来る
    (lambda c: (feature(c, "FUNC-101").update(stage="STG-02"), feature(c, "FUNC-102").update(stage="STG-01")),
     "前の節目なのに"),
    (lambda c: c.pop("stages"), "節目（stages）が無いのに"),
])
def test_inconsistent_stages_are_rejected(repo, breaks, expected):
    c = catalog_with_stages()
    breaks(c)
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1 and expected in r.stderr, r.stderr


def test_a_catalog_without_stages_is_accepted_as_before(repo):
    r = import_catalog(repo, BASE_CATALOG, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "## 節目" not in r.stdout


# ---- 束ねた機能（scope: bundled） ----


def catalog_with_bundle() -> dict:
    """FUNC-104（要素を持たない小さい機能）を FUNC-102 に束ねる。FUNC-102 は FUNC-104 の要件・AC も持つ。"""
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-102")["source_requirements"] = ["REQ-002", "REQ-004"]
    feature(c, "FUNC-102")["acceptance_criteria"] = ["AC-004"]
    c["features"].append({"feature_id": "FUNC-104", "title": "小さい機能", "scope": "bundled", "bundled_into": "FUNC-102",
                          "source_requirements": ["REQ-004"], "acceptance_criteria": ["AC-004"],
                          "implements": [], "uses": []})
    return c


def test_a_bundled_feature_is_listed_on_the_overview_page(repo):
    # 束ねた機能は自分の機能の行を持たないが、進み具合の画面から消えない（宿主つきで並べる）
    assert import_catalog(repo, catalog_with_bundle(), "--by", "STK-001").returncode == 0
    d = page_data(repo)
    assert "FUNC-104" not in [f["id"] for f in d["features"]]
    assert d["bundled"] == [{"id": "FUNC-104", "title": "小さい機能", "host": "FUNC-102"}]


def test_a_bundled_feature_is_shown_under_its_host_and_not_counted(repo):
    r = import_catalog(repo, catalog_with_bundle(), "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "完了 0/2" in r.stdout                                   # 束ねた機能は Feature として数えない
    row = next(line for line in r.stdout.splitlines() if line.startswith("| 2 |"))
    assert "FUNC-102" in row and "（束ねた機能：FUNC-104）" in row
    assert "- FUNC-104：FUNC-102に束ねた（宿主が未完了）" in r.stdout


@pytest.mark.parametrize("breaks, expected", [
    (lambda c: feature(c, "FUNC-104").update(bundled_into="FUNC-199"), "が機能一覧にありません"),
    (lambda c: feature(c, "FUNC-104").update(bundled_into="FUNC-103"), "in_scopeではありません"),
    (lambda c: feature(c, "FUNC-104").update(uses=["TBL-001"]), "設計要素を持っています"),
    (lambda c: feature(c, "FUNC-102").update(source_requirements=["REQ-002"]), "REQ-004"),
    (lambda c: feature(c, "FUNC-102").pop("acceptance_criteria"), "AC-004"),
    (lambda c: feature(c, "FUNC-104").pop("bundled_into"), "bundled_into"),
    (lambda c: feature(c, "FUNC-101").update(bundled_into="FUNC-102"), "bundled_into"),   # in_scope に束ね先は書けない
])
def test_inconsistent_bundles_are_rejected(repo, breaks, expected):
    c = catalog_with_bundle()
    breaks(c)
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 1 and expected in r.stderr, r.stderr


def test_a_started_feature_cannot_be_bundled(repo):
    c = copy.deepcopy(BASE_CATALOG)
    c["features"].append({"feature_id": "FUNC-104", "title": "小さい機能", "scope": "in_scope", "order": 3,
                          "order_reason": "x", "source_requirements": ["REQ-002"], "implements": [], "uses": []})
    import_catalog(repo, c, "--by", "STK-001")
    assert ledger(repo, "start", "FUNC-104", "--by", "STK-001", "--reason", "x").returncode == 0
    r = import_catalog(repo, catalog_with_bundle(), "--dry-run")
    assert r.returncode == 1 and "着手済み" in r.stderr, r.stderr


def test_starting_a_bundled_feature_points_to_its_host(repo):
    import_catalog(repo, catalog_with_bundle(), "--by", "STK-001")
    r = ledger(repo, "start", "FUNC-104", "--by", "STK-001")
    assert r.returncode == 1 and "FUNC-102 に着手" in r.stderr
    assert not (repo / "ledger" / "features" / "FUNC-104.yaml").exists()


def test_closing_the_host_closes_the_bundled_feature(repo):
    import_catalog(repo, catalog_with_bundle(), "--by", "STK-001")
    put_feature(repo, "FUNC-102", status="closed", process_version=2, design_elements=["API-002"])
    assert "- FUNC-104：FUNC-102に束ねた（完了）" in ledger(repo, "board").stdout


def test_upstream_owner_of_a_bundled_feature_is_checked_against_its_host(repo):
    write_screen_list(repo, "| ID | 名前 | 対応FUNC |\n|---|---|---|\n| API-001 | API A | FUNC-104 |\n")
    r = import_catalog(repo, catalog_with_bundle(), "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "FUNC-104を束ねたFUNC-102" in r.stdout                      # 宿主は API-001 を持たない
    c = catalog_with_bundle()
    feature(c, "FUNC-102")["uses"].append("API-001")
    assert "FUNC-104を束ねた" not in import_catalog(repo, c, "--dry-run").stdout


# ---- 依存の線の一覧を写して確かめる（import-catalog --links） ----


def write_links(root: Path, links: list[dict], **extra) -> str:
    path = root / "links.yaml"
    path.write_text(yaml.safe_dump({"links": links, **extra}, allow_unicode=True), encoding="utf-8")
    return str(path)


def dep(**over) -> dict:
    return {"id": "DEP-001", "from": "API-002", "to": "TBL-001", "kind": "data", "strength": "required",
            "sources": [{"type": "table", "doc": "d.md", "where": "w"}], "confidence": "medium", "raise_by": "本文を読む", **over}


def test_dry_run_with_links_prints_and_writes_the_summary(repo):
    r = import_catalog(repo, catalog_with_stages(), "--dry-run", "--links",
                       write_links(repo, [dep()], questions=["最初の節目をどこで区切るか"]))
    assert r.returncode == 0, r.stderr
    assert "# 機能一覧の要約" in r.stdout and "1. 最初の節目をどこで区切るか" in r.stdout
    summary = (repo / "runs" / "reports" / "feature-catalog-summary.md").read_text(encoding="utf-8")
    assert "| STG-01 土台（到達点：全層が1本通る） | FUNC-101 | 0（1件は未記入） |" in summary
    assert not (repo / "ledger" / "catalog.yaml").exists()


@pytest.mark.parametrize("links, expected", [
    ([dep(**{"from": "API-001", "to": "API-002"})], "FUNC-101 の uses に API-002 がありません"),   # 機能一覧から消える依存
    ([dep(confidence="high")], "表と本文の2つの出どころ"),                                        # 線の一覧そのものの誤り
    ([dep(to="XYZ-001")], "design_elements に無い"),
])
def test_links_that_do_not_fit_stop_the_import(repo, links, expected):
    r = import_catalog(repo, catalog_with_stages(), "--by", "STK-001", "--links", write_links(repo, links))
    assert r.returncode == 1 and expected in r.stderr, r.stderr
    assert not (repo / "ledger" / "catalog.yaml").exists()


def test_a_missing_links_file_is_an_error(repo):
    r = import_catalog(repo, BASE_CATALOG, "--dry-run", "--links", str(repo / "no-such.yaml"))
    assert r.returncode == 1 and "見つかりません" in r.stderr


def test_forgetting_links_when_the_link_list_exists_stops_the_approval(repo):
    # 線の一覧が無い案件は、今までどおり --links なしで取り込める（先に「通す」側も確かめる）
    assert import_catalog(repo, BASE_CATALOG, "--dry-run").returncode == 0
    links = repo / "runs" / "plans" / "feature-links.yaml"
    links.parent.mkdir(parents=True, exist_ok=True)
    links.write_text(yaml.safe_dump({"links": [dep()]}, allow_unicode=True), encoding="utf-8")
    r = import_catalog(repo, BASE_CATALOG, "--dry-run")
    assert r.returncode == 0 and "--links が無いため、線の検査と要約を出していません" in r.stdout
    r = import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    assert r.returncode == 1 and "--links がありません" in r.stderr
    assert not (repo / "ledger" / "catalog.yaml").exists()
    # 案内どおり --links を付けると取り込める
    r = import_catalog(repo, BASE_CATALOG, "--by", "STK-001", "--links", "runs/plans/feature-links.yaml")
    assert r.returncode == 0, r.stderr


LINKS_COPY = "ledger/catalog_links.yaml"


def test_approval_with_links_records_the_ends_kinds_and_strengths_of_that_version(repo):
    links = [dep(note="作った側のメモ", part="一覧の区画")]
    assert import_catalog(repo, BASE_CATALOG, "--dry-run", "--links", write_links(repo, links)).returncode == 0
    assert not (repo / LINKS_COPY).exists()                                  # --dry-run では写さない
    r = import_catalog(repo, BASE_CATALOG, "--by", "STK-001", "--links", write_links(repo, links))
    assert r.returncode == 0, r.stderr
    copied = yaml.safe_load((repo / LINKS_COPY).read_text(encoding="utf-8"))
    assert copied["catalog_version"] == 1 and copied["source"] == "links.yaml"
    # 作った側の理由（出どころ・自信・raise_by・note）は写さない（台帳は git で読める）
    assert copied["links"] == [{"id": "DEP-001", "from": "API-002", "to": "TBL-001", "part": "一覧の区画",
                                "kind": "data", "strength": "required"}]
    # 取り直すと、写しの版も進む
    assert import_catalog(repo, BASE_CATALOG, "--by", "STK-001", "--links", write_links(repo, links)).returncode == 0
    assert yaml.safe_load((repo / LINKS_COPY).read_text(encoding="utf-8"))["catalog_version"] == 2


def test_approval_without_links_does_not_leave_the_previous_versions_links(repo):
    assert import_catalog(repo, BASE_CATALOG, "--by", "STK-001", "--links", write_links(repo, [dep()])).returncode == 0
    assert (repo / LINKS_COPY).exists()
    r = import_catalog(repo, BASE_CATALOG, "--by", "STK-001")               # 線の一覧を使うのをやめた（runs/plans/ に無い）
    assert r.returncode == 0, r.stderr
    assert not (repo / LINKS_COPY).exists() and "写しを消しました" in r.stdout


def test_links_of_another_version_are_not_read_as_the_approved_links(tmp_path, monkeypatch):
    # 読み込み済みの ledgerlib があればそれを使う（どちらでも、写しの場所は差し替える）
    monkeypatch.syspath_prepend(str(REAL_ROOT / "tools"))
    import ledgerlib.domain.catalog as catalog_mod

    path = tmp_path / "copy.yaml"
    monkeypatch.setattr(catalog_mod, "CATALOG_LINKS_FILE", path)
    assert catalog_mod._approved_links({"catalog_version": 2}) is None       # 写しが無い
    path.write_text(yaml.safe_dump({"catalog_version": 1, "links": [{"id": "DEP-001"}]}), encoding="utf-8")
    assert catalog_mod._approved_links({"catalog_version": 2}) is None       # 前の版の写し
    assert catalog_mod._approved_links({"catalog_version": 1}) == [{"id": "DEP-001"}]
    assert catalog_mod._approved_links(None) is None


# ---- 決定待ちの線の先を、未決事項・意思決定管理表と突き合わせる（FB-21(c)） ----

REGISTER_WITH_TBDS = """\
# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 次期に回す | 理由 | 2026-12-01 | STK-001 | 担当判断 | 不要 |  |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 記録の形を実物で確かめる | STK-001 | コーディング工程 | Open |  |
| TBD-002 | 済んだ確かめ | STK-001 | コーディング工程 | Closed（2026-12-01） |  |
"""

STOPPED = "## 着手で止まる Feature"


def write_register_with_tbds(root: Path) -> None:
    from conftest import decision_register_path

    decision_register_path(root).write_text(REGISTER_WITH_TBDS, encoding="utf-8")


def wait(lid: str, frm: str, to: str, strength: str = "required") -> dict:
    return dep(id=lid, **{"from": frm, "to": to, "kind": "decision_wait", "strength": strength})


@pytest.mark.parametrize("target", ["TBD-009", "DEC-009"])
def test_a_decision_wait_to_an_id_missing_from_the_register_stops_the_import(repo, target):
    write_register_with_tbds(repo)
    r = import_catalog(repo, BASE_CATALOG, "--dry-run", "--links", write_links(repo, [wait("DEP-002", "API-001", target)]))
    assert r.returncode == 1
    assert f"DEP-002: 決定待ちの先 {target} が、未決事項・意思決定管理表にありません" in r.stderr


def test_a_decision_wait_stops_the_import_when_the_register_has_no_tbd_table(repo):
    # fixture の管理表は意思決定の表だけ（未決事項の表が無い）：先を確かめられないので、無いとして止める
    r = import_catalog(repo, BASE_CATALOG, "--dry-run", "--links", write_links(repo, [wait("DEP-002", "API-001", "TBD-001")]))
    assert r.returncode == 1 and "TBD-001 が、未決事項・意思決定管理表にありません" in r.stderr


def test_the_summary_lists_the_features_whose_start_an_open_required_wait_stops(repo):
    write_register_with_tbds(repo)
    links = [dep(),
             wait("DEP-002", "API-001", "TBD-001"),                      # FUNC-101・必須・Open → 止まる
             wait("DEP-003", "TBL-001", "TBD-001"),                      # 同じ Feature・同じ先 → 1行にまとめる
             wait("DEP-004", "API-002", "TBD-002"),                      # FUNC-102・必須・Closed → 止まらない
             wait("DEP-005", "API-002", "TBD-001", "replaceable"),       # FUNC-102・仮の値で進められる → 止まらない
             wait("DEP-006", "API-002", "DEC-001")]                      # 決定 → 止まらない
    r = import_catalog(repo, BASE_CATALOG, "--dry-run", "--links", write_links(repo, links))
    assert r.returncode == 0, r.stderr
    summary = (repo / "runs" / "reports" / "feature-catalog-summary.md").read_text(encoding="utf-8").splitlines()
    i = next(n for n, line in enumerate(summary) if line.startswith(STOPPED))
    assert summary[i] == f"{STOPPED}（1件。待つ未決事項が決まるまで、start が止める。--reason で越えられる）"
    assert [line for line in summary[i + 1:] if line] == ["- FUNC-101：TBD-001（状態：Open。線 DEP-002, DEP-003）"]


def test_the_summary_has_no_stopped_section_when_every_wait_is_settled(repo):
    write_register_with_tbds(repo)
    r = import_catalog(repo, BASE_CATALOG, "--dry-run", "--links", write_links(repo, [wait("DEP-002", "API-001", "TBD-002")]))
    assert r.returncode == 0, r.stderr
    assert STOPPED not in r.stdout


def test_an_approved_wait_stops_start_until_the_tbd_is_closed(repo):
    # 取り込みの写し（ledger/catalog_links.yaml）を、start が読んで止める（写しを手で置かない通しの確かめ）
    write_register_with_tbds(repo)
    links = write_links(repo, [wait("DEP-002", "API-001", "TBD-001")])
    assert import_catalog(repo, BASE_CATALOG, "--by", "STK-001", "--links", links).returncode == 0
    r = ledger(repo, "start", "FUNC-101", "--by", "STK-001")
    assert r.returncode == 1 and "TBD-001（状態：Open）" in r.stderr
    from conftest import decision_register_path

    path = decision_register_path(repo)
    path.write_text(path.read_text(encoding="utf-8").replace("| Open |", "| Closed（2026-12-09） |"), encoding="utf-8")
    assert ledger(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0


# ---- 結合テストへの引継ぎ（handover）：後から足す作業の残りを未完了として数える ----


def handover_section1(root: Path) -> str:
    assert ledger(root, "handover").returncode == 0
    text = (root / "runs" / "reports" / "integration-handover.md").read_text(encoding="utf-8")
    return text.split("## 1. 完了していないFeature")[1].split("## 1-2.")[0]


def test_handover_lists_closed_feature_with_pending_extends(repo):
    # closedでも、後から足す作業が残っていれば、その画面・APIを使う結合テストは実行できない（未実装で落ちる）
    import_catalog(repo, catalog_with_extends(), "--by", "STK-001")
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001", "TBL-001"])
    put_feature(repo, "FUNC-102", status="closed", process_version=2, design_elements=["API-002"])
    s = handover_section1(repo)
    assert "FUNC-101" in s and "後から足す作業が残っている：API-002" in s
    assert "FUNC-102" not in s
    # 足す作業を終えたら、未完了から外れる
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001", "TBL-001", "API-002"])
    assert "（無し）" in handover_section1(repo)


# ---- 進み具合の画面（board・import-catalogが docs/overview.html を生成する） ----


def graph(root: Path) -> str:
    return (root / "docs" / "overview.html").read_text(encoding="utf-8")


def page_data(root: Path, name: str = "progress") -> dict:
    """ページに埋め込んだデータ（進み具合：data-progress、結合テスト：data-it）。描く側（JS）はこの値だけを使う。"""
    import json
    import re
    m = re.search(r'<script type="application/json" id="data-' + name + r'">(.*?)</script>', graph(root), re.S)
    assert m, f"data-{name} がありません"
    return json.loads(m.group(1))


def node(root: Path, fid: str) -> dict:
    found = [f for f in page_data(root)["features"] if f["id"] == fid]
    assert found, f"{fid}が地図にありません"
    return found[0]


def test_graph_lights_up_as_dependency_closes(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    # 先に、何も完了していない状態で、依存先を待つ機能が着手できないことを確かめる（着手できる側だけを見ると、常に着手できる故障を見逃す）
    assert node(repo, "FUNC-101")["kind"] == "startable" and node(repo, "FUNC-102")["kind"] == "idle"
    d = page_data(repo)
    assert "FUNC-103" not in [f["id"] for f in d["features"]]          # 対象外は地図に置かない（範囲外の一覧にだけ出す）
    assert [f["id"] for f in d["deferred"]] == ["FUNC-103"]
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001", "TBL-001"])
    assert ledger(repo, "board").returncode == 0
    assert node(repo, "FUNC-101")["kind"] == "done" and node(repo, "FUNC-102")["kind"] == "startable"


def test_graph_closed_with_missing_elements_is_not_done(repo):
    import_catalog(repo, BASE_CATALOG, "--by", "STK-001")
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001"])
    ledger(repo, "board")
    f = node(repo, "FUNC-101")
    assert (f["stage"], f["kind"]) == ("完了", "decide") and "TBL-001 が未実装" in f["todo"]
    assert node(repo, "FUNC-102")["kind"] == "idle"                    # 依存の判定上は完了でないので、後続は着手できない
    # 実装した要素の記録が無いまま閉じたもの（機能一覧の導入前）は、記録するコマンドを出す
    put_feature(repo, "FUNC-101", status="closed", process_version=2)
    ledger(repo, "board")
    f = node(repo, "FUNC-101")
    assert f["kind"] == "decide" and f["cmd"].startswith("python tools/ledger.py record-elements FUNC-101 --elements API-001,TBL-001")


def test_graph_closed_feature_with_pending_extends_is_done_with_mark(repo):
    # 依存の判定上は完了（後続が着手できる）なので完了にし、足す作業の残りは印で示す。足す作業の線は地図のデータに持つ
    import_catalog(repo, catalog_with_extends(), "--by", "STK-001")
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001", "TBL-001"])
    ledger(repo, "board")
    f = node(repo, "FUNC-101")
    assert f["kind"] == "done" and f["pending_extends"] is True
    assert page_data(repo)["ext_edges"] == [["FUNC-102", "FUNC-101", "API-002"]]   # 土台を作る FUNC-102 → 後から足す FUNC-101
    put_feature(repo, "FUNC-101", status="closed", process_version=2, design_elements=["API-001", "TBL-001", "API-002"])
    ledger(repo, "board")
    assert node(repo, "FUNC-101")["pending_extends"] is False


def test_graph_omits_edges_implied_by_others(repo):
    c = copy.deepcopy(BASE_CATALOG)
    c["features"].append({"feature_id": "FUNC-104", "title": "両方使う機能", "scope": "in_scope", "order": 3,
                          "order_reason": "x", "source_requirements": ["REQ-003"],
                          "implements": [], "uses": ["TBL-001", "API-002"]})
    r = import_catalog(repo, c, "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert "FUNC-101⚠, FUNC-102⚠" in ledger(repo, "board").stdout   # 依存の判定（board）は両方を持つ
    assert sorted(page_data(repo)["edges"]) == [["FUNC-101", "FUNC-102"], ["FUNC-102", "FUNC-104"]]   # 101→104 は省く
    assert node(repo, "FUNC-104")["deps"] == ["FUNC-101", "FUNC-102"]  # 機能のデータ（依存の判定）は両方を持つ


def test_graph_escapes_titles_and_is_not_written_on_dry_run(repo):
    c = copy.deepcopy(BASE_CATALOG)
    feature(c, "FUNC-101")["title"] = "<script>x</script> </script y"   # ブラウザは「</script」の後が空白でも閉じる
    assert import_catalog(repo, c, "--dry-run").returncode == 0
    assert not (repo / "docs" / "overview.html").exists()
    import_catalog(repo, c, "--by", "STK-001")
    assert not (repo / "docs" / "feature-graph.html").exists()       # 旧い名前では作らない
    # 名前はデータとして埋め込み、ページの構造を壊さない（埋め込んだデータの途中で script が閉じられない）。描く側は esc() を通す
    page = graph(repo)
    assert page.count("</script") == page.count("<script")
    assert node(repo, "FUNC-101")["title"] == "<script>x</script> </script y"


# ---- 上流（画面・外部I_F一覧の対応FUNC欄）との突き合わせ（警告のみで取り込みは止めない） ----

SCREEN_LIST = """# 画面・外部I_F一覧

## 1. 画面一覧

| SCR | 画面名 | 主な担当 | 対応FUNC | 主な表示・操作 | 区分 |
|---|---|---|---|---|---|
| API-002 | 画面の操作を担う要素 | 一般社員 | FUNC-102、FUNC-101 | 操作 | 画面 |
"""


def write_screen_list(root: Path, text: str = SCREEN_LIST) -> None:
    path = root / "docs" / "03_Requirements" / "画面・外部I_F一覧.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_upstream_feature_without_element_is_warned(repo):
    write_screen_list(repo)   # API-002はFUNC-102が実装。上流はFUNC-101も挙げるが、機能一覧のFUNC-101は持たない
    r = import_catalog(repo, copy.deepcopy(BASE_CATALOG), "--dry-run")
    assert r.returncode == 0
    assert "FUNC-101" in r.stdout and "API-002" in r.stdout and "画面・外部I_F一覧" in r.stdout
    assert "FUNC-102は" not in r.stdout   # 実装しているFeatureは警告されない


@pytest.mark.parametrize("key", ["uses", "extends"])
def test_upstream_feature_with_element_is_not_warned(repo, key):
    # 上流はAPI-001（FUNC-101が実装）の対応FUNCにFUNC-102も挙げる
    write_screen_list(repo, SCREEN_LIST.replace("API-002", "API-001"))
    c = copy.deepcopy(BASE_CATALOG)
    assert "FUNC-102" in import_catalog(repo, c, "--dry-run").stdout   # 先に、持たなければ警告されることを確かめる
    feature(c, "FUNC-102")[key] = list(feature(c, "FUNC-102").get(key) or []) + ["API-001"]
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "画面・外部I_F一覧は" not in r.stdout


def test_upstream_warning_is_silenced_only_with_a_reason(repo):
    write_screen_list(repo)
    c = copy.deepcopy(BASE_CATALOG)
    c["upstream_notes"] = [{"feature_id": "FUNC-101", "element_id": "API-002", "reason": "使う側の記載で実装は担わない"}]
    r = import_catalog(repo, c, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "画面・外部I_F一覧は" not in r.stdout
    c["upstream_notes"][0]["reason"] = ""
    assert import_catalog(repo, c, "--dry-run").returncode == 1   # 理由が空なら、Schemaが拒否する


def test_upstream_list_missing_or_without_table_is_ignored(repo):
    # 取り込みは止めない。ただし、照合を行わなかったことは黙らずに示す（担当の抜けが警告されないため）
    r = import_catalog(repo, copy.deepcopy(BASE_CATALOG), "--dry-run")   # 文書が無い（別案件・導入前）
    assert r.returncode == 0 and "画面・外部I_F一覧は" not in r.stdout
    assert "上流との担当の照合を行っていません" in r.stdout
    write_screen_list(repo, "# 画面・外部I_F一覧\n\n| SCR | 画面名 |\n|---|---|\n| API-002 | 表に対応FUNC欄が無い |\n")
    r = import_catalog(repo, copy.deepcopy(BASE_CATALOG), "--dry-run")
    assert r.returncode == 0 and "画面・外部I_F一覧は" not in r.stdout
    assert "上流との担当の照合を行っていません" in r.stdout


def test_upstream_notice_is_not_shown_when_the_list_is_read(repo):
    write_screen_list(repo)
    r = import_catalog(repo, copy.deepcopy(BASE_CATALOG), "--dry-run")
    assert "上流との担当の照合を行っていません" not in r.stdout
