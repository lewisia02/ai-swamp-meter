"""コマンドラインの入口（main：引数の組み立てと、コマンドの振り分け）と、Ledgerを書き換えるコマンドの後の自動の作り直し
（実装チェックリスト・機能一覧のボード）。tools/ledger.py は main を呼ぶだけ。"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from ledgerlib.agents.adversary import cmd_import_adversary, cmd_run_adversary, cmd_triage_adversary, cmd_verify_rejects
from ledgerlib.agents.fact_check import cmd_run_fact_check
from ledgerlib.agents.common import HEADLESS_ENV_VAR
from ledgerlib.agents.cycle import cmd_cycle
from ledgerlib.agents.loop import cmd_loop
from ledgerlib.agents.failure import cmd_import_failure_review, cmd_record_failure, cmd_run_failure_review
from ledgerlib.agents.mutants import cmd_run_mutants
from ledgerlib.agents.propagate import cmd_propagate_run
from ledgerlib.checks.mutation import cmd_apply_mutants, cmd_resolve_mutant
from ledgerlib.agents.quality import cmd_import_quality, cmd_run_quality_check
from ledgerlib.agents.recover import cmd_recover
from ledgerlib.agents.review import cmd_import_review, cmd_run_review
from ledgerlib.agents.runner import cmd_run
from ledgerlib.agents.plan import PLAN_ROLES, cmd_run_plan
from ledgerlib.agents.test_analysis import cmd_run_integration_analysis, cmd_run_test_analysis
from ledgerlib.agents.test_code_review import cmd_import_test_code_review, cmd_run_test_code_review
from ledgerlib.checks.adapters import ADAPTER_KINDS, CheckTimeout, CheckUnavailable, _DEFAULT_SYMBOL_KINDS, cmd_adapter_test, cmd_check_adapters, cmd_symbols
from ledgerlib.checks.env_derive import ENV_STAGES
from ledgerlib.checks.environment import cmd_check_env
from ledgerlib.checks.gate import cmd_human_gate, cmd_legacy, cmd_plan_gate, cmd_record_gate
from ledgerlib.scope_init import cmd_init_scope
from ledgerlib.checks.hide import BlindWorkerError, _blind_guard
from ledgerlib.checks.reopen import cmd_reopen_test_task
from ledgerlib.checks.report_shape import CHECK_REPORT_KINDS, cmd_check_report
from ledgerlib.checks.validate import cmd_cancel, cmd_validate
from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.decisions_link import DecisionsUnavailable
from ledgerlib.domain.doc_version import cmd_check_doc_versions
from ledgerlib.domain.feature import cmd_init
from ledgerlib.domain.plan_import import cmd_import_plan
from ledgerlib.domain.propagate import cmd_propagate_pack
from ledgerlib.domain.propagate_apply import cmd_propagate_apply
from ledgerlib.domain.cycle_lock import CYCLE_ID_ENV, write_refusal
from ledgerlib.domain.off_loop import OffLoopMove, off_loop_move, task_of_item
from ledgerlib.domain.run_marker import _run_guard
from ledgerlib.domain.patterns import SWEEP_JUDGEMENT_RULE, _add_pattern_args
from ledgerlib.domain.review import _TRIAGE_ACTIONS, _add_override_args
from ledgerlib.domain.waits import bind_answer_after
from ledgerlib.domain.trace import cmd_carry_over, cmd_resolve_finding, cmd_stale, cmd_trace
from ledgerlib.integration.connection_map import cmd_import_map
from ledgerlib.integration.it_board import cmd_env_ready, cmd_it_board, cmd_record_check, cmd_record_sensitivity, cmd_rerun_integration
from ledgerlib.gitops import GitReadError, _unquote_paths_for_children
from ledgerlib.paths import ENTITY_DIRS, REPO_ROOT
from ledgerlib.scope import load_non_writing_commands
from ledgerlib.vocab import OCCURRENCE_KINDS, PERMANENT_FIX_KINDS, REACTION_RESULTS, STOP_REASONS, SWEEP_OUTCOMES, WAIT_KINDS, WAIT_SUPPORTS
from ledgerlib.reporting.catalog_links import cmd_catalog_links
from ledgerlib.reporting.catalog import _render_board, _write_board, _write_graph, cmd_board, cmd_import_catalog, cmd_record_elements, cmd_start
from ledgerlib.reporting.cost import cmd_cost
from ledgerlib.reporting.stop_stats import cmd_stop_stats
from ledgerlib.reporting.graph import _render_graph
from ledgerlib.reporting.brief import KINDS as BRIEF_KINDS, cmd_brief
from ledgerlib.reporting.gaps import cmd_gaps
from ledgerlib.reporting.next_view import cmd_next
from ledgerlib.reporting.stage_events import capture_stages, record_changes, record_off_loop_move
from ledgerlib.reporting.patterns_cmd import cmd_patterns, cmd_record_pattern, cmd_record_permanent_fix, cmd_record_reaction, cmd_record_sweep
from ledgerlib.reporting.waits_cmd import cmd_wait_open, cmd_wait_resolve
from ledgerlib.reporting.report import _render_checklist, cmd_checklist, cmd_handover, cmd_report, cmd_show, cmd_unit_spec
from ledgerlib.reporting.issues import cmd_issues
from ledgerlib.reporting.retro import cmd_retro
from ledgerlib.store import ledger_written, load_entity, reading_once


# Ledgerを書き換えるコマンドの後に、実装チェックリストを作り直す対象。値は、引数からFeature IDを求める方法。
# 実装チェックリストは実行時点のLedgerを写したスナップショットで、runs/（git管理外）に置かれるため、
# 作り直さないと古い版（例：計画段階の全項目「未」）が残り、進捗の根拠として誤読される。
_CHECKLIST_REFRESH_COMMANDS = {
    "validate": "task_id", "cancel": "task_id", "recover": "task_id", "reopen-test-task": "task_id", "record-gate": "checklist_id",
    "plan-gate": "feature_id", "human-gate": "feature_id", "legacy": "feature_id",
}


def _feature_id_for_refresh(args: argparse.Namespace) -> str | None:
    key = _CHECKLIST_REFRESH_COMMANDS.get(getattr(args, "command", ""))
    if key is None:
        return None
    value = getattr(args, key, None)
    if not value:
        return None
    if key == "feature_id":
        return value
    task_id = task_of_item(value) if key == "checklist_id" else value
    task = load_entity("task", task_id)
    return task.get("feature_id") if task else None


def _refresh_checklist_after(args: argparse.Namespace) -> None:
    """Ledgerを書き換えたコマンドの後に、そのFeatureの実装チェックリストを作り直す。失敗しても本来の処理の結果は変えず、警告だけ出す。"""
    try:
        feature_id = _feature_id_for_refresh(args)
        if feature_id is None or load_entity("feature", feature_id) is None:
            return
        out_dir = REPO_ROOT / "runs" / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"checklist-{feature_id}.md"
        out_path.write_text(_render_checklist(feature_id), encoding="utf-8")
        print(f"実装チェックリストを更新しました: {out_path}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: 実装チェックリストを更新できませんでした（{e}）。`ledger.py checklist` で作り直してください", file=sys.stderr)


# Feature・Taskの状態を変えるコマンドの後に、機能一覧のボード・進み具合の画面（docs/overview.html）を作り直す対象。
# 画面は生成物で、作り直さないと承認（closed）後も古い状態（例：実装中）が残る。
# Taskの段ごとに生成を待つことになるため、生成は読んだ台帳を使い回して短くしている（store.reading_once）。
_BOARD_REFRESH_COMMANDS = frozenset({
    "start", "import-plan", "run-plan", "plan-gate", "import-review", "human-gate", "legacy", "record-elements",
    "run", "validate", "record-gate", "import-adversary", "triage-adversary", "import-quality", "apply-mutants",
    "resolve-mutant", "recover", "cancel", "reopen-test-task",
})


def _refresh_board_after(args: argparse.Namespace) -> None:
    """Featureの状態を変えたコマンドの後に、ボードと進み具合の画面を作り直す。機能一覧が無ければ何もしない。
    台帳を書いたときに限る。終了コードでは決めない（`run`・`validate` は、Taskを failed にしたうえで1を返す。
    書く前に止まった失敗は、作り直さない）。
    「新たに着手できるようになった」の比較の基準（it-ready-snapshot）は更新しない。失敗しても本来の処理の結果は変えない。"""
    if not ledger_written() or getattr(args, "command", "") not in _BOARD_REFRESH_COMMANDS:
        return
    try:
        catalog = _load_catalog()
        if catalog is None:
            return
        with reading_once():
            board, graph = _render_board(catalog), _render_graph(catalog, write_snapshot=False)
        _write_board(board)
        graph_path = _write_graph(graph)
        print(f"ボードと進み具合の画面を更新しました: {graph_path}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: 進み具合の画面を更新できませんでした（{e}）。`ledger.py board` で作り直してください", file=sys.stderr)


def _stages_before(args: argparse.Namespace) -> dict | None:
    """台帳を書き換えるコマンドの前の、全対象の段（段の出入りのイベントの「前」）。書き換えないコマンドと、分類を読めないとき
    （policy.yaml が無い場所）・機能一覧が無いときは None ＝ イベントを書かない（書かない側に倒れる）。失敗してもコマンドは続ける。"""
    non_writing = load_non_writing_commands()
    if non_writing is None or args.command in non_writing:
        return None
    try:
        return capture_stages()
    except Exception as e:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: 段の出入りの記録のために、コマンドの前の段を取れませんでした（{e}）。このコマンドの段のイベントは書きません", file=sys.stderr)
        return None


def _record_stage_events_after(args: argparse.Namespace, before: dict | None) -> None:
    """台帳を書いたコマンドの後に、前後で段が変わった対象のイベントを書く（ledger/events/）。書き込みに失敗しても、コマンドの結果は変えない。"""
    if before is None or not ledger_written():
        return
    try:
        after = capture_stages()
        if after is not None:
            written = record_changes(before, after, args)
            if written:
                print(f"段の出入りを {len(written)} 件記録しました（ledger/events/）", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: 段の出入りのイベントを書けませんでした（{e}）。台帳とコマンドの結果は変わりません（途中まで書いた対の片方は消しました）", file=sys.stderr)


def _off_loop_before(args: argparse.Namespace, before: dict | None) -> OffLoopMove | None:
    """loop の受け持ちの段の Feature に打たれた、`next` の許される一手の外の書き込みのコマンドなら、警告して返す（拒まない）。
    判定はコマンドの前の台帳で行う。cycle・loop の中から呼ばれた子（CYCLE_ID_ENV がある）は照らさない。失敗してもコマンドは続ける。"""
    if before is None or os.environ.get(CYCLE_ID_ENV):
        return None
    try:
        move = off_loop_move(args, before)
    except Exception as e:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: ループの外の一手かを確かめられませんでした（{e}）", file=sys.stderr)
        return None
    if move is not None:
        print(f"警告: {move.feature_id} は段「{move.stage}」（loop の受け持ち）です。`{move.command}` は `next` の許される一手の外なので、"
              f"記録します（ledger/events/）。許される一手：{'、'.join(move.allowed) or 'なし'}", file=sys.stderr)
    return move


def _record_off_loop_after(move: OffLoopMove | None, rc: int) -> None:
    """ループの外の一手を、コマンドの後に1件書く（前に書くと作業ツリーが汚れ、run などが始まらない）。失敗しても結果は変えない。"""
    if move is None:
        return
    try:
        record_off_loop_move(move, rc)
    except Exception as e:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: ループの外の一手のイベントを書けませんでした（{e}）", file=sys.stderr)


def _refuse_in_headless(command: str) -> str | None:
    """ヘッドレスの印（LEDGER_HEADLESS=1）があるとき、書き換えるサブコマンドを拒む理由。通すときは None。
    書き換えるかの分類は policy.yaml の ledger_command_classes.non_writing（Hook と同じ一覧）。そこに無いサブコマンド
    （新しいもの・分類していないもの）と、分類を読めないときは、拒む側に倒れる。環境変数は外せるので、柵の1枚（承認系を子のAIが打てない）。"""
    if os.environ.get(HEADLESS_ENV_VAR) != "1":
        return None
    non_writing = load_non_writing_commands()
    if non_writing is None:      # 分類を読めないときは、書き換えるものとして拒む
        return f"{command} は、ヘッドレスの実行（{HEADLESS_ENV_VAR}=1）では実行できません（書き換えるかの分類を読めませんでした）"
    if command in non_writing:
        return None
    return (f"{command} は、ヘッドレスの実行（{HEADLESS_ENV_VAR}=1）では実行できません。ヘッドレスのエージェントは台帳を書き換えません。"
            "作業の結果は報告で返し、台帳への記録はメインのセッションが行います")


def _add_decision_gate_args(s: argparse.ArgumentParser) -> None:
    """承認（plan-gate・human-gate）で、決定の確認と、計画への対応の免除を記録する引数。"""
    s.add_argument("--confirm-decision", default="",
                   help="承認時に、ユーザーが本文を読んで確認した決定（担当判断・事後報告のDEC-*。カンマ区切り）。"
                        "Featureに関係する確認待ちの決定が残っていると承認できない。管理表の承認列を承認済みに書き換える")
    s.add_argument("--exempt-decision", default="",
                   help="承認時に、計画（FU・Test Case）への対応を免除する決定（DEC-*。カンマ区切り）。ユーザーが判断した場合に限る")
    s.add_argument("--exempt-reason", default=None, help="--exempt-decisionの理由（必須）")


class _ExactOptionParser(argparse.ArgumentParser):
    """選択肢の省略形を受け付けない解析器（decisions.py にも同じものがある。両方を tests/test_approval_command_coverage.py が検査する）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def main() -> None:
    # Windowsでは標準出力の既定がcp932になり、日本語が文字化けする。UTF-8を明示する。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    _unquote_paths_for_children()      # 子のgitが、日本語のファイル名をエスケープせずに出すように

    # 選択肢の省略形（`--ap` を `--approve` と読む）を受け付けない。人の判断を記録するコマンドの確認（settings.json の ask・Hook）は
    # 完全な綴りに当てるので、省略形を受け付けると、確認に当たらない綴りで同じ操作ができる。サブコマンドの解析器は親の指定を継がず、
    # 親と同じクラスで作られるので、クラスの側で指定する
    p = _ExactOptionParser(description="Task Ledgerを扱う薄いCLI")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="ledger/ を初期化する").set_defaults(func=cmd_init)

    s = sub.add_parser("import-catalog", help="機能一覧（担当する設計要素・推奨の着手順）を検証してLedgerへ取り込む")
    s.add_argument("catalog_file", help="機能一覧（案）のYAMLファイル")
    s.add_argument("--by", default=None, help="一覧を承認した人（役割。例：STK-XX）。--dry-run以外では必須")
    s.add_argument("--dry-run", action="store_true", help="検証と一覧の表示だけを行い、取り込まない（承認前に人へ示す用）")
    s.add_argument("--links", default=None,
                   help="依存の線の一覧（runs/plans/feature-links.yaml）。機能一覧に写して確かめ、--dry-run では1枚の要約も出す。"
                        "取り込み（--by）では、線の両端・種類・強さを ledger/catalog_links.yaml に写す（進み具合の画面が読む）")
    s.set_defaults(func=cmd_import_catalog)
    s = sub.add_parser("catalog-links", help="機能一覧を作る根拠の、依存の線の一覧を扱う（runs/plans/ にだけ書く。台帳は書かない）")
    mode = s.add_mutually_exclusive_group(required=True)
    mode.add_argument("--draft", action="store_true",
                      help="docs/ の設計書の表（依存を書く列）から、線の一覧の下書きを作る")
    mode.add_argument("--check-pack", action="store_true",
                      help="自信が medium・low の境目と線を、理由を除いて investigator に確かめさせる依頼を作る")
    mode.add_argument("--apply-check", default=None, metavar="ANSWER",
                      help="investigator の答え（YAML）を線の一覧に当てる。食い違った項目は自信を1段下げる")
    mode.add_argument("--map-candidates", action="store_true",
                      help="Feature をまたぐ replaceable・shared_state の線を、連携の地図の組の候補にする（地図に既にある組は除く）")
    s.add_argument("--catalog", default=None,
                   help="機能一覧（省略時は runs/plans/feature-catalog.yaml、無ければ ledger/catalog.yaml。"
                        "--map-candidates は ledger/catalog.yaml を先に使う）")
    s.add_argument("--links", default=None, help="線の一覧（省略時は runs/plans/feature-links.yaml。--draft では使わない）")
    s.add_argument("--map", default=None,
                   help="--map-candidates で、既にある組として読む地図の案（省略時は ledger/connection_map.yaml）")
    s.add_argument("--out", default=None,
                   help="書き出す先（--draft の省略時は runs/plans/feature-links.draft.yaml、"
                        "--map-candidates の省略時は runs/plans/connection-map-candidates.yaml）")
    s.set_defaults(func=cmd_catalog_links)
    s = sub.add_parser("import-map", help="連携の地図（機能間のつながりの組 LNK-*）を検証してLedgerへ取り込む")
    s.add_argument("map_file", help="連携の地図（案）のYAMLファイル")
    s.add_argument("--by", default=None, help="地図を承認した人（役割。例：STK-XX）。--dry-run以外では必須")
    s.add_argument("--dry-run", action="store_true", help="検証だけを行い、取り込まない（承認前に人へ示す用）")
    s.add_argument("--remove", default=None,
                   help="この取り込みで消す組（LNK-*。カンマ区切り）。取り込んである地図から消える組と過不足なく一致しないと、取り込まない")
    s.set_defaults(func=cmd_import_map)

    sub.add_parser("board", help="機能一覧に、Ledgerから作った状態を重ねて表示する（進み具合の画面のHTMLも生成する）").set_defaults(func=cmd_board)

    s = sub.add_parser("next", help="許される次の一手と、止める理由を示す（読むだけ。IDを省くと、全Featureと結合テスト計画を急ぐ順に並べる）")
    s.add_argument("target_id", nargs="?", default=None, help="対象のFeature IDまたは結合テスト計画のID（省略可。指定すると、承認の前に片付けることも示す）")
    s.add_argument("--json", action="store_true", help="JSONで出す")
    s.add_argument("--check-waits", action="store_true",
                   help="待ちと止まりの食い違い（開いているのに解けている待ち・止まっているのに待ちが無い）だけを出す。1件でもあれば終了コード1")
    s.set_defaults(func=cmd_next)

    s = sub.add_parser("wait-open", help="人の答えを待って止まっている所を、待ち（WAIT-*）として記録する（`next` は自動では開かない）")
    s.add_argument("target_id", help="対象のID（FUNC-・INT-・DEV-・TST-・IT-・ST-・ENV-・RVF-・TBD-・DEC-）。設計の穴（design_gap）は TBD・DEC への参照だけを持つ")
    s.add_argument("--kind", choices=list(WAIT_KINDS), default=None, help="待ちの種類（答えを記録するコマンドで決まる）。--from-next なら省ける")
    s.add_argument("--from-next", action="store_true", help="機能（FUNC-*）・結合テスト計画（INT-*）の `next` の止まりから、種類・止める理由・段・選べる答えを写す")
    s.add_argument("--stop-reason", choices=list(STOP_REASONS), default=None, help="止めた理由のコード（`next` の stop）")
    s.add_argument("--support", choices=list(WAIT_SUPPORTS), default="none", help="人を支えた方法")
    s.add_argument("--chosen-move", default=None, help="人が選んだ一手（200文字以内）")
    s.add_argument("--role", default=None, help="人の役割（STK-*。氏名は書かない）")
    s.add_argument("--note", default=None, help="メモ（200文字以内。秘密らしい文字列は保存しない）")
    s.set_defaults(func=cmd_wait_open)

    s = sub.add_parser("wait-resolve", help="答えのコマンドが結び付けなかった待ちに、答えの参照を結び付ける（状態は変えない）")
    s.add_argument("wait_id", help="WAIT-*")
    s.add_argument("--answer-ref", required=True, help="答えた記録の参照（<サブコマンド>:<対象ID>。例：plan-gate:FUNC-XXX）")
    s.add_argument("--role", default=None, help="人の役割（STK-*）")
    s.set_defaults(func=cmd_wait_resolve)

    s = sub.add_parser("start", help="機能一覧から着手するFeatureを記録する（draft→ready）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--by", required=True, help="着手を決めた人（役割。例：STK-XX）")
    s.add_argument("--reason", default=None, help="依存先が未完了のまま・待つ未決事項（機能一覧の決定待ちの線）が決まる前に着手する理由（その場合は必須）")
    s.set_defaults(func=cmd_start)

    s = sub.add_parser("record-elements", help="機能一覧の導入前に計画・実装したFeatureの、実装済みの設計要素を記録する")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--elements", required=True, help="実装済みの設計要素（カンマ区切り。例：TBL-XXX,API-XXX）")
    s.add_argument("--by", required=True, help="判断した人（役割。例：STK-XX）")
    s.add_argument("--reason", required=True, help="実装済みと判断した根拠（どのTaskで実装したか等）")
    s.set_defaults(func=cmd_record_elements)

    s = sub.add_parser("import-plan", help="dev-plannerの報告を検証してLedgerへ取り込む")
    s.add_argument("plan_file", help="dev-plannerが出力した計画YAMLファイル")
    s.add_argument(
        "--reason-ref", default=None,
        help="Featureがplanningより先へ進んだ後に計画をやり直す場合に必須。"
             "未決事項・意思決定管理表に登録済みのTBD-*またはDEC-*（例：TBD-XXX）",
    )
    s.add_argument(
        "--acknowledge-gap", default="",
        help="計画に対応が無いまま取り込む決定（DEC-XXX。カンマ区切り）を、「免除の予定」として明示する。"
             "明示は免除ではない（免除は、ユーザーが明言した後に plan-gate --approve --exempt-decision で行う）",
    )
    s.add_argument(
        "--check", action="store_true",
        help="取り込まずに、検査（計画の検証・決定の対応[gap]）だけを行う。台帳には何も書かない",
    )
    _add_pattern_args(s)
    s.set_defaults(func=cmd_import_plan)

    s = sub.add_parser("validate", help="完了報告を検証し、Evidence登録・Task状態を更新する")
    s.add_argument("task_id", help="対象のTask ID（例：DEV-XXX-01）")
    s.add_argument("report_file", help="dev-workerの完了報告YAMLファイル")
    s.add_argument("--base-revision", default=None, help="差分検査の基準commit（省略時は、最新の実行記録の主ブランチとTaskのブランチの分岐点。求められなければ、その実行記録のbase_revision。実行記録が無ければHEAD全体）")
    s.add_argument("--cwd", default=None, help="completion_checksを実行するディレクトリ（既定：project_scope.yamlのcomponentのcwd）")
    s.add_argument(
        "--accept-error", default="",
        help="ERRORを「実装前に失敗する」の確認として認めるTest Case ID（カンマ区切り）。"
             "既定はFAILEDのみを認める（ERRORは収集エラー・環境不備でも出るため）。"
             "指定する場合は--byも必須",
    )
    s.add_argument("--by", default=None, help="--accept-errorを認めた人（役割。例：STK-XX）")
    s.add_argument("--accept-unaudited", action="store_true",
                   help="テストを見ないWorker（版3）の実行の会話記録が見つからないとき、確かめずに進めると人が決めた場合に限る。--byが必要。実行記録に残る")
    s.set_defaults(func=cmd_validate)

    s = sub.add_parser("show", help="Feature/Task等の現在の状態を表示する")
    s.add_argument("kind", choices=list(ENTITY_DIRS.keys()))
    s.add_argument("id")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("run", help="Taskを claude -p --agent <dev-worker|tester> でheadless実行する（IDのprefixで判定）")
    s.add_argument("task_id")
    s.add_argument("--brief", metavar="FILE",
                   help="依頼文（Context Pack）の末尾に足す、メインセッションの補足（画面の下見の表など）のファイル。"
                        "実行記録に場所と指紋を残す。テストを見ないWorkerのTaskには使えない")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("recover", help="途中で止まった run（ledger.py の強制終了・端末の終了）の Task を ready に戻す。"
                                       "実行記録は failed・試行に数えない。作業ツリーには触らず、残っている変更と次の操作を表示する")
    s.add_argument("task_id")
    s.add_argument("--force", action="store_true",
                   help="この端末に実行中の目印が無い（別の端末で実行した等）、または目印のpidが別のプロセスに使い回されている、"
                        "と確かめたうえで戻す")
    s.set_defaults(func=cmd_recover)

    s = sub.add_parser("cycle", help="1つのTask（テストを書く・実装）を、台帳の状態から続きを判断して回す（載せ直し→run→validate→マージ→"
                                     "台帳のコミット）。人・メインの判断が要る所で、終了コードと1行を出して終わる")
    s.add_argument("task_id")
    s.add_argument("--dry-run", action="store_true", help="何もせず、次の一手か止まる理由を1行で出す")
    s.add_argument("--retry", action="store_true",
                   help="不合格（failed）のTaskをもう一度回す。失敗の仕分け（record-failure）を済ませた後に使う")
    s.add_argument("--override", action="store_true",
                   help="止め時（ledger_rules.yaml の loop_limits）に達していても続ける。人の判断で、--by と --reason が要る")
    s.add_argument("--by", default=None, help="--override を判断した人（役割。例：STK-XX）")
    s.add_argument("--reason", default=None, help="--override の理由（止め時を超えて続ける理由）")
    s.set_defaults(func=cmd_cycle)

    s = sub.add_parser("loop", help="1つのFeatureの段5〜6（テストを書く・実装）を、Taskごとに cycle を当てて回す。ゲート待ちの Task は脇に"
                                    "置いて回し続け、回せる Task が無くなったら1回で返す。人・メインの判断が要る所で、終了コードと1行を出して終わる")
    s.add_argument("feature_id")
    s.add_argument("--dry-run", action="store_true", help="何もせず、各Taskの cycle --dry-run の1行と、loop が次にすることを出す")
    s.add_argument("--until", default=None,
                   help="ループ全体の終了時刻（HH:MM か YYYY-MM-DDTHH:MM。この時刻を過ぎたら、次の Task を始めずに止まる）。--dry-run 以外は必須")
    s.add_argument("--max-cost", type=float, default=None,
                   help="ループ全体の費用の上限（ドル。開始からの Task の実行記録の合計）。--dry-run 以外は必須")
    s.add_argument("--by", default=None, help="上限を決めた人（役割。例：STK-XX）。--dry-run 以外は必須")
    s.set_defaults(func=cmd_loop)

    s = sub.add_parser("cancel", help="方針変更・スコープ外化等でTaskを中止する（blocked・ready・failedに限る）")
    s.add_argument("task_id")
    s.add_argument("--by", required=True, help="判断した人（役割。例：STK-XX）")
    s.add_argument("--reason", required=True, help="中止する理由")
    s.set_defaults(func=cmd_cancel)

    s = sub.add_parser("reopen-test-task", help="完了済みのTest Taskを、計画を取り直さずfailedへ開き直す（テストコードだけの不備の直し。"
                                                "仕分けが済んだ失敗に限る。Featureの状態・計画の版は変えない）")
    s.add_argument("task_id")
    s.add_argument("--reason-ref", required=True, help="直す理由になった単体のTest Case（UT-*。カンマ区切り）。このTaskのchecklistのverified_byにあるものだけ")
    s.set_defaults(func=cmd_reopen_test_task)

    s = sub.add_parser("run-plan", help="計画役をheadless実行し、計画を監査・検査して、通れば取り込む（承認は plan-gate）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--role", required=True, choices=list(PLAN_ROLES), help="dev：dev-planner（開発計画）。test：test-planner（テスト計画。先に開発計画と run-test-analysis の出力が要る）")
    s.add_argument("--replace", action="store_true", help="計画があるFeatureの計画を作り直す（版が上がり、済ませた敵対検証がやり直しになる）")
    s.add_argument("--reason-ref", default=None, help="planningより先へ進んだFeatureの計画を戻すときに必須。未決事項・意思決定管理表に登録済みのTBD-*またはDEC-*。修正分だけの計画を作らせる")
    s.add_argument("--acknowledge-gap", default="", help="計画に対応が無いまま取り込む決定（DEC-XXX。カンマ区切り）を「免除の予定」として明示する（import-plan と同じ）")
    _add_pattern_args(s)
    s.set_defaults(func=cmd_run_plan)
    s = sub.add_parser("run-test-analysis", help="test-decomposition-auditorをheadless実行する（Stage 1：独立分析）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.set_defaults(func=cmd_run_test_analysis)
    s = sub.add_parser("run-adversary", help="plan-adversaryをheadless実行する（計画の敵対検証。計画の承認の前）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--since", action="store_true",
                   help="差分の再実行。前回の取り込みの後に変わった・増えた・消えた計画の要素だけを攻撃の対象にする")
    _add_override_args(s)
    s.set_defaults(func=cmd_run_adversary)
    s = sub.add_parser("run-quality-check", help="implementation-quality-reviewerをheadless実行する（実装後の品質チェック。Featureレビューの前）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--base", help="差分の起点を手で指定する（selection.selected_atが無い旧いFeature用）")
    s.add_argument("--pack-only", action="store_true", help="パック（重複の検出を含む）だけを作り、レビュアーは起動しない")
    _add_override_args(s)
    s.set_defaults(func=cmd_run_quality_check)
    s = sub.add_parser("run-mutants", help="待ち行列（queue_mutation）の指摘ごとに、mutant-writerをheadless実行して変異を作る（全Taskの完了後）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.set_defaults(func=cmd_run_mutants)
    s = sub.add_parser("apply-mutants", help="待ち行列の変異を、HEADから作った隔離した作業ツリーに直列で当ててテストを流し、結果を記録する")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.set_defaults(func=cmd_apply_mutants)
    s = sub.add_parser("resolve-mutant", help="テストを通り抜けた変異を、等価（振る舞いが変わらない）と裁定する（ユーザーだけ）")
    s.add_argument("mutant_id", help="MUT-*")
    s.add_argument("--equivalent", action="store_true", required=True, help="等価と裁定する（今は等価の裁定だけ）")
    s.add_argument("--reason", required=True, help="等価と判断した理由（編集の前後で振る舞いが変わらない根拠）")
    s.add_argument("--by", required=True, help="裁定した人（役割。例：STK-XX）")
    s.set_defaults(func=cmd_resolve_mutant)
    s = sub.add_parser("import-quality", help="品質チェックの報告を検査し、指摘を台帳に登録する（Featureの状態は変えない）")
    s.add_argument("report", help="報告のパス（例：runs/reports/quality-FUNC-XXX.yaml）")
    s.set_defaults(func=cmd_import_quality)
    sub.add_parser("run-integration-analysis",
                   help="integration-analystをheadless実行する（結合テストの上から下への独立分析）").set_defaults(func=cmd_run_integration_analysis)

    s = sub.add_parser("trace", help="REQ/AC/FU/Task/Test Case/Evidenceの対応関係を表示し、未対応を検出する")
    s.add_argument("id", help="起点のID（FU-*・REQ-*・AC-*・DEC-*（共通部分のFunctional Unit）・UT-*/IT-*/ST-*等）")
    s.set_defaults(func=cmd_trace)

    s = sub.add_parser("stale", help="対象ファイルが変更されたEvidenceを一覧する（--feature を付けたときだけ、"
                                     "そのFeatureのEvidenceをstaleへ変更する）")
    s.add_argument("--feature", default=None,
                   help="このFeature（例：FUNC-XXX）のEvidenceだけをstaleへ変更する。付けなければ、書き換えずに一覧するだけ")
    s.set_defaults(func=cmd_stale)

    s = sub.add_parser("carry-over", help="stale化したEvidenceを、現在のHEADに対する新しいEvidenceとして引き継ぐ"
                                          "（先に、変更が既知の修正だけであることと、HEADでの検証を確かめる）")
    s.add_argument("evidence_ids", nargs="+",
                   help="引き継ぐEvidenceのID（`ledger.py stale`の出力に出たもの。カンマ区切り・複数指定可）")
    s.add_argument("--checked", required=True,
                   help="そのファイルを変更したコミットが既知の修正だけであることを、何で確かめたか（Evidenceに記録される）")
    s.add_argument("--dry-run", action="store_true", help="作成せず、引き継ぎの内容だけを表示する")
    s.set_defaults(func=cmd_carry_over)

    s = sub.add_parser("resolve-finding", help="Review Findingを、根拠を付けてresolvedにする（openのものだけ）")
    s.add_argument("finding_id", help="Review FindingのID（例：RVF-XXX）")
    s.add_argument("--resolution", required=True, help="解消の根拠（何で・どう解消したか。引き継ぎ先のID等）")
    _add_pattern_args(s)
    s.set_defaults(func=cmd_resolve_finding)

    s = sub.add_parser("import-review", help="reviewerの報告を検証し、RVF-*を登録してFeature状態を更新する")
    s.add_argument("report_file", help="reviewerが出力したレビュー報告YAMLファイル")
    s.add_argument("--supplement", action="store_true",
                   help="追補：human_reviewのFeatureへ、追加のFinding（確認できなかった項目のunverified等）だけを登録する。"
                        "状態と総合判定は変えない。critical/highは含められない")
    s.set_defaults(func=cmd_import_review)

    s = sub.add_parser("run-review", help="feature-reviewerを、ツールが作ったレビューパック（差分・git log・実行結果）と固定の依頼文でヘッドレス実行する")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--base", default=None, help="差分の起点のコミット。既定はFeatureの着手（selection.selected_at）より前の最後のコミット。"
                                                "着手時刻が無い旧いFeatureだけ手で指定する（手指定だったことはパックの目録に残る）")
    s.add_argument("--pack-only", action="store_true", help="レビューパックだけを作り、レビュアーは実行しない")
    s.add_argument("--skip-checks", action="store_true", help="lint・型・テストの実行を省く（省いたことはパックに残り、レビュアーはunverifiedにする）")
    _add_override_args(s)
    s.set_defaults(func=cmd_run_review)

    s = sub.add_parser("report", help="単体テスト仕様書・結果・トレーサビリティ表・Human Gate承認サマリーを生成する")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("retro", help="Featureの実装後の振り返りの雛形を作る（自動の表を書き込む。【要記入】が残るとhuman-gate --approveは通らない）")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--force", action="store_true", help="既にある振り返りを上書きする")
    s.set_defaults(func=cmd_retro)

    s = sub.add_parser("stop-stats", help="止まるたびの記録を Feature ごとに数える（loop・cycle の止まった理由、待ちと答えたコマンド、"
                                          "同じテストが同じ分類で続いた回数、ヘッドレスの Worker の Hook の拒否）。読むだけ")
    s.add_argument("feature_id", nargs="?", default=None, help="対象 Feature ID（省略時は Task のある全 Feature）")
    s.set_defaults(func=cmd_stop_stats)

    s = sub.add_parser("record-pattern", help="修正・指摘の型の発生を1件、台帳（ledger/patterns/）に記録する。同じ型・同じ発生・同じ Feature は二重に記録しない")
    s.add_argument("pattern_id", nargs="+", help="型のID（`ledger.py patterns` の一覧。複数可）。一覧に無い型は local-<名前>")
    s.add_argument("--occurrence", required=True, help="発生のID（DEC・TBD・RVF・UT・IT・ST・DEV・TST）。項目の番号は --note に書く")
    s.add_argument("--feature", required=True, help="発生した Feature（FUNC-XXX・INT-XXX）")
    s.add_argument("--kind", required=True, choices=list(OCCURRENCE_KINDS), help="fix：直した／finding：レビューの指摘／design_gap：設計が決めていない")
    s.add_argument("--note", required=True, help="要約（200文字以内）")
    s.add_argument("--local-title", default=None, help="新しい local- の型の名前")
    s.add_argument("--local-description", default=None, help="新しい local- の型の説明")
    s.set_defaults(func=cmd_record_pattern)

    s = sub.add_parser("record-sweep", help="同種の洗い出しを1件、型の台帳（ledger/patterns/）に記録する。修正の計画を取り込む前に行う（import-plan --reason-ref が確かめる）")
    s.add_argument("pattern_id", nargs="+", help="型のID（`ledger.py patterns` の一覧。複数可）")
    s.add_argument("--occurrence", required=True, help="洗い出しのきっかけの発生のID（import-plan の --reason-ref と同じ ID）")
    s.add_argument("--feature", required=True, help="修正する Feature（FUNC-XXX・INT-XXX）")
    s.add_argument("--method", required=True, help=f"同じ形かどうかの確かめ方（200文字以内）。{SWEEP_JUDGEMENT_RULE}")
    group = s.add_mutually_exclusive_group(required=True)
    group.add_argument("--candidates", default=None, metavar="YAML", help=f"候補の一覧のファイル（各要素に location・outcome〔{'／'.join(SWEEP_OUTCOMES)}〕・reason）")
    group.add_argument("--none-found", action="store_true", help="同じ形の箇所が無かった")
    s.set_defaults(func=cmd_record_sweep)

    s = sub.add_parser("record-permanent-fix", help="同じ型の2回目に作った機械の恒久策を、型の台帳に記録する（human-gate --approve の止めを解く記録の1つ）")
    s.add_argument("pattern_id", help="型のID")
    s.add_argument("--kind", required=True, choices=list(PERMANENT_FIX_KINDS), help="恒久策の種類")
    s.add_argument("--location", required=True, help="置き場所（リポジトリの直下からのパス。実在するファイルで、文書〔.md〕でないもの）")
    s.add_argument("--summary", required=True, help="何をどう止めるかの要約（200文字以内）")
    s.set_defaults(func=cmd_record_permanent_fix)

    s = sub.add_parser("record-reaction", help="恒久策が発生に反応したかを、型の台帳に記録する（human-gate --approve の止めを解く記録の1つ）")
    s.add_argument("pattern_id", help="型のID")
    s.add_argument("--occurrence", required=True, help="確かめた発生のID（この Feature の発生）")
    s.add_argument("--command", required=True, help="確かめたコマンド（200文字以内）")
    s.add_argument("--result", required=True, choices=list(REACTION_RESULTS), help="結果")
    s.set_defaults(func=cmd_record_reaction)

    s = sub.add_parser("patterns", help="修正・指摘の型の一覧と、型ごとの発生の数・Feature を出す。読むだけ")
    s.set_defaults(func=cmd_patterns)

    s = sub.add_parser("cost", help="Featureのコスト実績（Task実行・メインセッション・サブエージェントのモデル別トークン数、やり直しの指標）を出す")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    s.add_argument("--since", help="集計の開始（ISO日時。既定はFeatureのselection.selected_at）")
    s.add_argument("--until", help="集計の終了（ISO日時。既定はHuman Gate承認日時、承認前は現在）")
    s.set_defaults(func=cmd_cost)

    s = sub.add_parser("record-gate", help="メインセッション・人が行ったゲート確認（code-review等）の結果をEvidenceとして登録する")
    s.add_argument("checklist_id", help="verified_byにgateを持つChecklist項目のID（例：DEV-XXX-01-C01）")
    s.add_argument("--method", required=True,
                   choices=["manual_review", "code_inspection", "static_analysis", "command_execution", "automated_test"])
    s.add_argument("--source", required=True, help="確認した主体と手段（例：メインセッション（security-review Skill））")
    s.add_argument("--result", required=True, choices=["passed", "failed", "inconclusive"])
    s.add_argument("--artifact", action="append", help="確認対象のファイル（複数指定可）")
    s.add_argument("--accept-major", default="",
                   help="テストコードの敵対レビューのゲートを passed にするときだけ：今回直せない未解決の致命的・重要の指摘のID（カンマ区切り）を受け入れる。"
                        "--accept-major-ref（登録済みのTBD-*）と --by が必要。受け入れはユーザーだけが行う")
    s.add_argument("--accept-major-ref", default="", help="--accept-majorの根拠として、未決事項・意思決定管理表に登録したTBD-*")
    s.add_argument("--by", default=None, help="--accept-majorで受け入れた人（役割。例：STK-XX）")
    s.set_defaults(func=cmd_record_gate)

    s = sub.add_parser("unit-spec", help="単体テスト仕様書（Featureごと）をdocs/06_Testing/01_Unit/に生成する")
    s.add_argument("feature_id")
    s.set_defaults(func=cmd_unit_spec)

    s = sub.add_parser("plan-gate", help="単体テスト仕様書・実装チェックリストに対する人の判断（承認→executing）を記録する")
    s.add_argument("feature_id")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--approve", action="store_true")
    g.add_argument("--reject", action="store_true")
    g.add_argument("--check", action="store_true",
                   help="承認を記録せず、承認の前提の検査だけを行う（ユーザーに承認を求める前に実行する）")
    s.add_argument("--by", default=None, help="判断した人（役割。例：STK-XX）。--approve・--rejectで必須")
    s.add_argument("--note", default=None, help="差し戻し理由・承認時の補足")
    s.add_argument("--accept-major", default="",
                   help="承認時に、今回直せない致命的・重要の指摘を受け入れるRVF-*（カンマ区切り）。ユーザーが明言した場合に限る。"
                        "--accept-major-refに、未決事項・意思決定管理表に登録したTBD-*が必要")
    s.add_argument("--accept-major-ref", default="", help="--accept-majorの受け入れの根拠として登録したTBD-*")
    _add_decision_gate_args(s)
    s.set_defaults(func=cmd_plan_gate)
    s = sub.add_parser("import-adversary", help="計画の敵対検証の報告を検査し、指摘を台帳に登録する（引用の照合・計画の指紋・周回）")
    s.add_argument("report", help="報告のパス（例：runs/reports/adversary-FUNC-XXX.yaml）")
    s.set_defaults(func=cmd_import_adversary)
    s = sub.add_parser("symbols", help="公開要素の一覧を、案件の変換器（symbol_index）で作る（計画の依頼文に渡して、既存の部品の作り直しを防ぐ）")
    s.add_argument("--path", action="append", help="対象のファイル・ディレクトリ（ワークスペース直下からの相対パス）。複数指定可。省略時は製品コード全体")
    s.add_argument("--kinds", default=_DEFAULT_SYMBOL_KINDS,
                   help=f"載せる種類（カンマ区切り。function・class・type・constant・component。all＝すべて）。既定：{_DEFAULT_SYMBOL_KINDS}")
    s.set_defaults(func=cmd_symbols)
    s = sub.add_parser("check-adapters", help="言語に対応する変換器（test_references・symbol_index）が、コンポーネントごとに用意されているかを確かめる（読むだけ）")
    s.add_argument("--brief", action="store_true", help="問題のあるコンポーネントだけを出す（問題が無ければ何も出さない。Hook用）")
    s.add_argument("--skip-missing-workdir", action="store_true",
                   help="作業場所（cwd）がまだ無いコンポーネントを確かめない（--brief と一緒に。セッション開始の Hook が使う）")
    s.set_defaults(func=cmd_check_adapters)
    s = sub.add_parser("check-env", help="使う道具と環境が動くかを、段（存在・動作・依存サービス・結果の取り方）ごとに確かめる（読むだけ）")
    s.add_argument("--stage", action="append", choices=list(ENV_STAGES), help="確かめる段（複数指定可）。省略時はすべて")
    s.add_argument("--derived-only", action="store_true", help="手書きの environment_checks を含めない（セッション開始の Hook が使う）")
    s.add_argument("--brief", action="store_true", help="動かないものだけを、1行1件（タブ区切り）で出す（Hook 用）")
    s.add_argument("--skip-missing-workdir", action="store_true",
                   help="作業場所（cwd）がまだ無いコンポーネントを確かめず、名前を「作業場所なし」の行で出す（--brief と一緒に。セッション開始の Hook が使う）")
    s.set_defaults(func=cmd_check_env)
    s = sub.add_parser("init-scope", help="プロジェクト定義書.md の 1.7（コンポーネントの表）から、project_scope.yaml の雛形を作る（既にあれば書かない）")
    s.add_argument("--definition", help="定義書のパス（既定：docs/00_ProjectInfo/プロジェクト定義書.md）")
    s.add_argument("--output", help="書き出す先（既定：ワークスペース直下の project_scope.yaml。既にあるファイルには書かない）")
    s.set_defaults(func=cmd_init_scope)
    s = sub.add_parser("check-report", help="報告・計画のYAMLを、取り込む前にSchemaで検査する（読むだけ。形だけを見る）")
    s.add_argument("file", help="報告・計画のYAMLファイル")
    s.add_argument("--kind", required=True, choices=list(CHECK_REPORT_KINDS), help="報告・計画の種類")
    s.set_defaults(func=cmd_check_report)
    s = sub.add_parser("adapter-test", help="変換器が規約を満たすかを、案件の正解データ（入力と期待する出力）で確かめる")
    s.add_argument("--kind", required=True, choices=ADAPTER_KINDS)
    s.add_argument("--component", required=True, help="project_scope.yaml の test_runner.components の名前")
    s.add_argument("--fixtures", required=True, help="正解データ（*.yaml：inputs・expected）のディレクトリ")
    s.set_defaults(func=cmd_adapter_test)
    s = sub.add_parser("run-test-code-review", help="test-code-adversaryで、失敗確認の済んだテストコード（Test Task）を攻撃させる（段5a）")
    s.add_argument("task_id", help="対象のTest Task（TST-*。status=verification、テスト先行のもの）")
    _add_override_args(s)
    s.set_defaults(func=cmd_run_test_code_review)
    s = sub.add_parser("import-test-code-review", help="テストコードの敵対レビューの報告を検査し、指摘を台帳に登録する")
    s.add_argument("report", help="runs/reports/test-code-review-<TST-ID>.yaml")
    s.set_defaults(func=cmd_import_test_code_review)
    s = sub.add_parser("triage-adversary", help="計画の敵対検証・テストコードの敵対レビューの指摘の仕分けを記録する")
    s.add_argument("finding_id", help="RVF-*")
    s.add_argument("--action", required=True, choices=_TRIAGE_ACTIONS,
                   help="fix_test_design（テスト設計を直す。計画の敵対検証の指摘）／fix_test_code（テストコードを直す。テストコードの敵対レビューの指摘）／"
                        "fix_plan（実装計画・契約を直す）／design_gap（設計の不足・矛盾）／reject（採らない）／"
                        "queue_mutation（計画の敵対検証の passing_mutant を、実装の後に変異の実行で閉じる。run-mutants）")
    s.add_argument("--reason", required=True,
                   help="理由。rejectは、どの手順（手順1〜5）で食い違ったかと、その証拠（文書・台帳の該当箇所の引用）を書く")
    s.add_argument("--ref", default="", help="design_gapで登録したTBD-*・DEC-*")
    s.add_argument("--without-fact-check", default=None, metavar="理由",
                   help="致命的・重要の指摘を、事実確認（run-fact-check）の記録なしで仕分ける理由。事実確認が失敗し続けるときに、人の判断でだけ使う（記録して brief に出す）")
    s.add_argument("--by", default=None, help="--without-fact-check を使うときは必須。判断した人（役割。例：STK-XX）")
    _add_pattern_args(s)
    s.set_defaults(func=cmd_triage_adversary)
    s = sub.add_parser("run-fact-check", help="仕分けの前に、計画の敵対検証・テストコードの敵対レビューの指摘を、fact-checkerに1件ずつ現物で確かめさせ、"
                                              "記録する（FCK-*。指摘も引く記述も変わっていなければ流し直さない。仕分けは記録しない）")
    s.add_argument("feature_id", help="FUNC-*・INT-*")
    s.add_argument("--include-minor", action="store_true", help="軽微の指摘も確かめる（既定は致命的・重要だけ。仕分けの前提になるのも致命的・重要だけ）")
    s.add_argument("--finding", default=None, help="この指摘（RVF-*）だけを確かめる（重大度・仕分けの有無によらない）")
    s.set_defaults(func=cmd_run_fact_check)
    s = sub.add_parser("verify-rejects", help="採らないにした致命的・重要の指摘を、fact-checkerに1回でまとめて確かめさせ、結果を反映する")
    s.add_argument("feature_id")
    s.set_defaults(func=cmd_verify_rejects)

    s = sub.add_parser("brief", help="承認系の停止（計画の承認・人の最終承認・重要な指摘の受け入れ・設計の不足）の場で示す、1ページの"
                                     "「判断してほしいこと」（確認してほしいこと・判断軸・軸が割れる点・選択肢）を生成する（読み取りだけ）。推奨は出さない")
    s.add_argument("feature_id")
    s.add_argument("--kind", choices=list(BRIEF_KINDS), default=None,
                   help="停止の種類。省くと、計画中は plan_approval、承認待ち（結合テスト計画は締めの実行中も）は final_approval")
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("propagate-pack", help="承認された決定1件から、直すべき文書の候補（種別・出現行・文書の状態・閉じていないTBD）を洗い出す（読み取りだけ。runs/propagation/<DEC-ID>/ に書く）")
    s.add_argument("decision_id", help="決定のID（例：DEC-XXX）")
    s.add_argument("--also", action="append", help="追加で検索するID（例：SCR-XXX）。決定の本文に無い要素を、着手の前に洗い出すとき。複数回指定できる")
    s.add_argument("--word", action="append", help="追加で検索する言い回し（決定が扱う記述の言い方。例：「対象外」）。複数回指定できる")
    s.set_defaults(func=cmd_propagate_pack)

    s = sub.add_parser("propagate-run", help="承認された決定1件のパックを作り、decision-propagatorをheadless実行して、文書に反映する修正案（answer.yaml）を作る（文書は書かない。検査に落ちたら書き直させる）")
    s.add_argument("decision_id", help="決定のID（例：DEC-XXX）")
    s.add_argument("--also", action="append", help="追加で検索するID（例：SCR-XXX）。複数回指定できる")
    s.add_argument("--word", action="append", help="追加で検索する言い回し。複数回指定できる")
    s.add_argument("--steps", help="ユーザーが承認した、反映の進め方（テキストのファイル）。書き手の入力 steps.md になる")
    s.set_defaults(func=cmd_propagate_run)

    s = sub.add_parser("propagate-apply", help="書き手の修正案（runs/propagation/<DEC-ID>/answer.yaml）を検査し、全部通ったときだけ文書に当てる（1つでも落ちたら何も書かない）")
    s.add_argument("decision_id", help="決定のID（例：DEC-XXX）")
    s.add_argument("--answer", help="修正案のファイル（既定は runs/propagation/<DEC-ID>/answer.yaml）")
    s.add_argument("--check", action="store_true", help="検査だけを行い、文書を書かない")
    s.set_defaults(func=cmd_propagate_apply)

    s = sub.add_parser("check-doc-versions", help="手書きの版上げの検査（読み取りだけ。コミットの前に）：HEAD から変わった文書の版・日付・変更履歴の一致と、承認済みの本文を変えたときの版上げ")
    s.add_argument("--all", action="store_true", help="HEAD から変わっていない文書も含め、書いてよい文書の全部を見る（今ある食い違いも出る）")
    s.set_defaults(func=cmd_check_doc_versions)

    s = sub.add_parser("gaps", help="計画に対応が無い決定（[gap]）がある Feature と、足す先を知らせる（読み取りだけ。決定を承認した後に使う）")
    s.add_argument("--decision", default=None, help="この決定（DEC-XXX。項目に分かれた決定は項目ごとに出る）だけを見る")
    s.set_defaults(func=cmd_gaps)

    s = sub.add_parser("checklist", help="実装チェックリスト（Dev Task×確認項目×TDDの4段）を生成する")
    s.add_argument("feature_id")
    s.set_defaults(func=cmd_checklist)

    sub.add_parser("handover", help="全Featureの結合テストへ引き継ぐ観点を1つの一覧にする").set_defaults(func=cmd_handover)
    sub.add_parser("issues", help="案件の閉じていない問題点（未決事項・未解決の指摘・失敗した Task・未取り込みの観点・旧い手順の機能・人の番）を、"
                   "1行1件の一覧にする（読むだけ。runs/reports/issues.yaml にも書く）").set_defaults(func=cmd_issues)
    sub.add_parser("it-board", help="結合テスト計画のIT・業務シナリオを、失敗・着手できる・前提待ち（何を待っているか）・合格に分けて示す").set_defaults(func=cmd_it_board)
    s = sub.add_parser("env-ready", help="結合テストの環境の能力（ENV-*）を用意済みにし、新たに着手できるようになったITを示す")
    s.add_argument("env_id")
    s.add_argument("--by", required=True, help="用意を確かめた人（STK-*）")
    s.set_defaults(func=cmd_env_ready)
    s = sub.add_parser("rerun-integration", help="結合テストを実行し、結合テスト計画のITの結果を記録し直す（Taskの状態は変えない。締めの全件再実行など）")
    s.add_argument("--component", default=None, help="対象のコンポーネント（省略時はintegration_testを持つすべて）")
    s.set_defaults(func=cmd_rerun_integration)
    s = sub.add_parser("record-failure", help="失敗を分類し、戻し先とともに記録する（結合テスト：product_defect・test_defect・environment。"
                                              "単体のUT-*：product_defect・test_defect・contract_gap・design_gap・environment・test_static）")
    s.add_argument("test_case_id")
    s.add_argument("--class", dest="failure_class", required=True,
                   help="product_defect（実装のずれ・製品不具合）・test_defect（テストのずれ・テスト不良）・contract_gap（契約の不足）・"
                        "design_gap（設計の不足・矛盾）・environment（環境問題）・test_static（テスト側の静的検査）。後ろの3つのうち契約・設計・テスト側は単体のみ")
    s.add_argument("--note", required=True, help="何が起きたか（仕分けの理由）")
    s.add_argument("--fix", default=None, help="戻し先（修正のTask ID、FeatureのID、環境構築手順など）")
    s.add_argument("--design", default=None, help="product_defect（単体）のとき：破られている設計の記述。再実行のWorkerの依頼文に渡す（テストの中身は渡さない）")
    s.add_argument("--observed", default=None, help="product_defect（単体）のとき：観察された振る舞い（実装が何をしたか。テストの断言は書かない）")
    s.add_argument("--final", action="store_true", help="失敗の仕分けの確認が食い違った（disagreed）ときに、ユーザーが仕分けを決める（--byは決めた人）")
    s.add_argument("--by", required=True)
    _add_pattern_args(s)
    s.set_defaults(func=cmd_record_failure)
    s = sub.add_parser("run-failure-review", help="失敗の仕分けの確認：テストを再実行して、fact-checkerに結論を伏せて仕分けさせる（単体のUT-*のうち、"
                                                  "test_defect・contract_gap・design_gapに仕分けたもの）")
    s.add_argument("test_case_id")
    _add_override_args(s)
    s.set_defaults(func=cmd_run_failure_review)
    s = sub.add_parser("import-failure-review", help="失敗の仕分けの確認の報告を取り込み、記録した仕分けと照らす（一致：確認済み、食い違い：ユーザーが決める）")
    s.add_argument("report")
    s.set_defaults(func=cmd_import_failure_review)
    s = sub.add_parser("record-check", help="自動テスト以外で確かめる結合テスト・業務シナリオの結果を記録する")
    s.add_argument("test_case_id")
    s.add_argument("--result", required=True, choices=["passed", "failed"])
    s.add_argument("--note", required=True, help="何をどう確かめたか")
    s.add_argument("--by", required=True)
    s.set_defaults(func=cmd_record_check)
    s = sub.add_parser("record-sensitivity", help="感度確認（つなぎ目を壊すと落ち、戻すと通る）を記録する。壊せない場合は--exemptで理由")
    s.add_argument("test_case_id")
    s.add_argument("--how", default=None, help="何をどう壊し、どう落ち、戻して通ったか")
    s.add_argument("--exempt", default=None, help="壊して確かめられない理由")
    s.add_argument("--by", required=True)
    s.set_defaults(func=cmd_record_sensitivity)

    s = sub.add_parser("legacy", help="旧い手順の版で閉じたFeatureの扱い（受入／後付け検証）を記録する")
    s.add_argument("feature_id")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--accept", action="store_true", help="旧手順のまま受け入れる")
    g.add_argument("--retrofit", action="store_true", help="新しい手順で後付けの検証をする（planningへ戻す）")
    s.add_argument("--by", required=True, help="判断した人（役割。例：STK-XX）")
    s.add_argument("--reason", required=True, help="その扱いにした理由")
    s.set_defaults(func=cmd_legacy)

    s = sub.add_parser("human-gate", help="提出物に対する人の判断（承認→closed／差し戻し→rework）を記録する")
    s.add_argument("feature_id", help="対象Feature ID（例：FUNC-XXX）")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--approve", action="store_true")
    g.add_argument("--reject", action="store_true")
    s.add_argument("--by", required=True, help="判断した人（役割。例：STK-XX）")
    s.add_argument("--note", default=None, help="差し戻し理由・承認時の補足")
    s.add_argument("--accept-unverified", default="",
                   help="承認時に、レビュアーが確認できなかった項目（type=unverifiedのFinding）を受け入れるRVF-*（カンマ区切り）。"
                        "未受入のunverifiedが残っていると承認できない。受け入れた人は--byに記録される")
    s.add_argument("--accept-major", default="",
                   help="承認時に、今回直せない致命的・重要のFindingを受け入れるRVF-*（カンマ区切り）。ユーザーが明言した場合に限る。"
                        "--accept-major-refに、未決事項・意思決定管理表に登録したTBD-*が必要。受け入れた人と参照が記録される")
    s.add_argument("--accept-major-ref", default="", help="--accept-majorの受け入れの根拠として登録したTBD-*")
    s.add_argument("--accept-survivor", default="",
                   help="承認時に、今回直せない、テストを通り抜けた変異（survived・equivalent_suspected）を受け入れるMUT-*（カンマ区切り）。"
                        "ユーザーが明言した場合に限る。--accept-survivor-refに、未決事項・意思決定管理表に登録したTBD-*が必要")
    s.add_argument("--accept-survivor-ref", default="", help="--accept-survivorの受け入れの根拠として登録したTBD-*")
    s.add_argument("--override-pattern", default="",
                   help="承認時に、同じ型の2回目の止めを越える型（カンマ区切り）。AI が恒久策を作れないときだけ、ユーザーが明言した場合に限る。--override-reasonが必要")
    s.add_argument("--override-reason", default="", help="--override-patternの理由（AI が恒久策を作れない理由）")
    _add_decision_gate_args(s)
    s.set_defaults(func=cmd_human_gate)

    args = p.parse_args()
    refusal = _refuse_in_headless(args.command)
    if refusal:
        print(f"エラー: {refusal}", file=sys.stderr)
        sys.exit(1)
    # 動いている cycle の目印がある作業コピーでは、ほかから打たれた書き込みのコマンドを止める（分類を読めないときは書き込みとみなす）
    non_writing = load_non_writing_commands()
    try:
        cycle_refusal = write_refusal(args.command, writing=non_writing is None or args.command not in non_writing)
    except OSError:
        cycle_refusal = None          # git が無い等。cycle を使っていない場所では止めない
    if cycle_refusal:
        print(f"エラー: {cycle_refusal}", file=sys.stderr)
        sys.exit(1)
    # テストが外れたままになっていないか（Workerの実行の中断のあと）。外したプロセスが動いていなければ戻す。gitの無い場所では何もしない
    # 環境変数LEDGER_NO_BLIND_GUARDがあるときは、しない（Workerのセッションの開始時にHookが呼ぶ`check-adapters`が、実行中のテストを戻さないため）
    if args.command not in ("init",) and not os.environ.get("LEDGER_NO_BLIND_GUARD"):
        try:
            guard_message = _blind_guard()
        except BlindWorkerError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            sys.exit(1)
        except OSError:
            guard_message = None      # gitが無い等。テストを外す機能を使っていない場所では、何も言わない
        if guard_message:
            print(guard_message, file=sys.stderr)      # 標準出力には出さない（--briefのように、出力を機械が読むコマンドが、無言のままでいられるように）
        # 途中で止まった run が残っていないか（自動では戻さず、知らせる。recover 自身は、自分で確かめて表示する）
        if args.command != "recover":
            try:
                run_message = _run_guard()
            except OSError:
                run_message = None
            except GitReadError as exc:     # 知らせるだけの確認なので止めない。「止まった run は無い」とも言わない
                run_message = f"注意: 途中で止まった run が残っていないかを確かめられません：{exc}"
            if run_message:
                print(run_message, file=sys.stderr)
    stages_before = _stages_before(args)
    off_loop = _off_loop_before(args, stages_before)
    try:
        rc = args.func(args)
    except CheckTimeout as exc:
        print(f"\nエラー: 時間切れ：{exc}", file=sys.stderr)
        print("  検査が終わらなかったため、ここで止めました。Taskの状態と、検査の結果の記録は変えていません。"
              "環境（テストの準備・外部の接続・importの途中で固まっていないか）を確かめてから、もう一度実行してください。"
              "長くかかるのが正常な検査なら、project_scope.yaml のコンポーネントの check_timeouts で上限を延ばせます",
              file=sys.stderr)
        sys.exit(1)
    except CheckUnavailable as exc:
        print(f"\nエラー: 検査を実行できません：{exc}", file=sys.stderr)
        print("  合否が分からないため、ここで止めました。Taskの状態と、検査の結果の記録は変えていません。"
              "検査のツールが起動できるか（.venv・node_modules 等。環境の確認は project_scope.yaml の environment_checks）と、"
              "project_scope.yaml の commands の定義を確かめてから、もう一度実行してください", file=sys.stderr)
        sys.exit(1)
    except DecisionsUnavailable as exc:
        print(f"\nエラー: {exc}", file=sys.stderr)
        sys.exit(1)
    except GitReadError as exc:
        print(f"\nエラー: {exc}", file=sys.stderr)
        print("  git から読めなかったものを「無い」「変更なし」とは扱わず、ここで止めました。"
              "git の状態（作業ツリーか・記録されたコミットがあるか）を確かめてから、もう一度実行してください", file=sys.stderr)
        sys.exit(1)
    bind_answer_after(args, rc)
    _record_stage_events_after(args, stages_before)
    _record_off_loop_after(off_loop, rc)
    _refresh_checklist_after(args)
    _refresh_board_after(args)
    sys.exit(rc)
