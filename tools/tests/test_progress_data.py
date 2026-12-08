"""進み具合の画面のデータ（reporting/progress.py）：段と種類の判定、承認の前に片付けること、結合テストの段と次の一手、
IT ごとの「実行できる」。"""
import argparse
import copy

import pytest
import yaml

from test_integration_readiness import CATALOG, PLAN, approve, import_plan, ledger, put_feature, repo, tc  # noqa: F401

from conftest import seed_fact_check


def L(root):
    from conftest import load_ledger

    return load_ledger(root / "tools" / "ledger.py")


def put(root, kind, eid, **fields):
    d = root / "ledger" / kind
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{eid}.yaml").write_text(yaml.safe_dump(fields, allow_unicode=True), encoding="utf-8")


def put_task(root, tid, fid, status, **fields):
    put(root, "tasks", tid, id=tid, feature_id=fid, title="t", objective="o", status=status, checklist=[], **fields)


def progress(root):
    mod = L(root)
    return mod, mod._progress_data(mod._load_catalog())


def feature_of(data, fid):
    return next(f for f in data["features"] if f["id"] == fid)


# ---- 機能の段。止める入力・判断の入力を先に、それから進む入力 ----

def test_draft_feature_is_startable_only_when_dependencies_are_closed(repo):
    _, d = progress(repo)
    assert (feature_of(d, "FUNC-101")["stage"], feature_of(d, "FUNC-101")["kind"]) == ("着手", "startable")
    assert (feature_of(d, "FUNC-102")["stage"], feature_of(d, "FUNC-102")["kind"]) == ("着手", "idle")   # FUNC-101 を使う
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    _, d = progress(repo)
    assert feature_of(d, "FUNC-101")["kind"] == "done"
    assert feature_of(d, "FUNC-102")["kind"] == "startable"


@pytest.mark.parametrize("fields, tasks, stage, kind, cmd", [
    ({"status": "ready"}, [], "計画づくり", "command", ""),
    ({"status": "planning"}, [("DEV-101-01", "ready")], "計画づくり", "command", ""),
    ({"status": "planning", "adversary": {"checked_version": 0}},
     [("DEV-101-01", "ready"), ("TST-101-01", "ready")], "計画の点検（AI）", "command", "run-adversary FUNC-101 --since"),
    ({"status": "planning", "adversary": {"checked_version": 1}},
     [("DEV-101-01", "ready"), ("TST-101-01", "ready")], "計画の承認", "decide", "plan-gate FUNC-101 --approve"),
    ({"status": "executing"}, [("DEV-101-01", "blocked"), ("TST-101-01", "ready")], "テストを書く", "command", "run TST-101-01"),
    ({"status": "executing"}, [("DEV-101-01", "blocked"), ("TST-101-01", "failed")], "テストを書く", "blocked", "show TST-101-01"),
    ({"status": "executing"}, [("DEV-101-01", "ready"), ("TST-101-01", "completed")], "実装", "command", "run DEV-101-01"),
    ({"status": "executing"}, [("DEV-101-01", "completed"), ("TST-101-01", "completed")], "品質の確認", "command",
     "run-quality-check FUNC-101"),
    ({"status": "executing", "review_rounds": {"quality_check": 1}}, [("DEV-101-01", "completed"), ("TST-101-01", "completed")],
     "レビュー", "command", "run-review FUNC-101"),
    ({"status": "human_review"}, [("DEV-101-01", "completed")], "人の最終承認", "decide", "human-gate FUNC-101 --approve"),
])
def test_feature_stage_follows_the_ledger(repo, fields, tasks, stage, kind, cmd):
    put_feature(repo, "FUNC-101", **fields)
    for tid, status in tasks:
        put_task(repo, tid, "FUNC-101", status)
    _, d = progress(repo)
    f = feature_of(d, "FUNC-101")
    assert (f["stage"], f["kind"]) == (stage, kind), f["todo"]
    assert cmd in f["cmd"]


