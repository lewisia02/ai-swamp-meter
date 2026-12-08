"""import-plan（計画の取り込み）と、その検査（Test Case・契約・決定の参照・結合テストへ引き継ぐ観点など）。"""
from __future__ import annotations

import argparse
import posixpath
import re
import sys
from pathlib import Path

from ledgerlib.domain.catalog import _catalog_entry, _load_catalog
from ledgerlib.domain.connection_map import _load_map, _map_gaps
from ledgerlib.domain.decisions_link import (
    DecisionsUnavailable, _decision_ref_ids, _describe_gap, _load_decisions, _missing_contract_errors,
    _normalize_decision_refs, _plan_decision_gaps, _reason_ref_exists, _split_ids,
)
from ledgerlib.domain.patterns import missing_sweep_problems, pattern_args, pattern_choice_problems, record_pattern_choice
from ledgerlib.domain.feature import (
    _current_process_version, _dep_satisfied, _is_gate_item, _is_integration, _is_manual, _is_past_planning, _is_retrofit, _is_unit_test_first_task,
    _item_test_case_ids, _replan_task_status, _replannable_task_states, _set_feature_status, _test_tasks_without_lint,
)
from ledgerlib.domain.gates import _test_code_review_gate_errors
from ledgerlib.paths import CATALOG_FILE
from ledgerlib.scope import _matches_any, _resolve_component
from ledgerlib.store import (
    _all_entities, entity_path, load_entity, load_report_yaml, load_rules, now_iso, save_yaml, validate_against_schema,
)
from ledgerlib.text import _digest
from ledgerlib.vocab import (
    _ID_END, _ID_START, _LEDGER_OWNED_TASK_FIELDS, _LEDGER_OWNED_TEST_CASE_FIELDS, _STATIC_CHECKS, INTEGRATION_PREFIX,
)


def _is_integration_retrofit_test_task(task: dict) -> bool:
    """結合テストの後付けのTest Task（TST-INT-*。test_mode: retrofit）。"""
    return str(task.get("id", "")).startswith("TST-" + INTEGRATION_PREFIX) and _is_retrofit(task)


def _static_check_errors(tasks: list[dict], key: str, applies, reason: str) -> list[str]:
    """対象のTest Task（applies）の completion_checks に、コンポーネントが決めた静的検査
    （project_scope.yaml の test_runner.components.<名前>.<key>）が揃っていない計画の誤りを返す。設定が無いコンポーネントは判定しない
    （lintの警告は別に出る）。コンポーネントを決められないTaskの設定の誤りは、他の検査が扱うので、ここでは判定しない。
    設定そのものの誤り（不明な検査名・コマンドが無い）は、コンポーネントごとに1回だけ返す。"""
    errors: list[str] = []
    seen: set[str] = set()
    for task in tasks:
        if not applies(task):
            continue
        name, component, problem = _resolve_component(task)
        required = (component or {}).get(key) or []
        if problem or not required:
            continue
        if name not in seen:
            seen.add(str(name))
            where = f"project_scope.yaml の test_runner.components.{name}"
            unknown = [c for c in required if c not in _STATIC_CHECKS]
            if unknown:
                errors.append(f"{where}.{key} に、不明な検査名があります：{', '.join(unknown)}（使えるのは {', '.join(_STATIC_CHECKS)}）")
            no_command = [c for c in required if c in _STATIC_CHECKS and not (component.get("commands") or {}).get(c)]
            if no_command:
                errors.append(f"{where}.{key} に挙げた {', '.join(no_command)} のコマンドが、{where}.commands にありません")
        missing = [c for c in required if c not in (task.get("completion_checks") or [])]
        if missing:
            errors.append(f"{task['id']}: completion_checks に {', '.join(missing)} がありません（{name} の{reason}")
    return errors


def _test_first_static_check_errors(tasks: list[dict]) -> list[str]:
    """テスト先行の単体のTest Taskの completion_checks に、コンポーネントが「テスト先行でも必ず流す」と決めた静的検査
    （test_first_static_checks）が揃っていない計画の誤りを返す。テストコードの型・lintの誤りが、実装の後（Dev Taskの検証）まで
    見つからず、Taskを誤って failed にするのを防ぐ。実装が無くても流せるかはコンポーネントごとに違うため（動的な取り込みなら
    型検査が流せ、静的な取り込みでは未実装のモジュールで必ず落ちる）、設定が無いコンポーネントは判定しない。"""
    return _static_check_errors(
        tasks, "test_first_static_checks", _is_unit_test_first_task,
        "テスト先行のTest Taskは、project_scope.yaml の test_first_static_checks により、実装の前から必ず流します。"
        "テストコードの型・lintの誤りを、実装の後まで持ち越さないため）")


def _retrofit_static_check_errors(tasks: list[dict]) -> list[str]:
    """結合テストの後付けのTest Task（TST-INT-*）の completion_checks に、コンポーネントが決めた静的検査
    （retrofit_static_checks）が揃っていない計画の誤りを返す。後付けは実装が既にあり、型が解決するので、型の誤りを
    その場で止める（足したテストの型の誤りを、レビューの前まで持ち越さない）。設定が無いコンポーネントは判定しない。"""
    return _static_check_errors(
        tasks, "retrofit_static_checks", _is_integration_retrofit_test_task,
        "結合テストの後付けのTest Taskは、project_scope.yaml の retrofit_static_checks により、必ず流します。"
        "実装が既にあるので、足したテストの型・lintの誤りを、その場で見つけるため）")


_DEC_ID = r"DEC-\d{3}"     # 決定のIDの形（--reason-ref の検査と --acknowledge-gap の検査が使う）
_ACKNOWLEDGE_ID_RE = re.compile(_DEC_ID)


