# 指摘の事実確認（ledger.py run-fact-check と、台帳の記録 FCK-*）の回帰テスト。
#
# - 判定の語彙（反例が成り立つか）は Schema が正本。人に示す言い方・2つの Schema が同じ語彙を持つ。
# - 依頼文に渡すのは指摘の中身だけ（仕分け・理由・状態を渡さない）。指紋も同じ中身と、引く記述の今の中身から作る。
# - 指紋が同じ記録があれば、起動しない（使い回す）。指摘か引く記述が変われば、確かめ直す。
# - 報告の書式が合わなければ、理由を添えて1回だけ起動し直す（実行のエラー終了はやり直さない）。2回とも合わなければ記録しない。
# - 対象は、仕分けの前の致命的・重要（--include-minor で軽微も）。確かめる反例の無い unverified は対象にしない。
# - 過去の指摘を読ませない役は、事実確認の記録も読めない（Hook の規則）。
import argparse
import json
import types
from pathlib import Path

import pytest
import yaml

from conftest import copy_agents, copy_tools, load_ledger, patch_ledger

REAL_ROOT = Path(__file__).resolve().parents[2]
FEATURE = "FUNC-100"
DESIGN_PATH = Path("docs/04_Design/02_Detail/処理詳細設計.md")
DESIGN = "# 処理詳細設計\n\n## API-100\n\n当日は日本時間で判定する。\n"
TEST_FILE = Path("src/backend/tests/test_a.py")


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def put_finding(root: Path, fid: str, **overrides) -> None:
    data = {"id": fid, "feature_id": FEATURE, "review_point": "plan_adversary", "plan_version": 2, "type": "passing_mutant",
            "severity": "major", "status": "open", "description": "UTCの日付で求める実装が通る",
            "counterexample": "当日をUTCの日付で求める実装", "why_passes": "正午に固定している",
            "spec_refs": [{"ref": f"{DESIGN_PATH.as_posix()} API-100", "quote": "当日は日本時間で判定する"}],
            "passing_cases": ["UT-100"], "targets": ["FU-100-01", "UT-100"]}
    data.update(overrides)
    write_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml", data)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    copy_tools(tmp_path / "tools")
    copy_agents(tmp_path, "fact-checker")
    (tmp_path / DESIGN_PATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / DESIGN_PATH).write_text(DESIGN, encoding="utf-8")
    (tmp_path / TEST_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / TEST_FILE).write_text("def test_a():\n    assert today()\n", encoding="utf-8")
    write_yaml(tmp_path / "ledger" / "features" / f"{FEATURE}.yaml",
               {"feature_id": FEATURE, "title": "テスト機能", "status": "planning", "plan_version": 2, "functional_units": ["FU-100-01"]})
    write_yaml(tmp_path / "ledger" / "functional_units" / "FU-100-01.yaml", {"id": "FU-100-01", "feature_id": FEATURE, "name": "当日の判定"})
    write_yaml(tmp_path / "ledger" / "test_cases" / "UT-100.yaml",
               {"id": "UT-100", "functional_unit_id": "FU-100-01", "condition": "正午に固定する", "expected_result": "当日の日付が出る"})
    put_finding(tmp_path, "RVF-001")
    return tmp_path


def load(root: Path):
    return load_ledger(root / "tools" / "ledger.py", f"ledger_fact_check_{abs(hash(str(root)))}")


def report_yaml(fid: str = "RVF-001", holds: str = "does_not_hold", **extra) -> str:
    data = {"finding_id": fid, "counterexample_holds": holds, "evidence": "UT-101 が 0時台を確かめる（ledger/test_cases/UT-101.yaml）",
            "side_facts": [{"fact": "計画の文面に時刻の基準が書かれていない", "evidence": "FU-100-01 の conditions"}],
            "alternative_views": "なし（同じ基準の別の記述を探した）"}
    data.update(extra)
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def fake_claude(monkeypatch, mod, results: list) -> list[str]:
    """claude -p の起動を差し替え、渡された依頼文を記録する。results は応答の文（YAML のコードブロックを含む）か、
    エラー終了にする印（None）の並び。足りなくなったら失敗にする（起動の回数を確かめるため）。"""
    prompts: list[str] = []

    def run_tree(cmd, **kw):
        prompts.append(kw.get("input_text", ""))
        assert results, "想定より多く起動しました"
        text = results.pop(0)
        payload = ({"is_error": True, "result": "失敗", "total_cost_usd": 0.01} if text is None
                   else {"is_error": False, "result": text, "total_cost_usd": 0.2, "num_turns": 5, "session_id": "s"})
        return types.SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0)

    patch_ledger(monkeypatch, mod, "_run_tree", run_tree)
    return prompts


