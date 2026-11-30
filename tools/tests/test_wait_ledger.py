"""待ち（ledger/waits/WAIT-*.yaml。人の答えを待って止まっている所の記録）と、`next` の待ちの表示・束ねる表示（6b の順4）。

開くのは人の `wait-open`（`next` は読むだけで自動では開かない）。答えは、答えのコマンドの成功が結び付ける（状態は変えない）。
『解けたか』は台帳の今の状態から導く（待ちの記録に持たない）。`ledger/waits/` が無い古い台帳は、待ちが無いものとして読む。"""
import hashlib
import json
import pathlib
import shutil
import sys

import pytest
import yaml

from approval_cli_options import _capture_parser
from test_approval_command_coverage import CLASSIFICATION
from test_integration_readiness import PLAN, import_plan, ledger, put_feature, repo  # noqa: F401  repo はフィクスチャ
from test_progress_data import progress, put_task

TOOLS = pathlib.Path(__file__).resolve().parents[1]
SCHEMA = json.loads((TOOLS / "schemas" / "wait.schema.json").read_text(encoding="utf-8"))["properties"]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib.domain import waits  # noqa: E402
from ledgerlib.vocab import STOP_REASONS, STOP_TO_WAIT_KIND, WAIT_HOLDS, WAIT_KINDS, WAIT_SUPPORTS, WAIT_TARGET_KINDS  # noqa: E402

# 承認系の確認の層（settings.json の ask・Hook の APR）にあるのに、待ちの種類を持たないサブコマンドと、その理由
NO_WAIT_KIND = {
    "import-catalog": "機能一覧の取り込みは、機能（Feature）に属さない入口の承認",
    "import-map": "連携の地図の取り込みは、機能に属さない入口の承認",
    "validate": "--accept-error・--accept-unaudited は、止まりを人に答えさせる入口でなく、検査の結果の受け入れ（待ちとして開く場面を持たない）",
    "record-sensitivity": "--exempt（感度確認の免除）は、止まりでなく、記録のときの判断",
    "resolve-mutant": "変異の裁定は、変異の待ち行列の中で完結する（指摘の状態から導かれる）",
    "record-elements": "実装した設計要素の記録は、Feature を閉じる前の記録（next の止まり design_elements_*）で、人の判断の待ちではない",
    "start": "start --reason は、着手の順序を人が変えるときの理由の記録で、止まりに答える入口ではない",
    "triage-adversary": "--without-fact-check は、事実確認が失敗し続けるときに、仕分けの前提を人の判断で外す記録で、"
                        "next の止まり（待ちを開く場面）を持たない",
}


def wait_files(root):
    d = root / "ledger" / "waits"
    return sorted(p.name for p in d.glob("WAIT-*.yaml")) if d.exists() else []


def load_wait(root, wid):
    return yaml.safe_load((root / "ledger" / "waits" / f"{wid}.yaml").read_text(encoding="utf-8"))


def next_row(root, fid):
    r = ledger(root, "next", fid, "--json")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)[0]


# ---- 固定語彙：Schema の enum と vocab.py が同じ（SN-01） ----

def test_schema_enums_match_the_vocabulary():
    assert SCHEMA["kind"]["enum"] == list(WAIT_KINDS)
    assert [s for s in SCHEMA["stop_reason"]["enum"] if s is not None] == list(STOP_REASONS)
    assert SCHEMA["support"]["enum"] == list(WAIT_SUPPORTS)
    assert SCHEMA["target"]["properties"]["kind"]["enum"] == list(WAIT_TARGET_KINDS)
    assert SCHEMA["note"]["maxLength"] == SCHEMA["chosen_move"]["maxLength"] == waits.TEXT_LIMIT


def test_every_kind_has_a_label_and_a_known_hold_and_stops_map_to_kinds():
    assert all(k["label"] and k["hold"] in WAIT_HOLDS for k in WAIT_KINDS.values())
    assert set(STOP_TO_WAIT_KIND) <= set(STOP_REASONS) and set(STOP_TO_WAIT_KIND.values()) <= set(WAIT_KINDS)
    assert any(k["hold"] == "batch" for k in WAIT_KINDS.values())          # 束ねる表示の対象がある


