# 同じ型の2回目の止め（human-gate --approve の前提）と、止めを解く記録（record-permanent-fix・record-reaction・--override-pattern）の回帰テスト。
#
# - 別の Feature の先の発生（直した・設計の不足）がある型は、この Feature の締めを止める。レビューの指摘と、同じ Feature の中の繰り返しは数えない。
# - 止めを解くのは、この Feature の発生より後の恒久策（置き場所が今も実在する、文書でないファイル）と、その後の、すべての発生への reacted。
# - AI が恒久策を作れないときだけ、人が human-gate の引数で越える。承認の前提を満たしたときだけ書く。
# 何も起きないのが正常な検査なので、止める側を先に確かめる。
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

FEATURE = "FUNC-100"
PATTERN = "date-basis"
BEFORE, AT, AFTER, LATER = (f"2026-11-0{day}T10:00:00+09:00" for day in (1, 2, 3, 4))
SOURCE = "src/backend/app/calc.py"
STOPPED = "同じ型の2回目で、止めを解く記録がそろっていません"
FIX = {"kind": "check", "location": SOURCE, "summary": "検査を足した", "recorded_at": AFTER}
REACTED = {"occurrence": "DEC-002", "command": "pytest x", "result": "reacted", "recorded_at": LATER}


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def occ(occurrence: str, feature: str, when: str = AT, kind: str = "fix") -> dict:
    return {"occurrence": occurrence, "feature_id": feature, "kind": kind, "note": "n", "recorded_at": when}


FIRST = occ("DEC-001", "FUNC-200", BEFORE)
SECOND = occ("DEC-002", FEATURE)


def pattern_path(root: Path, pattern: str = PATTERN) -> Path:
    return root / "ledger" / "patterns" / f"{pattern}.yaml"


def put(root: Path, occurrences: list[dict] | None = None, pattern: str = PATTERN, **extra) -> None:
    write_yaml(pattern_path(root, pattern), {"id": pattern, "occurrences": [FIRST, SECOND] if occurrences is None else occurrences, **extra})


