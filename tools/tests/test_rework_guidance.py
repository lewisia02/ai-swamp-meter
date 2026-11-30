# 差し戻し（rework）の後の案内の回帰テスト。
#
# 背景：rework は終端（状態は戻らない）なのに、run-review・human-gate・import-review の拒否文は、次の手（計画へ戻す）を
# 示さず、ledger.py next は「レビューを流す」と案内して、案内どおりに打つと断られた。
# (1) rework のとき、拒否文と import-review・human-gate の出力が、次の手（import-plan --reason-ref → plan-gate → run-review）を出す。
# (2) rework でない状態の拒否には、出さない。
# (3) 設計との食い違いの指摘（spec_conformance・design_quality）を取り込んだときだけ、設計側も読む注意を出す。
# (4) 案内された手順（import-plan --reason-ref）を実際に打つと、状態が planning に戻る。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。
from pathlib import Path

from test_severity_three_levels import _report, read_yaml, repo, run, seed, write_yaml  # noqa: F401  repo は fixture

FEATURE = Path("ledger") / "features" / "FUNC-100.yaml"


def status(root: Path) -> str:
    return read_yaml(root / FEATURE)["status"]


def set_status(root: Path, value: str) -> None:
    data = read_yaml(root / FEATURE)
    data["status"] = value
    write_yaml(root / FEATURE, data)


def import_review(root: Path, report: dict, *args: str):
    path = root / "runs" / "reports" / "review-FUNC-100.yaml"
    write_yaml(path, report)
    return run(root, "import-review", str(path), *args)


def to_rework(root: Path) -> None:
    seed(root, "executing")
    result = import_review(root, _report("major", "rework_required"))
    assert result.returncode == 0, result.stderr
    assert status(root) == "rework"


def assert_next_steps(text: str) -> None:
    assert "rework は終端" in text and "import-plan <計画> --reason-ref <DEC>" in text
    assert "plan-gate" in text and "run-review" in text and "feature_states.replan" in text


# ---------- (1) rework のときは、次の手を出す ----------


def test_import_review_that_sends_the_feature_to_rework_shows_the_next_steps(repo: Path):
    seed(repo, "executing")

    result = import_review(repo, _report("major", "rework_required"))

    assert result.returncode == 0, result.stderr
    assert "status=rework" in result.stdout
    assert_next_steps(result.stdout)


def test_run_review_on_a_reworked_feature_is_refused_with_the_next_steps(repo: Path):
    to_rework(repo)

    result = run(repo, "run-review", "FUNC-100", "--pack-only")

    assert result.returncode == 1 and "status=rework" in result.stderr
    assert_next_steps(result.stderr)


def test_import_review_on_a_reworked_feature_is_refused_with_the_next_steps(repo: Path):
    to_rework(repo)

    result = import_review(repo, _report("minor", "approved"))

    assert result.returncode == 1
    assert_next_steps(result.stderr)
    assert status(repo) == "rework"


def test_human_gate_on_a_reworked_feature_is_refused_with_the_next_steps(repo: Path):
    to_rework(repo)

    result = run(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")

    assert result.returncode == 1
    assert_next_steps(result.stderr)
    assert status(repo) == "rework"


def test_human_gate_that_sends_the_feature_back_shows_the_next_steps(repo: Path):
    seed(repo, "human_review")

    result = run(repo, "human-gate", "FUNC-100", "--reject", "--by", "STK-004", "--note", "直す")

    assert result.returncode == 0, result.stderr
    assert status(repo) == "rework"
    assert_next_steps(result.stdout)


# ---------- (2) rework でない拒否には出さない ----------


def test_refusals_in_other_states_do_not_show_the_rework_steps(repo: Path):
    seed(repo, "closed")

    for args in (("run-review", "FUNC-100", "--pack-only"), ("human-gate", "FUNC-100", "--approve", "--by", "STK-004")):
        result = run(repo, *args)
        assert result.returncode == 1 and "status=closed" in result.stderr, args
        assert "rework は終端" not in result.stderr, args
    result = import_review(repo, _report("minor", "approved"))
    assert result.returncode == 1 and "rework は終端" not in result.stderr


def test_an_approved_import_does_not_show_the_rework_steps(repo: Path):
    seed(repo, "executing")

    result = import_review(repo, _report("minor", "approved"))

    assert result.returncode == 0, result.stderr
    assert "rework は終端" not in result.stdout


# ---------- (3) 設計との食い違いの指摘のときだけ、設計側も読む注意 ----------


def _with_type(finding_type: str, severity: str = "minor") -> dict:
    report = _report(severity, "approved")
    report["findings"][0]["type"] = finding_type
    return report


def test_the_design_side_note_is_shown_for_design_findings(repo: Path):
    for finding_type in ("spec_conformance", "design_quality"):
        seed(repo, "executing")
        result = import_review(repo, _with_type(finding_type))
        assert result.returncode == 0, (finding_type, result.stderr)
        assert "設計側も読んで確かめる" in result.stdout and "設計書の不整合" in result.stdout, finding_type
        assert "RVF-" in result.stdout.split("設計との食い違いの指摘")[1].split("。")[0], finding_type


def test_the_design_side_note_is_not_shown_for_other_findings(repo: Path):
    for finding_type in ("code_quality", "test_adequacy", "traceability", "unverified"):
        seed(repo, "executing")
        result = import_review(repo, _with_type(finding_type))
        assert result.returncode == 0, (finding_type, result.stderr)
        assert "設計側も読んで確かめる" not in result.stdout, finding_type


# ---------- (4) 案内された手順を、実際にたどる ----------


def test_following_the_guidance_returns_the_feature_to_planning(repo: Path):
    to_rework(repo)
    write_yaml(repo / "plan.yaml", {"feature_id": "FUNC-100"})

    refused = run(repo, "import-plan", str(repo / "plan.yaml"))
    assert refused.returncode == 1 and "--reason-ref" in refused.stderr and status(repo) == "rework"

    result = run(repo, "import-plan", str(repo / "plan.yaml"), "--reason-ref", "TBD-001")

    assert result.returncode == 0, result.stdout + result.stderr
    assert status(repo) == "planning"
    assert read_yaml(repo / FEATURE)["replan_history"][-1] == {
        "from_status": "rework", "reason_ref": "TBD-001", "at": read_yaml(repo / FEATURE)["replan_history"][-1]["at"], "no_pattern": "テストの関心の外"}
    # 戻した後の run-review は、rework の案内ではなく、状態の理由で断られる
    again = run(repo, "run-review", "FUNC-100", "--pack-only")
    assert again.returncode == 1 and "status=planning" in again.stderr and "rework は終端" not in again.stderr