def test_untriaged_adversary_finding_is_your_decision(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    put(repo, "review_findings", "RVF-001", id="RVF-001", feature_id="FUNC-101", type="gap", severity="major", status="open",
        review_point="plan_adversary", description="d")
    # 致命的・重要の指摘は、仕分けの前に事実確認（run-fact-check。コマンドで進む）。記録ができたら、仕分けはあなたの判断
    _, d = progress(repo)
    f = feature_of(d, "FUNC-101")
    assert (f["stage"], f["kind"]) == ("計画の点検（AI）", "command") and "run-fact-check FUNC-101" in f["cmd"]
    seed_fact_check(repo, "RVF-001")
    _, d = progress(repo)
    f = feature_of(d, "FUNC-101")
    assert (f["stage"], f["kind"]) == ("計画の点検（AI）", "decide") and "RVF-001" in f["todo"]


# ---- 承認の前に片付けること（承認の段より前はたたむ。判定は human-gate と同じ関数） ----

def test_human_gate_needs_are_the_same_as_human_gate_refuses(repo):
    put_feature(repo, "FUNC-101", status="human_review", design_elements=["API-001"])
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    put(repo, "review_findings", "RVF-002", id="RVF-002", feature_id="FUNC-101", type="unverified", severity="minor",
        status="open", description="d")
    _, d = progress(repo)
    needs = feature_of(d, "FUNC-101")["needs"]
    assert needs["collapsed"] is False
    assert any("RVF-002" in x for x in needs["items"])
    r = ledger(repo, "human-gate", "FUNC-101", "--approve", "--by", "STK-001")
    assert r.returncode == 1
    for item in needs["items"]:                       # 画面の項目は、human-gate が止める理由と同じ文
        assert item.split("\n")[0] in r.stderr


def test_missing_decision_table_is_shown_as_a_reason_and_the_page_is_still_made(repo):
    # 意思決定管理表が無いと、plan-gate・human-gate は止まる。画面は生成を止めず、止める理由として同じ文を出す
    assert import_plan(repo, PLAN).returncode == 0                       # 結合テスト計画は planning
    assert ledger(repo, "unit-spec", "INT-001").returncode == 0          # plan-gate が手前の前提で止まらないように
    (repo / "docs" / "01_Management" / "01_ScheduleProgress" / "未決事項・意思決定管理表.md").unlink()
    _, d = progress(repo)
    assert d["it"]["stage"] == "計画の承認"
    assert any(x.startswith("意思決定管理表がありません") for x in d["it"]["needs"]["items"])
    r = ledger(repo, "plan-gate", "INT-001", "--approve", "--by", "STK-001")
    assert r.returncode == 1 and "意思決定管理表がありません" in r.stderr
    assert ledger(repo, "board").returncode == 0


def test_needs_are_collapsed_before_the_approval_stage(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    _, d = progress(repo)
    needs = feature_of(d, "FUNC-101")["needs"]
    assert needs["items"] and needs["collapsed"] is True


# ---- 結合テスト。機能と並行して、2行の次にやることが両方出る ----

def it_ready(root):
    assert import_plan(root, PLAN).returncode == 0
    approve(root)


def test_startable_features_are_the_same_as_the_board_recommends(repo):
    # 段0（coding-authoring）：board の▶（着手可）と「次の推奨」（先頭）と、画面の「次に着手できる」（着手できるを推奨の順に並べる）が
    # 同じ Feature・同じ順になる。FUNC-101 が閉じると、FUNC-102 が▶になる
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    mod, d = progress(repo)
    st = mod._board_state(mod._load_catalog())
    shown = [f["id"] for f in sorted(d["features"], key=lambda f: f["order"]) if f["kind"] == "startable"]
    assert shown == st["startable"] == ["FUNC-102"]
    board = ledger(repo, "board").stdout
    assert "次の推奨：FUNC-102" in board and "▶ FUNC-102" in board


def test_feature_and_integration_next_actions_both_appear(repo):
    it_ready(repo)
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    _, d = progress(repo)
    assert d["next_feature"] == "FUNC-101"
    assert d["it"]["stage"] == "実行" and d["it"]["kind"] in ("command", "decide", "idle", "blocked")
    assert d["it"]["todo"]


def test_integration_plan_missing_then_approval(repo):
    _, d = progress(repo)
    assert d["it"]["stage"] == "計画が無い"
    assert import_plan(repo, PLAN).returncode == 0
    _, d = progress(repo)
    assert (d["it"]["stage"], d["it"]["kind"]) == ("計画の承認", "decide") and "plan-gate INT-001" in d["it"]["cmd"]


def test_waiting_integration_tests_are_counted_per_feature(repo):
    it_ready(repo)
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    assert ledger(repo, "env-ready", "ENV-OIDC", "--by", "STK-001").returncode == 0
    _, d = progress(repo)
    # IT-901・903 は API-001（FUNC-101）だけ、IT-902・ST-901 は SCR-001（FUNC-102 が作り、FUNC-101 が後から足す）を待つ
    f101, f102 = feature_of(d, "FUNC-101"), feature_of(d, "FUNC-102")
    assert f101["blocks_its"] == 4 and f102["blocks_its"] == 2
    # この機能だけを待つもの：IT-901 だけ（IT-903 は決定 TBD-001 も待ち、IT-902・ST-901 は2つの機能を待つ）
    assert f101["blocks_its_only"] == 1
    assert f102["blocks_its_only"] == 0


def unimported_from(root, status):
    """FUNC-101 の計画に、結合テストへ送る観点（IT-*）を1つ置く。"""
    put(root, "functional_units", "FU-101-01", id="FU-101-01", feature_id="FUNC-101", name="n", objective="o",
        source_requirements=["REQ-001"])
    put(root, "test_cases", "IT-990", id="IT-990", functional_unit_id="FU-101-01", viewpoint="副作用", applicability="deferred",
        risk_level="medium", generation_reason="x", test_level="integration", condition="c", expected_result="e")
    put_feature(root, "FUNC-101", status=status, functional_units=["FU-101-01"], design_elements=["API-001"])


def test_integration_tests_are_counted_per_feature_by_state(repo):
    # 地図の箱の帯：その機能に関わる結合テストの状態ごとの件数（1件が使う機能のすべてに数える）
    it_ready(repo)
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    mod, d = progress(repo)
    items = mod._integration_items(mod._load_catalog())
    for fid in ("FUNC-101", "FUNC-102"):
        mine = [i for i in items if fid in i["features"]]
        assert feature_of(d, fid)["its"] == {s: sum(i["state"] == s for i in mine) for s in mod.IT_RESULT_LABELS}, fid
    assert feature_of(d, "FUNC-101")["its"]["ready"] == 1                 # IT-901 だけが前提をそろえた


def test_revision_is_due_only_for_observations_of_closed_features(repo):
    it_ready(repo)
    unimported_from(repo, "executing")
    _, d = progress(repo)
    assert d["it"]["stage"] != "計画の改訂が要る"
    assert (d["it"]["unimported_due"], d["it"]["unimported_later"]) == (0, 1)
    unimported_from(repo, "closed")
    _, d = progress(repo)
    assert d["it"]["stage"] == "計画の改訂が要る" and d["it"]["unimported_due"] == 1


def test_failure_comes_before_revision(repo):
    it_ready(repo)
    unimported_from(repo, "closed")
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    t = yaml.safe_load((repo / "ledger" / "test_cases" / "IT-901.yaml").read_text(encoding="utf-8"))
    t["execution_result"] = "failed"
    (repo / "ledger" / "test_cases" / "IT-901.yaml").write_text(yaml.safe_dump(t, allow_unicode=True), encoding="utf-8")
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    _, d = progress(repo)
    assert (d["it"]["stage"], d["it"]["kind"]) == ("実行", "blocked")
    assert "その後" in d["it"]["detail"] and "改訂" in d["it"]["detail"]


# ---- IT ごとの「実行できる」（許可）。1つずつ欠けた入力で「できない」を先に確かめる ----

def item(mod, root, tid):
    return next(i for i in mod._integration_items(mod._load_catalog()) if i["tc"]["id"] == tid)


def set_tc(root, tid, **fields):
    p = root / "ledger" / "test_cases" / f"{tid}.yaml"
    t = yaml.safe_load(p.read_text(encoding="utf-8"))
    t.update(fields)
    p.write_text(yaml.safe_dump(t, allow_unicode=True), encoding="utf-8")


def test_each_missing_condition_blocks_running(repo):
    assert import_plan(repo, PLAN).returncode == 0          # 計画は未承認
    mod = L(repo)
    assert mod._it_missing(item(mod, repo, "IT-901")) == ["elements", "env", "spec", "code"]
    approve(repo)
    mod = L(repo)
    assert mod._it_missing(item(mod, repo, "IT-901")) == ["elements", "env", "code"]
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    mod = L(repo)
    assert mod._it_missing(item(mod, repo, "IT-901")) == ["env", "code"]
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    mod = L(repo)
    assert mod._it_missing(item(mod, repo, "IT-901")) == ["code"]
    assert mod._it_missing(item(mod, repo, "IT-903")) == ["env", "code"]       # 決定（TBD-001）が未決
    set_tc(repo, "IT-901", preparation_status="implemented")
    mod = L(repo)
    assert mod._it_missing(item(mod, repo, "IT-901")) == []


def test_manual_check_needs_no_test_code(repo):
    plan = copy.deepcopy(PLAN)
    plan["test_cases"][0]["verification_method"] = "user_check"
    plan["test_tasks"][0]["checklist"][0]["verified_by"].remove("IT-901")   # 手で確かめるものは Test Task に入れない
    assert import_plan(repo, plan).returncode == 0
    approve(repo)
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    mod = L(repo)
    assert mod._it_missing(item(mod, repo, "IT-901")) == []


def test_ready_is_split_into_runnable_and_to_write(repo):
    it_ready(repo)
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001", "SCR-001"])   # SCR-001 に後から足す作業も済み
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    for env in ("ENV-DB", "ENV-OIDC"):
        assert ledger(repo, "env-ready", env, "--by", "STK-001").returncode == 0
    set_tc(repo, "IT-901", preparation_status="implemented")
    _, d = progress(repo)
    it = d["it"]
    assert it["counts"]["ready"] == it["runnable"] + it["to_write"]
    # IT-901（コードあり）と ST-901（業務シナリオは手で確かめる）が実行でき、IT-902 はコードがまだ
    assert (it["runnable"], it["to_write"]) == (2, 1)
    assert "実行できる 2 件" in it["todo"] and "テストを書く 1 件" in it["todo"]


# ---- 提出物の承認サマリー：human-gate と同じ判定で「未解決」を出す ----

@pytest.mark.parametrize("fields, blocks", [
    ({"status": "open"}, True),
    ({"status": "accepted"}, False),
    ({"status": "rejected", "reject_check": "confirmed"}, False),
    ({"status": "open", "triage": {"action": "queue_mutation"}}, False),
])
def test_report_summary_agrees_with_human_gate(repo, fields, blocks):
    put_feature(repo, "FUNC-101", status="human_review", design_elements=["API-001"])
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    put(repo, "review_findings", "RVF-003", id="RVF-003", feature_id="FUNC-101", type="gap", severity="major",
        description="d", **fields)
    mod = L(repo)
    summary = next(line for line in mod._render_feature_report("FUNC-101").splitlines() if "承認を止める未解決" in line)
    problems = mod._human_gate_problems("FUNC-101", mod.load_entity("feature", "FUNC-101"), argparse.Namespace())[0]
    gate_blocks = any(p.startswith("未解決のcritical") and "RVF-003" in p for p in problems)
    assert ("RVF-003" in summary) is blocks
    assert gate_blocks is blocks


# ---- ループの回数：記録を始める前に閉じた機能は「記録なし」（None）。0回と区別する ----

def test_loops_without_records_are_none_only_for_closed_features(repo):
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])          # 記録そのものが無いまま閉じた
    put_feature(repo, "FUNC-102", status="executing")                                    # 進行中：まだ0回
    put_task(repo, "DEV-102-01", "FUNC-102", "failed")
    put(repo, "executions", "EXEC-DEV-102-01-01", execution_id="EXEC-DEV-102-01-01", task_id="DEV-102-01", status="failed")
    put(repo, "executions", "EXEC-DEV-102-01-02", execution_id="EXEC-DEV-102-01-02", task_id="DEV-102-01", status="failed",
        total_cost_usd=0.5)
    _, d = progress(repo)
    f101, f102 = feature_of(d, "FUNC-101"), feature_of(d, "FUNC-102")
    assert (f101["loops"]["adversary"], f101["loops"]["review"]) == (None, None)
    assert (f102["loops"]["adversary"], f102["loops"]["review"]) == (0, 0)
    assert (f102["loops"]["runs"], f102["loops"]["runs_without_cost"], f102["usd"]) == (2, 1, 0.5)
    assert f102["tasks"] == [{"id": "DEV-102-01", "status": "failed", "runs": 2}]
    assert f102["history"] == ["DEV-102-01 が不合格（実行 2 回）"]
    # 記録がある閉じた機能は、回数を出す
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"], review_rounds={"feature_review": 1},
                imported_reports=[{"command": "import-adversary"}, {"command": "import-review"}])
    _, d = progress(repo)
    assert (feature_of(d, "FUNC-101")["loops"]["adversary"], feature_of(d, "FUNC-101")["loops"]["review"]) == (1, 1)


