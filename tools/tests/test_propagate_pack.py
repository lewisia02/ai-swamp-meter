# 決定の波及の候補の洗い出し（`ledger.py propagate-pack`。MV-01 手順1）のテスト。
#
# 読み取りだけのコマンド（文書・台帳を変えない）。「何も出ない・空で通る」ことが危ない検査（設定が無いのに通る、
# 表が読めないのに「未決事項は無い」と出す）は、通らない入力を先に確かめる。判定の部品（版の比べ方・状態の食い違い・
# IDの境界・種別の当て方）は純粋な関数として確かめ、コマンドは隔離した台帳（tools 一式の複製）で流す。
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import copy_tools, decision_register_path, load_ledger
from test_gaps_command import seed_feature

ledger = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py")

CONF = {
    "searchable_paths": ["docs/**/*.md", "project_state.yml", "ledger/**/*.yaml"],
    "generated_paths": ["docs/06_Testing/**"],
    "read_only_paths": ["docs/05_Development/03_Notes/**", "docs/**/*での振り返り.md"],
}


def history(*rows: tuple[str, str, str]) -> str:
    body = "".join(f"| {v} | {d} | メイン | 変更 | {a} |\n" for v, d, a in rows)
    return f"\n## 変更履歴\n\n| Version | 日付 | 更新者 | 変更内容 | 承認者 |\n|---|---|---|---|---|\n{body}"


def document(version: str, updated: str, rows: list[tuple[str, str, str]], status: str = "approved", body: str = "本文\n") -> str:
    return f"---\nstatus: {status}\nversion: {version}\nlast_updated: {updated}\n---\n\n{body}{history(*rows)}"


# ---------- 判定の部品（純粋な関数） ----------

def test_version_is_compared_by_parts_not_as_a_decimal():
    assert ledger.version_key("1.10") > ledger.version_key("1.9")
    assert ledger.version_key("2.0") > ledger.version_key("1.99")
    assert ledger.version_key("1.10") != ledger.version_key("1.1")
    assert ledger.version_key("v1") is None
    assert ledger.version_key("") is None


def test_matching_front_matter_and_history_report_no_problem():
    state = ledger.document_state(document("1.10", "2026-10-16", [("1.9", "2026-10-08", "ユーザー本人"), ("1.10", "2026-10-16", "ユーザー本人")]))

    assert state.problems == []
    assert (state.status, state.version, state.last_updated) == ("approved", "1.10", "2026-10-16")
    assert state.latest["Version"] == "1.10"


def test_version_1_10_is_not_read_as_the_decimal_1_1():
    # YAML として読むと 1.10 は 1.1 になり、履歴の最新 1.10 と食い違って見える（または 1.1 の行と取り違える）
    state = ledger.document_state(document("1.10", "2026-10-16", [("1.1", "2026-10-01", "ユーザー本人"), ("1.10", "2026-10-16", "ユーザー本人")]))

    assert state.problems == []
    assert state.latest["Version"] == "1.10"


def test_front_matter_version_behind_the_history_is_reported():
    state = ledger.document_state(document("1.9", "2026-10-16", [("1.9", "2026-10-08", "ユーザー本人"), ("1.10", "2026-10-16", "ユーザー本人")]))

    assert state.problems == ["版が食い違う（Front Matter 1.9／変更履歴の最新 1.10）"]


def test_last_updated_differing_from_the_latest_history_date_is_reported():
    state = ledger.document_state(document("1.10", "2026-10-08", [("1.10", "2026-10-16", "ユーザー本人")]))

    assert state.problems == ["日付が食い違う（last_updated 2026-10-08／変更履歴の最新 2026-10-16）"]


def test_empty_approver_cell_of_the_latest_row_is_reported():
    state = ledger.document_state(document("1.1", "2026-10-16", [("1.1", "2026-10-16", "")]))

    assert state.problems == ["変更履歴の最新の行の承認者の欄が空"]


def test_document_without_a_history_table_is_reported():
    state = ledger.document_state("---\nstatus: draft\nversion: 0.1\nlast_updated: 2026-10-16\n---\n\n本文\n")

    assert state.problems == ["変更履歴に、版を読める行が無い"]
    assert state.latest is None


def test_document_without_front_matter_has_no_state():
    assert ledger.document_state("# 見出しだけ\n\n" + history(("1.0", "2026-10-16", "ユーザー本人"))) is None


