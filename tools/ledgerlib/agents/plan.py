"""計画役のヘッドレス実行（run-plan：dev-planner・test-planner）。固定の依頼文を作って起動し、計画を監査・検査して、通れば取り込む。"""
from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from ledgerlib.agents.code_facts import FACT_QUESTION_TAG, facts_prompt, is_fact_question, questions_prompt, run_fact_finding
from ledgerlib.agents.common import _PATH_REQUIRED_NOTE, _attempt_prompt_path, _invalid_report_path, _retry_exec_record_path, _retry_prompt, _run_readonly_analysis_once
from ledgerlib.checks.adapters import _symbols_for_prompt
from ledgerlib.checks.audit import _audit_failure_label, _audit_readonly_transcript
from ledgerlib.domain.catalog import _catalog_entry, _load_catalog
from ledgerlib.domain.connection_map import _load_map
from ledgerlib.domain.decisions_link import (
    DecisionsUnavailable, _decided_since_selection, _decision_body, _decisions_module, _feature_decisions, _reason_ref_exists,
)
from ledgerlib.domain.feature import (
    _feature_scope, _is_integration, _is_legacy_retrofit, _is_past_planning, _item_test_case_ids, _replannable_task_states, _test_analysis_path,
)
from ledgerlib.domain.gates import _test_code_review_gate_version
from ledgerlib.domain.patterns import pattern_args
from ledgerlib.domain.plan_import import _malformed_acknowledge_problem, _reason_ref_of, _replan_choice_problems, cmd_import_plan
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, load_entity, load_rules, load_schema, load_yaml
from ledgerlib.vocab import _LEDGER_OWNED_TEST_CASE_FIELDS


@dataclass(frozen=True)
class PlanRole:
    agent: str
    required_key: str    # 応答のYAMLに必須のキー（無ければ差し戻す）
    content_key: str     # 計画の中身の一覧のキー（空なら、問いも gap も無いのに何も計画していないので拒否する）


PLAN_ROLES = {
    "dev": PlanRole("dev-planner", "functional_units", "functional_units"),
    # 照合の結果が無いと gap が無いことを確かめられないので、decomposition_findings を必須にする（gap があるときは test_cases が空になる）
    "test": PlanRole("test-planner", "decomposition_findings", "test_cases"),
}

PLAN_RETRIES = 1        # 取り込めない計画の差し戻しの回数
PLAN_FACT_ROUNDS = 1    # 既存のコードの事実の問いを調査役へ回して、計画役を動かし直す回数

# 調査役を動かさないときの「既存のコードの事実」の節
_UNSURVEYED = ["（この Feature は既存の設計要素に手を加えないため、調べていません）"]

# 計画役が探す文書の置き場所（docs/README.md の構成）。節は選ばず、計画役が ID で Grep する
_PLAN_DOC_GLOBS = (
    "docs/03_Requirements/*.md", "docs/04_Design/01_Basic/*.md", "docs/04_Design/02_Detail/*.md",
    "docs/05_Development/01_Standards/*.md", "docs/05_Development/02_Setup/*.md",
)

_PLAN_CONTENT = (("Functional Unit", "functional_units"), ("Dev Task", "dev_tasks"), ("Test Task", "test_tasks"), ("Test Case", "test_cases"))

_NO_WRITE_TOOL_NOTE = "あなたには Write ツールが無いため、呼び出し元がこの応答から YAML を取り出して保存します。"


def _refuse_plan(message: str) -> int:
    print(f"エラー: {message}", file=sys.stderr)
    return 1


def _plan_paths(feature_id: str, role: str) -> tuple[Path, Path]:
    """計画の置き場所（取り込めた計画だけが残る）と、止めた計画の置き場所。"""
    plan_path = REPO_ROOT / "runs" / "plans" / f"{feature_id}-{role}.yaml"
    return plan_path, _invalid_report_path(plan_path)


def _fixed_tasks(tasks: list[dict]) -> list[dict]:
    """計画で登録し直せない（実行・検証・完了・中止の）Task。"""
    replannable = _replannable_task_states()
    return [t for t in tasks if t.get("status") not in replannable]


def _is_fix_plan(feature: dict, tasks: list[dict]) -> bool:
    """修正分だけの計画になるか。実行の進んだ Feature を全体から作り直すと、実行済みの Task の ID を含み、import-plan が必ず拒否する。"""
    return _is_past_planning(feature) or bool(_fixed_tasks(tasks))