def test_review_rounds_per_point_come_from_the_records_and_the_limit_from_the_settings(repo):
    rules_path = repo / "tools" / "ledger_rules.yaml"
    rules = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    rules["headless_execution"]["max_review_rounds"] = 5          # 実物の値と違う値で、設定から読んでいることを確かめる
    rules_path.write_text(yaml.safe_dump(rules, allow_unicode=True, sort_keys=False), encoding="utf-8")
    put_feature(repo, "FUNC-101", status="executing", design_elements=["API-001"],
                review_rounds={"plan_adversary": 2, "quality_check": 1, "test_code_adversary:TST-101-01": 3})
    put_feature(repo, "FUNC-102", status="closed", design_elements=["API-002"])                    # 記録を始める前に閉じた
    _, d = progress(repo)
    live, old = feature_of(d, "FUNC-101")["loops"], feature_of(d, "FUNC-102")["loops"]
    assert live["rounds"] == {"plan_adversary": 2, "quality_check": 1, "feature_review": 0}          # Task ごとの地点は含めない
    assert live["round_limit"] == 5
    assert old["rounds"] is None and old["round_limit"] == 5


def test_the_screen_and_the_limit_check_read_the_same_limit(repo):
    mod, d = progress(repo)

    assert feature_of(d, "FUNC-101")["loops"]["round_limit"] == mod.review_round_limit()