@pytest.fixture()
def repo(tmp_path):
    from conftest import copy_tools

    (tmp_path / "tools").mkdir()
    copy_tools(tmp_path / "tools")
    run(tmp_path, "init")
    register = tmp_path / "docs" / "01_Management" / "01_ScheduleProgress" / "未決事項・意思決定管理表.md"
    register.parent.mkdir(parents=True, exist_ok=True)
    register.write_text("# 未決事項・意思決定管理表\n\n## 意思決定\n\n| ID | 決定内容 |\n|---|---|\n\n## 未決事項\n\n| ID | 内容 |\n|---|---|\n", encoding="utf-8")
    write_yaml(tmp_path / "project_scope.yaml", {"product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
                                                 "test_runner": {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", "commands": {}}}}})
    ledger = tmp_path / "ledger"
    write_yaml(ledger / "features" / f"{FEATURE}.yaml", {"feature_id": FEATURE, "title": "機能", "status": "human_review", "plan_version": 3, "source_requirements": ["REQ-001"]})
    write_yaml(ledger / "tasks" / "DEV-100-01.yaml", {"id": "DEV-100-01", "feature_id": FEATURE, "title": "t", "objective": "t", "status": "completed", "execution_mode": "headless",
                                                       "component": "backend", "checklist": [{"id": "DEV-100-01-C01", "required": True, "verified_by": ["review"]}]})
    write_yaml(ledger / "evidence" / "EVD-001.yaml", {"evidence_id": "EVD-001", "claim": "DEV-100-01-C01", "subject_revision": "abc1234", "method": "manual_review", "result": "passed",
                                                      "artifact_refs": ["src/x.py"], "validity": "valid", "related_checklist_id": "DEV-100-01-C01"})
    retro = retro_path(tmp_path)
    retro.parent.mkdir(parents=True, exist_ok=True)
    retro.write_text("記入済みの振り返り", encoding="utf-8")
    source = tmp_path / SOURCE
    source.parent.mkdir(parents=True)
    source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("手順\n", encoding="utf-8")
    (tmp_path / "NOTES.MD").write_text("手順\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("tools/\nledger/\ndocs/\nruns/\n", encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def retro_path(root: Path) -> Path:
    return root / "docs" / "05_Development" / "03_Notes" / f"実装後の振り返り_{FEATURE}.md"


def approve(root: Path, *extra: str) -> subprocess.CompletedProcess:
    return run(root, "human-gate", FEATURE, "--approve", "--by", "STK-004", *extra)


def status(root: Path) -> str:
    return read_yaml(root / "ledger" / "features" / f"{FEATURE}.yaml")["status"]


def assert_stopped(root: Path, *extra: str) -> subprocess.CompletedProcess:
    result = approve(root, *extra)
    assert result.returncode == 1 and status(root) == "human_review", result.stdout + result.stderr
    return result


# ---------- 止める ----------

def test_a_second_occurrence_stops_the_human_gate(repo):
    put(repo)
    result = assert_stopped(repo)
    assert STOPPED in result.stderr and PATTERN in result.stderr and "DEC-002" in result.stderr and "FUNC-200" in result.stderr


def test_following_the_refusal_closes_the_feature(repo):
    put(repo)
    guided = re.search(r"`ledger\.py (record-permanent-fix \S+) --kind <([a-z_]+)\|", assert_stopped(repo).stderr)
    assert guided
    args = [*guided.group(1).split(), "--kind", guided.group(2), "--location", SOURCE, "--summary", "検査を足した"]
    assert run(repo, *args).returncode == 0

    reaction = re.search(r"`ledger\.py (record-reaction \S+ --occurrence \S+) --command <確かめたコマンド> --result reacted`", assert_stopped(repo).stderr)
    assert reaction
    assert run(repo, *reaction.group(1).split(), "--command", "pytest x", "--result", "reacted").returncode == 0

    result = approve(repo)
    assert result.returncode == 0, result.stderr
    assert status(repo) == "closed"


@pytest.mark.parametrize("extra", [
    {"permanent_fixes": [FIX]},                                                                      # 反応が無い
    {"reactions": [REACTED]},                                                                        # 恒久策が無い
    {"permanent_fixes": [FIX], "reactions": [{**REACTED, "result": "did_not_react"}]},
    {"permanent_fixes": [{**FIX, "recorded_at": BEFORE}], "reactions": [REACTED]},                   # 発生より前の恒久策（前の対策が効かなかった）
    {"permanent_fixes": [FIX], "reactions": [{**REACTED, "recorded_at": AT}]},                       # 恒久策より前の反応
    {"permanent_fixes": [FIX], "reactions": [{**REACTED, "occurrence": "DEC-001"}]},                 # 別の発生への反応
    {"permanent_fixes": [FIX], "reactions": [REACTED, {**REACTED, "result": "did_not_react"}]},      # 新しい方が反応しなかった
    {"permanent_fixes": [{**FIX, "location": "README.md"}], "reactions": [REACTED]},                 # 文書
    {"permanent_fixes": [{**FIX, "location": "src/backend/app/gone.py"}], "reactions": [REACTED]},   # 実在しない
    {"permanent_fixes": [{**FIX, "location": "../outside.py"}], "reactions": [REACTED]},             # リポジトリの外
    {"permanent_fixes": [{**FIX, "location": "src/backend/app"}], "reactions": [REACTED]},           # フォルダ
])
def test_incomplete_records_do_not_lift_the_stop(repo, extra):
    put(repo, **extra)
    assert STOPPED in assert_stopped(repo).stderr


def test_a_fix_and_a_reaction_lift_the_stop(repo):
    put(repo, permanent_fixes=[FIX], reactions=[REACTED])
    result = approve(repo)
    assert result.returncode == 0, result.stderr
    assert status(repo) == "closed"


def test_every_occurrence_in_the_feature_needs_a_reaction(repo):
    third = occ("DEC-003", FEATURE)
    put(repo, [FIRST, SECOND, third], permanent_fixes=[FIX], reactions=[REACTED])
    result = assert_stopped(repo)
    assert "--occurrence DEC-003" in result.stderr and "--occurrence DEC-002" not in result.stderr
    put(repo, [FIRST, SECOND, third], permanent_fixes=[FIX], reactions=[REACTED, {**REACTED, "occurrence": "DEC-003"}])
    assert approve(repo).returncode == 0


def test_a_fix_whose_file_was_removed_no_longer_lifts_the_stop(repo):
    put(repo, permanent_fixes=[FIX], reactions=[REACTED])
    (repo / SOURCE).unlink()
    assert STOPPED in assert_stopped(repo).stderr


def test_a_design_gap_counts_as_a_second_occurrence(repo):
    put(repo, [occ("DEC-001", "FUNC-200", BEFORE, "design_gap"), occ("DEC-002", FEATURE, AT, "design_gap")])
    assert STOPPED in assert_stopped(repo).stderr


@pytest.mark.parametrize("recorded_at", ["いつか", "2026-11-02T10:00:00"])   # 読めない日時・時差の無い日時（時差のある日時と比べられない）
def test_an_unreadable_ledger_stops_rather_than_passes(repo, recorded_at):
    put(repo, [FIRST, {**SECOND, "recorded_at": recorded_at}])
    assert "型の台帳を読めません" in assert_stopped(repo).stderr


# ---------- 止めない ----------

@pytest.mark.parametrize("occurrences", [
    [SECOND],                                                                         # 1回目
    [FIRST],                                                                          # この Feature の発生が無い
    [occ("RVF-001", "FUNC-200", BEFORE, "finding"), SECOND],                          # 先の発生が指摘
    [FIRST, occ("RVF-002", FEATURE, AT, "finding")],                                  # この Feature の発生が指摘
    [occ("DEC-005", FEATURE, BEFORE), SECOND],                                        # 同じ Feature の中の繰り返し
    [occ("DEC-001", "FUNC-200", LATER), SECOND],                                      # 別の Feature の発生が後
])
def test_what_is_not_a_second_occurrence_does_not_stop(repo, occurrences):
    put(repo, occurrences)
    result = approve(repo)
    assert result.returncode == 0, result.stderr
    assert status(repo) == "closed"


def put_catalog(root: Path) -> None:
    write_yaml(root / "ledger" / "catalog.yaml", {"design_elements": [], "features": [{"feature_id": FEATURE, "title": "機能", "scope": "in_scope", "order": 1, "implements": [], "uses": []}]})


def test_a_closed_feature_is_not_touched(repo):
    put(repo)
    put_catalog(repo)
    path = repo / "ledger" / "features" / f"{FEATURE}.yaml"
    write_yaml(path, {**read_yaml(path), "status": "closed"})
    result = run(repo, "next", FEATURE)
    assert result.returncode == 0, result.stderr
    assert STOPPED not in result.stdout
    refused = approve(repo)
    assert refused.returncode == 1 and STOPPED not in refused.stderr


# ---------- 人の上書き ----------

def test_an_override_closes_the_feature_and_is_recorded(repo):
    put(repo)
    result = approve(repo, "--override-pattern", PATTERN, "--override-reason", "検査で表せない")
    assert result.returncode == 0, result.stderr
    assert status(repo) == "closed"
    entry = read_yaml(pattern_path(repo))["overrides"][0]
    assert (entry["feature_id"], entry["by"], entry["reason"]) == (FEATURE, "STK-004", "検査で表せない")


def test_an_override_covers_only_the_named_pattern(repo):
    put(repo)
    put(repo, pattern="weak-assertion")
    result = assert_stopped(repo, "--override-pattern", PATTERN, "--override-reason", "r")
    assert "weak-assertion" in result.stderr
    assert "overrides" not in read_yaml(pattern_path(repo))


@pytest.mark.parametrize("extra, message", [
    (("--override-pattern", PATTERN), "--override-reason"),
    (("--override-pattern", "weak-assertion", "--override-reason", "r"), "止めていません"),
    (("--override-reason", "r"), "--override-patternと一緒に"),
    (("--override-pattern", PATTERN, "--override-reason", "password=abcd1234"), "秘密らしい"),
])
def test_a_bad_override_is_refused_and_writes_nothing(repo, extra, message):
    put(repo)
    assert message in assert_stopped(repo, *extra).stderr
    assert "overrides" not in read_yaml(pattern_path(repo))


def test_an_override_is_not_written_when_another_precondition_fails(repo):
    put(repo)
    retro_path(repo).unlink()
    result = assert_stopped(repo, "--override-pattern", PATTERN, "--override-reason", "r")
    assert STOPPED not in result.stderr and "振り返り" in result.stderr
    assert "overrides" not in read_yaml(pattern_path(repo))


def test_a_reject_cannot_carry_an_override(repo):
    put(repo)
    result = run(repo, "human-gate", FEATURE, "--reject", "--by", "STK-004", "--note", "n", "--override-pattern", PATTERN, "--override-reason", "r")
    assert result.returncode == 1 and status(repo) == "human_review"


def test_an_overridden_pattern_no_longer_stops(repo):
    put(repo, overrides=[{"feature_id": FEATURE, "by": "STK-004", "reason": "r", "recorded_at": LATER}])
    assert approve(repo).returncode == 0


def test_an_override_for_another_feature_does_not_count(repo):
    put(repo, overrides=[{"feature_id": "FUNC-200", "by": "STK-004", "reason": "r", "recorded_at": LATER}])
    assert STOPPED in assert_stopped(repo).stderr


# ---------- 記録のコマンド ----------

def fix_args(pattern: str = PATTERN, kind: str = "check", location: str = SOURCE, summary: str = "検査") -> tuple[str, ...]:
    return ("record-permanent-fix", pattern, "--kind", kind, "--location", location, "--summary", summary)


def reaction_args(pattern: str = PATTERN, occurrence: str = "DEC-002", command: str = "pytest x", result: str = "reacted") -> tuple[str, ...]:
    return ("record-reaction", pattern, "--occurrence", occurrence, "--command", command, "--result", result)


def test_record_permanent_fix_appends_to_the_ledger(repo):
    put(repo)
    assert run(repo, *fix_args(location=" src\\backend\\app\\calc.py ")).returncode == 0
    entry = read_yaml(pattern_path(repo))["permanent_fixes"][0]
    assert (entry["kind"], entry["location"], entry["summary"]) == ("check", SOURCE, "検査")
    assert entry["recorded_at"]


@pytest.mark.parametrize("kwargs, message", [
    ({"location": "README.md"}, "機械の恒久策になりません"),
    ({"location": "NOTES.MD"}, "機械の恒久策になりません"),                  # 拡張子が大文字の文書
    ({"location": "no-such.py"}, "実在するファイルではありません"),
    ({"location": "../outside.py"}, "リポジトリの外"),
    ({"location": ""}, "実在するファイルではありません"),
    ({"pattern": "no-record"}, "発生の記録が無い型"),
    ({"pattern": "Bad Id"}, "発生の記録が無い型"),
    ({"summary": "  "}, "--summary が空です"),
    ({"summary": "x" * 201}, "--summary は"),
])
def test_record_permanent_fix_refuses_what_it_cannot_keep(repo, kwargs, message):
    put(repo)
    result = run(repo, *fix_args(**kwargs))
    assert result.returncode == 1, result.stdout
    assert message is None or message in result.stderr
    assert "permanent_fixes" not in read_yaml(pattern_path(repo))


def test_record_reaction_appends_to_the_ledger(repo):
    put(repo, permanent_fixes=[FIX])
    assert run(repo, *reaction_args()).returncode == 0
    entry = read_yaml(pattern_path(repo))["reactions"][0]
    assert (entry["occurrence"], entry["command"], entry["result"]) == ("DEC-002", "pytest x", "reacted")


@pytest.mark.parametrize("kwargs, message", [
    ({"occurrence": "DEC-999"}, "この型の発生ではありません"),
    ({"pattern": "no-record"}, "発生の記録が無い型"),
    ({"command": " "}, "--command が空です"),
    ({"command": "x" * 201}, "--command は"),
])
def test_record_reaction_refuses_what_it_cannot_keep(repo, kwargs, message):
    put(repo, permanent_fixes=[FIX])
    result = run(repo, *reaction_args(**kwargs))
    assert result.returncode == 1, result.stdout
    assert message is None or message in result.stderr
    assert "reactions" not in read_yaml(pattern_path(repo))


def test_the_commands_refuse_words_outside_the_vocabulary(repo):
    put(repo, permanent_fixes=[FIX])
    assert run(repo, *fix_args(kind="manual_rule")).returncode == 2
    assert run(repo, *reaction_args(result="maybe")).returncode == 2
    record = read_yaml(pattern_path(repo))
    assert len(record["permanent_fixes"]) == 1 and "reactions" not in record


def test_record_reaction_needs_a_permanent_fix_first(repo):
    put(repo)
    result = run(repo, *reaction_args())
    assert result.returncode == 1 and "先に恒久策" in result.stderr


# ---------- 表示 ----------

def test_the_stop_shows_in_next_and_brief(repo):
    put(repo)
    put_catalog(repo)
    assert STOPPED in run(repo, "next", FEATURE).stdout
    assert STOPPED in run(repo, "brief", FEATURE, "--kind", "final_approval").stdout


def report_text(repo: Path) -> str:
    assert run(repo, "report", FEATURE).returncode == 0
    return "\n".join(p.read_text(encoding="utf-8") for p in repo.rglob("*.md") if FEATURE in p.name and "振り返り" not in p.name)


def test_the_report_shows_a_lifted_second_occurrence(repo):
    put(repo, permanent_fixes=[FIX], reactions=[REACTED])
    text = report_text(repo)
    assert "### 同じ型の2回目" in text and PATTERN in text and SOURCE in text and "FUNC-200" in text


def test_the_report_shows_an_override(repo):
    put(repo, overrides=[{"feature_id": FEATURE, "by": "STK-004", "reason": "検査で表せない", "recorded_at": LATER}])
    assert "検査で表せない" in report_text(repo)


def test_the_report_has_no_section_without_a_second_occurrence(repo):
    put(repo, [SECOND])
    assert "### 同じ型の2回目" not in report_text(repo)


# ---------- 集計：patterns の列・振り返りの雛形 ----------

def put_finding(root: Path, fid: str, severity: str, point: str) -> None:
    write_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml", {"id": fid, "feature_id": FEATURE, "review_point": point, "type": "passing_mutant", "severity": severity,
                                                                      "status": "resolved", "description": "d"})


def pattern_row(root: Path, pattern: str = PATTERN) -> list[str]:
    catalog = Path(".claude/reference/fix_patterns.yaml")
    (root / catalog).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).resolve().parents[2] / catalog, root / catalog)
    result = run(root, "patterns")
    assert result.returncode == 0, result.stderr
    return next(line for line in result.stdout.splitlines() if line.startswith(f"| {pattern} |")).strip("|").split(" | ")