def _role_stop_reason(feature_id: str, feature: dict, role: str, replace: bool) -> str | None:
    """役ごとの、起動してはいけない理由。テスト計画は開発計画と独立分析の後で、開発計画はテスト計画より前にしか作り直せない（修正の計画を除く）。"""
    _, _, tasks, test_cases = _feature_scope(feature_id)
    has_dev_plan = bool(feature.get("functional_units"))
    has_test_plan = bool(test_cases) or any(str(t.get("id", "")).startswith("TST-") for t in tasks)
    past = _is_past_planning(feature)
    already = (f"{feature_id} には計画があります（plan_version={feature.get('plan_version')}）。計画役は実行のたびに違う中身を返すので、"
               "取り込むと版が上がり、済ませた敵対検証がやり直しになります。作り直すときは --replace を付けてください")
    if role == "dev":
        if has_test_plan and not _is_fix_plan(feature, tasks):   # 作り直した開発計画は verified_by が空なので、import-plan が必ず拒否する。費用がかかる前に止める
            return (f"{feature_id} にはテスト計画があります。作り直した開発計画は Test Case との対応を失うため、取り込めません。"
                    "計画の YAML を直して `ledger.py import-plan <計画>` で取り込んでください")
        return already if has_dev_plan and not replace and not past else None
    if not has_dev_plan:
        return f"{feature_id} に開発計画がありません。先に `ledger.py run-plan {feature_id} --role dev` を実行してください"
    if not _test_analysis_path(feature_id).exists():
        return f"{feature_id} の独立分析がありません。先に `ledger.py run-test-analysis {feature_id}` を実行してください"
    return already if has_test_plan and not replace and not past else None


def _replan_stop_reason(feature_id: str, feature: dict, args: argparse.Namespace) -> str | None:
    """計画を戻すときの止め（import-plan と同じ判定を、費用がかかる前に行う）。計画を戻さないときに指定された理由・型は、黙って捨てずに止める。"""
    reason_ref = _reason_ref_of(args)
    patterns, waiver = pattern_args(args)
    if not _is_past_planning(feature):
        if reason_ref or patterns or waiver:
            return (f"{feature_id} は status={feature.get('status')} で、計画を戻す操作ではありません。"
                    "--reason-ref・--pattern・--no-pattern は planning より先へ進んだ Feature にだけ使います")
        return None
    if not reason_ref:
        return (f"{feature_id} は status={feature.get('status')} です。計画を戻すには --reason-ref <TBD-XXX または DEC-XXX> と、"
                "--pattern <型>（または --no-pattern <理由>）が要ります。先に未決事項・意思決定管理表へ問題点を登録してください")
    if not _reason_ref_exists(reason_ref):
        return f"{reason_ref} が未決事項・意思決定管理表に見つかりません。先に登録してから指定してください"
    return "\n".join(_replan_choice_problems(args, reason_ref, feature_id)) or None


def _stop_reason(feature_id: str, feature: dict | None, role: str, args: argparse.Namespace) -> str | None:
    """計画役を起動してはいけない理由（費用がかかる前に止める）。無ければNone。"""
    if _is_integration(feature_id):
        return f"{feature_id} は結合テスト計画です。run-plan の対象は Feature（FUNC-*）だけです"
    if feature is None or feature.get("status") == "draft":
        return f"{feature_id} は着手が記録されていません。先に `ledger.py start {feature_id} --by <STK-*>` で着手を記録してください"
    if _is_legacy_retrofit(feature):
        return (f"{feature_id} は後付けの検証です（legacy --retrofit）。run-plan の依頼文は後付けの Test Task（test_mode: retrofit）を扱わないので、"
                "`coding-authoring` の stale-and-versions.md のとおり、test-planner を Agent tool で動かして計画してください")
    return _malformed_acknowledge_problem(args) or _replan_stop_reason(feature_id, feature, args) or _role_stop_reason(feature_id, feature, role, args.replace)