def block(text: str) -> str:
    return "調べた結果です。\n```yaml\n" + text + "```\n"


def run_check(mod, include_minor: bool = False, finding: str | None = None) -> int:
    return mod.cmd_run_fact_check(argparse.Namespace(feature_id=FEATURE, include_minor=include_minor, finding=finding))


def records(root: Path) -> list[dict]:
    return [read_yaml(p) for p in sorted((root / "ledger" / "fact_checks").glob("FCK-*.yaml"))]


# ---------- 語彙と、渡す中身 ----------

def test_the_verdict_vocabulary_is_the_schemas():
    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_fact_check_vocab")
    schemas = REAL_ROOT / "tools" / "schemas"
    report = json.loads((schemas / "fact_check_report.schema.json").read_text(encoding="utf-8"))
    entity = json.loads((schemas / "fact_check.schema.json").read_text(encoding="utf-8"))
    enum = report["properties"]["counterexample_holds"]["enum"]
    assert enum == entity["properties"]["counterexample_holds"]["enum"]
    assert list(mod.VERDICT_LABELS) == enum
    assert (mod.HOLDS, mod.DOES_NOT_HOLD, mod.CANNOT_TELL) == tuple(enum)


def test_the_verdict_labels_are_the_same_in_the_schema_and_the_skill():
    # 人に示す言い方（VERDICT_LABELS）を、Schema の説明（レビュアーへの語彙の説明）と Skill の列挙が同じ組で持つ
    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_fact_check_labels")
    description = json.loads((REAL_ROOT / "tools" / "schemas" / "fact_check_report.schema.json").read_text(encoding="utf-8")
                             )["properties"]["counterexample_holds"]["description"]
    skill = (REAL_ROOT / ".claude" / "skills" / "claim-verification" / "SKILL.md").read_text(encoding="utf-8")
    for value, label in mod.VERDICT_LABELS.items():
        assert f"{value}={label}" in description
        assert f"`{value}`（{label}）" in skill


def test_the_latest_record_is_chosen_by_number_not_by_text():
    # 「FCK-1000」は文字列では「FCK-999」より小さいが、新しい
    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_fact_check_order")
    older, newer = {"id": "FCK-999", "finding_id": "RVF-001"}, {"id": "FCK-1000", "finding_id": "RVF-001"}
    assert mod.latest_fact_check("RVF-001", [newer, older]) is newer
    assert mod.latest_fact_check("RVF-001", [older, newer]) is newer


def test_the_claim_leaves_out_the_triage_and_the_ledgers_own_fields(repo: Path):
    mod = load(repo)
    rf = read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")
    rf.update({"triage": {"action": "reject", "reason": "手順4：違う"}, "reject_check": "pending", "quote_not_found": True,
               "resolution": "直した", "accepted_by": "STK-1"})
    claim = mod.finding_claim(rf)
    assert {"type", "severity", "description", "counterexample", "spec_refs", "passing_cases", "why_passes", "targets"} <= set(claim)
    assert not {"triage", "status", "reject_check", "quote_not_found", "resolution", "accepted_by", "id", "feature_id",
                "plan_version", "review_point"} & set(claim)