def test_patterns_breaks_findings_down_by_severity_and_review_point(repo):
    put_finding(repo, "RVF-001", "major", "plan_adversary")
    put_finding(repo, "RVF-002", "major", "quality_check")
    put_finding(repo, "RVF-003", "minor", "quality_check")
    put(repo, [occ("RVF-001", FEATURE, AT, "finding"), occ("RVF-002", FEATURE, AT, "finding"), occ("RVF-003", FEATURE, AT, "finding"), occ("TBD-001", FEATURE, AT, "finding"), SECOND])
    row = [cell.strip() for cell in pattern_row(repo)]
    assert row[-3] == "- 1・major 2・minor 1"
    assert row[-2] == "- 1・plan_adversary 1・quality_check 2"
    assert row[-1] == FEATURE


def test_patterns_shows_a_dash_without_findings(repo):
    put(repo, [SECOND])
    assert [cell.strip() for cell in pattern_row(repo)][-3:-1] == ["-", "-"]


def retro_text(root: Path) -> str:
    result = run(root, "retro", FEATURE, "--force")
    assert result.returncode == 0, result.stderr
    return retro_path(root).read_text(encoding="utf-8")


def test_the_retrospective_counts_occurrences_and_second_occurrences(repo):
    put(repo, [FIRST, SECOND, occ("RVF-005", FEATURE, AT, "finding")])
    put(repo, [occ("DEC-006", FEATURE, AT, "design_gap")], pattern="weak-assertion")
    text = retro_text(repo)
    assert "この Feature の発生：3件・2型（fix 1、finding 1、design_gap 1）" in text
    assert "同じ型の2回目：1型（止めを解いていないもの 1型）" in text


def test_the_retrospective_does_not_count_a_lifted_stop_as_open(repo):
    put(repo, permanent_fixes=[FIX], reactions=[REACTED])
    assert "同じ型の2回目：1型（止めを解いていないもの 0型）" in retro_text(repo)


def test_the_retrospective_has_no_pattern_names(repo):
    put(repo)
    text = retro_text(repo)
    assert PATTERN not in text
    assert "`ledger.py patterns`" in text


def test_the_retrospective_shows_zero_without_occurrences(repo):
    put(repo, [FIRST])
    assert "この Feature の発生：0件・0型" in retro_text(repo)