def _choice_args(args: argparse.Namespace) -> str:
    """やり直しの案内に引き継ぐ、理由・型・免除の予定の引数。"""
    patterns, waiver = pattern_args(args)
    parts = [*([f"--reason-ref {_reason_ref_of(args)}"] if _reason_ref_of(args) else []), *[f"--pattern {p}" for p in patterns],
             *([f'--no-pattern "{waiver}"'] if waiver else []), *([f"--acknowledge-gap {args.acknowledge_gap}"] if args.acknowledge_gap else [])]
    return "".join(f" {p}" for p in parts)


def _next_ids(entities: list[dict], kinds: tuple[str, ...], scope: str, width: int) -> str:
    """種類ごとの次の空き ID（件数でなく、最大の番号＋1）。scope は種類と番号の間に入る部分（`021-` など）。"""
    highest = dict.fromkeys(kinds, 0)
    for entity in entities:
        m = re.fullmatch(rf"({'|'.join(kinds)})-{scope}(\d+)", str(entity.get("id", "")))
        if m:
            highest[m[1]] = max(highest[m[1]], int(m[2]))
    return "・".join(f"{kind}-{scope}{n + 1:0{width}d}" for kind, n in highest.items())


def _fix_sections(feature_id: str, feature: dict, role: str, args: argparse.Namespace) -> list[str]:
    """修正の計画の節。修正の計画でなければ空。全体を作り直すと、実行済みの Task の ID を含み、取り込みが必ず止まる。"""
    _, fus, tasks, _ = _feature_scope(feature_id)
    if not _is_fix_plan(feature, tasks):
        return []
    fixed = _fixed_tasks(tasks)
    reason_ref = _reason_ref_of(args)
    # 開発計画が作り直すと Test Case との対応が消える Task も含めない。テスト計画は、これから動く Task へ verified_by を埋め戻すので、登録し直せない Task だけを除く
    shown = fixed if role == "test" else [t for t in tasks if t in fixed or any(_item_test_case_ids(i) for i in t.get("checklist") or [])]
    return [
        "## これは修正の計画です（全体を作り直さない）",
        *([f"理由は `{reason_ref}` です。意思決定管理表の本文を読んでください。"] if reason_ref else []),
        "直すために要る要素だけを出力してください。下の Task は計画に含めないでください。ここに無い未実行の Task は、直すなら同じ ID で出し直せます。変えない一覧は空の配列にします。",
        *[f"- {t['id']}（status={t.get('status')}）：{t.get('title', '')}" for t in sorted(shown, key=lambda t: t["id"])],
        "既存の Functional Unit：",
        *[f"- {fu['id']}：{fu.get('name', '')}" for fu in sorted(fus, key=lambda f: f["id"])],
        f"新しい要素の次の ID：{_next_ids([*fus, *tasks], ('FU', 'DEV', 'TST'), feature_id.split('-')[-1] + '-', 2)}",
        "",
    ]


def _planning_docs() -> list[str]:
    """計画役が読む文書の一覧（リポジトリ直下からのパス）。ファイルの実在から並べる。"""
    found = [p.relative_to(REPO_ROOT).as_posix() for pattern in _PLAN_DOC_GLOBS for p in sorted(REPO_ROOT.glob(pattern))]
    return [*found, Path(_decisions_module().LEDGER).as_posix()] if found else []


def _owned_elements(entry: dict) -> set[str]:
    """機能一覧で、このFeatureが担当する設計要素（実装する・手を加える）。利用するだけの要素は含めない。"""
    return set(entry.get("implements") or []) | set(entry.get("extends") or [])


def _later_decisions(feature: dict, entry: dict) -> list[dict]:
    """着手以降に決まった、Featureに関係する決定。最初の計画の前は台帳に設計要素が無いので、機能一覧の担当の要素で探す。"""
    elements = set(feature.get("design_elements") or []) | _owned_elements(entry)
    return _decided_since_selection(feature, _feature_decisions({**feature, "design_elements": sorted(elements)}))