def test_the_fingerprint_follows_the_claim_and_the_cited_sources_only(repo: Path):
    mod = load(repo)
    path = repo / "ledger" / "review_findings" / "RVF-001.yaml"
    rf = read_yaml(path)
    base = mod.fact_check_fingerprint(rf)
    assert mod.fact_check_fingerprint({**rf, "status": "rejected", "triage": {"action": "reject"}, "reject_check": "pending"}) == base
    assert mod.fact_check_fingerprint({**rf, "counterexample": "別の実装"}) != base
    (repo / DESIGN_PATH).write_text(DESIGN + "\n補足：当日は利用者の時間帯で判定する。\n", encoding="utf-8")   # 引く設計が変わる
    assert mod.fact_check_fingerprint(rf) != base
    (repo / DESIGN_PATH).write_text(DESIGN, encoding="utf-8")
    assert mod.fact_check_fingerprint(rf) == base
    write_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml",                                       # 通ってしまう Test Case が変わる
               {"id": "UT-100", "functional_unit_id": "FU-100-01", "condition": "0時に固定する", "expected_result": "当日の日付が出る"})
    assert mod.fact_check_fingerprint(rf) != base


def test_the_fingerprint_ignores_the_ledgers_own_fields_of_a_cited_plan_entity(repo: Path):
    # Task の状態・実行結果が変わっただけで、確かめ直しにしない（計画の中身が変わったときだけ）
    task = {"id": "DEV-100-01", "feature_id": FEATURE, "title": "実装", "objective": "当日の判定", "status": "ready",
            "functional_units": ["FU-100-01"], "checklist": [{"id": "DEV-100-01-C01", "description": "当日を日本時間で求める"}]}
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", task)
    mod = load(repo)
    rf = {"id": "RVF-002", "type": "plan_deviation", "severity": "major", "description": "計画が設計と食い違う",
          "plan_refs": [{"ref": "ledger/tasks/DEV-100-01.yaml DEV-100-01-C01", "quote": "当日を日本時間で求める"}],
          "targets": ["DEV-100-01"]}
    base = mod.fact_check_fingerprint(rf)
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", {**task, "status": "running", "execution_result": "passed"})
    assert mod.fact_check_fingerprint(rf) == base
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml",
               {**task, "checklist": [{"id": "DEV-100-01-C01", "description": "当日をUTCで求める"}]})
    assert mod.fact_check_fingerprint(rf) != base


def test_the_fingerprint_follows_the_cited_test_code(repo: Path):
    mod = load(repo)
    rf = {"id": "RVF-002", "type": "weak_assertion", "severity": "major", "description": "緩い断言",
          "test_refs": [{"file": TEST_FILE.as_posix(), "line": 2}]}
    base = mod.fact_check_fingerprint(rf)
    (repo / TEST_FILE).write_text("def test_a():\n    assert today() == JST_TODAY\n", encoding="utf-8")
    assert mod.fact_check_fingerprint(rf) != base


# ---------- run-fact-check ----------

