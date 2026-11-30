# ledger.py run-adversary（計画の敵対検証）の回帰テスト。
#
# 敵対検証者（plan-adversary）は読み取り専用で、応答の最後のYAMLをledger.pyが取り出して保存する。
# 指摘の種類・重大度は固定の語彙で、SchemaとエージェントのSkill側の記述が食い違うと、Agentが選んだ
# 表記が素通りするか、正しい表記が拒否される。報告はSchemaで検査し、合わなければ失敗として止める。
import json
import pathlib
import types

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
LEDGER_PATH = ROOT / "tools" / "ledger.py"

from conftest import load_ledger, patch_ledger  # noqa: E402

ledger = load_ledger(LEDGER_PATH, "ledger_under_test_adversary")


def _report(**overrides):
    base = {
        "feature_id": "FUNC-001",
        "plan_version": 3,
        "findings": [
            {
                "kind": "passing_mutant",
                "severity": "major",
                "targets": ["UT-001", "FU-001-01"],
                "summary": "日付の基準を取り違えても通る",
                "counterexample": "当日をUTCの日付で求める実装",
                "spec_refs": [{"ref": "AC-001", "quote": "当日（日本時間）"}],
                "passing_cases": ["UT-001"],
                "why_passes": "固定した時刻が正午で、UTCでも日本時間でも同じ日付になる",
            },
            {"kind": "unverified", "severity": "minor", "summary": "画面設計の該当節を読めなかった"},
        ],
    }
    base.update(overrides)
    return base


def _errors(report):
    return ledger.validate_against_schema(report, "adversary_report", "adversary")


# --- Schema：拒否すべきものを先に確かめる ----------------------------------

def test_schema_rejects_old_severity_vocabulary():
    report = _report()
    report["findings"][0]["severity"] = "high"   # 旧い4段階の語彙
    assert _errors(report)


def test_schema_rejects_unknown_kind():
    report = _report()
    report["findings"][0]["kind"] = "risk"
    assert _errors(report)


def test_schema_requires_passing_cases_for_passing_mutant():
    report = _report()
    del report["findings"][0]["passing_cases"]
    assert _errors(report)


def test_schema_requires_spec_refs_for_passing_mutant():
    # 破られる設計の記述を挙げられない誤った実装は、passing_mutantにできない（spec_gapにする）
    report = _report()
    report["findings"][0]["spec_refs"] = []
    assert _errors(report)


def test_schema_requires_counterexample_for_spec_gap():
    report = _report(findings=[{"kind": "spec_gap", "severity": "major", "targets": ["FU-001-01"],
                                "summary": "空と未指定の扱いが決まっていない"}])
    assert _errors(report)


def test_schema_rejects_extra_keys():
    report = _report(summary="まとめ")
    assert _errors(report)


def test_schema_accepts_valid_report():
    assert _errors(_report()) == []


def test_schema_accepts_empty_findings():
    assert _errors(_report(findings=[])) == []


# --- 報告の取り出しと検査（_run_readonly_analysis） --------------------------

def _fake_claude(monkeypatch, result_text):
    # claude -p の起動（_run_tree。子まで止めるため Popen を使う）を差し替える。subprocess.run の差し替えでは届かない
    payload = json.dumps({"is_error": False, "result": result_text, "session_id": "s-1", "num_turns": 3})
    patch_ledger(monkeypatch, ledger, "_run_tree",
                 lambda cmd, **kw: types.SimpleNamespace(stdout=payload, stderr="", returncode=0))


def test_invalid_report_fails_and_is_not_saved_as_report(tmp_path, monkeypatch):
    bad = _report()
    bad["findings"][0]["severity"] = "high"
    text = "結論：\n```yaml\n" + yaml.safe_dump(bad, allow_unicode=True) + "```\n"
    _fake_claude(monkeypatch, text)
    report_path = tmp_path / "adversary-FUNC-001.yaml"
    rc = ledger._run_readonly_analysis("plan-adversary", "FUNC-001", "依頼", report_path,
                                       tmp_path / "exec.yaml", "findings", "次へ",
                                       schema_name="adversary_report")
    assert rc == 1
    assert not report_path.exists()
    assert (tmp_path / "adversary-FUNC-001.invalid.yaml").exists()   # 調べられるように別名で残す


def test_valid_report_is_saved(tmp_path, monkeypatch):
    text = "```yaml\n" + yaml.safe_dump(_report(), allow_unicode=True) + "```\n"
    _fake_claude(monkeypatch, text)
    report_path = tmp_path / "adversary-FUNC-001.yaml"
    rc = ledger._run_readonly_analysis("plan-adversary", "FUNC-001", "依頼", report_path,
                                       tmp_path / "exec.yaml", "findings", "次へ",
                                       schema_name="adversary_report")
    assert rc == 0
    assert yaml.safe_load(report_path.read_text(encoding="utf-8"))["feature_id"] == "FUNC-001"


def test_exec_record_started_before_finished(tmp_path, monkeypatch):
    # 実行記録の開始時刻は、起動の前に取る（記録を書く時点で取ると、終了時刻より後になる）
    clock = iter(f"2026-01-01T00:00:0{i}+09:00" for i in range(10))
    patch_ledger(monkeypatch, ledger, "now_iso", lambda: next(clock))
    text = "```yaml\n" + yaml.safe_dump(_report(), allow_unicode=True) + "```\n"
    _fake_claude(monkeypatch, text)
    exec_path = tmp_path / "exec.yaml"
    ledger._run_readonly_analysis("plan-adversary", "FUNC-001", "依頼", tmp_path / "r.yaml",
                                  exec_path, "findings", "次へ", schema_name="adversary_report")
    record = yaml.safe_load(exec_path.read_text(encoding="utf-8"))
    assert record["started_at"] < record["finished_at"]


# --- 依頼文 ----------------------------------------------------------------

def _prompt():
    feature = {"feature_id": "FUNC-001", "title": "例の機能", "plan_version": 4,
               "functional_units": ["FU-001-01", "FU-001-02"], "design_elements": ["API-001"]}
    tasks = [{"id": "DEV-001-01"}, {"id": "TST-001-01"}]
    test_cases = [{"id": "UT-010"}, {"id": "UT-011"}]
    return ledger._adversary_prompt(feature, tasks, test_cases)


def test_prompt_lists_the_plan_to_attack():
    text = _prompt()
    for id_ in ("FUNC-001", "FU-001-01", "FU-001-02", "DEV-001-01", "TST-001-01", "UT-010", "UT-011", "API-001"):
        assert id_ in text, id_
    assert "plan_version: 4" in text


def test_prompt_does_not_carry_findings_or_review_material():
    # 依頼文は固定で、既知の指摘・見立て・過去のレビューの所在を入れない（独立性のため）
    text = _prompt()
    assert "RVF-" not in text
    assert "review_findings" not in text