def test_state_is_read_from_a_file_with_crlf_line_endings():
    text = document("1.2", "2026-10-16", [("1.2", "2026-10-16", "ユーザー本人")]).replace("\n", "\r\n")

    assert ledger.document_state(text).problems == []


def test_id_pattern_does_not_match_a_longer_number():
    pattern = ledger.id_pattern("AC-02")

    assert pattern.search("AC-022") is None
    assert pattern.search("（AC-02）") is not None
    assert ledger.id_pattern("REQ-008").search("REQ-0081") is None


def test_ac_ids_are_traced_from_the_lines_that_mention_the_requirement():
    text = "| AC-022〜023 | REQ-008 | SCR-007 |\n| AC-040 | REQ-016 | x |\n| AC-031〜AC-032 | REQ-008 | y |\n"

    ids, notes = ledger.derive_ac_ids(["REQ-008"], [text])

    assert ids == ["AC-022", "AC-023", "AC-031", "AC-032"]
    assert notes == []


def test_ac_trace_ignores_a_requirement_with_a_longer_number():
    ids, _ = ledger.derive_ac_ids(["REQ-008"], ["| AC-050 | REQ-0081 | x |\n"])

    assert ids == []


def test_ac_range_wider_than_the_limit_is_cut_and_noted():
    ids, notes = ledger.derive_ac_ids(["REQ-001"], ["REQ-001 AC-001〜999\n"])

    assert len(ids) == ledger.MAX_AC_RANGE
    assert ids[-1] == f"AC-{ledger.MAX_AC_RANGE:03d}"
    assert len(notes) == 1 and "AC-001〜999" in notes[0]


def test_seed_ids_exclude_the_decision_itself_and_repeat_nothing():
    decision = {"id": "DEC-300", "body": "SCR-007 を DEC-111 で置き換える。SCR-007 は残す", "reason": "FUNC-011（DEC-300）", "related": "REQ-008、SCR-007"}

    assert ledger.seed_ids(decision) == ["SCR-007", "DEC-111", "FUNC-011", "REQ-008"]


def test_kind_follows_ledger_then_generated_then_record_then_writable():
    kind = lambda rel: ledger.kind_of(rel, CONF)  # noqa: E731

    assert kind("ledger/features/FUNC-001.yaml") == ledger.PROPAGATION_LEDGER
    assert kind("docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-001.md") == ledger.PROPAGATION_GENERATED
    assert kind("docs/05_Development/03_Notes/実装後の振り返り_FUNC-001.md") == ledger.PROPAGATION_RECORD
    assert kind("docs/04_Design/01_Basic/基本設計での振り返り.md") == ledger.PROPAGATION_RECORD
    assert kind("docs/04_Design/01_Basic/基本設計書.md") == ledger.PROPAGATION_WRITABLE
    assert kind("project_state.yml") == ledger.PROPAGATION_WRITABLE


def test_a_path_in_both_generated_and_record_is_treated_as_generated_and_never_writable():
    conf = {**CONF, "read_only_paths": ["docs/06_Testing/**"]}

    assert ledger.kind_of("docs/06_Testing/a.md", conf) == ledger.PROPAGATION_GENERATED
    assert ledger.kind_of("ledger/a.yaml", {"searchable_paths": ["x"], "generated_paths": [], "read_only_paths": []}) == ledger.PROPAGATION_LEDGER


def test_lines_with_more_matching_words_come_first_and_are_shown_in_line_order():
    patterns = {"A-001": ledger.id_pattern("A-001"), "B-001": ledger.id_pattern("B-001")}
    lines = [f"行{n} A-001" for n in range(1, 12)] + ["行12 A-001 B-001", "行13 B-001"]
    hits = ledger.find_hits("\n".join(lines), patterns)

    shown = [n for n, _, _ in ledger.top_lines(hits)]

    assert len(shown) == ledger.MAX_LINES
    assert 12 in shown                       # 2語が当たった行は、先に選ばれる
    assert shown == sorted(shown)
    assert hits.counts == {"A-001": 12, "B-001": 2}
    assert len(hits.lines) == 13


def test_no_hit_in_a_text_gives_empty_hits():
    hits = ledger.find_hits("何も無い\n", {"A-001": ledger.id_pattern("A-001")})

    assert hits.counts == {} and hits.lines == []


# ---------- コマンド（隔離した台帳） ----------