def test_documents_are_linked_only_when_the_file_exists(repo):
    put_feature(repo, "FUNC-101", status="human_review", design_elements=["API-001"])
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    _, d = progress(repo)
    assert feature_of(d, "FUNC-101")["docs"] == []
    report = repo / "runs" / "reports" / "feature-report-FUNC-101.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("x", encoding="utf-8")
    _, d = progress(repo)
    assert feature_of(d, "FUNC-101")["docs"] == [["提出物", "../runs/reports/feature-report-FUNC-101.md"]]   # docs/ からの相対


# ---- 節目と、Feature の組ごとの依存の線（承認した版の写しから） ----

STAGED = {
    "stages": [{"id": "STG-01", "name": "土台", "goal": "全層が1本通る", "check": "最初の画面が開く"},
               {"id": "STG-02", "name": "使う側", "goal": "使う機能が動く", "check": "受入条件"}],
    "design_elements": [{"id": "API-001", "title": "API A", "scope": "in_scope"},
                        {"id": "SCR-001", "title": "画面A", "scope": "in_scope"},
                        {"id": "TBL-001", "title": "表A", "scope": "in_scope"}],
    "features": [
        {"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1, "order_reason": "x", "stage": "STG-01",
         "source_requirements": ["REQ-001"], "implements": ["API-001"], "uses": [], "effort_days": 1},
        {"feature_id": "FUNC-102", "title": "画面の機能", "scope": "in_scope", "order": 2, "order_reason": "x", "stage": "STG-02",
         "source_requirements": ["REQ-001"], "implements": ["SCR-001"], "uses": ["API-001"]},
        {"feature_id": "FUNC-103", "title": "表の機能", "scope": "in_scope", "order": 3, "order_reason": "x", "stage": "STG-02",
         "source_requirements": ["REQ-001"], "implements": ["TBL-001"], "uses": []},
    ],
}


