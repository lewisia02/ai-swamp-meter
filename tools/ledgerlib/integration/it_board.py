"""結合テストの進め方の操作（it-board・env-ready・rerun-integration・record-check・record-sensitivity）。"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.checks.adapters import _run_check
from ledgerlib.domain.connection_map import _load_map, _map_gaps
from ledgerlib.domain.evidence import _find_test_case_matches, _mark_passed
from ledgerlib.domain.feature import _is_manual
from ledgerlib.domain.integration import (
    IT_STATE_LABELS, _integration_context, _integration_test_case, _it_unlock_ranking, _product_changed_since, _ready_test_case_ids,
    _rerun_reason, _test_case_state, _test_case_waits,
)
from ledgerlib.domain.plan_import import _unimported_feature_its
from ledgerlib.gitops import _current_head
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import load_test_runner
from ledgerlib.store import entity_path, load_entity, now_iso, save_yaml
from ledgerlib.text import _cell
from ledgerlib.vocab import _FAILURE_CLASSES


def _print_newly_ready(before: set[str], reason: str) -> None:
    ctx = _integration_context()
    new = sorted(_ready_test_case_ids(ctx) - before)
    if not new:
        return
    by_id = {tc["id"]: tc for tc in ctx["test_cases"]}
    print(f"{reason}により、新たに着手できるようになった結合テスト・業務シナリオ（{len(new)}件）：")
    for tid in new:
        print(f"  - {tid}　{_cell(by_id[tid].get('condition'))[:60]}")
    print("  一覧：`ledger.py it-board`")


def _render_it_board() -> str:
    ctx = _integration_context()
    groups: dict[str, list[dict]] = {"fail": [], "ready": [], "rerun": [], "wait": [], "pass": []}
    for tc in ctx["test_cases"]:
        groups[_test_case_state(tc, ctx)].append(tc)
    total = len(ctx["test_cases"])
    lines = ["# 結合テストの着手状況", "",
             f"生成：{now_iso()}（{_current_head() or '-'}）。Task Ledgerから毎回作る（`ledger.py it-board`）。", "",
             f"全{total}件：失敗 {len(groups['fail'])}・着手できる {len(groups['ready'])}・再実行が必要 {len(groups['rerun'])}・"
             f"前提待ち {len(groups['wait'])}・合格 {len(groups['pass'])}", ""]
    for key in ("fail", "ready", "rerun", "wait", "pass"):
        lines += [f"## {IT_STATE_LABELS[key]}（{len(groups[key])}）", ""]
        for tc in groups[key]:
            kind = tc.get("integration_kind") or ("業務シナリオ" if tc.get("test_level") == "system" else "-")
            line = f"- {tc['id']}（{kind}）{_cell(tc.get('condition'))[:60]}"
            if key == "wait":
                line += "　待ち：" + "、".join(_test_case_waits(tc, ctx))
            elif key == "fail" and tc.get("failure"):
                f = tc["failure"]
                line += f"　分類：{_FAILURE_CLASSES.get(f.get('class'), f.get('class'))}　{f.get('note', '')}　戻し先：{f.get('fix') or '-'}"
            elif key == "rerun":
                line += (f"　{_rerun_reason(tc, ctx)}"
                         f"（{'ledger.py record-check' if _is_manual(tc) else 'ledger.py rerun-integration'}）")
            lines.append(line)
        lines.append("")
    unimported = _unimported_feature_its()
    lines += [f"## Featureから引き継いだ観点（未取り込み {len(unimported)}）", ""]
    lines += [f"- {tc['id']}（{tc.get('functional_unit_id')}）{_cell(tc.get('condition'))[:60]}" for tc in unimported] or ["（無し）"]
    lines.append("")
    gaps = _map_gaps()
    lines += [f"## テストが無いつなぎ目（{len(gaps)}）", ""]
    lines += [f"- {link['id']}（{link['kind']}）{', '.join(link['from'])} → {', '.join(link['to'])}：{link['description']}"
              for link in gaps] or ["（無し。連携の地図が無い案件では判定しない）" if _load_map() is None else "（無し）"]
    lines.append("")
    lines += ["## 次の一手（それだけで着手できるようになる件数の順）", ""]
    ranked = _it_unlock_ranking([_test_case_waits(tc, ctx) for tc in groups["wait"]])
    lines += [f"- {w}：+{only}件（関係 {n}件）" for w, only, n in ranked if only] or ["（無し）"]
    return "\n".join(lines) + "\n"


def cmd_it_board(args: argparse.Namespace) -> int:
    """結合テスト計画の結合・業務シナリオのTest Caseを、失敗・着手できる・前提待ち（何を待っているか）・合格に分けて示す。"""
    content = _render_it_board()
    print(content)
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "it-board.md").write_text(content, encoding="utf-8")
    return 0


def cmd_env_ready(args: argparse.Namespace) -> int:
    """結合テストの環境の能力（ENV-*）を用意済みにし、それで新たに着手できるようになった結合テストを示す。"""
    env = load_entity("environment", args.env_id)
    if env is None:
        print(f"エラー: 環境 {args.env_id} がLedgerにありません（結合テスト計画の environments に定義して取り込む）", file=sys.stderr)
        return 1
    before = _ready_test_case_ids()
    env.update({"status": "ready", "ready_by": args.by, "ready_at": now_iso()})
    save_yaml(entity_path("environment", args.env_id), env)
    print(f"環境 {args.env_id}（{env.get('title')}）を用意済みにしました")
    _print_newly_ready(before, f"{args.env_id}の用意")
    return 0


def cmd_rerun_integration(args: argparse.Namespace) -> int:
    """結合テスト（project_scope.yamlのintegration_test）を実行し、結合テスト計画のIT・業務シナリオのうち、
    確かめ方がテストコード（automated・browser_automation）で前提が揃っているものの結果を記録し直す。Taskの状態は変えない。
    締めの全件再実行と、修正の後の確かめ直しに使う（validateは作業者の完了報告を前提にしたTaskの検証のため）。"""
    ctx = _integration_context()
    targets = [tc for tc in ctx["test_cases"] if not _is_manual(tc) and not _test_case_waits(tc, ctx)]
    if not targets:
        print("再実行の対象がありません（前提が揃った、テストコードで確かめる結合テストが無い）")
        return 0
    runner = load_test_runner()
    components = runner.get("components") or {}
    names = [args.component] if args.component else [
        n for n, c in components.items() if (c.get("commands") or {}).get("integration_test")]
    if not names:
        print("エラー: project_scope.yaml の test_runner.components に integration_test のコマンドがありません", file=sys.stderr)
        return 1
    head = _current_head() or "HEAD"
    uncommitted, error = _product_changed_since(head, ctx)
    if uncommitted:
        print("注意: 製品コードにコミットしていない変更があります。この実行の結果はコミット前のコードのものなので、"
              "記録しても「再実行が必要」のまま残ります。コミットしてから再実行してください")
    elif uncommitted is None:
        print(f"注意: 製品コードにコミットしていない変更が無いかを確かめられません（{error}）。"
              "記録しても「再実行が必要」のまま残ることがあります")
    statuses: dict[str, str] = {}
    for name in names:
        component = components.get(name)
        if component is None:
            print(f"エラー: project_scope.yaml の test_runner.components に「{name}」がありません", file=sys.stderr)
            return 1
        passed, desc, st = _run_check(REPO_ROOT / component.get("cwd", "."), component, "integration_test")
        print(f"[{name}] {desc}")
        if passed is None:
            return 1
        statuses.update(st)
    results = {"passed": [], "failed": [], "missing": []}
    for tc in targets:
        nodes = _find_test_case_matches(tc["id"], statuses)
        if not nodes:
            results["missing"].append(tc["id"])
            continue
        if all(statuses[n] == "PASSED" for n in nodes):
            tc["execution_result"] = "passed"
            _mark_passed(tc, head)
            results["passed"].append(tc["id"])
        else:
            tc["execution_result"] = "failed"
            results["failed"].append(tc["id"])
        save_yaml(entity_path("test_case", tc["id"]), tc)
    print(f"合格 {len(results['passed'])}件：{', '.join(results['passed']) or '-'}")
    print(f"失敗 {len(results['failed'])}件：{', '.join(results['failed']) or '-'}"
          + ("（分類と戻し先は `ledger.py record-failure` で記録する）" if results["failed"] else ""))
    print(f"テスト結果に見つからない {len(results['missing'])}件：{', '.join(results['missing']) or '-'}"
          + ("（テスト名にITのIDが含まれているか、テストコードが書かれているかを確かめる）" if results["missing"] else ""))
    return 1 if results["failed"] or results["missing"] else 0


def cmd_record_check(args: argparse.Namespace) -> int:
    """自動テスト以外で確かめる結合テスト・業務シナリオ（ユーザー確認・ブラウザ操作）の結果を記録する。"""
    tc, ctx = _integration_test_case(args.test_case_id)
    if tc is None:
        print(f"エラー: {args.test_case_id} は結合テスト計画の結合テスト・業務シナリオにありません", file=sys.stderr)
        return 1
    if not _is_manual(tc):
        print(f"エラー: {tc['id']} の確かめ方は {tc.get('verification_method') or 'automated'}（テストコード）です。"
              "結果は `ledger.py validate`・`ledger.py rerun-integration` で記録します", file=sys.stderr)
        return 1
    waits = _test_case_waits(tc, ctx)
    if waits:
        print(f"エラー: {tc['id']} は前提が揃っていません：{'、'.join(waits)}", file=sys.stderr)
        return 1
    tc["execution_result"] = args.result
    tc["manual_check"] = {"result": args.result, "note": args.note, "checked_by": args.by, "checked_at": now_iso()}
    if args.result == "passed":
        _mark_passed(tc, _current_head() or "HEAD")
    save_yaml(entity_path("test_case", tc["id"]), tc)
    print(f"{tc['id']} の確認結果を記録しました（{args.result}）")
    if args.result == "failed":
        print(f"  失敗の分類と戻し先は `ledger.py record-failure {tc['id']} --class ... --note ... --by ... --pattern <型>`（型に当たらなければ --no-pattern <理由>）で記録してください")
    return 0


def cmd_record_sensitivity(args: argparse.Namespace) -> int:
    """感度確認（つなぎ目を故意に壊すとテストが落ち、戻すと通ること）の記録。壊せない場合は免除の理由を記録する。"""
    tc, _ = _integration_test_case(args.test_case_id)
    if tc is None:
        print(f"エラー: {args.test_case_id} は結合テスト計画の結合テスト・業務シナリオにありません", file=sys.stderr)
        return 1
    if bool(args.how) == bool(args.exempt):
        print("エラー: --how（壊し方と結果）か --exempt（壊せない理由）のどちらか一方を指定してください", file=sys.stderr)
        return 1
    if tc.get("execution_result") != "passed":
        print(f"エラー: {tc['id']} はまだ合格していません。合格を記録してから、感度確認を行ってください", file=sys.stderr)
        return 1
    record = {"checked_by": args.by, "checked_at": now_iso(), "revision": _current_head() or "HEAD"}
    record.update({"how": args.how} if args.how else {"exempt_reason": args.exempt})
    tc["sensitivity"] = record
    save_yaml(entity_path("test_case", tc["id"]), tc)
    print(f"{tc['id']} の感度確認を記録しました（{'免除：' + args.exempt if args.exempt else args.how}）")
    return 0
