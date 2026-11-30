# 計画の敵対検証の指摘を、計画の承認（plan-gate）までの流れに組み込む部分の回帰テスト。
#
# - import-adversary：計画の版が一致する報告だけを取り込み、指摘を台帳（review_point: plan_adversary）に登録する。
#   引用（spec_refs・plan_refs）が引用元に実在しない指摘には印を付ける。計画の各要素の指紋と、周回を記録する。
# - triage-adversary：仕分けの語彙を固定し、rejectには「どの手順で食い違ったか」を、design_gapには登録済みのTBD・DECを必須にする。
# - 致命的・重要のrejectは、別のエージェントの確認を通るまで、plan-gateを止める。
# - plan-gateは、今の計画に対する敵対検証が無い・仕分けが無い・未解決の致命的・重要がある、のどれかで止まる。
#   --checkは記録せずに検査だけを出す。--accept-majorは登録済みのTBDを必須にする。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
from conftest import load_ledger, seed_fact_check, with_pattern_choice  # noqa: E402

ledger_mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_triage")

REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 一覧の既定の並びは締切日の昇順とする | 選択 | 2026-10-01 | STK-004 | 個別承認 | 承認済み（2026-10-01・STK-004） | API-999 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 設計の決定待ちの食い違い | STK-004 | 次の工程 | Open（2026-10-07） | FUNC-100 |
"""
DESIGN_PATH = Path("docs/04_Design/02_Detail/処理詳細設計.md")
DESIGN = "# 処理詳細設計\n\n## API-100\n\n当日は日本時間で判定する。空の入力は422とする。\n"


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    run(tmp_path, "init")
    for path, text in ((REGISTER_PATH, REGISTER), (DESIGN_PATH, DESIGN)):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    seed(tmp_path)
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *with_pattern_choice(args)],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def seed(root: Path, feature_id: str = "FUNC-100") -> None:
    write_yaml(root / "ledger" / "features" / f"{feature_id}.yaml", {
        "feature_id": feature_id, "title": "テスト機能", "status": "planning", "plan_version": 2,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"],
        "unit_spec": {"path": "docs/06_Testing/01_Unit/x.md", "plan_version": 2},
    })
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", {
        "id": "FU-100-01", "feature_id": feature_id, "name": "当日の判定",
        "conditions": ["当日は日本時間で判定する"],
    })
    write_yaml(root / "ledger" / "tasks" / "DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": feature_id, "title": "実装", "objective": "当日の判定",
        "status": "blocked", "execution_mode": "headless", "functional_units": ["FU-100-01"],
        "checklist": [{"id": "DEV-100-01-C01", "required": True, "verified_by": ["UT-100"]}],
    })
    write_yaml(root / "ledger" / "tasks" / "TST-100-01.yaml", {
        "id": "TST-100-01", "feature_id": feature_id, "title": "テスト", "objective": "テスト",
        "status": "ready", "execution_mode": "headless", "functional_units": ["FU-100-01"],
        "checklist": [{"id": "TST-100-01-C01", "required": True, "verified_by": ["UT-100"]}],
    })
    write_yaml(root / "ledger" / "test_cases" / "UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "時間", "applicability": "applicable",
        "risk_level": "high", "condition": "システム日時を正午に固定する", "expected_result": "当日の日付が出る",
        "test_level": "unit",
    })


def adversary_report(plan_version: int = 2, findings: list | None = None) -> dict:
    if findings is None:
        findings = [
            {"kind": "passing_mutant", "severity": "major", "targets": ["FU-100-01", "UT-100"],
             "summary": "UTCの日付で求める実装が通る", "counterexample": "UTCの日付を使う実装",
             "spec_refs": [{"ref": "docs/04_Design/02_Detail/処理詳細設計.md API-100", "quote": "当日は日本時間で判定する"}],
             "passing_cases": ["UT-100"], "why_passes": "正午に固定している"},
            {"kind": "spec_gap", "severity": "minor", "targets": ["FU-100-01"],
             "summary": "空と未指定の区別が無い", "counterexample": "空文字列を送る",
             "spec_refs": [{"ref": "FU-100-01", "quote": "存在しない文言をここに書く"}]},
        ]
    return {"feature_id": "FUNC-100", "plan_version": plan_version, "findings": findings}


def import_report(root: Path, report: dict) -> subprocess.CompletedProcess:
    path = root / "runs" / "reports" / "adversary-FUNC-100.yaml"
    write_yaml(path, report)
    return run(root, "import-adversary", str(path))


def findings(root: Path) -> dict[str, dict]:
    return {p.stem: read_yaml(p) for p in sorted((root / "ledger" / "review_findings").glob("RVF-*.yaml"))}


# ---------- import-adversary ----------

def test_import_rejects_report_for_another_plan_version(repo: Path):
    result = import_report(repo, adversary_report(plan_version=1))
    assert result.returncode == 1
    assert not findings(repo)


def test_import_registers_findings_checks_quotes_and_records_fingerprints(repo: Path):
    result = import_report(repo, adversary_report())
    assert result.returncode == 0, result.stderr
    fs = findings(repo)
    assert len(fs) == 2
    assert {f["review_point"] for f in fs.values()} == {"plan_adversary"}
    by_kind = {f["type"]: f for f in fs.values()}
    assert not by_kind["passing_mutant"].get("quote_not_found")
    assert by_kind["spec_gap"]["quote_not_found"] is True
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "planning"
    assert feature["adversary"]["checked_version"] == 2
    assert set(feature["adversary"]["fingerprints"]) == {"FU-100-01", "DEV-100-01", "TST-100-01", "UT-100"}
    assert feature["review_rounds"]["plan_adversary"] == 1


# ---------- triage-adversary ----------

def _ids(repo: Path) -> dict[str, str]:
    return {f["type"]: rid for rid, f in findings(repo).items()}


def test_triage_rejects_unknown_action_and_reject_without_step(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    assert run(repo, "triage-adversary", rid, "--action", "ignore", "--reason", "x").returncode != 0
    assert run(repo, "triage-adversary", rid, "--action", "reject", "--reason", "違うと思う").returncode == 1
    assert run(repo, "triage-adversary", rid, "--action", "design_gap", "--reason", "設計に無い", "--ref", "TBD-999").returncode == 1
    assert "triage" not in findings(repo)[rid]


def test_reject_of_major_waits_for_check(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    seed_fact_check(repo, rid, "holds")      # 事実確認は「反例は成り立つ」：仕分けの後の確認（verify-rejects）が残る
    result = run(repo, "triage-adversary", rid, "--action", "reject",
                 "--reason", "手順4：UT-100の期待結果『当日の日付が出る』は、0時台を含めて確かめる別のTest Caseで落ちる")
    assert result.returncode == 0, result.stderr
    f = findings(repo)[rid]
    assert f["status"] == "rejected"
    assert f["triage"]["action"] == "reject"
    assert f["reject_check"] == "pending"


# ---------- 事実確認（run-fact-check の記録 FCK-*）が仕分けの前提 ----------
# 致命的・重要の指摘は、今の指摘・現物に対する事実確認の記録が無ければ、仕分けを受け付けない。拒否される側を先に確かめる。

REJECT_REASON = "手順4：UT-100の期待結果『当日の日付が出る』は、0時台を含めて確かめる別のTest Caseで落ちる"


def test_triage_of_a_major_finding_without_a_fact_check_is_refused(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    for action, reason in (("fix_test_design", "直す"), ("reject", REJECT_REASON)):
        result = run(repo, "triage-adversary", rid, "--action", action, "--reason", reason)
        assert result.returncode == 1 and "run-fact-check FUNC-100" in result.stderr
    assert "triage" not in findings(repo)[rid] and findings(repo)[rid]["status"] == "open"


def test_a_fact_check_made_before_the_cited_design_changed_does_not_count(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    fck = seed_fact_check(repo, rid)
    (repo / DESIGN_PATH).write_text(DESIGN + "\n## API-100 補足\n\n当日は利用者の時間帯で判定する。\n", encoding="utf-8")
    result = run(repo, "triage-adversary", rid, "--action", "fix_test_design", "--reason", "直す")
    assert result.returncode == 1 and fck in result.stderr and "変わっています" in result.stderr
    seed_fact_check(repo, rid)                                            # 今の現物で確かめ直すと通る
    assert run(repo, "triage-adversary", rid, "--action", "fix_test_design", "--reason", "直す").returncode == 0


def test_retriaging_after_the_source_changed_points_at_the_single_finding(repo: Path):
    # 仕分け済みの指摘は run-fact-check <FUNC> の既定の対象（仕分けの前）に入らないので、案内は --finding で1件を指す
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    first = run(repo, "triage-adversary", rid, "--action", "fix_test_design", "--reason", "直す")
    assert first.returncode == 1 and "--finding" not in first.stderr
    seed_fact_check(repo, rid)
    assert run(repo, "triage-adversary", rid, "--action", "fix_test_design", "--reason", "直す").returncode == 0
    (repo / DESIGN_PATH).write_text(DESIGN + "\n## API-100 補足\n\n当日は利用者の時間帯で判定する。\n", encoding="utf-8")
    again = run(repo, "triage-adversary", rid, "--action", "reject", "--reason", REJECT_REASON)
    assert again.returncode == 1 and f"run-fact-check FUNC-100 --finding {rid}" in again.stderr


def test_a_minor_finding_is_triaged_without_a_fact_check(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["spec_gap"]
    assert run(repo, "triage-adversary", rid, "--action", "fix_plan", "--reason", "直す").returncode == 0
    assert "fact_check" not in findings(repo)[rid]["triage"]


def test_the_triage_records_which_fact_check_it_read(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    fck = seed_fact_check(repo, rid)
    assert run(repo, "triage-adversary", rid, "--action", "fix_test_design", "--reason", "直す").returncode == 0
    assert findings(repo)[rid]["triage"]["fact_check"] == fck


def test_a_person_can_triage_without_a_fact_check_and_the_reason_is_kept(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    result = run(repo, "triage-adversary", rid, "--action", "reject", "--reason", REJECT_REASON,
                 "--without-fact-check", "事実確認が2回とも書式の失敗で止まった", "--by", "STK-001")
    assert result.returncode == 0, result.stderr
    f = findings(repo)[rid]
    assert f["triage"]["fact_check_waived"] == "事実確認が2回とも書式の失敗で止まった"
    assert f["triage"]["fact_check_waived_by"] == "STK-001"
    assert f["reject_check"] == "pending"                                # 事実確認が無いので、仕分けの後の確認が残る


def test_triage_without_a_fact_check_needs_the_person_who_decided(repo: Path):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    result = run(repo, "triage-adversary", rid, "--action", "reject", "--reason", REJECT_REASON,
                 "--without-fact-check", "事実確認が2回とも書式の失敗で止まった")
    assert result.returncode == 1
    assert "--by" in result.stderr
    assert "triage" not in findings(repo)[rid]                           # 仕分けは記録されない


def test_a_reject_that_the_fact_check_supports_is_confirmed_without_verify_rejects(repo: Path):
    import_report(repo, adversary_report())
    ids = _ids(repo)
    rid = ids["passing_mutant"]
    fck = seed_fact_check(repo, rid, "does_not_hold")
    result = run(repo, "triage-adversary", rid, "--action", "reject", "--reason", REJECT_REASON)
    assert result.returncode == 0, result.stderr
    f = findings(repo)[rid]
    assert (f["status"], f["reject_check"]) == ("rejected", "confirmed")
    assert f["reject_check_history"][-1]["source"] == fck and f["reject_check_history"][-1]["verdict"] == "finding_is_wrong"
    run(repo, "triage-adversary", ids["spec_gap"], "--action", "fix_plan", "--reason", "直す")
    check = run(repo, "plan-gate", "FUNC-100", "--check")
    assert "verify-rejects" not in check.stdout + check.stderr           # 確かめていない「採らない」として止めない


def test_a_reject_once_overturned_by_verify_rejects_is_not_confirmed_by_the_fact_check(repo: Path):
    # 仕分けの後の確認（別の目）が「指摘は正しい」とした指摘を、もう一度 reject にしたとき、事実確認（別の目）が「成り立たない」でも、
    # 2つの確認が食い違うので、確認済みにしない
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    path = repo / "ledger" / "review_findings" / f"{rid}.yaml"
    finding = read_yaml(path)
    finding["reject_check_history"] = [{"verdict": "finding_is_correct", "evidence": "落とさない", "at": "2026-11-08T00:00:00+09:00"}]
    write_yaml(path, finding)
    seed_fact_check(repo, rid, "does_not_hold")
    assert run(repo, "triage-adversary", rid, "--action", "reject", "--reason", REJECT_REASON).returncode == 0
    assert findings(repo)[rid]["reject_check"] == "pending"


@pytest.mark.parametrize("verdict", ["holds", "cannot_tell"])
def test_a_reject_against_the_fact_check_still_waits_for_verify_rejects(repo: Path, verdict: str):
    import_report(repo, adversary_report())
    rid = _ids(repo)["passing_mutant"]
    seed_fact_check(repo, rid, verdict)
    assert run(repo, "triage-adversary", rid, "--action", "reject", "--reason", REJECT_REASON).returncode == 0
    f = findings(repo)[rid]
    assert f["reject_check"] == "pending" and "reject_check_history" not in f


def test_apply_reject_check_reopens_when_finding_is_correct(tmp_path, monkeypatch):
    findings_dir = tmp_path / "review_findings"
    findings_dir.mkdir()
    monkeypatch.setitem(ledger_mod.ENTITY_DIRS, "review_finding", findings_dir)
    for rid in ("RVF-001", "RVF-002"):
        (findings_dir / f"{rid}.yaml").write_text(yaml.safe_dump({
            "id": rid, "feature_id": "FUNC-100", "type": "passing_mutant", "severity": "major", "status": "rejected",
            "review_point": "plan_adversary", "reject_check": "pending",
            "triage": {"action": "reject", "reason": "手順4：…"}}, allow_unicode=True), encoding="utf-8")
    ledger_mod._apply_reject_check({"feature_id": "FUNC-100", "results": [
        {"finding_id": "RVF-001", "verdict": "finding_is_wrong", "evidence": "期待結果が落とす"},
        {"finding_id": "RVF-002", "verdict": "finding_is_correct", "evidence": "落とさない"},
    ]})
    f1 = yaml.safe_load((findings_dir / "RVF-001.yaml").read_text(encoding="utf-8"))
    f2 = yaml.safe_load((findings_dir / "RVF-002.yaml").read_text(encoding="utf-8"))
    assert f1["reject_check"] == "confirmed" and f1["status"] == "rejected"
    assert f2["status"] == "open" and "triage" not in f2 and f2["reject_check"] == "overturned"


# ---------- plan-gate ----------

def test_plan_gate_check_reports_missing_adversary_without_recording(repo: Path):
    result = run(repo, "plan-gate", "FUNC-100", "--check")
    assert result.returncode == 1
    assert "敵対検証" in result.stdout + result.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "planning" and not feature.get("plan_gates")


def test_plan_gate_blocks_untriaged_open_major_and_pending_reject(repo: Path):
    import_report(repo, adversary_report())
    ids = _ids(repo)
    approve = ("plan-gate", "FUNC-100", "--approve", "--by", "STK-004")
    assert run(repo, *approve).returncode == 1                       # 仕分けが無い
    seed_fact_check(repo, ids["passing_mutant"])
    run(repo, "triage-adversary", ids["spec_gap"], "--action", "fix_plan", "--reason", "計画に空入力を足す")
    assert run(repo, "triage-adversary", ids["passing_mutant"], "--action", "fix_test_design", "--reason", "0時台のTest Caseを足す").returncode == 0
    blocked = run(repo, *approve)
    assert blocked.returncode == 1 and ids["passing_mutant"] in blocked.stderr   # 未解決の重要
    assert ids["spec_gap"] not in blocked.stderr                                 # 軽微は仕分けがあれば止めない


def test_plan_gate_accepts_major_only_with_registered_tbd(repo: Path):
    import_report(repo, adversary_report())
    ids = _ids(repo)
    seed_fact_check(repo, ids["passing_mutant"])
    for rid in ids.values():
        assert run(repo, "triage-adversary", rid, "--action", "fix_plan", "--reason", "直す").returncode == 0
    rid = ids["passing_mutant"]
    assert run(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004", "--accept-major", rid).returncode == 1
    ok = run(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004",
             "--accept-major", rid, "--accept-major-ref", "TBD-001")
    assert ok.returncode == 0, ok.stderr
    feature = read_yaml(repo / "ledger" / "features" / "FUNC-100.yaml")
    assert feature["status"] == "executing"
    assert feature.get("review_rounds", {}) == {}                      # 計画の承認で周回を0に戻す
    f = findings(repo)[rid]
    assert f["status"] == "accepted" and f["accepted_ref"] == "TBD-001"


def test_plan_gate_blocks_reject_until_checked(repo: Path):
    import_report(repo, adversary_report())
    ids = _ids(repo)
    run(repo, "triage-adversary", ids["spec_gap"], "--action", "fix_plan", "--reason", "直す")
    seed_fact_check(repo, ids["passing_mutant"], "cannot_tell")
    assert run(repo, "triage-adversary", ids["passing_mutant"], "--action", "reject", "--reason", "手順4：反例が落ちる").returncode == 0
    blocked = run(repo, "plan-gate", "FUNC-100", "--approve", "--by", "STK-004")
    assert blocked.returncode == 1 and "verify-rejects" in blocked.stderr


def test_unit_spec_shows_adversary_section(repo: Path):
    import_report(repo, adversary_report())
    ids = _ids(repo)
    run(repo, "triage-adversary", ids["spec_gap"], "--action", "fix_plan", "--reason", "計画に空入力を足す")
    assert run(repo, "unit-spec", "FUNC-100").returncode == 0
    text = next((repo / "docs" / "06_Testing" / "01_Unit").glob("*FUNC-100*.md")).read_text(encoding="utf-8")
    assert "敵対検証の結果と扱い" in text
    assert ids["spec_gap"] in text and "計画に空入力を足す" in text


# ---------- 引用の照合：実データ（FUNC-004の45件）で見つかった誤警報 ----------
# エージェントが実際に書く参照の形：チェックリスト項目のID（Taskの台帳ファイルの中にある）、台帳ファイルのパス、
# Markdownの表の`\|`、文書名とIDを組み合わせた自由な書き方。いずれも引用は実在するので、印を付けない。

def _spec_gap(ref: str, quote: str) -> dict:
    return {"kind": "spec_gap", "severity": "minor", "targets": ["FU-100-01"], "summary": f"確認用（{ref}）",
            "counterexample": "確認用", "spec_refs": [{"ref": ref, "quote": quote}]}


@pytest.mark.parametrize("ref, quote", [
    ("DEV-100-01-C01", "当日の判定"),                                            # チェックリスト項目のID → Taskの台帳ファイル
    ("ledger/tasks/DEV-100-01.yaml DEV-100-01-C01", "当日の判定"),                # 台帳ファイルのパス＋項目のID
    ("docs/04_Design/02_Detail/表.md API-200", "`a`|`b`（必須）"),               # 表の中の`\|`は`|`と同じ
    ("処理詳細設計 4.x API-100（入力）", "当日は日本時間で判定する"),               # 文書名とIDの自由な書き方
])
def test_quotes_in_the_forms_agents_actually_write_are_not_marked(repo: Path, ref: str, quote: str):
    (repo / "docs" / "04_Design" / "02_Detail" / "表.md").write_text("| 項目 | `a`\\|`b`（必須） |\n", encoding="utf-8")
    result = import_report(repo, adversary_report(findings=[_spec_gap(ref, quote)]))
    assert result.returncode == 0, result.stderr
    (finding,) = findings(repo).values()
    assert not finding.get("quote_not_found"), finding.get("quote_not_found_refs")


@pytest.mark.parametrize("ref, quote", [
    ("DEV-100-01-C01", "計画に書かれていない文言"),
    ("docs/04_Design/02_Detail/表.md API-200", "`a`|`c`（必須）"),
    ("処理詳細設計 4.x API-100（入力）", "設計に無い文言"),
    ("DEV-100-99-C01", "当日の判定"),                                            # 存在しないTask
])
def test_quotes_that_really_are_missing_are_still_marked(repo: Path, ref: str, quote: str):
    (repo / "docs" / "04_Design" / "02_Detail" / "表.md").write_text("| 項目 | `a`\\|`b`（必須） |\n", encoding="utf-8")
    import_report(repo, adversary_report(findings=[_spec_gap(ref, quote)]))
    (finding,) = findings(repo).values()
    assert finding.get("quote_not_found") is True


# ---------- 「採らない」の確認の履歴を、単体テスト仕様書の節に出す ----------
# 確認で「指摘は正しい」とされ、採らないを取り消して仕分けをやり直すと、確認の状態（reject_check）は消える。
# 履歴（reject_check_history）は指摘に残るので、節にも出す（どの指摘が、誰の確認で、なぜ取り消されたかを提出物で読めるように）。

def test_unit_spec_keeps_the_reject_check_history_after_the_triage_is_redone(repo: Path):
    import_report(repo, adversary_report())
    ids = _ids(repo)
    rid = ids["passing_mutant"]
    path = repo / "ledger" / "review_findings" / f"{rid}.yaml"
    finding = read_yaml(path)
    finding["reject_check_history"] = [{"verdict": "finding_is_correct", "at": "2026-10-08T00:25:13+09:00",
                                        "evidence": "UT-444は3種のみで、終了・取消の行を用意しない"}]
    write_yaml(path, finding)
    seed_fact_check(repo, rid)
    assert run(repo, "triage-adversary", rid, "--action", "fix_test_design", "--reason", "テスト設計を直す").returncode == 0
    assert run(repo, "unit-spec", "FUNC-100").returncode == 0
    text = next((repo / "docs" / "06_Testing" / "01_Unit").glob("*FUNC-100*.md")).read_text(encoding="utf-8")
    assert "「採らない」の確認の履歴" in text
    assert rid in text.split("「採らない」の確認の履歴")[1]
    assert "指摘は正しい" in text and "採らないを取り消し" in text
    assert "UT-444は3種のみで、終了・取消の行を用意しない" in text


def test_unit_spec_has_no_reject_check_history_when_there_is_none(repo: Path):
    import_report(repo, adversary_report())
    assert run(repo, "unit-spec", "FUNC-100").returncode == 0
    text = next((repo / "docs" / "06_Testing" / "01_Unit").glob("*FUNC-100*.md")).read_text(encoding="utf-8")
    assert "「採らない」の確認の履歴" not in text