def link(lid, src, dst, kind, strength):
    return {"id": lid, "from": src, "to": dst, "kind": kind, "strength": strength, "confidence": "medium",
            "sources": [{"type": "table", "doc": "d.md", "where": "w"}], "raise_by": "本文を読む", "note": "作った側のメモ"}


def import_staged(root, links=None, fakes=()):
    cat = root / "staged.yaml"
    cat.write_text(yaml.safe_dump(STAGED, allow_unicode=True), encoding="utf-8")
    extra = []
    if links is not None:
        lp = root / "links.yaml"
        lp.write_text(yaml.safe_dump({"links": links, "fakes": list(fakes)}, allow_unicode=True), encoding="utf-8")
        extra = ["--links", str(lp)]
    r = ledger(root, "import-catalog", str(cat), "--by", "STK-001", *extra)
    assert r.returncode == 0, r.stderr


def test_milestones_list_their_features_and_count_the_done_ones(repo):
    import_staged(repo)
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    _, d = progress(repo)
    assert [(m["id"], m["name"], m["goal"], m["check"], m["features"], m["done"]) for m in d["milestones"]] == [
        ("STG-01", "土台", "全層が1本通る", "最初の画面が開く", ["FUNC-101"], 1),
        ("STG-02", "使う側", "使う機能が動く", "受入条件", ["FUNC-102", "FUNC-103"], 0)]
    assert [(f["id"], f["milestone"], f["effort_days"]) for f in d["features"]] == [
        ("FUNC-101", "STG-01", 1), ("FUNC-102", "STG-02", None), ("FUNC-103", "STG-02", None)]