def test_a_finding_is_checked_once_and_recorded_without_the_triage_in_the_prompt(repo: Path, monkeypatch):
    put_finding(repo, "RVF-001", triage=None)   # 仕分けの前
    mod = load(repo)
    prompts = fake_claude(monkeypatch, mod, [block(report_yaml())])
    assert run_check(mod) == 0
    (rec,) = records(repo)
    assert (rec["id"], rec["finding_id"], rec["counterexample_holds"], rec["attempts"]) == ("FCK-001", "RVF-001", "does_not_hold", 1)
    assert rec["side_facts"][0]["fact"] == "計画の文面に時刻の基準が書かれていない"
    assert rec["fingerprint"] == mod.fact_check_fingerprint(read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml"))
    assert not mod.validate_against_schema(rec, "fact_check", "fact_check")
    (prompt,) = prompts
    assert "当日をUTCの日付で求める実装" in prompt and "holds・does_not_hold・cannot_tell" in prompt
    assert "triage" not in prompt and "plan_adversary" not in prompt


def test_the_prompt_does_not_carry_the_main_sessions_view(repo: Path, monkeypatch):
    # 仕分けた後の指摘を --finding で確かめ直すときも、仕分け・理由・確認の結果は渡さない
    put_finding(repo, "RVF-001", status="rejected", triage={"action": "reject", "reason": "手順4：別のTest Caseが落とす"},
                reject_check="pending")
    mod = load(repo)
    prompts = fake_claude(monkeypatch, mod, [block(report_yaml())])
    assert run_check(mod, finding="RVF-001") == 0
    assert "手順4" not in prompts[0] and "reject" not in prompts[0] and "pending" not in prompts[0]


def test_the_same_finding_and_sources_are_not_checked_again(repo: Path, monkeypatch):
    mod = load(repo)
    fake_claude(monkeypatch, mod, [block(report_yaml())])
    assert run_check(mod) == 0
    fake_claude(monkeypatch, mod, [])                       # 起動したら失敗する
    assert run_check(mod) == 0
    assert len(records(repo)) == 1


def test_a_changed_source_is_checked_again_and_kept_as_a_new_record(repo: Path, monkeypatch):
    mod = load(repo)
    fake_claude(monkeypatch, mod, [block(report_yaml())])
    assert run_check(mod) == 0
    (repo / DESIGN_PATH).write_text(DESIGN + "\n補足：当日は利用者の時間帯で判定する。\n", encoding="utf-8")
    fake_claude(monkeypatch, mod, [block(report_yaml(holds="holds"))])
    assert run_check(mod) == 0
    assert [(r["id"], r["counterexample_holds"]) for r in records(repo)] == [("FCK-001", "does_not_hold"), ("FCK-002", "holds")]
    rf = read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")
    assert mod.current_fact_check(rf)["id"] == "FCK-002"


BROKEN_YAML = ("finding_id: RVF-001\ncounterexample_holds: does_not_hold\nevidence: 根拠: UT-101 が落とす\n"
               "side_facts: []\nalternative_views: なし\n")   # 引用符の無いコロン（順0 で 20% あった書式の失敗）


def test_a_report_that_cannot_be_read_is_retried_once_with_the_reason(repo: Path, monkeypatch):
    mod = load(repo)
    prompts = fake_claude(monkeypatch, mod, [block(BROKEN_YAML), block(report_yaml())])
    assert run_check(mod) == 0
    (rec,) = records(repo)
    assert rec["attempts"] == 2
    assert len(prompts) == 2 and "やり直し" in prompts[1] and "YAMLとして読み込めません" in prompts[1]
    assert prompts[1].startswith(prompts[0])               # 同じ依頼に、理由を足しただけ
    reports = repo / "runs" / "reports"
    assert (reports / "fact-check-RVF-001-exec.yaml").exists() and (reports / "fact-check-RVF-001-exec-retry1.yaml").exists()


def test_a_report_off_the_schema_is_retried_and_the_old_invalid_file_goes(repo: Path, monkeypatch):
    mod = load(repo)
    prompts = fake_claude(monkeypatch, mod, [block(report_yaml(holds="一部成立")), block(report_yaml())])
    assert run_check(mod) == 0
    assert "Schema" in prompts[1] and "一部成立" in prompts[1]
    assert not (repo / "runs" / "reports" / "fact-check-RVF-001.invalid.yaml").exists()
    assert records(repo)[0]["attempts"] == 2


def test_two_unreadable_reports_record_nothing(repo: Path, monkeypatch):
    mod = load(repo)
    prompts = fake_claude(monkeypatch, mod, [block(BROKEN_YAML), block(report_yaml(holds="一部成立"))])
    assert run_check(mod) == 1
    assert len(prompts) == 2 and records(repo) == []


def test_a_failed_run_is_not_retried(repo: Path, monkeypatch):
    mod = load(repo)
    prompts = fake_claude(monkeypatch, mod, [None])
    assert run_check(mod) == 1
    assert len(prompts) == 1 and records(repo) == []


def test_a_report_for_another_finding_is_not_recorded(repo: Path, monkeypatch):
    mod = load(repo)
    fake_claude(monkeypatch, mod, [block(report_yaml(fid="RVF-999"))])
    assert run_check(mod) == 1
    assert records(repo) == []


def test_the_targets_are_untriaged_critical_and_major_findings(repo: Path, monkeypatch):
    put_finding(repo, "RVF-002", severity="minor", type="spec_gap")
    put_finding(repo, "RVF-003", type="unverified", severity="major")
    put_finding(repo, "RVF-004", triage={"action": "fix_plan", "reason": "直す"})
    put_finding(repo, "RVF-005", review_point="quality_check")
    put_finding(repo, "RVF-006", feature_id="FUNC-200")
    mod = load(repo)
    assert [rf["id"] for rf in mod.fact_check_targets(FEATURE)] == ["RVF-001"]
    assert [rf["id"] for rf in mod.fact_check_targets(FEATURE, include_minor=True)] == ["RVF-001", "RVF-002"]
    prompts = fake_claude(monkeypatch, mod, [block(report_yaml()), block(report_yaml(fid="RVF-002"))])
    assert run_check(mod, include_minor=True) == 0
    assert [r["finding_id"] for r in records(repo)] == ["RVF-001", "RVF-002"] and len(prompts) == 2


def test_an_unverified_finding_is_refused_even_when_named(repo: Path, monkeypatch):
    put_finding(repo, "RVF-003", type="unverified")
    mod = load(repo)
    fake_claude(monkeypatch, mod, [])
    assert run_check(mod, finding="RVF-003") == 1


# ---------- 人に示す行 ----------

def test_a_triaged_finding_shows_the_record_it_was_triaged_with(repo: Path, monkeypatch):
    mod = load(repo)
    fake_claude(monkeypatch, mod, [block(report_yaml())])
    assert run_check(mod) == 0
    put_finding(repo, "RVF-001", status="rejected", triage={"action": "reject", "reason": "手順4", "fact_check": "FCK-001"},
                reject_check="confirmed")
    (repo / DESIGN_PATH).write_text(DESIGN + "\n補足：仕分けの後に直した。\n", encoding="utf-8")   # 仕分けの後に計画・設計を直す
    lines = mod.fact_check_lines([read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")])
    assert lines[0].startswith("- RVF-001（major・reject・reject_check confirmed）：反例は成り立たない（FCK-001）")
    assert lines[1].strip().startswith("- 付随する事実：計画の文面に時刻の基準が書かれていない")


def test_an_untriaged_finding_without_a_record_says_so(repo: Path):
    mod = load(repo)
    (line,) = mod.fact_check_lines([read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")])
    assert "事実確認が無い" in line and "run-fact-check" in line


def test_an_untriaged_finding_whose_source_changed_after_the_check_says_so(repo: Path, monkeypatch):
    mod = load(repo)
    fake_claude(monkeypatch, mod, [block(report_yaml())])
    assert run_check(mod) == 0
    (repo / DESIGN_PATH).write_text(DESIGN + "\n補足：確かめた後に直した。\n", encoding="utf-8")
    (line,) = mod.fact_check_lines([read_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml")])
    assert "事実確認（FCK-001）の後に、指摘か引く記述が変わった" in line


def test_a_finding_triaged_without_a_check_says_how(repo: Path):
    mod = load(repo)
    put_finding(repo, "RVF-001", triage={"action": "fix_plan", "reason": "直す", "fact_check_waived": "事実確認が3回失敗した"})
    put_finding(repo, "RVF-002", triage={"action": "fix_plan", "reason": "直す"})
    waived, before = mod.fact_check_lines([read_yaml(p) for p in sorted((repo / "ledger" / "review_findings").glob("*.yaml"))])
    assert "事実確認なしで仕分けた（人の判断。理由：事実確認が3回失敗した）" in waived
    assert before.startswith("- RVF-002") and "事実確認の記録が無いまま仕分けた" in before


# ---------- 過去の指摘を読ませない役は、事実確認の記録も読めない ----------

def test_agents_that_cannot_read_past_findings_cannot_read_fact_checks_either():
    policy = yaml.safe_load((REAL_ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
    blind = {name for name, a in policy["agents"].items() if "ledger/review_findings/**" in (a.get("forbidden_read_paths") or [])}
    assert blind                                                      # 必ず当たる（規則が無くなっていない）
    missing = sorted(name for name in blind if "ledger/fact_checks/**" not in policy["agents"][name]["forbidden_read_paths"])
    assert not missing, f"指摘は読めないが、事実確認の記録は読める役：{missing}"