def _common_sections(feature_id: str, entry: dict, decisions: list[dict], docs: list[str]) -> list[str]:
    ids = [feature_id, *(entry.get("source_requirements") or []), *(entry.get("acceptance_criteria") or []),
           *(entry.get("implements") or []), *(entry.get("extends") or []), *(entry.get("uses") or [])]
    return [
        f"## 対象の Feature（機能一覧の行）\n```yaml\n{yaml.safe_dump(entry, allow_unicode=True, sort_keys=False)}```",
        f"- 実装する設計要素：{', '.join(entry.get('implements') or []) or 'なし'}",
        f"- 手を加える既存の設計要素（extends）：{', '.join(entry.get('extends') or []) or 'なし'}",
        f"- 利用する設計要素：{', '.join(entry.get('uses') or []) or 'なし'}",
        "",
        "## 読む資料（該当の節は、あなたが探す）",
        f"次の文書を、ID（{', '.join(ids)}）と、それらの本文に出てくる決定・未決事項の ID（DEC-*・TBD-*）で Grep し、該当の箇所を読んでください。"
        "意思決定管理表は、関係する決定だけでなく、関係する未決事項（TBD-*。前の Feature で見つかった、同じ形を作らないための事項を含む）も読みます。",
        f"Grep・Glob の path には、下の文書か、そのフォルダを指定してください{_PATH_REQUIRED_NOTE}。",
        *[f"- `{d}`" for d in docs],
        "",
        "## Feature の着手以降に決まった決定",
        *([f"- {d['id']}：{_decision_body(d)}" for d in decisions] or ["（ありません）"]),
        "",
    ]


def _dev_prompt(feature_id: str, entry: dict, decisions: list[dict], docs: list[str], symbols: str, gaps: list[dict], fix: list[str], facts: list[str]) -> str:
    return "\n".join([
        f"Feature {feature_id} の開発計画（Functional Unit・Dev Task・Checklist）を、定義と Skill（functional-decomposition・task-planning）に従って作ってください。"
        "製品コード・テストコードは読めません（Hook）。既存のコードについては、下の「既存のコードの事実」と公開関数の一覧だけが経路です。",
        "",
        *fix,
        *_common_sections(feature_id, entry, decisions, docs),
        *(["## テスト計画の照合で見つかった分解漏れ（gap）",
           "前回の開発計画に対して、テスト計画の照合が次の漏れを挙げました。計画に反映してください（source_design があるときは、その節を読みます）。",
           f"```yaml\n{yaml.safe_dump(gaps, allow_unicode=True, sort_keys=False)}```", ""] if gaps else []),
        "## 既存のコードの事実（調査役が調べた。本文は渡していません）",
        *facts,
        f"ここに無い既存のコードの事実が要るときは、推測せず open_questions に、先頭に {FACT_QUESTION_TAG} を付けた問いを書いてください（設計の不足の問いには付けません）。",
        "",
        "## 既存の公開関数の一覧（`ledger.py symbols` の出力）",
        symbols or "（公開要素の変換器が設定されていないため、一覧はありません）",
        "",
        "## 出力",
        "`ledger.py import-plan` が取り込める YAML 全体を、この応答の最後に YAML のコードブロック（```yaml ... ```）として含めてください。"
        f"決められないことは、推測で埋めず `open_questions` に書いてください。{_NO_WRITE_TOOL_NOTE}",
    ])


def _next_test_case_ids() -> str:
    """Test Case の次の空き番号（IDは Feature をまたいで一意）。"""
    return _next_ids(_all_entities("test_case"), ("UT", "IT", "ST"), "", 3)


def _test_case_format() -> list[str]:
    """Test Case の書式の要点（Schema から作る。計画役が tools/・台帳の既存の Test Case を読みに行かないため）。"""
    schema = load_schema("test_case")
    owned = set(_LEDGER_OWNED_TEST_CASE_FIELDS)
    enums = [f"- `{name}`：{'／'.join(str(v) for v in spec['enum'])}"
             for name, spec in schema["properties"].items() if "enum" in spec and name not in owned]
    return [f"- 必須の項目：{', '.join(schema['required'])}", *enums]


def _linked_lines(entry: dict) -> list[str]:
    """連携の地図のうち、このFeatureが担当する設計要素に関わる組（結合テストへ送る観点の手がかり）。"""
    owned = _owned_elements(entry)
    links = [link for link in (_load_map() or {}).get("links", []) if owned & (set(link.get("from") or []) | set(link.get("to") or []))]
    return [f"- {link['id']}（{link.get('kind')}）{', '.join(link.get('from') or [])} → {', '.join(link.get('to') or [])}：{link.get('description', '')}"
            for link in links] or ["（ありません）"]