# ---- 答えのコマンドは、承認系の確認の層（APR・ask）の一覧と食い違わない（正本は test_approval_command_coverage.CLASSIFICATION） ----

def confirmed_ledger_commands():
    """settings.json の ask か Hook の APR で確認される ledger.py のサブコマンド（フラグつきの確認も含む）。"""
    return {sub for (tool, sub, _flag), (layer, *_rest) in CLASSIFICATION.items() if tool == "ledger" and layer != "none"}


def test_answer_commands_are_all_in_the_confirmation_layers():
    confirmed = confirmed_ledger_commands()
    answers = {c for kind in WAIT_KINDS.values() for c in kind["answers"]}
    assert answers <= confirmed, f"確認の層に無い答えのコマンド：{sorted(answers - confirmed)}"


def test_confirmation_layer_commands_are_all_answers_or_excluded_with_a_reason():
    confirmed = confirmed_ledger_commands()
    answers = {c for kind in WAIT_KINDS.values() for c in kind["answers"]}
    assert confirmed - answers == set(NO_WAIT_KIND), sorted((confirmed - answers) ^ set(NO_WAIT_KIND))
    assert all(NO_WAIT_KIND.values())                                         # 理由が空でない


# ---- 答えのコマンド → どの待ちに答えたことになるか ----

PARSER = _capture_parser("ledger")      # 実際の引数の定義。引数の名前が変わったとき、規則が黙って働かなくならないように、ここを通す
BY = ["--by", "STK-001"]
RULE_CASES = [
    (["plan-gate", "FUNC-1", "--approve", *BY], ("plan_approval", "FUNC-1", "plan-gate:FUNC-1")),
    (["plan-gate", "FUNC-1", "--reject", *BY], None),                       # 却下は止まりが続くので答えに数えない
    (["human-gate", "FUNC-1", "--approve", *BY], ("final_approval", "FUNC-1", "human-gate:FUNC-1")),
    (["human-gate", "FUNC-1", "--reject", *BY], None),
    (["legacy", "FUNC-1", "--accept", *BY, "--reason", "x"], ("legacy_decision", "FUNC-1", "legacy:FUNC-1")),
    (["legacy", "FUNC-1", "--retrofit", *BY, "--reason", "x"], ("legacy_decision", "FUNC-1", "legacy:FUNC-1")),
    (["run-review", "FUNC-1", "--override", *BY, "--reason", "x"], ("review_override", "FUNC-1", "run-review:FUNC-1")),
    (["run-review", "FUNC-1"], None),
    (["run-test-code-review", "TST-1-01", "--override", *BY, "--reason", "x"], ("review_override", "TST-1-01", "run-test-code-review:TST-1-01")),
    (["run-failure-review", "UT-1", "--override", *BY, "--reason", "x"], ("review_override", "UT-1", "run-failure-review:UT-1")),
    (["cancel", "DEV-1-01", *BY, "--reason", "x"], ("task_cancel", "DEV-1-01", "cancel:DEV-1-01")),
    (["cycle", "DEV-1-01", "--override", *BY, "--reason", "x"], ("loop_limit", "DEV-1-01", "cycle:DEV-1-01")),
    (["cycle", "DEV-1-01", "--override", "--dry-run", *BY, "--reason", "x"], None),   # 確かめるだけは答えに数えない
    (["cycle", "DEV-1-01"], None),
    (["loop", "FUNC-1", "--until", "18:00", "--max-cost", "20", *BY], ("loop_budget", "FUNC-1", "loop:FUNC-1")),
    (["loop", "FUNC-1", "--dry-run"], None),                                          # 確かめるだけは答えに数えない
    (["loop", "FUNC-1"], None),                                                        # 上限の無い起動は、引数の誤りで止まる
    (["record-gate", "DEV-1-01-C02", "--method", "manual_review", "--source", "s", "--result", "passed", "--accept-major", "RVF-1",
      "--accept-major-ref", "TBD-1", *BY], ("accept_major", "DEV-1-01", "record-gate:DEV-1-01-C02")),
    (["record-gate", "DEV-1-01-C02", "--method", "manual_review", "--source", "s", "--result", "passed"], None),
    (["record-failure", "UT-1", "--class", "product_defect", "--note", "n", *BY, "--final"], ("failure_final", "UT-1", "record-failure:UT-1")),
    (["record-failure", "UT-1", "--class", "product_defect", "--note", "n", *BY], None),
    (["env-ready", "ENV-DB", *BY], ("env_ready", "ENV-DB", "env-ready:ENV-DB")),
    (["record-check", "IT-1", "--result", "passed", "--note", "n", *BY], ("manual_check", "IT-1", "record-check:IT-1")),
    (["show", "feature", "FUNC-1"], None),
    (["next"], None),
]