def _malformed_acknowledge_problem(args: argparse.Namespace) -> str | None:
    """--acknowledge-gap の値の形の誤り。無ければNone。"""
    malformed = [a for a in _split_ids(getattr(args, "acknowledge_gap", None)) if not _ACKNOWLEDGE_ID_RE.fullmatch(a)]
    return f"--acknowledge-gap には決定のID（DEC-XXX。項目に分かれた決定も、IDで指定）を渡してください: {', '.join(malformed)}" if malformed else None


def _replan_note(reason_ref: str) -> str:
    """計画を戻すときに、修正の型の台帳へ残す要約。"""
    return f"{reason_ref} を理由に計画を戻した"


def _reason_ref_of(args: argparse.Namespace) -> str:
    """--reason-ref の値（大文字に揃える。指定が無ければ空）。"""
    return (getattr(args, "reason_ref", None) or "").strip().upper()


def _replan_choice_problems(args: argparse.Namespace, reason_ref: str, feature_id: str) -> list[str]:
    """計画を戻すときの、修正の型（または型を付けない理由）と、同種の洗い出しの問題。"""
    return pattern_choice_problems(args, True, reason_ref, feature_id, "fix", _replan_note(reason_ref)) or missing_sweep_problems(args, reason_ref, feature_id)


def _plan_gap_gate(feature_id: str, plan: dict, args: argparse.Namespace) -> tuple[int | None, list[str]]:
    """取り込む計画に、対応が無い決定（[gap]）があれば、取り込みの前に断る（台帳は変えない）。`gaps`・`plan-gate` と同じ判定。
    --acknowledge-gap で明示した決定の抜けは通し、(None, 明示した決定のID) を返す（明示は免除ではない。免除は plan-gate --approve
    --exempt-decision で、ユーザーの明言の後に行う）。断るときは (1, [])。"""
    acknowledged = _split_ids(getattr(args, "acknowledge_gap", None))
    malformed_problem = _malformed_acknowledge_problem(args)
    if malformed_problem:
        print(f"エラー: {malformed_problem}", file=sys.stderr)
        return 1, []
    gaps = _plan_decision_gaps(feature_id, plan)
    blocking = [g for g in gaps if g[1]["id"] not in acknowledged]
    used = sorted({g[1]["id"] for g in gaps if g[1]["id"] in acknowledged})
    unused = [a for a in acknowledged if a not in used]
    if unused:
        print(f"注意: --acknowledge-gap の {', '.join(unused)} は、この計画では抜けではありません（明示は不要です。記録しません）")
    if blocking:
        print("エラー: 計画に対応が無い決定があります（[gap]）。取り込みを中止します（台帳は変えていません）。", file=sys.stderr)
        for key, d, missing in blocking:
            print(_describe_gap(key, d, missing, indent="  "), file=sys.stderr)
        print("  直し方：(1) 計画のFunctional Unitのsource_decisionsと、Test Caseのdecision_refsに、決定（項目に分かれた決定は DEC-XXX(n)）を足して、"
              "取り込み直す。(2) 計画に加える要素が無い決定は、--acknowledge-gap DEC-XXX で「免除の予定」と明示して取り込み、"
              "ユーザーが明言した後に plan-gate --approve --exempt-decision で免除する（明示は免除ではない。免除するまで plan-gate は通らない）",
              file=sys.stderr)
        return 1, []
    if used:
        print(f"注意: 計画に対応が無いまま通した決定（--acknowledge-gap で明示）: {', '.join(used)}。"
              "Featureに記録します（acknowledged_gaps）。承認の前に、ユーザーが免除するか、計画に足すかを決めます")
    return None, used


_REASON_ID_RE = re.compile(
    rf"{_ID_START}(?:(?:UT|IT|ST)-\d{{3,}}|(?:DEV|TST)-(?:INT-)?\d{{3}}(?:-\d{{2}})?|(?:FUNC|INT)-\d{{3}}){_ID_END}"
)


_REASON_DEC_RE = re.compile(rf"{_ID_START}{_DEC_ID}{_ID_END}")


def _skip_reason_errors(label: str, reason: str | None) -> list[str]:
    """スキップ（not_applicable・Task中止）の理由が、時間・工数・難しさ・後回しに当たらないか確認する。
    明らかな言い回しだけを拒否する簡易な検査（ledger_rules.yaml skip_rules）。"""
    phrases = (load_rules().get("skip_rules") or {}).get("banned_phrases") or []
    hits = [p for p in phrases if p in (reason or "")]
    if not hits:
        return []
    return [
        f"{label}: 理由に「{'」「'.join(hits)}」とあります。時間・工数・難しさ・後回しはスキップの理由にできません。"
        "①実装する（大きい場合は計画の時点でTaskを分ける）、または②技術的な理由を具体的に書いてください"
    ]


def _not_applicable_test_case_errors(tc: dict) -> list[str]:
    """not_applicableにするTest Caseの理由を確認する。新しくnot_applicableにするものは理由の種類も必須。"""
    if tc.get("applicability") != "not_applicable":
        return []
    label = f"test_case {tc.get('id')}"
    reason = (tc.get("applicability_reason") or "").strip()
    if not reason:
        return [f"{label}: not_applicableには理由（applicability_reason）が必要です"]
    errors = _skip_reason_errors(label, reason)
    existing = load_entity("test_case", tc.get("id")) or {}
    already = existing.get("applicability") == "not_applicable"
    reason_type = tc.get("applicability_reason_type") or (existing.get("applicability_reason_type") if already else None)
    if not already and not reason_type:
        errors.append(
            f"{label}: 新しくnot_applicableにするには applicability_reason_type が必要です"
            "（holds_without_implementation／covered_elsewhere／removed_by_decision／technically_infeasible。"
            "tools/schemas/test_case.schema.json を参照）"
        )
    if reason_type == "covered_elsewhere" and not _REASON_ID_RE.search(reason):
        errors.append(f"{label}: covered_elsewhere の理由には、確認済みのTest Case・Task・FeatureのIDを書いてください")
    if reason_type == "removed_by_decision" and not _REASON_DEC_RE.search(reason):
        errors.append(f"{label}: removed_by_decision の理由には、根拠のDEC-*を書いてください")
    return errors