def _test_prompt(feature_id: str, feature: dict, entry: dict, decisions: list[dict], docs: list[str], fix: list[str]) -> str:
    _, _, tasks, _ = _feature_scope(feature_id)
    gate_version = _test_code_review_gate_version()
    return "\n".join([
        f"Feature {feature_id} のテスト計画を、定義と independent-test-analysis Skill に従って作ってください"
        "（Stage 2：独立分析と開発計画の照合、Stage 3：標準テスト観点の適用・Coverage Matrix・Test Case・Test Task）。",
        *([f"テストコードの敵対レビューのゲートを入れる（手順の版{gate_version}以上）。"
           f"テスト先行の Test Task の Checklist に、「{load_rules()['test_code_review']['gate_phrase']}」で始まる必須の項目（verified_by: [gate] だけ）を加えてください。"]
          if gate_version else []),
        "",
        "## 入力（Read してください）",
        f"- 独立分析：`{_test_analysis_path(feature_id).relative_to(REPO_ROOT).as_posix()}`",
        "- 開発計画（取り込み済み）：",
        *[f"  - `ledger/functional_units/{fu}.yaml`" for fu in feature.get("functional_units") or []],
        *[f"  - `ledger/tasks/{t['id']}.yaml`" for t in sorted(tasks, key=lambda t: t["id"]) if t["id"].startswith("DEV-")],
        "",
        *fix,
        *_common_sections(feature_id, entry, decisions, docs),
        "## Test Case の ID と書式",
        f"ID は Feature をまたいで一意です。次の空き番号から使ってください：{_next_test_case_ids()}。空き番号や書式を調べるために、`ledger/test_cases/`・`tools/` を読まないでください。",
        *_test_case_format(),
        "",
        "## 連携の地図（このFeatureが担当する設計要素に関わる組）",
        "単体で確かめられない組は、結合テストへ送る観点（`IT-*`、`applicability: deferred`）にして、`generation_reason` か `applicability_reason` に組の ID（LNK-*）を書いてください。",
        *_linked_lines(entry),
        "",
        "## 否定型の Test Case の注意",
        "「〜が表示されない」「〜されない」型の Test Case は、対象が未実装の時点で成立しないかを作る前に確かめてください。"
        "実装の前から成立するものは、最初から `not_applicable`（`holds_without_implementation`）にして、実装側の Dev Task の `review` 項目で確かめる形にします。",
        "",
        "## 出力",
        "Stage 2 と Stage 3 の結果を1つにまとめ、`ledger.py import-plan` が取り込める YAML 全体を、この応答の最後に YAML のコードブロック（```yaml ... ```）として含めてください。"
        "含めるもの：`feature_id`、`decomposition_findings`（Stage 2 の指摘の一覧。無ければ空の配列）、`verified_by`・`depends_on` を埋め戻した `dev_tasks`、`test_cases`、`test_tasks`、`open_questions`。"
        "`decomposition_findings` に `type: gap` が1件でもあるときは、推測で埋めず、`test_cases` を空の配列にして返してください（呼び出し元が止めて、開発計画へ差し戻します）。" + _NO_WRITE_TOOL_NOTE,
    ])


def _gaps(plan: dict) -> list[dict]:
    return [f for f in plan.get("decomposition_findings") or [] if isinstance(f, dict) and str(f.get("type", "")).strip().lower() == "gap"]


def _pending_gaps(feature_id: str) -> list[dict]:
    """直前のテスト計画の実行が止めた計画に残っている gap（開発計画の作り直しへ渡す）。無ければ空。"""
    _, invalid = _plan_paths(feature_id, "test")
    return _gaps(load_yaml(invalid) or {}) if invalid.exists() else []


def _retry_with_plan(prompt: str, problems: list[str], previous: str | None) -> str:
    """差し戻しの依頼文：理由に、取り込めなかった計画を添える（作り直しでなく、指摘の箇所の直しにするため）。"""
    text = _retry_prompt(prompt, problems)
    if previous is None:
        return text
    return f"{text}\n\n## 前回の計画\n理由に当たる箇所を直し、YAML 全体を出力し直してください。\n```yaml\n{previous}```\n"


def _form_problems(plan: dict, feature_id: str) -> list[str]:
    """import-plan が見ない、応答の形の誤り。"""
    problems = []
    if plan.get("feature_id") != feature_id:   # import-plan は計画の feature_id の Feature へ取り込むので、別の Feature の台帳を書き換えないよう止める
        problems.append(f"feature_id（{plan.get('feature_id')}）が、依頼した {feature_id} と違います")
    findings = plan.get("decomposition_findings", [])
    if not isinstance(findings, list) or not all(isinstance(f, dict) for f in findings):   # 崩れた形を「gap なし」と読まない
        problems.append("decomposition_findings は、指摘（type・description を持つ項目）の一覧にしてください")
    return problems