@pytest.mark.parametrize("argv, expected", RULE_CASES, ids=[" ".join(a[:3]) for a, _ in RULE_CASES])
def test_answer_rule(argv, expected):
    assert waits.answer_rule(PARSER.parse_args(argv)) == expected


def test_stop_reasons_with_a_wait_kind_are_answered_on_the_feature_itself():
    # `wait-open <機能> --from-next` は対象が機能の待ちを作る。答えのコマンドが、その機能の ID で待ちを探せない種類は入れない
    for stop, kind in STOP_TO_WAIT_KIND.items():
        rules = [rule for _argv, rule in RULE_CASES if rule and rule[0] == kind]
        assert rules and all(rule[1].startswith("FUNC-") for rule in rules), (stop, kind)


def test_the_target_kinds_of_a_wait_kind_are_the_targets_the_answer_rules_look_for():
    from ledgerlib.reporting.waits_cmd import target_kind_of
    from ledgerlib.vocab import WAIT_KIND_TARGETS, WAIT_TARGET_KINDS
    assert set(WAIT_KIND_TARGETS) == set(WAIT_KINDS) and all(set(v) <= set(WAIT_TARGET_KINDS) for v in WAIT_KIND_TARGETS.values())
    for _argv, rule in RULE_CASES:
        if rule:
            assert target_kind_of(rule[1]) in WAIT_KIND_TARGETS[rule[0]], rule             # 答えのコマンドが探す対象で、待ちを開ける
    assert WAIT_KIND_TARGETS["design_gap"] == ("decision",)


def test_every_answer_kind_is_reachable_by_a_rule():
    reached = {rule[0] for args, rule in RULE_CASES if rule}
    assert reached == set(WAIT_KINDS) - {"design_gap"}                         # design_gap の答えはコマンドでなく TBD・DEC への参照


# ---- 秘密らしい文字列・長さ ----

@pytest.mark.parametrize("text", [
    "token=abcdef123456", "password: hunter2hunter2", "sk-abcdefghijklmnopqrstuv", "AKIAABCDEFGHIJKLMNOP",
    "-----BEGIN RSA PRIVATE KEY-----", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "postgres://user:pw123@db/app",
])
def test_secret_looking_text_is_refused(text):
    assert waits.text_problem("--note", text)


@pytest.mark.parametrize("text", [None, "", "TBD-012 を見て決める", "plan-gate は FUNC-001 の計画版3を承認する", "x" * waits.TEXT_LIMIT])
def test_ordinary_text_is_accepted(text):
    assert waits.text_problem("--note", text) is None


def test_too_long_text_is_refused():
    assert waits.text_problem("--note", "x" * (waits.TEXT_LIMIT + 1))


# ---- wait-open・wait-resolve ----

def test_wait_open_writes_a_valid_record_and_refuses_duplicates(repo):
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    r = ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel", "--support", "explanation", "--role", "STK-001", "--note", "試行の上限")
    assert r.returncode == 0, r.stderr
    assert wait_files(repo) == ["WAIT-001.yaml"]
    w = load_wait(repo, "WAIT-001")
    assert (w["kind"], w["target"], w["support"], w["role"], w["answer_ref"]) == ("task_cancel", {"kind": "task", "id": "DEV-101-01"}, "explanation", "STK-001", None)
    again = ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel")
    assert again.returncode == 1 and "WAIT-001" in again.stderr and wait_files(repo) == ["WAIT-001.yaml"]
    other = ledger(repo, "wait-open", "DEV-101-01", "--kind", "review_override")             # 種類が違えば開ける
    assert other.returncode == 0 and wait_files(repo) == ["WAIT-001.yaml", "WAIT-002.yaml"]
    assert ledger(repo, "show", "wait", "WAIT-001").returncode == 0


