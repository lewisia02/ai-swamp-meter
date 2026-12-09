"""1つのTask（Dev Task・Test Task）を、dev-worker・tester としてヘッドレス実行する（run）。依頼文（文脈の束）の組み立てを含む。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from ledgerlib.agents import run_end
from ledgerlib.agents.common import _run_claude_headless, _turn_limit_note
from ledgerlib.checks.environment import _environment_gate
from ledgerlib.checks.hide import BlindWorkerError, _hide_tests, _unhide_tests
from ledgerlib.checks.report_shape import report_shape_problems
from ledgerlib.domain.decisions_link import _decision_ref_ids, _describe_decision, _fu_decision_refs, _referenced_decisions, _test_case_decision_refs
from ledgerlib.domain.feature import (
    _agent_for_task, _blind_worker, _counted_attempts, _is_retrofit, _next_attempt, _paired_dev_tasks, _reopen_impl_present, _set_task_status,
)
from ledgerlib.domain.review import TEST_CODE_REVIEW_POINT
from ledgerlib.domain.run_marker import _alive_pids, _clear_run_marker, _run_marker, _set_run_marker
from ledgerlib.gitops import _git_checked, _is_ancestor, _run_branch_problem, executor_fields
from ledgerlib.paths import ENTITY_DIRS, REPO_ROOT, RUN_WORK_DIR, RUN_WORK_DIR_ENV, SCHEMA_DIR, SCHEMA_FILES
from ledgerlib.scope import _load_project_scope, _resolve_component
from ledgerlib.store import _all_entities, entity_path, load_entity, load_rules, load_yaml, now_iso, save_yaml
from ledgerlib.vocab import AGENT_FOR_TASK_PREFIX, INTEGRATION_TESTER, TEST_AGENTS, TEST_CASE_ID_RE

#  台帳が書く、前回の validate の検査の結果（vocab の _LEDGER_OWNED_TASK_FIELDS のうち、検査の結果のもの）
_PAST_CHECK_FIELDS = ("contract_check", "test_side_check")
#  yaml.dumpは空白の位置で長い行を折り返すので、空白を入れない
_PAST_CHECK_NOTE = ("前回の検査の結果（checked_atの時点）。その後に仕組み・計画が変わっていれば、今は成り立たないことがある。"
                    "照合は、今回のvalidateが改めて行う")


def _test_code_findings_to_fix(task: dict) -> list[str]:
    """テストコードの敵対レビュー（段5a）の指摘のうち、このTest Taskのテストコードを直すと仕分けた、未解決のもの。
    再実行のtesterの依頼文に入れる行を返す（無ければ空）。採らない指摘・解消済みの指摘は渡さない。"""
    found = sorted((rf for rf in _all_entities("review_finding")
                    if rf.get("review_point") == TEST_CODE_REVIEW_POINT and rf.get("task_id") == task.get("id")
                    and rf.get("status") == "open" and (rf.get("triage") or {}).get("action") == "fix_test_code"),
                   key=lambda rf: rf.get("id", ""))
    if not found:
        return []
    lines = ["## テストコードの敵対レビューの指摘（直す）",
             "前回のテストコードを、別の目が攻撃して見つけた弱点です。次の指摘をすべて直し、直したら失敗確認からやり直してください。"
             "反例の実装でテストが通ってしまわないように、断言・前提・手順を強めます（承認したTest Caseの範囲で）。"]
    for rf in found:
        lines.append(f"- {rf['id']}（{rf.get('type')}・{rf.get('severity')}）：{rf.get('description')}")
        if rf.get("counterexample"):
            lines.append(f"  - 通ってしまう誤った実装・入力：{rf['counterexample']}")
        for ref in rf.get("test_refs") or []:
            lines.append(f"  - 場所：{ref.get('file')}:{ref.get('line')}")
        if rf.get("suggested_fix"):
            lines.append(f"  - 直す方向：{rf['suggested_fix']}")
        reason = (rf.get("triage") or {}).get("reason")
        if reason:
            lines.append(f"  - 仕分けの理由：{reason}")
    return lines + [""]


def _reopen_notes(task: dict) -> list[str]:
    """開き直したTest Task（reopen-test-task）の再実行のtesterの依頼文に入れる行（開き直していなければ空）。直す理由になったTest Caseの
    失敗の記録と、対のDev Taskのテスト側の静的検査の結果を渡し、確認内容・期待結果を変えないことを禁止事項にする。"""
    history = task.get("reopen_history") or []
    if not history:
        return []
    lines = ["## テストの直し（開き直し）",
             "完了済みのTest Taskを、テストコードだけの不備を直すために開き直しました（計画は取り直していません）。"
             "次の不備を、テストコードだけの変更で直してください。**Test Caseの確認内容・期待結果を変えない**こと。"
             "テストコードだけでは直せない（期待結果・契約・設計を変える必要がある）ときは、変更せず、problemsに報告して止まってください。"]
    for ref in history[-1].get("reason_refs") or []:
        failure = (load_entity("test_case", ref) or {}).get("failure") or {}
        lines.append(f"- {ref}：{failure.get('class') or '失敗の記録なし'}" + (f"（{failure['note']}）" if failure.get("note") else ""))
    for dev in _paired_dev_tasks(task["id"]):
        side = dev.get("test_side_check") or {}
        if side.get("status") == "ng":
            lines.append(f"- 対のDev Task {dev['id']} のテスト側の静的検査（NG）：")
            lines += [f"  - {d}" for d in side.get("detail") or []]
    return lines + [""]


def _shared_test_setup_notes(task: dict, agent: str) -> list[str]:
    """tester・integration-tester の依頼文に入れる、テストの共通の準備の置き場（無ければ空）。
    置き場は project_scope.yaml の test_runner.components.<component>.shared_test_setup（{path, for, use}）が持つ。
    tester は開発ルールを読まないため、取り決め（使う・定義し直さない）は、ここからしか届かない。
    for は commands のキー名（unit_test・integration_test）。integration-tester は integration_test、tester は unit_test の項目だけを渡す
    （結合テストに単体テスト用の準備を渡さない）。for の無い項目は、どちらにも渡す。形の違う項目は載せない（check-env が報告する）。"""
    kind = "integration_test" if agent == INTEGRATION_TESTER else "unit_test"
    _name, resolved, _error = _resolve_component(task)
    component = resolved or {}
    entries = component.get("shared_test_setup")
    if not isinstance(entries, list):
        return []
    found = [e for e in entries
             if isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"].strip()
             and (e.get("for") is None or (isinstance(e.get("for"), list) and kind in e["for"]))]
    if not found:
        return []
    lines = ["## テストの共通の準備（使う。同じものをテストファイルの中で定義し直さない）",
             f"コンポーネントの作業ディレクトリ（{component.get('cwd') or '.'}）からの相対パス。"
             "既存のテストファイルが自前で定義していても、写さずにこちらを使ってください。"
             "必要な準備がここに無いときは、テストファイルの中に書き写さず、problemsに報告してください（共通の置き場に足すTaskを立てます）。"]
    for e in found:
        lines.append(f"- `{e['path']}`" + (f"：{e['use']}" if isinstance(e.get("use"), str) and e["use"].strip() else ""))
    return lines + [""]


def _retry_failures(task: dict) -> list[tuple[str, dict]]:
    """再実行のWorkerへ渡す、前回の失敗（Checklist項目ID、失敗の記録）。実装のずれ（product_defect）で、設計の記述か観察された振る舞いが
    記録されているものだけ。Test Caseは、テストを外している間は読めないため、外す前に集める。"""
    found = []
    for item in task.get("checklist") or []:
        for ref in item.get("verified_by") or []:
            failure = ((load_entity("test_case", ref) if TEST_CASE_ID_RE.match(ref or "") else None) or {}).get("failure") or {}
            if failure.get("class") == "product_defect" and (failure.get("design") or failure.get("observed")):
                found.append((item.get("id"), failure))
    return found


def _report_shape(task_id: str, example_status: str, examples: list[str]) -> list[str]:
    """完了報告の形（最上位のキーと例）。Worker・tester の依頼文が同じ定義を使う。"""
    return [
        "## 完了報告の形（固定。書き方を取り違えると検証が止まる）",
        f"`runs/reports/{task_id}.yaml`に、次のキーだけで書く。**これ以外のキー（`summary`・`checklist`・`id`など）は書かない。**",
        "```yaml",
        f"task_id: {task_id}",
        "status: completed          # completed | failed | blocked",
        "checklist_results:",
        "  - checklist_id: <Checklistの項目ID>",
        f"    status: {example_status}{' ' * max(1, 15 - len(example_status))}# 下の語彙から選ぶ",
        "    evidence:",
        *[f"      - {e}" for e in examples],
        "    note: <補足。省略可>",
        "problems: []               # 止まる事情があれば {type, description}",
        "findings: []               # {type: reuse|risk|improvement|deviation, description}",
        "```",
    ]


def _evidence_types_line(exclude: tuple[str, ...] = ()) -> str:
    """`evidence.type` の語彙の1行。語彙は報告の Schema（report.schema.json）から読む（依頼文に写しを持たない）。"""
    schema = json.loads((SCHEMA_DIR / SCHEMA_FILES["report"]).read_text(encoding="utf-8"))
    types = schema["properties"]["checklist_results"]["items"]["properties"]["evidence"]["items"]["properties"]["type"]["enum"]
    return f"- `evidence.type`の語彙：{'・'.join(f'`{t}`' for t in types if t not in exclude)}。"


def _build_context_pack(task: dict, fus: list[dict], agent: str, test_cases: list[dict],
                        retry_failures: list[tuple[str, dict]] | None = None, brief: str | None = None) -> str:
    task_kind = "Test Task" if agent in TEST_AGENTS else "Dev Task"
    lines = [
        f"あなたは{agent}です。次の{task_kind}を、対応するSkillの手順に従って実装してください。",
        "",
    ]
    if agent in TEST_AGENTS and _is_retrofit(task):
        lines += [
            "## 進め方：後付け（test_mode: retrofit）",
            "対象の実装は既に存在します。Test Caseの確認内容・期待結果（要件・設計から書かれたもの）どおりのテストを書き、"
            "既存の実装に対して通ることを確認してください。既存のテストがTest Caseと同じことを確かめている場合は、"
            "新しく書かずに、そのテスト名にTest Case IDを含めて結びつけてください。テストが通らない場合は、"
            "実装に合わせてテストを直さず、problemsに報告してください（実装の誤りの可能性があります）。",
            "",
        ]
        lines += _shared_test_setup_notes(task, agent)
    elif agent in TEST_AGENTS:
        if _reopen_impl_present(task):
            lines += [
                "## 進め方：テストの直し（test_mode: test_first。実装は既に入っています）",
                "対象の実装は既に入っています。テストを直した後は、既存の実装に対して通ることを確認してください（失敗確認は、開き直す前に済んでいます）。",
            ]
        else:
            lines += [
                "## 進め方：テスト先行（test_mode: test_first）",
                "対象の実装はまだありません。テストは、収集はでき、実行すると失敗する書き方にしてください。",
            ]
        lines += [
            "完了報告のChecklist項目の`status`は、`satisfied`・`not_satisfied`・`not_applicable`のどれか。**`verified_by: [gate]`の項目（敵対レビュー等）は、"
            "このTask自身では確かめないので`status: not_applicable`とする**（`not_verified`など、この語彙に無い値を書かない）。",
            "",
            *_report_shape(task["id"], "satisfied", ["{type: git_diff, path: <テストファイル>}"]),
            _evidence_types_line(),
            "",
        ]
        lines += _reopen_notes(task)
        lines += _shared_test_setup_notes(task, agent)
        # テストコードの敵対レビューで不合格になった後の再実行：直す指摘（未解決で、テストコードを直すと仕分けたもの）を渡す
        lines += _test_code_findings_to_fix(task)
    elif _blind_worker(task):
        lines += [
            "## 進め方：版3（テストを見ない・実行しない）",
            "- **テストは実行しない。** テストは、`ledger.py validate`だけが実行し、実装した結果として通るかを確かめる。自分で行う確認は、lint・型検査だけ"
            "（Taskの`allowed_scope`のファイルが対象。対のテストファイルは対象に含めない）。",
            "- 設計の記述（処理詳細設計・DB詳細設計・決定）と、実装計画（Checklistの文面）を満たすように実装する。",
            "- テストで確かめる項目（`verified_by`がUT-*）は、完了報告で、`status: implemented`（設計どおりに実装した）とし、"
            "**根拠（`code_symbol`・`git_diff`）を必ず付ける。** `satisfied`（テストが通った）とは書かない。",
            "",
            *_report_shape(task["id"], "implemented", ["{type: code_symbol, path: <ファイル>, symbol: <関数・クラス名>}",
                                                       "{type: git_diff, path: <ファイル>}"]),
            "- `status`の語彙（Checklist項目）：`implemented`（`verified_by`がUT-*の項目。根拠必須）、`satisfied`（`verified_by`がreviewの項目。"
            "設計・Checklistの文面と照らして満たした。**`implemented`・`satisfied`には、`evidence`を必ず付ける**（`note`だけでは、証拠不十分で不合格になる）。"
            "reviewの項目は、満たしたことを示す`code_symbol`・`git_diff`を`evidence`に書く）、`not_satisfied`、`not_applicable`（`verified_by`がgateの項目など、このTaskでは確かめられないもの）。",
            _evidence_types_line(exclude=("test_case_result",)),     # テストを見ない Worker は、テストの結果を根拠にしない
            "",
        ]
    blind_pack = agent not in TEST_AGENTS and _blind_worker(task)
    # テストを見ないWorkerには、Taskの台帳から、対のテストファイルのパス（protected_paths）を外し、契約は別の節に出す
    shown_task = {k: v for k, v in task.items() if k not in ("protected_paths", "interface_contract")} if blind_pack else dict(task)
    # 台帳が持つ検査の結果は、前回の validate のもの。原因が直った後の古い ng を今の事実と読んで止まらないよう、そう添える
    # （中身は、正当な ng の直しに要るので消さない）
    for field in _PAST_CHECK_FIELDS:
        if isinstance(shown_task.get(field), dict):
            shown_task[field] = {**shown_task[field], "note": _PAST_CHECK_NOTE}
    lines += [
        f"## {task_kind}",
        yaml.dump(shown_task, allow_unicode=True, sort_keys=False),
    ]
    if blind_pack and task.get("interface_contract"):
        lines += ["## 接点の契約（テストと実装が出会う点。実装は、ここに書かれた置き場所・名前・形で作る）",
                  yaml.dump(task["interface_contract"], allow_unicode=True, sort_keys=False)]
    if blind_pack:
        # 再実行のとき：前回の失敗が「実装のずれ」と仕分けられ、設計の記述と観察された振る舞いが記録されていれば、それだけを渡す
        # （テストの断言・期待値・テストコードは渡さない。Test CaseのIDも出さない）
        deviations = retry_failures if retry_failures is not None else _retry_failures(task)
        if deviations:
            lines.append("## 前回の失敗（設計との食い違い。これを直して、設計どおりにする）")
            for checklist_id, failure in deviations:
                lines.append(f"- Checklist項目 {checklist_id}")
                if failure.get("design"):
                    lines.append(f"  - 破られている設計の記述：{failure['design']}")
                if failure.get("observed"):
                    lines.append(f"  - 観察された振る舞い：{failure['observed']}")
            lines.append("")
    if fus:
        lines.append("## 対応するFunctional Unit")
        for fu in fus:
            lines.append(yaml.dump(fu, allow_unicode=True, sort_keys=False))
    if test_cases and not blind_pack:      # テストを見ないWorkerには、Test Case（確認内容・期待結果）を渡さない（決定の本文は、下で渡す）
        lines.append("## 対応するTest Case（Coverage Matrix）")
        for tc in test_cases:
            lines.append(yaml.dump(tc, allow_unicode=True, sort_keys=False))
    # FU・Test Caseが参照する決定は、IDだけでは中身が分からず「設計に規定が無い」と読まれうるため、本文を渡す
    ref_ids = _decision_ref_ids({r for fu in fus for r in _fu_decision_refs(fu)}
                                | {r for tc in test_cases for r in _test_case_decision_refs(tc)})
    referenced, note = _referenced_decisions(ref_ids)
    if referenced or note:
        lines += ["## 参照されている決定（未決事項・意思決定管理表。設計書と同じく正として扱う）", ""]
        lines += [f"- {_describe_decision(d)}" for d in sorted(referenced, key=lambda d: d["id"])]
        lines += [note] if note else []
        lines.append("")
    if brief:
        lines += [
            "## メインセッションからの補足（`ledger.py run --brief`。画面の下見など）",
            "手順・目印・データの前提の参考。Test Caseの確認内容・期待結果、設計と食い違うときは、それらが正で、"
            "食い違いを`problems`に報告する。補足の文言・値を、期待値として写さない。",
            "",
            brief.rstrip(),
            "",
        ]
    lines += [
        "## 出力先",
        f"完了報告は runs/reports/{task['id']}.yaml に書き出してください。",
        "allowed_scope外のファイルは変更しないでください（Write・Editも、Bashのリダイレクト・sed -i・cp・スクリプトの書き込みも、Hookが拒否します）。",
        "",
        "## コミット（重要）",
        "実装が完了したら、変更したファイルを必ずgit commitしてください（Bashツールでgit add・git commitを実行する）。",
        "git add は、変更したファイルを名指しで載せてください（git add -A・git add . は使わない）。ledger/ のファイル"
        "（ledger.py が書く実行記録・Task の状態）は載せないでください。載せると、変更範囲の検査で不合格になります。",
        f"コミットメッセージの件名の先頭に「{task['id']}: 」を付けてください（開発ルールのGit運用）。",
        "コミットしていない変更（ledger/ を除く。追跡外のファイルも）が残っていると、ledger.py validate は不合格にします。"
        "完了報告を書く前に、必ずコミットを済ませてください。一時ファイルは、一時の置き場所（$TEMP 等）に置いてください。",
    ]
    return "\n".join(lines)


def _new_commits(since: str | None) -> str | None:
    """since（この実行の前の枝の先頭）より後のコミット（`git log --oneline` の出力。無ければ空文字）。
    起点が無い・git で読めないときは None（コミットの有無が分からない。「無かった」と読んで cancelled にしないため）。"""
    if not since:
        return None
    r = subprocess.run(["git", "log", "--oneline", f"{since}..HEAD"],
                       cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace")
    return r.stdout.strip() if r.returncode == 0 else None


def _read_brief(path_arg: str | None, task: dict, agent: str) -> tuple[bool, dict | None]:
    """`run --brief` のファイルを読む。(続けてよいか, {text, path, sha256} または None)。
    読めない・空のファイルと、テストを見ないWorkerのTask（補足にテストの中身が混ざると、見ない仕組みが崩れる）は止める。"""
    if not path_arg:
        return True, None
    if agent not in TEST_AGENTS and _blind_worker(task):
        print(f"エラー: {task['id']} はテストを見ないWorkerのTaskのため、--brief は使えません（何も記録していません）", file=sys.stderr)
        return False, None
    path = Path(path_arg)
    path = path if path.is_absolute() else (Path.cwd() / path)
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"エラー: --brief のファイルを読めません（{path_arg}：{type(exc).__name__}）。何も記録していません", file=sys.stderr)
        return False, None
    if not text.strip():
        print(f"エラー: --brief のファイルが空です（{path_arg}）。何も記録していません", file=sys.stderr)
        return False, None
    try:
        shown = path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        shown = str(path.resolve())
    return True, {"text": text, "path": shown, "sha256": hashlib.sha256(data).hexdigest()}


def cmd_run(args: argparse.Namespace) -> int:
    task_id = args.task_id

    # project_scope.yaml が無いと、testerの製品コード書込み禁止・auditorの実装コード読取禁止
    # （project_scope.product_code_paths参照）が警告だけで機能しなくなる。
    # 他のコマンドと違い、runは新しい実行を1つ始める操作であり、ここで止めても既存の作業は壊れない。
    if not (REPO_ROOT / "project_scope.yaml").exists():
        print(
            "エラー: project_scope.yaml がありません。tools/project_scope.template.yaml をコピーし、"
            "案件の値（product_code_paths・test_runner）を埋めてから実行してください。",
            file=sys.stderr,
        )
        return 1

    task = load_entity("task", task_id)
    if task is None:
        print(f"エラー: Task {task_id} がLedgerに存在しません", file=sys.stderr)
        return 1

    if task.get("status") not in ("ready", "failed"):
        print(f"エラー: Task {task_id} はstatus={task.get('status')}のため実行できません（ready・failedのみ実行可）", file=sys.stderr)
        return 1

    feature = load_entity("feature", task.get("feature_id", "")) or {}
    if feature.get("status") != "executing":
        print(f"エラー: Feature {task.get('feature_id')} はstatus={feature.get('status')}です。"
              "単体テスト仕様書・実装チェックリストがplan-gateで承認され、executingになってから実行してください", file=sys.stderr)
        return 1

    problem = _run_branch_problem(str((_load_project_scope() or {}).get("integration_branch") or "") or None)
    if problem:
        print(f"エラー: Task {task_id} の run を始められません（何も記録していません）。{problem}", file=sys.stderr)
        return 1

    agent = _agent_for_task(task_id)
    if agent is None:
        print(f"エラー: Task ID {task_id} からAgentを決定できません（対応prefix: {list(AGENT_FOR_TASK_PREFIX)}）", file=sys.stderr)
        return 1
    if not (REPO_ROOT / ".claude" / "agents" / f"{agent}.md").exists():
        print(f"エラー: {task_id} は {agent} で実行しますが、定義（.claude/agents/{agent}.md）がありません。"
              "別のエージェントで代わりに動かすと前提が違う（例：testerはテスト先行が前提）ため、実行しません", file=sys.stderr)
        return 1

    ok, brief = _read_brief(getattr(args, "brief", None), task, agent)
    if not ok:
        return 1

    fus = [load_entity("functional_unit", fid) for fid in task.get("functional_units", [])]
    fus = [fu for fu in fus if fu is not None]

    fu_ids = {fu["id"] for fu in fus}
    all_test_cases = [load_yaml(p) for p in ENTITY_DIRS["test_case"].glob("*.yaml")]
    test_cases = [tc for tc in all_test_cases if tc and tc.get("functional_unit_id") in fu_ids]

    # --- 実行前チェック：作業ツリーがクリーンであること ---
    # 未コミットの変更が残っていると、後のvalidateのgit diff（base_revision..HEAD）が
    # 無関係な変更まで巻き込む可能性がある。
    status = _git_checked("status", "--porcelain").strip()      # 読めなければ止める（空を「クリーン」と読まない）
    if status:
        print("エラー: 作業ツリーに未コミットの変更があります。先にコミットしてください。", file=sys.stderr)
        print(status, file=sys.stderr)
        return 1

    attempt = _next_attempt(task_id)

    # 実行回数の上限。超えたら実行せず、人の判断を求めて止まる。
    # （cancelled＝実装作業に着手できないまま打ち切られた回は算入しない。_counted_attempts参照）
    max_attempts = load_rules().get("headless_execution", {}).get("max_attempts")
    counted = _counted_attempts(task_id)
    if max_attempts and counted >= max_attempts:
        print(
            f"エラー: Task {task_id} は既に{counted}回実行されており、"
            f"上限（max_attempts={max_attempts}、ledger_rules.yaml）に達しています。"
            "人による判断が必要です（escalation_triggers参照）。", file=sys.stderr,
        )
        return 1

    # 実行前チェック：検査の環境が動くこと（起動できない検査は「不合格」になり、Workerの誤りと区別できず、試行を1回使う）
    if not _environment_gate("run"):
        return 1

    execution_id = f"EXEC-{task_id}-{attempt:02d}"

    # 別の run が動いている・止まったまま残っているときは、始めない（目印は1つ。上書きすると、止まった実行を見つけられなくなる）
    marker = _run_marker()
    if marker:
        alive = _alive_pids(marker)
        if alive:
            print(f"エラー: 別の run（{marker['execution_id']}）が実行中です（pid {', '.join(map(str, alive))}）。"
                  "終わってから実行してください", file=sys.stderr)
        else:
            print(f"エラー: 途中で止まった run（{marker['execution_id']}）が残っています。"
                  "`python tools/ledger.py recover <Task ID>` で戻してから実行してください", file=sys.stderr)
        return 1

    # 実装前のコミットと、実行を始めたブランチ（主ブランチ）。validateが、Taskのブランチとの分岐点を差分検査の基準にする。
    # 読めなければ、ブランチを切り替える前に止める（空を記録すると、validate の差分の基準が取れない）
    base_revision = _git_checked("rev-parse", "--short", "HEAD").strip() or None
    base_branch = _git_checked("rev-parse", "--abbrev-ref", "HEAD").strip() or None

    # --- Task専用ブランチを作成・切替（ブランチはTask単位。開発ルールのGit運用） ---
    branch = f"feature/{task_id}"
    branch_exists = subprocess.run(
        ["git", "rev-parse", "--verify", branch],
        cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
    ).returncode == 0
    # 既存のブランチ（失敗したTaskの再実行）が主ブランチより古いと、Workerが古い土台
    # （依存Taskやテストの修正が入る前）に対して実装する。載せ直してから実行させる。
    if branch_exists and base_revision and not _is_ancestor(base_revision, branch):
        print(
            f"エラー: 既存のブランチ {branch} が、実行を始めたブランチ（{base_branch}）の先頭 {base_revision} を含んでいません。"
            f"先に `git checkout {branch}` → `git rebase {base_branch}` で載せ直してから、もう一度実行してください。",
            file=sys.stderr,
        )
        return 1
    checkout_cmd = ["git", "checkout", branch] if branch_exists else ["git", "checkout", "-b", branch]
    checkout = subprocess.run(
        checkout_cmd, cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
    )
    if checkout.returncode != 0:
        print(f"エラー: ブランチ{branch}への切替に失敗しました: {checkout.stderr.strip()}", file=sys.stderr)
        return 1
    # この実行の前の枝の先頭。Worker の新しいコミットの有無は、ここから数える（base_revision から数えると、
    # 枝に残った前回の試行のコミットまで数え、API エラーの打ち切りを「コミットがある」と取り違える）
    start_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True,
                                encoding="utf-8", errors="replace").stdout.strip() or None
    print(f"ブランチ {branch} で実行します（base: {base_revision}）")

    # 実行中の目印（running にする前に書き、状態を書き戻した後に消す）。書けなければ、止まっても見つけられないため、始めない
    if not _set_run_marker(execution_id, os.getpid()):
        print("エラー: gitの設定に、実行中の目印を書けませんでした。Workerを起動しません", file=sys.stderr)
        if base_branch:
            subprocess.run(["git", "checkout", base_branch], cwd=REPO_ROOT, capture_output=True)
        return 1

    # テストを見ないWorker（版3のFeatureのDev Task）には、実行中だけ、主の作業ツリーからテストを外す。外せないときは、Workerを起動しない
    blind = agent not in TEST_AGENTS and _blind_worker(task)
    retry_failures = _retry_failures(task) if blind else None      # Test Caseの台帳は、テストを外すと読めなくなる
    if blind:
        try:
            _hide_tests(task_id)
        except BlindWorkerError as exc:
            print(f"エラー: テストを外せないため、Workerを起動しません: {exc}", file=sys.stderr)
            _clear_run_marker()
            if base_branch:
                subprocess.run(["git", "checkout", base_branch], cwd=REPO_ROOT, capture_output=True)
            return 1
        print("  テストの置き場所を、実行中だけ外しました（Workerの実行が終わると戻します）")

    execution = {
        "execution_id": execution_id,
        "task_id": task_id,
        "attempt": attempt,
        "base_revision": base_revision,
        "base_branch": base_branch,
        "plan_version": None,
        "status": "running",
        "execution_mode": task.get("execution_mode", "headless"),
        "started_at": now_iso(),
        "runner_pid": os.getpid(),
        **executor_fields(),
    }
    if brief:
        execution["brief"] = {"path": brief["path"], "sha256": brief["sha256"]}
    # running にした後は、どこで止まっても（Ctrl+C・ledger.py の例外）running のまま残さず、その場で書き戻す
    try:
        return _start_and_record(task, execution, agent, fus, test_cases, retry_failures, blind,
                                 brief["text"] if brief else None, start_head)
    except BaseException as exc:
        _write_back_interrupted(task, execution, exc)
        raise
    finally:
        # 目印は、状態を書き戻せたときだけ消す（書き戻せずに running のまま残ったら、目印で見つけられるように残す）
        if execution.get("status") != "running":
            _clear_run_marker()
        if blind:        # 成功・失敗・中断のどれでも、外したテストを戻す（戻せなければ、例外で人に知らせる）
            _unhide_tests()
            print("  外したテストの置き場所を戻しました")


def _write_back_interrupted(task: dict, execution: dict, exc: BaseException) -> None:
    """run が途中で止まったとき（Ctrl+C・ledger.py の例外）、実行記録を failed・試行に数えない にし、Taskを ready に戻す。
    Workerの誤りではないため、試行を使わない。作業ツリー（ブランチ・Workerの変更）には触らず、確かめ方を知らせる。
    書き戻せなくても、元の例外を隠さない。"""
    reason = "中断（Ctrl+C）" if isinstance(exc, KeyboardInterrupt) else f"ledger.py の例外（{type(exc).__name__}）"
    try:
        if execution.get("status") == "running":
            execution.update({"status": "failed", "finished_at": now_iso(),
                              "excluded_from_attempts": True, "excluded_reason": reason})
            save_yaml(entity_path("execution", execution["execution_id"]), execution)
        if task.get("status") == "running":
            _set_task_status(task, "ready")
        print(f"\n=== {execution['execution_id']}: {reason}で止まりました。実行記録は failed（試行に数えない）、"
              f"Task {task['id']} は ready に戻しました ===", file=sys.stderr)
        print(f"  いまいるブランチは feature/{task['id']} です。Workerの変更が残っていないかを `git status` で確かめ、"
              "捨てるか使うかを決めてから、もう一度実行してください", file=sys.stderr)
    except Exception as write_error:          # noqa: BLE001  元の例外を優先して伝える
        print(f"エラー: 止まった実行の書き戻しに失敗しました（{write_error}）。Task・実行記録が running のまま"
              "残っている可能性があります", file=sys.stderr)


def _start_and_record(task: dict, execution: dict, agent: str, fus: list[dict], test_cases: list[dict],
                      retry_failures: list[tuple[str, dict]] | None, blind: bool, brief: str | None = None,
                      start_head: str | None = None) -> int:
    """実行記録とTaskを running にし、Workerを起動して、結果を記録する。start_head は、この実行の前の枝の先頭。"""
    task_id, execution_id = task["id"], execution["execution_id"]
    base_revision = execution["base_revision"]
    save_yaml(entity_path("execution", execution_id), execution)

    _set_task_status(task, "running")

    prompt = _build_context_pack(task, fus, agent, test_cases, retry_failures, brief)

    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"{task_id}.yaml"
    if report_path.exists():
        report_path.unlink()  # 前回の報告を残さない（今回の実行結果だけを見る）

    # 実行ごとの置き場所（感度確認の一時ファイルなど）。Hook は、テストを書く役に、この下だけ Write を許す。消さない（証拠）
    work_dir = RUN_WORK_DIR / execution_id
    work_dir.mkdir(parents=True, exist_ok=True)
    extra_env = {"LEDGER_TASK_ID": task_id, "LEDGER_EXEC_ID": execution_id, RUN_WORK_DIR_ENV: str(work_dir)}
    if blind:
        extra_env["LEDGER_BLIND_WORKER"] = "1"      # Hook（enforce_scope.py）が、テストの読み取り・実行を拒否する印

    def record_worker_pid(pid: int) -> None:
        # ledger.py が止まっても claude が動いていれば、Worker はまだ書いている。止まったかは両方のpidで見分ける
        if pid > 0:
            execution["worker_pid"] = pid
            save_yaml(entity_path("execution", execution_id), execution)
        _set_run_marker(execution_id, os.getpid(), pid)

    print(f"=== {execution_id} を開始します（headless: claude -p --agent {agent}） ===")
    result = _run_claude_headless(agent, prompt, extra_env, on_start=record_worker_pid)
    if result is None:      # claude コマンドが無い
        execution["status"] = "failed"
        execution["finished_at"] = now_iso()
        save_yaml(entity_path("execution", execution_id), execution)
        _set_task_status(task, "failed")
        run_end.notify_run_end("task", execution)
        return 1

    execution["finished_at"] = now_iso()

    result_json = result.result_json
    if result_json:
        fields = result.record_fields()
        for key in ("usage", "model_usage", "total_cost_usd"):
            execution[key] = fields[key]
        for key in ("num_turns", "terminal_reason"):
            if fields[key] is not None:
                execution[key] = fields[key]
        if fields["session_id"]:
            execution["transcript_ref"] = f"(session_id={fields['session_id']})"
    is_error = result.is_error

    if is_error or not report_path.exists():
        # base_revision以降に新しいコミットがあれば、Workerは完了報告の生成前後で止まっただけで
        # 実装自体はコミット済みの可能性がある。「実装が無い」と決めつけて次のTaskを進めたり、
        # 再実行で上書きしたりする前に、まずこの有無を確認する。
        since = start_head or base_revision      # この実行の新しいコミットを数える起点
        new_commits = _new_commits(since)

        # この実行のコミットが1件も無いまま、Agentが実質何もできずにAPIエラー（プロキシ等の接続エラー含む）
        # で打ち切られた場合は、Workerが実際に試みた回とみなさずcancelled扱いにする
        # task["status"]もreadyへ戻し、max_attemptsの算入からも除外する。
        # 起点が取得できていない・gitで読めなかった場合はコミット有無を確認できていないため、
        # 「無かった」とはみなさずcancelled判定の対象にしない（安全側＝failed扱いに倒す）。
        is_infra_error = (
            new_commits == ""
            and result_json.get("terminal_reason") == "api_error"
        )
        if is_infra_error:
            execution["status"] = "cancelled"
            save_yaml(entity_path("execution", execution_id), execution)
            _set_task_status(task, "ready")
            run_end.notify_run_end("task", execution)
            raw_path = reports_dir / f"{execution_id}-raw.json"
            raw_path.write_text(result.stdout, encoding="utf-8")
            print(f"=== {execution_id}: cancelled（APIエラーにより実装作業前に打ち切り。変更なし。max_attemptsに算入しない） ===")
            print(f"診断用に生のJSON出力を保存しました: {raw_path}", file=sys.stderr)
            return 1

        execution["status"] = "failed"
        save_yaml(entity_path("execution", execution_id), execution)
        _set_task_status(task, "failed")
        run_end.notify_run_end("task", execution)
        raw_path = reports_dir / f"{execution_id}-raw.json"
        raw_path.write_text(result.stdout, encoding="utf-8")
        print(f"=== {execution_id}: failed（完了報告が見つからないか、実行がエラー終了しました） ===")
        print(f"診断用に生のJSON出力を保存しました: {raw_path}", file=sys.stderr)
        limit_note = _turn_limit_note(result_json)
        if limit_note:
            print(f"注意：{limit_note}", file=sys.stderr)
        if new_commits:
            print(
                f"警告: この実行の前の枝の先頭（{since}）以降に新しいコミットがあります。"
                "Workerは実装をコミットした後、完了報告の生成中に止まった可能性があります。"
                "「実装が無い」と決めつけず、下のコミットを確認してから次を判断してください：",
                file=sys.stderr,
            )
            print(new_commits, file=sys.stderr)
        elif new_commits is None and since:
            print(f"警告: この実行の前の枝の先頭（{since}）以降のコミットを git で読めませんでした。"
                  f"Workerが実装をコミットしたかを `git log {since}..HEAD` で確かめてから、次を判断してください",
                  file=sys.stderr)
        return 1

    execution["status"] = "succeeded"
    save_yaml(entity_path("execution", execution_id), execution)
    _set_task_status(task, "verification")
    run_end.notify_run_end("task", execution)
    print(f"=== {execution_id}: succeeded ===")
    # 完了報告の形（Schemaの項目名・固定語彙）の誤りは、validate（長い実行）が止まってから分かると、試行を1回使う。
    # ここで先に知らせる。知らせるだけで、runの結果は変えない（形の誤りは、実装の誤りではない）
    shape_problems = report_shape_problems(report_path)
    if shape_problems:
        print(f"注意：完了報告が、Schema の形に合っていません（{len(shape_problems)}件）。このまま validate を流すと、"
              "Schema の検査で止まり、試行を1回使います。先に報告を直してください：")
        for line in shape_problems:
            print(f"  - {line}")
        print(f"  確かめ方：python tools/ledger.py check-report {report_path} --kind report")
    print(f"次は次のコマンドで検証してください: python tools/ledger.py validate {task_id} {report_path}")
    # runの直後はTaskのブランチにいる。ここで台帳の記録をコミットすると、次のrunの差分の起点がずれる
    print(f"注意：いまいるブランチは feature/{task_id} です。台帳の記録（ledger/）のコミットは、主ブランチ"
          f"（{execution.get('base_branch') or '主ブランチ'}）へ移ってから行ってください")
    return 0