def _import_problems(plan_path: Path, run_args: argparse.Namespace) -> tuple[list[str], str]:
    """import-plan を同じプロセスで呼び、拒否の理由の一覧（通れば空）と標準出力を返す。import-plan は、すべての検査（check-report と --check の分を含む）を
    台帳へ書く前に行うので、拒否されれば台帳は変わらない。計画役の出力は外部の入力なので、形の崩れによる例外も拒否に数える。"""
    args = argparse.Namespace(plan_file=str(plan_path), summary_only=True, reason_ref=run_args.reason_ref, acknowledge_gap=run_args.acknowledge_gap,
                              pattern=run_args.pattern, no_pattern=run_args.no_pattern)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cmd_import_plan(args)
    except (AttributeError, KeyError, TypeError) as e:
        return [f"計画の形が想定と違います（{type(e).__name__}: {e}）"], out.getvalue()
    if rc == 0:
        return [], out.getvalue()
    return [line.strip() for line in err.getvalue().splitlines() if line.strip()] or [f"import-plan が拒否しました（終了コード {rc}）"], out.getvalue()


def _print_summary(feature_id: str, plan: dict, import_output: str, paths: dict[str, Path]) -> None:
    if import_output.strip():
        print(import_output.rstrip())
    print(f"=== {feature_id}：計画を取り込みました ===")
    for label, key in _PLAN_CONTENT:
        ids = [str(e.get("id")) for e in plan.get(key) or []]
        print(f"{label} {len(ids)}件" + (f"：{', '.join(ids)}" if ids else ""))
    print("　".join(f"{label}: {path.relative_to(REPO_ROOT).as_posix()}" for label, path in paths.items()))


@dataclass(frozen=True)
class _PlanRun:
    """1回の run-plan の間、変わらない値。"""
    feature_id: str
    role_name: str
    role: PlanRole
    args: argparse.Namespace
    feature: dict
    docs: list[str]
    plan_path: Path
    invalid_path: Path

    @property
    def tasks(self) -> list[dict]:
        return _feature_scope(self.feature_id)[2]

    @property
    def rerun(self) -> str:
        """やり直しのコマンド。"""
        return f"ledger.py run-plan {self.feature_id} --role {self.role_name}" + (" --replace" if self.args.replace else "") + _choice_args(self.args)


def _set_aside(run: _PlanRun, headline: str, items: list, guidance: str) -> int:
    """取り込まずに止める：計画を .invalid.yaml へ移し、理由の項目と次の手順を出す。"""
    run.plan_path.replace(run.invalid_path)
    print(headline, file=sys.stderr)
    for item in items:
        print(f"  - {item}", file=sys.stderr)
    print(f"{guidance}（計画は {run.invalid_path.relative_to(REPO_ROOT).as_posix()}）", file=sys.stderr)
    return 1


def _build_prompt(feature_id: str, feature: dict, role: str, entry: dict, docs: list[str], decisions: list[dict],
                  args: argparse.Namespace) -> tuple[str | None, str | None]:
    """依頼文と、作れない理由。"""
    fix = _fix_sections(feature_id, feature, role, args)
    if role == "test":
        return _test_prompt(feature_id, feature, entry, decisions, docs, fix), None
    symbols, error = _symbols_for_prompt()
    if error:   # 一覧が無いまま動かすと、既存の処理を作り直す計画になる
        return None, f"公開要素の一覧を作れません（計画役を起動していません）: {error}"
    facts = _facts_or_unsurveyed(feature_id, entry, docs)
    if facts is None:
        return None, "既存のコードの事実を調べられませんでした（計画役を起動していません）。上の理由を確かめてください"
    return _dev_prompt(feature_id, entry, decisions, docs, symbols, _pending_gaps(feature_id), fix, facts), None