HEADER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
"""
TBD_HEAD = """
## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
"""
DECISIONS = {
    "DEC-300": "| DEC-300 | 第2次に着手する。範囲は SCR-007 と API-015（REQ-008）。DEC-111 を置き換える | 試すため | 2026-10-16 | STK-004 | 個別承認 | 承認済み（2026-10-16・STK-004） | FUNC-011、REQ-008 |",
    "DEC-301": "| DEC-301 | ~~撤回した決定~~ | 撤回 | 2026-10-16 | STK-004 | 個別承認 | 承認済み（2026-10-16・STK-004） | SCR-007 |",
    "DEC-302": "| DEC-302 | 承認待ちの決定（SCR-007） | 理由 | 2026-10-16 | STK-004 | 個別承認 | 要 | SCR-007 |",
}
TBDS = [
    "| TBD-010 | 閉じた件 | STK-004 | 第2次の着手前まで | Closed（DEC-300） | SCR-007 |",
    "| TBD-011 | 太字で閉じた件 | STK-004 | 第2次の着手前まで | **Closed**（DEC-300） | SCR-007 |",
    "| TBD-012 | 期限が遅い開いた件 | STK-004 | 結合テストの計画時 | Open | SCR-007 |",
    "| TBD-013 | 期限が早い開いた件 | STK-004 | 第2次の着手前まで | Open（2026-10-20） | API-015 |",
    "| TBD-014 | 状態の書き方が決まりに無い件 | STK-004 | 第2次の着手前まで | 保留 | API-015 |",
]
SCOPE = """propagation:
  searchable_paths: ["docs/**/*.md", "project_state.yml", "ledger/**/*.yaml"]
  generated_paths: ["docs/06_Testing/**"]
  read_only_paths: ["docs/05_Development/03_Notes/**"]