def test_a_catalog_without_milestones_has_none(repo):
    _, d = progress(repo)
    assert d["milestones"] == [] and all(f["milestone"] is None for f in d["features"])


def test_links_are_grouped_per_feature_pair_with_kinds_strengths_and_whether_they_are_dependencies(repo):
    import_staged(repo, [
        link("DEP-001", "SCR-001", "API-001", "calls", "required"),           # FUNC-102 → FUNC-101：依存になる
        link("DEP-002", "SCR-001", "API-001", "data", "replaceable"),
        link("DEP-003", "SCR-001", "API-001", "calls", "required"),
        link("DEP-004", "SCR-001", "TBL-001", "shared_state", "required"),    # FUNC-102 → FUNC-103：依存にならない
    ], fakes=[{"links": ["DEP-002"], "shape_source": "d.md 2.1", "made_by": "FUNC-102", "used_by": ["FUNC-102"]}])
    _, d = progress(repo)
    assert d["link_pairs"] == [
        {"from": "FUNC-102", "to": "FUNC-101", "relation": "strong", "dependency": True,
         "kinds": [{"kind": "calls", "required": 2, "replaceable": 0}, {"kind": "data", "required": 0, "replaceable": 1}]},
        {"from": "FUNC-102", "to": "FUNC-103", "relation": "strong", "dependency": False,
         "kinds": [{"kind": "shared_state", "required": 1, "replaceable": 0}]},
    ]
    assert d["link_labels"]["kinds"]["shared_state"] == "共有の状態"
    assert d["link_labels"]["strengths"] == {"required": "必須", "replaceable": "作り物で代えられる"}
    assert d["link_labels"]["relations"]["medium"] == "中くらい"


def test_the_relation_of_a_pair_with_one_required_call_is_medium(repo):
    import_staged(repo, [link("DEP-001", "SCR-001", "API-001", "calls", "required")])
    _, d = progress(repo)
    assert [(p["from"], p["to"], p["relation"]) for p in d["link_pairs"]] == [("FUNC-102", "FUNC-101", "medium")]


def test_links_are_none_without_an_approved_copy_and_empty_when_no_link_crosses_features(repo):
    import_staged(repo)                                                       # 線の一覧を使わない案件
    assert progress(repo)[1]["link_pairs"] is None
    inner = copy.deepcopy(STAGED)
    inner["design_elements"].append({"id": "SCR-002", "title": "画面B", "scope": "in_scope"})
    inner["features"][1]["implements"].append("SCR-002")
    cat = repo / "inner.yaml"
    cat.write_text(yaml.safe_dump(inner, allow_unicode=True), encoding="utf-8")
    lp = repo / "links.yaml"
    lp.write_text(yaml.safe_dump({"links": [link("DEP-001", "SCR-001", "SCR-002", "calls", "required")]},   # Feature の中だけの線
                                 allow_unicode=True), encoding="utf-8")
    r = ledger(repo, "import-catalog", str(cat), "--by", "STK-001", "--links", str(lp))
    assert r.returncode == 0, r.stderr
    assert progress(repo)[1]["link_pairs"] == []


# ---- コスト：1回の実行の金額は、モデルごとの記録があればその合計 ----

def test_execution_usd_prefers_model_usage(repo):
    mod = L(repo)
    assert mod._execution_usd({"model_usage": {"a": {"costUSD": 1.5}, "b": {"costUSD": 0.25}}, "total_cost_usd": 9}) == 1.75
    assert mod._execution_usd({"total_cost_usd": 2}) == 2.0
    assert mod._execution_usd({}) == 0.0