def _gap_guidance(feature_id: str, feature: dict, tasks: list[dict], args: argparse.Namespace) -> str:
    """gap で止めた後の次の手順（案内のとおりに打てば通るコマンド）。"""
    dev_args = _choice_args(args) if _is_past_planning(feature) else " --replace"
    test_args = " --replace" if _is_fix_plan(feature, tasks) else ""
    return (f"開発計画を直すなら `ledger.py run-plan {feature_id} --role dev{dev_args}`（gap は依頼文に自動で載ります）の後に "
            f"`ledger.py run-plan {feature_id} --role test{test_args}` を実行してください。設計の不足なら、先に上流を直してください")


def _facts_or_unsurveyed(feature_id: str, entry: dict, docs: list[str]) -> list[str] | None:
    """依頼文の「既存のコードの事実」の行。手を加える既存の要素が無ければ調べない。調べて失敗したら None（費用がかかる前に止める）。"""
    if not entry.get("extends"):
        return _UNSURVEYED
    return run_fact_finding(feature_id, facts_prompt(feature_id, entry, docs), "facts")


def _answer_questions(run: _PlanRun, questions: list, prompt: str) -> str | None:
    """既存のコードの事実の問いに調査役が答え、答えと前回の計画を足した依頼文を返す。調べられなければ計画を移して止め、None を返す。"""
    print(f"{run.role.agent} が既存のコードの事実の問いを返しました（{len(questions)}件）。調査役に答えさせ、計画役を動かし直します")
    answers = run_fact_finding(run.feature_id, questions_prompt(run.feature_id, [str(q) for q in questions], run.docs), "facts-questions")
    if answers is None:
        _set_aside(run, f"=== {run.feature_id}：事実の問いに答えられなかったため、取り込みません（台帳は変えていません） ===", questions,
                   f"問いを調べてから、`{run.rerun}` をやり直してください")
        return None
    previous = run.plan_path.read_text(encoding="utf-8")
    run.plan_path.replace(run.invalid_path)
    return "\n".join([prompt, "", "## 前回の問いへの答え（既存のコードの事実。調査役が調べた）", *answers, "",
                      "## 前回の計画", "答えを反映し、YAML 全体を出力し直してください。答えで決められない問いは open_questions に残してください。",
                      f"```yaml\n{previous}```"])


def _audit_failed(run: _PlanRun, exec_path: Path) -> bool:
    """計画役の会話記録の監査。通らなければ計画を移して止める。"""
    status, findings = _audit_readonly_transcript((load_yaml(exec_path) or {}).get("session_id"), run.role.agent)
    if status == "ok":
        return False
    _set_aside(run, f"エラー: {run.role.agent} の会話記録の監査で、{_audit_failure_label(status)}ため、取り込みません", findings, "会話記録を確かめてください")
    return True


def _content_problems(run: _PlanRun, plan: dict) -> list[str]:
    """問いも gap も無いのに、計画の中身が空でないか。修正の計画は、Task だけを足すことがある。"""
    has_content = any(plan.get(key) for _, key in _PLAN_CONTENT) if _is_fix_plan(run.feature, run.tasks) else plan.get(run.role.content_key)
    return [] if has_content else [f"{run.role.content_key} が空です。問い（open_questions）も分解漏れ（gap）も無いのに、計画の中身がありません"]


