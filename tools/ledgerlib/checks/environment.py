"""実行の前の環境の確認（run・run-review）と、全体の確認（check-env）。検査の定義は project_scope.yaml の environment_checks（手書き）と、
test_runner.components から導いた項目（checks/env_derive.py）。判定と表示はセッション開始の Hook（.claude/hooks/check_environment.py）の
check_items・format_report に任せる（同じ検査を二重に持たない）。

検査のツールが起動できない（.venv が別の端末のもの等）と、完了チェックが「不合格」になり、Workerの実装の誤りと
区別できない。Workerを起動する前に確かめ、動かなければ実行せずに止める。"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from types import ModuleType
from typing import Callable

from ledgerlib.checks.env_derive import ENV_STAGE_LABELS, ENV_STAGES, SKIP_NEEDS_BRIEF, Failure, derive, missing_workdirs
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _load_project_scope

HOOK_FILE = REPO_ROOT / ".claude" / "hooks" / "check_environment.py"
# run・run-review の前に確かめる段（構想 6節の 7：存在と依存サービスは止める。動作・結果の取り方は check-env だけ）
GATE_STAGES = ("presence", "services")
# --brief --skip-missing-workdir が、確かめなかったコンポーネントを出す行の印（セッション開始の Hook が読む）
SKIPPED_WORKDIR_TAG = "作業場所なし"

#: check-env に足す確認を返す関数（project_scope.yaml の中身 → (check_items に渡す項目, 静的な不合格)）。
#: 台帳のコードは確認の中身（開発の記録の送信など）を知らない。入口の ledger.py（ledgerlib の外）が登録する。
#: check-env の全体の確認でだけ流す（セッション開始・run の前では流さない：Task を止める前提ではないため）。
EnvCheckProvider = Callable[[dict], tuple[list[dict], list[Failure]]]
_env_check_providers: list[EnvCheckProvider] = []


def register_env_check_provider(provider: EnvCheckProvider) -> None:
    """check-env に足す確認を登録する（同じ関数は1回だけ）。"""
    if provider not in _env_check_providers:
        _env_check_providers.append(provider)


def unregister_all_env_check_providers() -> None:
    """登録をすべて外す（テストが、登録を空にして確かめ、終わったら戻すために使う）。"""
    _env_check_providers.clear()


def _registered_failures(hook: ModuleType, scope: dict) -> tuple[int, list[Failure]]:
    """(確かめた項目の数, 動かないもの)。項目が無ければ (0, [])（その案件では確かめるものが無い）。"""
    checked, failures = 0, []
    for provider in list(_env_check_providers):
        items, static = provider(scope)
        checked += len(items) + len(static)
        failures += list(hook.check_items(REPO_ROOT, items)) + list(static)
    return checked, failures


def _hook_missing_message() -> str:
    return (f"環境の確認の判定（{HOOK_FILE.relative_to(REPO_ROOT).as_posix()}）がありません。"
            "仕組み一式（.claude/ と tools/）をコピーし直してください")


def _load_hook() -> ModuleType | None:
    if not HOOK_FILE.is_file():
        return None
    spec = importlib.util.spec_from_file_location("ledger_check_environment", HOOK_FILE)
    if spec is None or spec.loader is None:
        return None
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    return hook


def _failures(hook: ModuleType, scope: dict, stages: tuple[str, ...], *, handwritten: bool, gate: bool = False,
              skip_missing_workdir: bool = False) -> list[Failure]:
    """手書きの項目（handwritten のとき）と、導いた項目のうち動かないもの。gate（run の前）は「未定義」を数えない。"""
    items, static = derive(scope, REPO_ROOT, stages, report_undefined=not gate, skip_missing_workdir=skip_missing_workdir)
    if handwritten:
        items = list(scope.get("environment_checks") or []) + items
    return list(hook.check_items(REPO_ROOT, items)) + static


def _environment_report() -> str | None:
    """動かない環境の報告。すべて動けば None。確かめる項目が1つも無ければ確かめない（None）。"""
    scope = _load_project_scope() or {}
    items, static = derive(scope, REPO_ROOT, GATE_STAGES, report_undefined=False)
    if not (scope.get("environment_checks") or items or static):
        return None
    hook = _load_hook()
    if hook is None:
        return _hook_missing_message()
    failures = _failures(hook, scope, GATE_STAGES, handwritten=True, gate=True)
    return hook.format_report(failures) if failures else None


def _environment_gate(command: str) -> bool:
    """動かない環境があれば理由を出して False（呼び出し側は、何も記録せずに止める）。"""
    report = _environment_report()
    if report is None:
        return True
    print(f"エラー: 環境の確認で動かないものがあるため、{command} を実行しません（台帳は変えていません）。"
          "検査のツールが起動できないと、完了チェックが「不合格」になり、実装の誤りと区別できないためです。", file=sys.stderr)
    for line in report.splitlines():
        print(f"  {line}", file=sys.stderr)
    print("  直してから、もう一度実行してください（確かめる項目は project_scope.yaml の environment_checks と test_runner.components。"
          "全体は ledger.py check-env）", file=sys.stderr)
    return False


def cmd_check_env(args: argparse.Namespace) -> int:
    """プロジェクトのはじめ・実装の入口（coding-authoring Step 4 の「準備」）で、使う道具と環境が動くかを、段ごとに確かめる（読むだけ。直さない）。"""
    scope = _load_project_scope()
    if scope is None:
        print("エラー: project_scope.yaml がありません。先に tools/project_scope.template.yaml から作ってください", file=sys.stderr)
        return 1
    hook = _load_hook()
    if hook is None:
        print(f"エラー: {_hook_missing_message()}", file=sys.stderr)
        return 1
    stages = tuple(s for s in ENV_STAGES if s in (args.stage or ENV_STAGES))
    registered = not args.derived_only and "services" in stages    # 足された確認（開発の記録の送信など）は、依存サービスの段と一緒に
    if args.skip_missing_workdir and not args.brief:     # 確かめなかったことを示す行は --brief にしか無い（全段の合格と誤って読ませない）
        print(f"エラー: {SKIP_NEEDS_BRIEF}", file=sys.stderr)
        return 1
    if args.brief:      # Hook 用：動かないものだけを、1行1件（名前・状況・直し方をタブで区切る）
        skip = args.skip_missing_workdir
        failures = _failures(hook, scope, stages, handwritten=not args.derived_only, skip_missing_workdir=skip)
        if registered:
            failures += _registered_failures(hook, scope)[1]
        for name, status, fix in failures:
            print("\t".join(" ".join(str(x).split()) for x in (name, status, fix)))
        skipped = missing_workdirs(scope, REPO_ROOT) if skip else []
        if skipped:     # 確かめなかったもの（不合格ではない）。タブが1つの行で、不合格の行（タブが2つ）と分ける
            print(f"{SKIPPED_WORKDIR_TAG}\t{'・'.join(skipped)}")
        return 1 if failures else 0
    total = 0
    sections: list[tuple[str, list[Failure]]] = []
    if not args.derived_only:
        sections.append(("手書きの項目（environment_checks）", list(hook.check_items(REPO_ROOT, scope.get("environment_checks") or []))))
    shown: set[tuple[str, str]] = set()     # 段ごとに導くため、段に共通の不合格（作業場所が無い）は、最初の段にだけ出す
    for stage in stages:
        failures = [f for f in _failures(hook, scope, (stage,), handwritten=False) if (f[0], f[1]) not in shown]
        shown.update((f[0], f[1]) for f in failures)
        sections.append((f"{ENV_STAGE_LABELS[stage]}（test_runner.components から導いたもの）", failures))
    if registered:
        checked, extra = _registered_failures(hook, scope)
        if checked:
            sections.append(("仕組みの道具の準備（project_scope.yaml の telemetry など）", extra))
    for title, failures in sections:
        total += len(failures)
        print(f"## {title}：" + ("すべて動きます" if not failures else f"{len(failures)}件、動きません"))
        for name, status, fix in failures:
            print(f"- {name}：{status}")
            if fix:
                print(f"  直し方：{fix}")
    print("\n" + ("すべての段で動きます（実装の入口〔機能一覧と最初の Feature の着手の前〕の前提）" if not total
                  else f"{total}件、動きません。直してから、もう一度確かめてください"))
    return 1 if total else 0