"""
REQ_DOC = document("1.11", "2026-10-16", [("1.10", "2026-10-08", "ユーザー本人"), ("1.11", "2026-10-16", "ユーザー本人")],
                   body="| REQ-008 | 貸出履歴検索 | SCR-007 | 第2次へ |\n| AC-022〜023 | REQ-008 | SCR-007 | 第1次では満たさない |\n")


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )


def write(path: Path, text: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


def write_register(root: Path, decisions: tuple[str, ...] = ("DEC-300",), tbds: list[str] | None = None) -> None:
    tbd_table = TBD_HEAD + "\n".join(TBDS if tbds is None else tbds) + "\n"
    write(decision_register_path(root), HEADER + "\n".join(DECISIONS[i] for i in decisions) + "\n" + tbd_table)


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "tools").mkdir()
    copy_tools(tmp_path / "tools")
    write_register(tmp_path)
    write(tmp_path / "project_scope.yaml", SCOPE)
    write(tmp_path / "docs/03_Requirements/要件定義書.md", REQ_DOC)
    write(tmp_path / "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-011.md", "SCR-007 の条件\n")
    write(tmp_path / "docs/05_Development/03_Notes/実装後の振り返り_FUNC-011.md", "SCR-007 を作った\n")
    write(tmp_path / "docs/00_ProjectInfo/無関係.md", "何も関係しない\n")
    write(tmp_path / "project_state.yml", "next: SCR-007 の設計\n")
    write(tmp_path / "ledger/features/FUNC-011.yaml", "feature_id: FUNC-011\ndesign_elements: [SCR-007]\n")
    assert run(tmp_path, "init").returncode == 0
    return tmp_path


def pack(root: Path, decision: str = "DEC-300") -> Path:
    return root / "runs" / "propagation" / decision


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and "runs" not in p.relative_to(root).parts and p.relative_to(root).parts[0] != "tools"}


def section(text: str, heading: str) -> str:
    """見出し（`## …` で始まる行）から、次の `## ` までの本文。"""
    start = next(i for i, line in enumerate(text.splitlines()) if line.startswith(heading))
    out = []
    for line in text.splitlines()[start + 1:]:
        if line.startswith("## "):
            break
        out.append(line)
    return "\n".join(out)


def test_pack_lists_the_writable_document_with_its_hit_lines_and_state(repo):
    proc = run(repo, "propagate-pack", "DEC-300")

    assert proc.returncode == 0, proc.stderr
    text = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    writable = section(text, "## 書いてよい文書")
    assert "### docs/03_Requirements/要件定義書.md" in writable
    assert "### project_state.yml" in writable
    assert "- 7行: | REQ-008 | 貸出履歴検索 | SCR-007 | 第2次へ |" in writable
    assert "- 8行: | AC-022〜023 | REQ-008 | SCR-007 | 第1次では満たさない |" in writable
    assert "status approved・版 1.11・last_updated 2026-10-16／変更履歴の最新：1.11・2026-10-16・承認者「ユーザー本人」" in writable
    assert "【要確認】" not in writable
    assert "無関係" not in text


def test_pack_traces_the_acceptance_criteria_of_the_requirement(repo):
    run(repo, "propagate-pack", "DEC-300")

    text = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    assert "AC を辿って足したもの：AC-022 / AC-023）" in text


def test_pack_separates_documents_that_must_not_be_written(repo):
    run(repo, "propagate-pack", "DEC-300")

    text = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    writable = section(text, "## 書いてよい文書")
    not_written = section(text, "## 書かない文書")
    assert "単体テスト仕様書_FUNC-011.md" not in writable and "実装後の振り返り_FUNC-011.md" not in writable
    assert "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-011.md（台帳から生成される）" in not_written
    assert "docs/05_Development/03_Notes/実装後の振り返り_FUNC-011.md（過去の事実の記録）" in not_written


def test_pack_reads_the_ledger_but_lists_it_apart_from_the_documents(repo):
    run(repo, "propagate-pack", "DEC-300")

    text = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    assert "ledger/features/FUNC-011.yaml" not in section(text, "## 書いてよい文書")
    assert "- ledger/features（1件）：FUNC-011" in section(text, "## 台帳側")


def test_pack_lists_every_open_tbd_by_due_date_and_leaves_out_closed_ones(repo):
    run(repo, "propagate-pack", "DEC-300")

    text = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    ids = [line.split("|")[1].strip() for line in section(text, "## 閉じていない未決事項").splitlines() if line.startswith("| TBD-")]
    assert ids == ["TBD-013", "TBD-014", "TBD-012"]     # 期限の順。Closed と **Closed** は除く。決まりに無い状態は開いているものとして出す
    assert "## 閉じていない未決事項（TBD）の全件（3件。" in text


def test_pack_writes_the_decision_text(repo):
    run(repo, "propagate-pack", "DEC-300")

    text = (pack(repo) / "decisions.md").read_text(encoding="utf-8")
    assert "## DEC-300" in text
    assert "決定内容：第2次に着手する。範囲は SCR-007 と API-015（REQ-008）。DEC-111 を置き換える" in text
    assert "最終判断者の承認：承認済み（2026-10-16・STK-004）" in text


def test_pack_flags_a_document_whose_front_matter_and_history_disagree(repo):
    write(repo / "docs/03_Requirements/要件定義書.md",
          document("1.11", "2026-10-08", [("1.11", "2026-10-16", "ユーザー本人")], body="| REQ-008 | x | SCR-007 | y |\n"))

    run(repo, "propagate-pack", "DEC-300")

    writable = section((pack(repo) / "candidates.md").read_text(encoding="utf-8"), "## 書いてよい文書")
    assert "- 【要確認】日付が食い違う（last_updated 2026-10-08／変更履歴の最新 2026-10-16）" in writable


def test_pack_points_to_a_gaps_command_that_names_the_feature(repo):
    seed_feature(repo, "FUNC-011", design="SCR-007")

    run(repo, "propagate-pack", "DEC-300")

    text = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    ledger_part = section(text, "## 台帳側")
    assert "- FUNC-011（planning）：計画に対応が無い決定 1件" in ledger_part
    command = re.search(r"`python tools/ledger\.py ([^`]+)`", ledger_part)
    assert command and command.group(1) == "gaps --decision DEC-300"
    shown = run(repo, *command.group(1).split())          # 案内された手順を、そのまま実行する
    assert shown.returncode == 0, shown.stderr
    assert "FUNC-011（planning）：計画に対応が無い決定 1件" in shown.stdout


def test_pack_does_not_change_documents_or_the_ledger(repo):
    before = snapshot(repo)

    proc = run(repo, "propagate-pack", "DEC-300", "--also", "SCR-008", "--word", "第1次")

    assert proc.returncode == 0, proc.stderr
    assert snapshot(repo) == before


def test_also_adds_ids_and_word_adds_phrases_to_the_search(repo):
    write(repo / "docs/04_Design/01_Basic/画面設計.md", document("1.0", "2026-10-16", [("1.0", "2026-10-16", "ユーザー本人")], body="SCR-099 の画面。対象外とする\n"))

    run(repo, "propagate-pack", "DEC-300")
    without = (pack(repo) / "candidates.md").read_text(encoding="utf-8")
    proc = run(repo, "propagate-pack", "DEC-300", "--also", "scr-099", "--word", "対象外")
    with_extra = (pack(repo) / "candidates.md").read_text(encoding="utf-8")

    assert proc.returncode == 0, proc.stderr
    assert "画面設計.md" not in without
    assert "### docs/04_Design/01_Basic/画面設計.md" in with_extra
    assert "出現数：SCR-099×1、対象外×1" in with_extra
    assert "（追加で指定したID：SCR-099）" in with_extra


@pytest.mark.parametrize("scope, message", [
    (None, "project_scope.yaml がありません"),
    ("test_runner: {}\n", "propagation 項がありません"),
    ('propagation:\n  searchable_paths: ["docs/**/*.md"]\n  generated_paths: []\n', "propagation.read_only_paths が"),
    ('propagation:\n  searchable_paths: []\n  generated_paths: []\n  read_only_paths: []\n', "searchable_paths が空"),
    ('propagation:\n  searchable_paths: "docs/**"\n  generated_paths: []\n  read_only_paths: []\n', "propagation.searchable_paths が"),
    ('propagation:\n  searchable_paths: ["../outside/**/*.md"]\n  generated_paths: []\n  read_only_paths: []\n', "リポジトリの外を指すパターン"),
    ('propagation:\n  searchable_paths: ["docs/**/*.md"]\n  generated_paths: ["/etc/**"]\n  read_only_paths: []\n', "リポジトリの外を指すパターン"),
])
def test_pack_stops_without_a_usable_propagation_setting(repo, scope, message):
    path = repo / "project_scope.yaml"
    path.unlink()
    if scope is not None:
        write(path, scope)

    proc = run(repo, "propagate-pack", "DEC-300")

    assert proc.returncode == 1
    assert message in proc.stderr
    assert not pack(repo).exists()


def test_pack_stops_for_an_unknown_decision(repo):
    proc = run(repo, "propagate-pack", "DEC-999")

    assert proc.returncode == 1
    assert "DEC-999 は意思決定管理表にありません" in proc.stderr
    assert not pack(repo, "DEC-999").exists()


def test_pack_stops_for_a_struck_decision(repo):
    write_register(repo, ("DEC-300", "DEC-301"))

    proc = run(repo, "propagate-pack", "DEC-301")

    assert proc.returncode == 1
    assert "取り消し線で撤回されています" in proc.stderr
    assert not pack(repo, "DEC-301").exists()


def test_pack_warns_about_a_decision_that_is_not_approved_but_still_writes_the_pack(repo):
    write_register(repo, ("DEC-300", "DEC-302"))

    proc = run(repo, "propagate-pack", "DEC-302")

    assert proc.returncode == 0, proc.stderr
    assert "最終判断者の承認は「要」です" in proc.stdout
    assert (pack(repo, "DEC-302") / "candidates.md").exists()


def test_pack_stops_when_the_tbd_table_cannot_be_read(repo):
    path = decision_register_path(repo)
    write(path, HEADER + DECISIONS["DEC-300"] + "\n")           # 未決事項の表が無い

    proc = run(repo, "propagate-pack", "DEC-300")

    assert proc.returncode == 1
    assert "未決事項の表を読めません" in proc.stderr
    assert not pack(repo).exists()


def test_pack_rejects_an_also_that_is_not_an_id(repo):
    proc = run(repo, "propagate-pack", "DEC-300", "--also", "画面")

    assert proc.returncode == 1
    assert "--also は ID" in proc.stderr
    assert not pack(repo).exists()


def test_search_range_that_matches_nothing_and_unreadable_files_are_reported(repo):
    write(repo / "project_scope.yaml", SCOPE.replace('"project_state.yml"', '"project_state.yml", "notes/**/*.md"'))
    write(repo / "docs/00_ProjectInfo/壊れた.md", b"\xff\xfe SCR-007 \x80")

    proc = run(repo, "propagate-pack", "DEC-300")

    assert proc.returncode == 0, proc.stderr
    unchecked = section((pack(repo) / "candidates.md").read_text(encoding="utf-8"), "## 確かめられなかったところ")
    assert "`notes/**/*.md` に当たるファイルが1件もない" in unchecked
    assert "読めなかったファイル（UTF-8 でない・開けない）：docs/00_ProjectInfo/壊れた.md" in unchecked