@pytest.mark.parametrize("args, message", [
    (["FUNC-999", "--kind", "plan_approval"], "台帳にありません"),
    (["WHAT-1", "--kind", "plan_approval"], "対象の種類を読み取れません"),
    (["DEV-101-01"], "--kind か --from-next"),
    (["DEV-101-01", "--kind", "task_cancel", "--note", "token=abcdef123456"], "秘密らしい文字列"),
    (["DEV-101-01", "--kind", "task_cancel", "--chosen-move", "x" * 201], "200 文字以内"),
    (["DEV-101-01", "--kind", "task_cancel", "--role", "山田"], "STK-"),
    (["DEV-101-01", "--kind", "plan_approval"], "plan_approval の待ちの対象は feature です"),       # 対象の種類が、種類と合わない
    (["TBD-012", "--kind", "plan_approval"], "plan_approval の待ちの対象は feature です"),
    (["FUNC-101", "--kind", "design_gap"], "design_gap の待ちの対象は decision です"),
    (["FUNC-101", "--kind", "env_ready"], "env_ready の待ちの対象は environment です"),
])
def test_wait_open_refuses_bad_input_and_writes_nothing(repo, args, message):
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    r = ledger(repo, "wait-open", *args)
    assert r.returncode != 0 and message in r.stderr, (r.returncode, r.stderr)
    assert wait_files(repo) == []


def test_design_gap_keeps_only_a_reference_to_the_decision(repo):
    r = ledger(repo, "wait-open", "TBD-012", "--kind", "design_gap")
    assert r.returncode == 0, r.stderr
    w = load_wait(repo, "WAIT-001")
    assert w["target"] == {"kind": "decision", "id": "TBD-012"} and not (set(w) & {"title", "body", "options", "text"})


def test_wait_resolve_binds_an_answer_once(repo):
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    assert ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel").returncode == 0
    r = ledger(repo, "wait-resolve", "WAIT-001", "--answer-ref", "cancel:DEV-101-01", "--role", "STK-001")
    assert r.returncode == 0, r.stderr
    w = load_wait(repo, "WAIT-001")
    assert w["answer_ref"] == "cancel:DEV-101-01" and w["answered_at"] and w["role"] == "STK-001"
    assert ledger(repo, "wait-resolve", "WAIT-001", "--answer-ref", "x:y").returncode == 1        # 二重に結び付けない
    assert ledger(repo, "wait-resolve", "WAIT-099", "--answer-ref", "x:y").returncode == 1


@pytest.mark.parametrize("args, message", [
    (["--answer-ref", "cancel:DEV-101-01", "--role", "山田"], "STK-"),                 # 氏名は書かない（Schema の形）
    (["--answer-ref", "token=abcdef123456"], "秘密らしい文字列"),
    (["--answer-ref", "x" * 201], "200 文字以内"),
    (["--answer-ref", ""], "--answer-ref が空です"),                                     # 空は「成功」と出して、解けないまま時刻だけ入った
    (["--answer-ref", "   "], "--answer-ref が空です"),
    (["--answer-ref", "x"], "<cancel>:<対象ID> の形です"),                                # 形でない
    (["--answer-ref", "cancel:"], "<cancel>:<対象ID> の形です"),
    (["--answer-ref", "plan-gate:DEV-101-01"], "<cancel>:<対象ID> の形です"),               # task_cancel の答えのコマンドでない
])
def test_wait_resolve_checks_its_input_and_leaves_the_record_unchanged(repo, args, message):
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    assert ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel").returncode == 0
    before = (repo / "ledger" / "waits" / "WAIT-001.yaml").read_bytes()
    r = ledger(repo, "wait-resolve", "WAIT-001", *args)
    assert r.returncode == 1 and message in r.stderr, (r.returncode, r.stderr)
    assert (repo / "ledger" / "waits" / "WAIT-001.yaml").read_bytes() == before