def _run_until_imported(run: _PlanRun, first_prompt: str) -> int:
    """計画役を動かし、取り込めるまで、事実の問いへの答え（PLAN_FACT_ROUNDS）と差し戻し（PLAN_RETRIES）の分だけ動かし直す。"""
    feature_id, role_name, agent = run.feature_id, run.role_name, run.role.agent
    reports_dir, pack_dir = REPO_ROOT / "runs" / "reports", REPO_ROOT / "runs" / "plan-pack" / feature_id
    for directory in (run.plan_path.parent, reports_dir, pack_dir):
        directory.mkdir(parents=True, exist_ok=True)
    run.plan_path.unlink(missing_ok=True)
    run.invalid_path.unlink(missing_ok=True)
    exec_path = reports_dir / f"plan-{feature_id}-{role_name}-exec.yaml"
    budget = load_rules().get("headless_execution", {}).get("planner_max_budget_usd")

    prompt, fact_rounds, retries, attempt = first_prompt, 0, 0, 0
    while True:
        attempt += 1
        pack_path = _attempt_prompt_path(pack_dir, role_name, attempt)
        pack_path.write_text(prompt, encoding="utf-8")
        attempt_exec_path = _retry_exec_record_path(exec_path, attempt)
        problems = _run_readonly_analysis_once(agent, feature_id, prompt, run.plan_path, attempt_exec_path, run.role.required_key, None,
                                               {"role": role_name, "attempt": attempt}, float(budget) if budget else None)
        if problems is None:   # 起動・実行の失敗は差し戻さない
            return 1
        previous = None
        if not problems:
            if _audit_failed(run, attempt_exec_path):
                return 1
            plan = load_yaml(run.plan_path) or {}
            questions = plan.get("open_questions") or []
            if questions:
                listed = questions if isinstance(questions, list) else [questions]
                if role_name == "dev" and fact_rounds < PLAN_FACT_ROUNDS and all(is_fact_question(q) for q in listed):   # 印の無い問いは設計の不足として扱い、回さない
                    fact_rounds += 1
                    answered = _answer_questions(run, listed, prompt)
                    if answered is None:
                        return 1
                    prompt = answered
                    continue
                return _set_aside(run, f"=== {feature_id}：{agent} が問いを返したため、取り込みません（台帳は変えていません） ===", listed,
                                  f"問いを調べて決定を登録するか設計を直してから、`{run.rerun}` をやり直してください")
            problems = _form_problems(plan, feature_id)
            if not problems and (gaps := _gaps(plan)):
                return _set_aside(run, f"=== {feature_id}：{agent} が分解漏れ（gap）を返したため、取り込みません（{len(gaps)}件。台帳は変えていません） ===",
                                  [g.get("description") for g in gaps], _gap_guidance(feature_id, run.feature, run.tasks, run.args))
            problems = problems or _content_problems(run, plan)
            import_output = ""
            if not problems:
                problems, import_output = _import_problems(run.plan_path, run.args)
            if not problems:
                run.invalid_path.unlink(missing_ok=True)
                _print_summary(feature_id, plan, import_output, {"計画": run.plan_path, "依頼文": pack_path, "実行記録": attempt_exec_path})
                return 0
            previous = run.plan_path.read_text(encoding="utf-8")
            run.plan_path.replace(run.invalid_path)
        print(f"=== {feature_id}：計画を取り込めません（{attempt}回目。台帳は変えていません） ===", file=sys.stderr)
        for problem_line in problems:
            print(f"  - {problem_line}", file=sys.stderr)
        if retries >= PLAN_RETRIES:
            print(f"差し戻しの後も取り込めませんでした（残した計画：{run.invalid_path.relative_to(REPO_ROOT).as_posix()}）。理由を確かめて、計画を直すか、設計を直してください", file=sys.stderr)
            return 1
        retries += 1
        print("理由を添えて、1回だけ差し戻します", file=sys.stderr)
        prompt = _retry_with_plan(prompt, problems, previous)


def cmd_run_plan(args: argparse.Namespace) -> int:
    """計画役をヘッドレスで動かし、計画を監査・検査して、通れば取り込む。計画の承認（plan-gate）は人のまま。
    runs/plans/<FUNC>-<role>.yaml は、取り込めた計画だけが残る（止めた計画は .invalid.yaml。後段が読まないため）。"""
    feature_id, role_name = args.feature_id, args.role
    feature = load_entity("feature", feature_id)
    reason = _stop_reason(feature_id, feature, role_name, args)
    if reason:
        return _refuse_plan(reason)
    assert feature is not None   # _stop_reason が None の Feature を止めている
    entry = _catalog_entry(_load_catalog(), feature_id)
    if entry is None:
        return _refuse_plan(f"{feature_id} は機能一覧にありません。計画役に渡す設計要素を決められません")
    docs = _planning_docs()
    if not docs:
        return _refuse_plan(f"計画役が読む文書がありません（{'、'.join(_PLAN_DOC_GLOBS)}）")
    try:
        decisions = _later_decisions(feature, entry)
    except DecisionsUnavailable as e:
        return _refuse_plan(str(e))
    prompt, problem = _build_prompt(feature_id, feature, role_name, entry, docs, decisions, args)
    if prompt is None:
        return _refuse_plan(str(problem))
    plan_path, invalid_path = _plan_paths(feature_id, role_name)
    return _run_until_imported(_PlanRun(feature_id, role_name, PLAN_ROLES[role_name], args, feature, docs, plan_path, invalid_path), prompt)