def _oversized_task_warnings(tasks: list[dict]) -> list[str]:
    limits = load_rules().get("planning") or {}
    max_items = limits.get("max_required_checklist_items_per_task")
    max_files = limits.get("max_allowed_scope_files_per_task")
    warnings = []
    for task in tasks:
        required = [i for i in task.get("checklist", []) if i.get("required", True)]
        files = task.get("allowed_scope") or []
        reasons = []
        if max_items and len(required) > max_items:
            reasons.append(f"必須のChecklist項目が{len(required)}件（目安{max_items}件）")
        if max_files and len(files) > max_files:
            reasons.append(f"allowed_scopeが{len(files)}件（目安{max_files}件）")
        if reasons:
            warnings.append(f"{task.get('id')}: {'、'.join(reasons)}")
    return warnings


_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _string_values(node: object, path: str = "plan"):
    """計画の中の文字列の値と、その場所（plan.dev_tasks[0].objective の形）。"""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _string_values(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _string_values(v, f"{path}[{i}]")


def _control_char_errors(node: object, path: str = "plan") -> list[str]:
    """計画の文字列に、タブ・改行以外の制御文字が混入していないかを検査する。
    パスなどを書くときの、バックスラッシュのエスケープの解釈ミス（バックスラッシュとbが
    バックスペースになる等）で混入し、仕様書の文字化けとして後から見つかるため、取り込みの前に止める。"""
    errors: list[str] = []
    for where, text in _string_values(node, path):
        m = _CONTROL_CHAR_RE.search(text)
        if m:
            start = max(0, m.start() - 12)
            around = text[start:m.end() + 12].replace(m.group(0), "<U+%04X>" % ord(m.group(0)))
            errors.append(
                f"{where}: 制御文字（U+{ord(m.group(0)):04X}）が含まれています（…{around}…）。"
                "バックスラッシュのエスケープの解釈ミス（バックスラッシュとbがバックスペースになる等）の可能性があります"
            )
    return errors


#: 埋め忘れの値：値の全体が仮置きの語（前後の空白・括弧を除く）か、IDの形で末尾が仮置きの語（DEC-placeholder 等）。
#: 文中の語（HTMLの placeholder 属性、TODOを扱う機能の説明）は、正当な記述なので拒否しない
_PLACEHOLDER_RE = re.compile(r"^[\s<(（\[【「]*(?:[A-Z]{2,5}-)?(?:placeholder|tbd|todo)[\s>)）\]】」:：]*$", re.IGNORECASE)


def _placeholder_errors(plan: dict) -> list[str]:
    """計画に、埋め忘れの値（placeholder・TBD・TODO だけの値）が残っていないかを検査する。
    仮置きのまま取り込むと、承認・実装が仮の値を正として進む。"""
    return [f"{where}: 値が仮置きのまま（{text.strip()}）です。計画を書き終えてから取り込んでください"
            for where, text in _string_values(plan) if _PLACEHOLDER_RE.match(text)]


def _feature_deferred_its() -> list[dict]:
    """Featureの計画で結合テストへ送った観点（結合テスト計画以外のFeatureの、applicability: deferredのIT-*・ST-*）。"""
    fu_feature = {fu["id"]: fu.get("feature_id") for fu in _all_entities("functional_unit")}
    return sorted((tc for tc in _all_entities("test_case")
                   if tc.get("test_level") in ("integration", "system") and tc.get("applicability") == "deferred"
                   and fu_feature.get(tc.get("functional_unit_id"))
                   and not _is_integration(fu_feature.get(tc.get("functional_unit_id")))), key=lambda t: t["id"])


def _unimported_feature_its() -> list[dict]:
    """Featureから引き継いだ観点のうち、結合テスト計画のどのTest Caseのorigin_test_case_idにも無いもの（取り込み漏れ）。
    取り込まないと判断した観点も、元のIDを持つnot_applicable・deferredのTest Caseで記録すれば漏れに数えない。"""
    fu_feature = {fu["id"]: fu.get("feature_id") for fu in _all_entities("functional_unit")}
    taken = {tc.get("origin_test_case_id") for tc in _all_entities("test_case")
             if _is_integration(fu_feature.get(tc.get("functional_unit_id")))}
    return [tc for tc in _feature_deferred_its() if tc["id"] not in taken]


def _integration_plan_errors(test_cases: list[dict], environments: list[dict]) -> list[str]:
    """結合テスト計画の、結合・業務シナリオのTest Caseの前提の検査。前提の書き忘れ（キーが無い）は、前提が無いこと
    （空の配列）と区別して拒否する。書き忘れたITを「前提なし＝着手できる」と誤って判定しないため。"""
    errors: list[str] = []
    catalog = _load_catalog()
    known_elements = {e["id"] for e in catalog.get("design_elements", [])} if catalog else None
    known_env = {e.get("id") for e in environments} | {e["id"] for e in _all_entities("environment")}
    cmap = _load_map()
    known_links = {link["id"] for link in cmap.get("links", [])} if cmap else None
    feature_its = {t["id"] for t in _feature_deferred_its()}
    for tc in test_cases:
        origin = tc.get("origin_test_case_id")
        if origin and origin not in feature_its:
            errors.append(f"test_case {tc.get('id')}: origin_test_case_id {origin} は、Featureの計画で結合テストへ送った観点"
                          "（applicability: deferredのIT-*・ST-*）ではありません")
        if tc.get("test_level") not in ("integration", "system") or tc.get("applicability") != "applicable":
            continue
        label = f"test_case {tc.get('id')}"
        if known_links is not None and tc.get("integration_kind") == "seam":
            refs = tc.get("connection_refs") or []
            if not refs:
                errors.append(f"{label}: connection_refs（確かめる連携の地図の組 LNK-*）がありません。地図がある案件では、機能間のつなぎ目のITに必須です")
            unknown = [r for r in refs if r not in known_links]
            if unknown:
                errors.append(f"{label}: 連携の地図に無い組を参照しています: {', '.join(unknown)}")
        if tc.get("test_level") == "integration" and not tc.get("integration_kind"):
            errors.append(f"{label}: integration_kind（contract・seam・real）がありません。結合テスト計画では種類を必須にします")
        for key in ("requires_elements", "requires_env"):
            if key not in tc:
                errors.append(f"{label}: {key} がありません。前提が無ければ空の配列（[]）を書いてください（書き忘れと区別するため）")
        if known_elements is not None:
            unknown = [e for e in tc.get("requires_elements") or [] if e not in known_elements]
            if unknown:
                errors.append(f"{label}: 機能一覧に無い設計要素を前提にしています: {', '.join(unknown)}")
        unknown = [e for e in tc.get("requires_env") or [] if e not in known_env]
        if unknown:
            errors.append(f"{label}: 定義されていない環境の能力を前提にしています: {', '.join(unknown)}（計画の environments に定義する）")
        unknown = [d for d in tc.get("requires_decisions") or [] if not _reason_ref_exists(d)]
        if unknown:
            errors.append(f"{label}: 未決事項・意思決定管理表に無い決定を前提にしています: {', '.join(unknown)}")
    return errors


_CONTRACT_PATH_KINDS = ("module", "function", "ui_marker")   # pathがファイルの置き場所である種類（api_callのpathはURL）


def _interface_contract_errors(tasks: list[dict]) -> list[str]:
    """接点の契約（interface_contract）の検査。Dev Taskだけが持つ。ファイルの置き場所は、そのTaskが変更してよい
    範囲（allowed_scope）の中でなければならない（契約に書いたものを、そのTaskが作れないことになるため）。"""
    errors: list[str] = []
    for task in tasks:
        contract = task.get("interface_contract")
        if not contract:
            continue
        if not str(task.get("id", "")).startswith("DEV-"):
            errors.append(f"task {task.get('id')}: interface_contractはDev Task（DEV-*）だけが持ちます。"
                          "Test Taskは、depends_onで対になるDev Taskの契約を使います")
            continue
        scope = task.get("allowed_scope") or []
        for element in contract:
            path = element.get("path")
            if element.get("kind") in _CONTRACT_PATH_KINDS and scope and not _matches_any(path, scope):
                errors.append(f"task {task.get('id')}: interface_contractの{element.get('kind')}の置き場所 {path} が、"
                              f"このTaskのallowed_scopeにありません（契約に書いたものを、このTaskは作れません）")
    return errors


def _allowed_scope_component_errors(tasks: list[dict]) -> list[str]:
    """Taskの allowed_scope の各パスが、Taskのコンポーネントの置き場所（project_scope.yaml の
    test_runner.components.<名前>.cwd）の下にあるかを検査する。置き場所の外のパスは、実行時にHookが範囲外として拒否し、
    Workerは何も変更できずにTaskが failed になる（例：置き場所の先頭の src/backend/ が抜けたパス）。
    パスは ``..`` を畳んでから比べる（置き場所の外へ抜けるパスを通さない）。コンポーネントを決められないTaskの設定の誤りと、
    置き場所がリポジトリの直下（cwd が "." または空）のコンポーネントは、他の検査が扱うので、ここでは判定しない。"""
    errors: list[str] = []
    for task in tasks:
        name, component, problem = _resolve_component(task)
        if problem or not component:
            continue
        cwd = posixpath.normpath(str(component.get("cwd") or ".").replace("\\", "/"))
        if cwd == ".":
            continue
        prefix = cwd + "/"
        outside = [p for p in task.get("allowed_scope") or []
                   if not posixpath.normpath(str(p).replace("\\", "/")).startswith(prefix)]
        if outside:
            errors.append(f"task {task.get('id')}: allowed_scope の {', '.join(map(str, outside))} が、component「{name}」の置き場所 "
                          f"{prefix} の下にありません（リポジトリの直下からのパスで、{prefix} から書いてください。"
                          "置き場所の外のパスは、実行時にHookが範囲外として拒否し、Workerが何も変更できません）")
    return errors


def _print_registered(args: argparse.Namespace, message: str) -> None:
    """要素を1件登録した知らせ。run-plan は、メインの文脈に入る量を抑えるため、この行を出さず、IDと件数でまとめて出す（summary_only）。"""
    if not getattr(args, "summary_only", False):
        print(message)


def cmd_import_plan(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan_file)
    if not plan_path.exists():
        print(f"エラー: 計画ファイルが見つかりません: {plan_path}", file=sys.stderr)
        return 1

    plan, ok = load_report_yaml(plan_path, "計画ファイル")
    if not ok:
        return 1
    errors: list[str] = []

    feature_id = plan.get("feature_id")
    if not feature_id:
        print("エラー: feature_id がありません", file=sys.stderr)
        return 1

    errors += _control_char_errors(plan)
    errors += _placeholder_errors(plan)

    # --- Functional Unit と Task（Dev/Test）・Test Case を Feature Schema とは別に検証する ---
    functional_units = plan.get("functional_units", [])
    dev_tasks = plan.get("dev_tasks", [])
    test_tasks = plan.get("test_tasks", [])
    test_cases = plan.get("test_cases", [])
    all_tasks = dev_tasks + test_tasks

    for fu in functional_units:
        errors += validate_against_schema(fu, "functional_unit", f"functional_unit {fu.get('id')}")
    for task in all_tasks:
        errors += validate_against_schema(task, "task", f"task {task.get('id')}")
    for tc in test_cases:
        errors += validate_against_schema(tc, "test_case", f"test_case {tc.get('id')}")
    errors += _interface_contract_errors(all_tasks)
    errors += _allowed_scope_component_errors(all_tasks)
    errors += _missing_contract_errors(feature_id, dev_tasks)
    errors += _test_code_review_gate_errors(all_tasks)

    # --- Test Case IDが、既存の別Featureのものと衝突していないか（グローバルに一意なはず） ---
    # 既存のTest Case（同じID）があり、functional_unit_idが今回の計画と異なる場合、
    # 別Featureが既に使っているIDを取り違えている。preparation_status等のledger-owned
    # フィールドをそのまま引き継ぐ後続処理が、無関係な既存レコードを汚染しないよう、ここで止める。
    for tc in test_cases:
        existing_tc = load_entity("test_case", tc.get("id")) or {}
        existing_fu = existing_tc.get("functional_unit_id")
        new_fu = tc.get("functional_unit_id")
        if existing_fu and existing_fu != new_fu:
            errors.append(
                f"test_case {tc.get('id')}: 既に別のFunctional Unit（{existing_fu}）が使用中のIDです"
                f"（今回の計画は{new_fu}）。Test Case IDはFeatureをまたいで一意である必要があります。"
                "番号を変えて計画を作り直してください"
            )

    # --- スキップ（not_applicable）の理由：技術的な理由だけを認める ---
    for tc in test_cases:
        errors += _not_applicable_test_case_errors(tc)

    # --- 計画が参照する決定（DEC-*）が、意思決定管理表に実在するか（対応の検査は、実在するIDでしか成り立たない） ---
    # 管理表が無い・読めないときは、参照を確かめられないので止める（空として扱うと、すべて「管理表に無い」と誤るか、黙って通る）
    decision_refs = [
        (label, ids) for label, refs in (
            [(f"functional_unit {fu.get('id')}", fu.get("source_decisions") or []) for fu in functional_units]
            + [(f"test_case {tc.get('id')}", tc.get("decision_refs") or []) for tc in test_cases]
        ) if (ids := _decision_ref_ids(_normalize_decision_refs(refs)))
    ]
    if decision_refs:
        try:
            known_decisions = {d["id"] for d in _load_decisions()}
        except DecisionsUnavailable as exc:
            errors.append(str(exc))
        else:
            for label, ids in decision_refs:
                unknown = sorted(r for r in ids if r not in known_decisions)
                if unknown:
                    errors.append(f"{label}: 意思決定管理表に無い決定を参照しています: {', '.join(unknown)}")

    # --- 結合テスト計画（INT-*）：前提を構造化して書かせ、実在するものだけを参照させる ---
    environments = plan.get("environments") or []
    for env in environments:
        errors += validate_against_schema({**env, "status": "not_ready"}, "environment", f"environment {env.get('id')}")
    if _is_integration(feature_id):
        others = sorted(f["feature_id"] for f in _all_entities("feature")
                        if _is_integration(f.get("feature_id")) and f["feature_id"] != feature_id)
        if others:
            errors.append(f"結合テスト計画は1案件に1つです（既に {', '.join(others)} があります）。既存の計画を直して取り込んでください"
                          "（テストが無いつなぎ目・取り込み漏れの判定を、計画ごとに分けないため）")
        errors += _integration_plan_errors(test_cases, environments)

    # --- verified_byにgateを含む項目は、gate単独でなければならない ---
    # _check_checklist は verified_by に "gate" が1つでもあれば、その項目全体をゲート判定のみで扱い、
    # 同じ項目内のTest Case IDの結果照合を完全にスキップする（early continue）。Test Case IDと
    # gateを混在させると、そのTest Caseがpassedになったかを自動確認する経路が無くなり、
    # record-gateの登録だけで完了扱いになってしまう（テストが通ったことを保証しないまま完了する）。
    for task in all_tasks:
        for item in task.get("checklist", []):
            mixed = _item_test_case_ids(item)
            if _is_gate_item(item) and mixed:
                errors.append(
                    f"task {task.get('id')} checklist {item.get('id')}: verified_byにgateとTest Case ID"
                    f"（{', '.join(mixed)}）が混在しています。gateを含む項目は同じ結果を保証しません"
                    "（gate項目はTest Case結果の自動照合をスキップします）。gate単独の項目と、"
                    "Test Case IDだけの項目に分けてください"
                )

    errors += _test_first_static_check_errors(all_tasks)
    errors += _retrofit_static_check_errors(all_tasks)

    if errors:
        print("計画の検証エラー：取り込みを中止します。", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    # --- テストファイルのlintが、どの検証にも掛からず残らないようにする ---
    no_lint = _test_tasks_without_lint(all_tasks)
    if no_lint:
        print("警告：次のTest Taskの completion_checks に lint がありません。テストファイルのlintの指摘が"
              "どの検証にも掛からず残ります（取り込みは続けます）：")
        for tid in no_lint:
            print(f"  - {tid}")

    # --- 大きすぎるTaskは、計画の時点で分ける（実行中に「大きい・難しい」を理由にスキップしないため） ---
    oversized = _oversized_task_warnings(all_tasks)
    if oversized:
        print("警告：次のTaskは大きめです。分割を検討してください（取り込みは続けます）：")
        for w in oversized:
            print(f"  - {w}")

    # --- open_questions があれば取り込みを止める（推測で埋めない） ---
    open_questions = plan.get("open_questions") or []
    if open_questions:
        print("dev-plannerがPlanning Blockerを報告しています。取り込みを中止します。", file=sys.stderr)
        for q in open_questions:
            print(f"  - {q}", file=sys.stderr)
        return 1

    # --- 実行・検証・完了済みのTaskを計画の再取り込みで上書きしない ---
    not_replannable = []
    replannable = _replannable_task_states()
    for task in all_tasks:
        existing = load_entity("task", task["id"])
        if existing and existing.get("status") not in replannable:
            not_replannable.append(f"{task['id']}（status={existing.get('status')}）")
    if not_replannable:
        print("エラー: 次のTaskは、登録し直せない状態のため、計画で上書きできません。取り込みを中止します。", file=sys.stderr)
        for t in not_replannable:
            print(f"  - {t}", file=sys.stderr)
        print(f"  計画に含められるのは、新しいTaskと、登録し直せる状態（{'・'.join(sorted(replannable))}）のTaskだけです。"
              "上のTaskは、中身が台帳と同じでも、計画から除いて取り込み直してください。", file=sys.stderr)
        print("  変更が必要な場合は、新しいTask IDで修正Taskを計画してください。", file=sys.stderr)
        return 1

    # --- applicableなTest Caseが、いずれかのDev TaskのChecklistから参照されているか ---
    # （test-plannerがDev Taskのverified_byへTest Case IDを埋め戻し忘れると、そのTest Caseは
    #   Tester Taskで「収集」されるだけで、passedを要求するTaskがどこにも無くなる）
    unreferenced = _unreferenced_test_cases(feature_id, all_tasks, test_cases)
    if unreferenced:
        print("エラー: 次のapplicableなTest Caseが、どのDev Task（DEV-*）・後付けのTest Task（test_mode: retrofit）のChecklistのverified_byにもありません。取り込みを中止します。", file=sys.stderr)
        for tc_id in unreferenced:
            print(f"  - {tc_id}", file=sys.stderr)
        print("  test-plannerの出力の dev_tasks に、verified_byを埋め戻したDev Taskを含めてください。", file=sys.stderr)
        return 1

    manual_refs = _manual_in_verified_by(feature_id, all_tasks, test_cases)
    if manual_refs:
        print("エラー: 手で確かめるIT・ST（verification_methodがautomated・browser_automation以外、または業務シナリオ）が、Checklistのverified_byにあります。取り込みを中止します。", file=sys.stderr)
        for r in manual_refs:
            print(f"  - {r}", file=sys.stderr)
        print("  手で確かめるものはTaskに入れず、`ledger.py record-check` で記録します（integration-test-analysis）。", file=sys.stderr)
        return 1

    # --- TDDの順序：UT-*を持つDev Taskは、そのUT-*をテストコード化するTest Taskにdepends_onしているか ---
    unpaired = _unpaired_dev_tasks(feature_id, all_tasks)
    if unpaired:
        print("エラー: 次のDev Taskは、確かめる単体テスト（UT-*）を先に書くTest Task（TST-*）にdepends_onしていません。取り込みを中止します。", file=sys.stderr)
        for line in unpaired:
            print(f"  - {line}", file=sys.stderr)
        print("  Dev Taskごとに対になるTest Taskを作り、Dev Taskのdepends_onに入れてください（テスト作成→失敗確認→実装→成功確認の順を強制するため）。", file=sys.stderr)
        return 1

    # --- 計画に対応が無い決定（[gap]）を、取り込みの前に断る（`gaps`・`plan-gate` と同じ判定。台帳は変えない） ---
    gap_rc, acknowledged_gaps = _plan_gap_gate(feature_id, plan, args)
    if gap_rc is not None:
        return gap_rc
    # --- 計画を戻すとき（planningより先のFeature）は、修正の型か、型を付けない理由を求める。台帳を変える前に確かめる ---
    current = load_entity("feature", feature_id)
    reason_ref = _reason_ref_of(args)
    replanning = bool(reason_ref) and current is not None and _is_past_planning(current)
    replan_note = _replan_note(reason_ref)
    # 結合テスト計画では、閉じたFeatureのID（そのFeatureから引き継いだ観点を取り込むための計画の更新）も理由として認める
    closed_feature_reason = (_is_integration(feature_id) and re.fullmatch(r"FUNC-\d{3}", reason_ref)
                             and (load_entity("feature", reason_ref) or {}).get("status") == "closed")
    # 理由が実在しないときは、取り込みの段の誤り（未登録の案内）を先に出す
    if replanning and (closed_feature_reason or _reason_ref_exists(reason_ref)):
        if closed_feature_reason and pattern_args(args)[0]:
            print(f"エラー: {reason_ref}（閉じた Feature）を理由にした取り込みは、修正の型に数えません。--no-pattern <理由> を指定してください", file=sys.stderr)
            return 1
        problems = _replan_choice_problems(args, reason_ref, feature_id)
        if problems:
            for problem in problems:
                print(f"エラー: {problem}", file=sys.stderr)
            return 1
    if getattr(args, "check", False):
        print(f"検査：Feature {feature_id} の計画は、ここまでの検査を通りました（--check：台帳には何も書いていません。"
              "--reason-ref・同じ中身の再取り込みの扱いは、取り込みのときに判定します）")
        return 0

    # --- Featureの状態を確認・更新 ---
    feature = load_entity("feature", feature_id)
    if CATALOG_FILE.exists() and not _is_integration(feature_id) and (feature is None or feature.get("status") == "draft"):
        # 機能一覧がある案件では、一覧から着手を決めた（start）Featureだけを計画できる
        print(f"エラー: Feature {feature_id} は着手が記録されていません。"
              f"先に `ledger.py start {feature_id} --by <STK-*>` で機能一覧から着手を記録してください", file=sys.stderr)
        return 1
    # 同じ中身の再取り込みは、何も変えない（版が上がると、敵対検証の対象の版が古くなり、やり直しになる）。
    # --reason-ref（計画をやり直す、という明示の指示）があるときは、中身が同じでもやり直す
    digest = _digest(plan)       # キーの順・YAMLの書き方の違いでは変わらない
    if feature is not None and feature.get("plan_digest") == digest and not reason_ref:
        print(f"Feature {feature_id}：同じ中身の計画は取り込み済みです（plan_version={feature.get('plan_version')}）。"
              "版を上げず、何も変えていません")
        return 0
    if feature is None:
        feature = {
            "feature_id": feature_id,
            "title": plan.get("feature_title", feature_id),
            "status": "planning",
            "plan_version": 1,
            "source_requirements": plan.get("source_requirements", []),
            "functional_units": [],
        }
        if _is_integration(feature_id):
            feature["kind"] = "integration"
            # 結合テスト計画は start を通らないので、最初の取り込みを着手として、その時点の手順の版を記録する
            # （FeatureのDev Taskと同じく、修正のDev TaskでWorkerからテストを隠す。記録が無いと版2として扱われ、隠せない）
            feature["process_version"] = _current_process_version()
    else:
        was_status = feature.get("status")
        feature["plan_version"] = int(feature.get("plan_version", 1)) + 1
        # ready（startで着手を決めた直後）からの取り込みは最初の計画であり、上流へ戻す操作ではない
        if _is_past_planning(feature):
            # planningより先へ進んだFeatureの計画をやり直す＝上流に戻す操作。
            # 理由を未決事項・意思決定管理表に転記してから戻す運用を機械的に強制する。
            if not reason_ref:
                print(
                    f"エラー: Feature {feature_id} はstatus={was_status}です。planningより先へ進んだ"
                    "Featureの計画をやり直すには --reason-ref TBD-XXX（または DEC-XXX）と、--pattern <型>（または --no-pattern <理由>）が必要です。"
                    "先に未決事項・意思決定管理表へ問題点を登録し、そのIDを指定してください。",
                    file=sys.stderr,
                )
                return 1
            if not _reason_ref_exists(reason_ref) and not closed_feature_reason:
                print(
                    f"エラー: {reason_ref} が未決事項・意思決定管理表に見つかりません。"
                    "先に登録してから指定してください。"
                    + ("（結合テスト計画では、閉じたFeatureのIDも理由にできます。このFeatureはまだ閉じていません）"
                       if _is_integration(feature_id) and reason_ref.startswith("FUNC-") else ""), file=sys.stderr,
                )
                return 1
            feature.setdefault("replan_history", []).append({
                "from_status": was_status, "reason_ref": reason_ref, "at": now_iso(),
                **({"no_pattern": pattern_args(args)[1]} if pattern_args(args)[1] else {}),
            })
            print(f"注意: Feature {feature_id} はstatus={was_status}でした。{reason_ref}を理由にplanningへ戻します"
                  "（単体テスト仕様書の再生成とplan-gateでの再承認が要る）")
            _set_feature_status(feature, "planning", replan=True)
        else:
            # ready→planning（最初の計画）、または planning→planning
            # （dev-plannerの計画に続けてtest-plannerの計画をimport-planする、承認前の反復）
            _set_feature_status(feature, "planning")

    # --- この計画で実装する設計要素（機能一覧で他のFeatureの担当とされた要素を作り直さない） ---
    plan_elements = plan.get("design_elements") or []
    catalog = _load_catalog()
    entry = _catalog_entry(catalog, feature_id)
    if entry is not None and plan_elements:
        foreign = sorted(set(plan_elements) - set(entry.get("implements") or []) - set(entry.get("extends") or []))
        if foreign:
            print(f"エラー: 機能一覧で{feature_id}の担当ではない設計要素を実装しようとしています: {', '.join(foreign)}。"
                  "取り込みを中止します（重複実装を防ぐため。担当を変えるなら機能一覧を直して承認を取り直す）", file=sys.stderr)
            return 1
    if plan_elements:
        feature["design_elements"] = sorted(set(feature.get("design_elements") or []) | set(plan_elements))
    if entry is not None:
        missing = sorted(set(entry.get("implements") or []) - set(feature.get("design_elements") or []))
        if missing:
            print(f"注意: 機能一覧で{feature_id}の担当とされた設計要素のうち、計画に含まれていないもの: {', '.join(missing)}"
                  "（含めないとHuman Gateで承認できない）")
        unplanned_extends = sorted(set(entry.get("extends") or []) - set(feature.get("design_elements") or []))
        if unplanned_extends:
            print(f"注意: 機能一覧で{feature_id}が後から足す（extends）とされた設計要素のうち、計画に含まれていないもの: "
                  f"{', '.join(unplanned_extends)}（足す作業をこの計画で行うなら design_elements に入れる。"
                  "入れないと、閉じても board は完了に数えず、その要素を待つ結合テストの待ちも解けない）")

    fu_ids = [fu["id"] for fu in functional_units]
    feature["functional_units"] = sorted(set(feature.get("functional_units", []) + fu_ids))
    if acknowledged_gaps:
        feature.setdefault("acknowledged_gaps", []).append({
            "plan_version": feature["plan_version"], "decisions": acknowledged_gaps, "at": now_iso(),
        })
    feature.pop("plan_digest", None)     # 指紋は、すべてを書き終えた後に残す（途中で止まった取り込みを「取り込み済み」としない）
    save_yaml(entity_path("feature", feature_id), feature)
    print(f"Feature {feature_id} を更新しました（plan_version={feature['plan_version']}）")

    # --- 結合テストの環境の能力を登録（用意済みの記録は、計画の再取り込みで失わない） ---
    for env in environments:
        existing = load_entity("environment", env["id"]) or {}
        data = {**env, "status": existing.get("status", "not_ready")}
        data.update({k: existing[k] for k in ("ready_by", "ready_at") if k in existing})
        save_yaml(entity_path("environment", env["id"]), data)
        _print_registered(args, f"  環境 {env['id']} を登録しました（status={data['status']}）")

    # --- Functional Unit を登録 ---
    for fu in functional_units:
        save_yaml(entity_path("functional_unit", fu["id"]), fu)
        _print_registered(args, f"  Functional Unit {fu['id']} を登録しました")

    # --- Task（Dev・Test）を登録。依存と元の状態から状態を決める（ledger_rules.yamlのtask_states.replan） ---
    for task in all_tasks:
        task_id = task["id"]
        existing = load_entity("task", task_id)
        unmet = [d for d in task.get("depends_on") or [] if not _dep_satisfied(d)]
        task["status"] = _replan_task_status(existing, unmet)
        for key in _LEDGER_OWNED_TASK_FIELDS:
            if key in (existing or {}) and key not in task:
                task[key] = existing[key]
        save_yaml(entity_path("task", task_id), task)
        _print_registered(args, f"  Task {task_id} を登録しました（status={task['status']}）")

    # --- Test Case（Coverage Matrix）を登録 ---
    for tc in test_cases:
        existing_tc = load_entity("test_case", tc["id"]) or {}
        for key in _LEDGER_OWNED_TEST_CASE_FIELDS:
            if key in existing_tc and key not in tc:
                tc[key] = existing_tc[key]
        save_yaml(entity_path("test_case", tc["id"]), tc)
        _print_registered(args, f"  Test Case {tc['id']} を登録しました（viewpoint={tc.get('viewpoint')}, applicability={tc.get('applicability')}）")

    feature["plan_digest"] = digest
    save_yaml(entity_path("feature", feature_id), feature)
    if replanning:
        record_pattern_choice(args, reason_ref, feature_id, "fix", replan_note)

    assumptions = plan.get("assumptions") or []
    if assumptions:
        print("\n【前提】として報告された事項（人が確認すること）：")
        for a in assumptions:
            print(f"  - {a}")

    # 計画の反復の途中では止めず、知らせる。承認（plan-gate）では拒否する
    if _is_integration(feature_id):
        gaps = _map_gaps()
        if gaps:
            print(f"\n注意: テストが無いつなぎ目（{len(gaps)}件）。ITを足すか、地図で除外の理由を書くまで plan-gate で承認できません：")
            for link in gaps:
                print(f"  - {link['id']}（{link['kind']}）{', '.join(link['from'])} → {', '.join(link['to'])}：{link['description']}")

    return 0


def _unreferenced_test_cases(feature_id: str, plan_tasks: list[dict], plan_test_cases: list[dict]) -> list[str]:
    """Ledger上の既存分に今回の計画を重ねた状態で、FeatureのapplicableなTest Caseのうち、
    どのDev TaskのChecklistのverified_byにも現れないものを返す。"""
    tasks = {t["id"]: t for t in _all_entities("task") if t.get("feature_id") == feature_id}
    tasks.update({t["id"]: t for t in plan_tasks})

    feature = load_entity("feature", feature_id) or {}
    fu_ids = set(feature.get("functional_units", []))
    for t in plan_tasks:
        fu_ids.update(t.get("functional_units") or [])
    test_cases = {tc["id"]: tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in fu_ids}
    test_cases.update({tc["id"]: tc for tc in plan_test_cases})

    # 通ることを求めるTask（Dev Task、後付けのTest Task）から参照されていればよい
    referenced: set[str] = set()
    for t in tasks.values():
        if t.get("status") == "cancelled":
            continue
        if not (t["id"].startswith("DEV-") or _is_retrofit(t)):
            continue
        for item in t.get("checklist", []):
            referenced.update(item.get("verified_by") or [])
    # 結合テスト計画で手で確かめるIT・STは、テストコードにせずrecord-checkで記録し、締めで確かめるため対象外
    integration = _is_integration(feature_id)
    return sorted(
        tc_id for tc_id, tc in test_cases.items()
        if tc.get("applicability") == "applicable" and tc_id not in referenced
        and not (integration and _is_manual(tc))
    )


def _manual_in_verified_by(feature_id: str, plan_tasks: list[dict], plan_test_cases: list[dict]) -> list[str]:
    """結合テスト計画で、手で確かめるIT・STをChecklistのverified_byに入れているものを返す。
    verified_byはテスト結果で合否を見るため、テストコードの無いIT・STを入れると検証で必ずmissingになる。"""
    if not _is_integration(feature_id):
        return []
    plan_tcs = {tc["id"]: tc for tc in plan_test_cases}
    found = []
    for t in plan_tasks:
        for item in t.get("checklist", []):
            for v in item.get("verified_by") or []:
                tc = plan_tcs.get(v) or load_entity("test_case", v)
                if tc and _is_manual(tc):
                    found.append(f"{t['id']} {item.get('id')}: {v}（{tc.get('verification_method') or tc.get('test_level')}）")
    return found


def _unit_test_ids(task: dict) -> set[str]:
    return {v for item in task.get("checklist", []) for v in (item.get("verified_by") or []) if v.startswith("UT-")}


def _unpaired_dev_tasks(feature_id: str, plan_tasks: list[dict]) -> list[str]:
    """これから実行するDev Taskのうち、verified_byのUT-*を、depends_onのTest Taskが
    テストコード化していないもの（TDDの「テストを先に書く」が保証されないもの）を返す。
    実行・完了済みのTaskは対象外（計画の再取り込みで変えられないため）。"""
    tasks = {t["id"]: t for t in _all_entities("task") if t.get("feature_id") == feature_id}
    tasks.update({t["id"]: t for t in plan_tasks})
    problems = []
    replannable = _replannable_task_states()
    for t in tasks.values():
        if not t["id"].startswith("DEV-"):
            continue
        existing = load_entity("task", t["id"])
        if existing and existing.get("status") not in replannable:
            continue
        uts = _unit_test_ids(t)
        if not uts:
            continue
        covered: set[str] = set()
        for dep in t.get("depends_on") or []:
            if dep.startswith("TST-") and dep in tasks:
                covered |= _unit_test_ids(tasks[dep])
        missing = sorted(uts - covered)
        if missing:
            problems.append(f"{t['id']}: depends_onのTest Taskに無いUT-*: {', '.join(missing)}")
    return problems