# ---- 答えのコマンドが、開いた待ちに答えを結び付ける（本物のコマンドで） ----

def test_cancel_binds_the_open_wait_and_changes_nothing_else(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    assert ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel").returncode == 0
    r = ledger(repo, "cancel", "DEV-101-01", "--by", "STK-001", "--reason", "方針の変更")
    assert r.returncode == 0, r.stderr
    w = load_wait(repo, "WAIT-001")
    assert w["answer_ref"] == "cancel:DEV-101-01" and w["answered_at"]
    assert yaml.safe_load((repo / "ledger" / "tasks" / "DEV-101-01.yaml").read_text(encoding="utf-8"))["status"] == "cancelled"


def test_a_failed_answer_command_does_not_bind(repo):
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")             # completed は中止できない
    assert ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel").returncode == 0
    assert ledger(repo, "cancel", "DEV-101-01", "--by", "STK-001", "--reason", "x").returncode != 0
    assert load_wait(repo, "WAIT-001")["answer_ref"] is None


def test_an_answer_for_another_kind_or_target_does_not_bind(repo):
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    put_task(repo, "DEV-101-02", "FUNC-101", "blocked")
    assert ledger(repo, "wait-open", "DEV-101-01", "--kind", "review_override").returncode == 0     # 種類が違う
    assert ledger(repo, "wait-open", "DEV-101-02", "--kind", "task_cancel").returncode == 0           # 対象が違う
    assert ledger(repo, "cancel", "DEV-101-01", "--by", "STK-001", "--reason", "x").returncode == 0
    assert load_wait(repo, "WAIT-001")["answer_ref"] is None and load_wait(repo, "WAIT-002")["answer_ref"] is None


# ---- next に待ちが出る・状態から導く・古い台帳 ----

def test_next_without_waits_dir_shows_no_waits_and_creates_nothing(repo):
    put_feature(repo, "FUNC-101", status="executing")
    shutil.rmtree(repo / "ledger" / "waits", ignore_errors=True)            # init が作る空のフォルダも無い、waits を知らない古い台帳
    assert not (repo / "ledger" / "waits").exists()
    row = next_row(repo, "FUNC-101")
    assert row["waits"] == [] and row["wait_bundles"] == []
    r = ledger(repo, "next")
    assert r.returncode == 0 and not (repo / "ledger" / "waits").exists()


def digest(root):
    h = hashlib.sha256()
    for p in sorted((root / "ledger").rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


def test_next_does_not_open_waits_by_itself(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    before = digest(repo)
    assert row_stop(repo) == "plan_approval"
    assert digest(repo) == before and wait_files(repo) == []


def row_stop(root, fid="FUNC-101"):
    return next_row(root, fid)["stop"]


def test_wait_open_from_next_copies_the_stop_and_the_open_wait_matches_it(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    stop = row_stop(repo)
    r = ledger(repo, "wait-open", "FUNC-101", "--from-next")
    assert r.returncode == 0, r.stderr
    w = load_wait(repo, "WAIT-001")
    assert (w["kind"], w["stop_reason"], w["stage"]) == (STOP_TO_WAIT_KIND[stop], stop, "計画の承認")
    assert w["answers"] and all(a["command"] for a in w["answers"])
    row = next_row(repo, "FUNC-101")
    assert [(x["id"], x["state"]) for x in row["waits"]] == [("WAIT-001", "open")]            # next の止まりと待ちが食い違わない


def test_an_open_wait_whose_state_already_moved_on_is_shown_as_a_mismatch(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    assert ledger(repo, "wait-open", "FUNC-101", "--from-next").returncode == 0
    put_feature(repo, "FUNC-101", status="executing")                                           # 状態は進んだが、答えは結び付いていない
    row = next_row(repo, "FUNC-101")
    assert row["stop"] != "plan_approval"
    assert [x["state"] for x in row["waits"]] == ["mismatch"]
    text = ledger(repo, "next").stdout
    assert "食い違い" in text


def test_wait_open_from_next_refuses_a_stop_that_has_no_wait_kind(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    put_task(repo, "TST-101-01", "FUNC-101", "failed")                                           # task_failed: 答えのコマンドで解ける待ちではない
    assert row_stop(repo) == "task_failed"
    r = ledger(repo, "wait-open", "FUNC-101", "--from-next")
    assert r.returncode == 1 and "対応しません" in r.stderr and wait_files(repo) == []
    with_kind = ledger(repo, "wait-open", "FUNC-101", "--from-next", "--kind", "legacy_decision")      # --kind を足しても、止まりが対応しなければ同じ
    assert with_kind.returncode == 1 and "--from-next を付けずに" in with_kind.stderr and wait_files(repo) == []
    followed = ledger(repo, "wait-open", "FUNC-101", "--kind", "legacy_decision")                      # 案内どおり --from-next を外すと開く
    assert followed.returncode == 0, followed.stderr
    assert wait_files(repo) == ["WAIT-001.yaml"]


# ---- MV-04：同じ種類の「まとめてよい」の待ちを1つに並べる（並べるだけ） ----

def test_batch_waits_of_one_kind_are_bundled_and_stop_waits_never_are(repo):
    assert import_plan(repo, PLAN).returncode == 0
    for tid in ("IT-901", "IT-902"):
        assert ledger(repo, "wait-open", tid, "--kind", "manual_check").returncode == 0, tid
    row = next_row(repo, "INT-001")
    assert [b["kind"] for b in row["wait_bundles"]] == ["manual_check"]
    assert row["wait_bundles"][0]["targets"] == ["IT-901", "IT-902"] and len(row["wait_bundles"][0]["wait_ids"]) == 2
    text = ledger(repo, "next").stdout
    assert "束ねた表示" in text and "まとめての選択はしない" in text
    # 「止める」種類は、同じ種類が複数あっても束ねない（1件ずつ読んで答える）
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    put_task(repo, "DEV-101-02", "FUNC-101", "blocked")
    for tid in ("DEV-101-01", "DEV-101-02"):
        assert ledger(repo, "wait-open", tid, "--kind", "task_cancel").returncode == 0
    assert all(b["kind"] != "task_cancel" for r in json.loads(ledger(repo, "next", "--json").stdout) for b in r["wait_bundles"])


def test_a_single_batch_wait_is_not_bundled(repo):
    assert import_plan(repo, PLAN).returncode == 0
    assert ledger(repo, "wait-open", "IT-901", "--kind", "manual_check").returncode == 0
    row = next_row(repo, "INT-001")
    assert len(row["waits"]) == 1 and row["wait_bundles"] == []


def test_answered_waits_are_not_listed_and_the_answer_command_binds_through_the_batch(repo):
    assert import_plan(repo, PLAN).returncode == 0
    for tid in ("IT-901", "IT-902"):
        assert ledger(repo, "wait-open", tid, "--kind", "manual_check").returncode == 0
    assert ledger(repo, "wait-resolve", "WAIT-001", "--answer-ref", "record-check:IT-901").returncode == 0
    row = next_row(repo, "INT-001")
    assert [w["target"] for w in row["waits"]] == ["IT-902"] and row["wait_bundles"] == []


# ---- 進み具合の画面（board の _progress_data）：next と同じ待ちを出す。待ちが無い台帳ではデータを変えない（LC-04） ----

WAIT_KEYS = {"waits", "wait_bundles"}


def board_rows(data):
    return {**{f["id"]: f for f in data["features"]}, **({data["it"]["id"]: data["it"]} if data["it"]["id"] else {})}


@pytest.mark.parametrize("waits_dir", ["missing", "empty"])
def test_board_data_without_waits_has_no_wait_items(repo, waits_dir):
    assert import_plan(repo, PLAN).returncode == 0
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    if waits_dir == "missing":
        shutil.rmtree(repo / "ledger" / "waits", ignore_errors=True)      # waits を知らない古い台帳
    else:
        (repo / "ledger" / "waits").mkdir(exist_ok=True)
    _, data = progress(repo)
    assert all(not (WAIT_KEYS & set(row)) for row in board_rows(data).values())
    assert "orphan_waits" not in data
    if waits_dir == "missing":
        assert not (repo / "ledger" / "waits").exists()                    # 画面を作っても、フォルダを作らない


def test_board_shows_the_same_waits_and_bundles_as_next(repo):
    assert import_plan(repo, PLAN).returncode == 0
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    assert ledger(repo, "wait-open", "FUNC-101", "--from-next").returncode == 0                  # 止める種類（計画の承認）
    for tid in ("IT-901", "IT-902"):
        assert ledger(repo, "wait-open", tid, "--kind", "manual_check").returncode == 0, tid     # まとめてよい種類が2件 → 束
    _, data = progress(repo)
    rows = board_rows(data)
    nexts = {r["id"]: r for r in json.loads(ledger(repo, "next", "--json").stdout)}
    with_waits = {rid for rid, r in nexts.items() if r["waits"]}
    assert with_waits == {"FUNC-101", "INT-001"} == {rid for rid, row in rows.items() if "waits" in row}
    for rid in with_waits:
        assert [(w["id"], w["state"], w["target"]) for w in rows[rid]["waits"]] == \
               [(w["id"], w["state"], w["target"]) for w in nexts[rid]["waits"]], rid
        assert [b["wait_ids"] for b in rows[rid]["wait_bundles"]] == [b["wait_ids"] for b in nexts[rid]["wait_bundles"]], rid
    assert [b["targets"] for b in rows["INT-001"]["wait_bundles"]] == [["IT-901", "IT-902"]]
    assert rows["FUNC-101"]["wait_bundles"] == []                                                  # 止める種類は束ねない
    assert "orphan_waits" not in data                                                              # 持ち主の行に出た待ちは、持ち主の分からない待ちに出ない
    # 表示の文言はデータが持つ（描く側に語彙を持たせない）。`next` の文字の出力と同じ文言
    text = ledger(repo, "next").stdout
    for w in rows["FUNC-101"]["waits"] + rows["INT-001"]["waits"]:
        assert w["state_label"] in text and w["hold_label"] in text
    assert rows["INT-001"]["wait_bundles"][0]["note"] in text


def test_board_marks_a_wait_whose_state_already_moved_on_as_a_mismatch(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    assert ledger(repo, "wait-open", "FUNC-101", "--from-next").returncode == 0
    _, data = progress(repo)
    assert [w["state"] for w in board_rows(data)["FUNC-101"]["waits"]] == ["open"]                  # 止まりと待ちが一致
    put_feature(repo, "FUNC-101", status="executing")
    _, data = progress(repo)
    assert [w["state"] for w in board_rows(data)["FUNC-101"]["waits"]] == ["mismatch"] == \
           [w["state"] for w in next_row(repo, "FUNC-101")["waits"]]


def test_check_waits_counts_both_directions_of_mismatch(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    r = ledger(repo, "next", "--check-waits")                                   # 計画の承認で止まっているのに、待ちが無い
    assert r.returncode == 1 and "FUNC-101 は plan_approval で止まっているが、plan_approval の待ちが開いていない" in r.stdout
    assert r.stdout.strip().endswith("食い違い：1件")
    assert ledger(repo, "wait-open", "FUNC-101", "--from-next").returncode == 0
    r = ledger(repo, "next", "--check-waits")                                   # 一致
    assert (r.returncode, r.stdout.strip()) == (0, "待ちと止まりの食い違い：0件")
    put_feature(repo, "FUNC-101", status="executing")
    r = ledger(repo, "next", "--check-waits")                                   # 開いているのに、状態では解けている
    assert r.returncode == 1 and "WAIT-001（計画の承認）は開いているが、FUNC-101 の状態では既に解けている" in r.stdout


def test_board_lists_waits_without_an_owner_on_the_whole_view(repo):
    assert ledger(repo, "wait-open", "TBD-012", "--kind", "design_gap").returncode == 0
    _, data = progress(repo)
    assert [w["target"] for w in data["orphan_waits"]] == ["TBD-012"]
    assert all(not (WAIT_KEYS & set(row)) for row in board_rows(data).values())
    assert "TBD-012" in ledger(repo, "next").stdout                                                 # next も同じ待ちを、持ち主の分からない待ちに出す
