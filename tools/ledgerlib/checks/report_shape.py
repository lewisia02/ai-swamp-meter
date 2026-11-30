"""報告・計画のYAMLの形の検査（check-report。取り込む前に、Schema と制御文字を見る）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ledgerlib.domain.plan_import import _control_char_errors
from ledgerlib.store import load_report_yaml, validate_against_schema


# 報告・計画の種類 → 検査に使うSchema（planは、計画の中のFunctional Unit・Task・Test Caseを、それぞれのSchemaで見る）
CHECK_REPORT_KINDS = {
    "report": "report",                          # dev-worker・tester・integration-testerの完了報告
    "review": "review_report",                   # feature-reviewer
    "adversary": "adversary_report",             # plan-adversary
    "quality": "quality_report",                 # implementation-quality-reviewer
    "test-code-review": "test_code_review_report",   # test-code-adversary
    "reject-check": "reject_check_report",       # fact-checker（verify-rejects）
    "failure-review": "failure_review_report",   # fact-checker（run-failure-review）
    "plan": None,                                # dev-planner・test-planner・integration-plannerの計画
    "definition-draft": "definition_draft",      # /00-project-draft の定義書の下書き（JSON。フォームが読み込む）
}


def shape_errors(data: dict, kind: str) -> list[str]:
    """報告・計画の形（必須の項目・固定語彙・型・制御文字）の誤りの一覧。無ければ空。"""
    schema = CHECK_REPORT_KINDS[kind]
    if schema:
        return validate_against_schema(data, schema, kind)
    errors = _control_char_errors(data)
    for fu in data.get("functional_units") or []:
        errors += validate_against_schema(fu, "functional_unit", f"functional_unit {fu.get('id')}")
    for task in (data.get("dev_tasks") or []) + (data.get("test_tasks") or []):
        errors += validate_against_schema(task, "task", f"task {task.get('id')}")
    for tc in data.get("test_cases") or []:
        errors += validate_against_schema(tc, "test_case", f"test_case {tc.get('id')}")
    return errors


def report_shape_problems(path: Path, kind: str = "report") -> list[str]:
    """完了報告の形の誤りの一覧（読むだけ。台帳は変えない）。`run` が、報告を受け取った直後に呼び、`validate`（長い実行）が
    Schemaの検査で止まる前に知らせる。ファイルが無いときは、ここでは扱わない（空を返す）。"""
    if not path.exists():
        return []
    data, ok = load_report_yaml(path, "完了報告")
    if not ok:
        return ["YAMLとして読めません（上の理由を直してください）"]
    if not isinstance(data, dict):
        return ["最上位が、キーと値の組（YAMLのマッピング）ではありません"]
    return shape_errors(data, kind)


def cmd_check_report(args: argparse.Namespace) -> int:
    """報告・計画のYAMLを、取り込む前にSchemaで検査する（読むだけ。台帳は変えない）。
    エージェントが報告を書いた直後に自分で確かめ、固定語彙の違反（Schemaに無い表記）で取り込みが止まるのを防ぐ。
    見るのは形（必須の項目・固定語彙・型）だけで、内容の検査（Test Case IDの衝突・決定の対応など）は取り込みで行う。"""
    path = Path(args.file)
    if not path.exists():
        print(f"エラー: ファイルがありません: {path}", file=sys.stderr)
        return 1
    data, ok = load_report_yaml(path, "報告・計画")
    if not ok:
        return 1
    if not isinstance(data, dict):
        print(f"NG：{path} の最上位が、キーと値の組（YAMLのマッピング）ではありません", file=sys.stderr)
        return 1
    errors = shape_errors(data, args.kind)
    if errors:
        print(f"NG：{path} は、{args.kind} の形に合っていません（{len(errors)}件）。直してから、もう一度確かめてください")
        for e in errors:
            print(f"  - {e}")
        return 1
    later = "フォームが読み込むときに" if args.kind == "definition-draft" else "取り込みで"
    print(f"OK：{path} は、{args.kind} の形（必須の項目・固定語彙・型）に合っています（内容の検査は{later}行います）")
    return 0
