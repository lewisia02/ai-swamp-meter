"""Task・Feature の状態と範囲（状態の遷移、完了、手順の版、Worker からテストを隠すか、Task の変更範囲）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ledgerlib.paths import ENTITY_DIRS, INTEGRATION_SPEC_DIR, LEDGER_DIR, REPO_ROOT, UNIT_SPEC_DIR
from ledgerlib.store import LedgerStateError, _all_entities, _next_number, _numbered_files, entity_path, load_entity, load_rules, load_yaml, save_yaml
from ledgerlib.vocab import (
    AGENT_FOR_TASK_PREFIX, GATE_VERIFIER, INTEGRATION_PREFIX, INTEGRATION_TESTER, TEST_CASE_ID_RE, TEST_CODE_METHODS,
    TEST_MODE_RETROFIT, _UNFINISHED_DEV_STATES, _UNRECORDED_PROCESS_VERSION,
)


def _is_integration(feature_id: str | None) -> bool:
    return str(feature_id or "").startswith(INTEGRATION_PREFIX)


_PLANNABLE_STATUSES = ("ready", "planning")   # 計画を作り直せる状態（これより先の計画の取り込みは、上流へ戻す操作）


def _is_past_planning(feature: dict) -> bool:
    """planning より先へ進んだ Feature か（計画の取り込みは、上流へ戻す操作になる）。"""
    return feature.get("status") not in _PLANNABLE_STATUSES


def _is_legacy_retrofit(feature: dict) -> bool:
    """旧い手順で閉じ、後付けの検証（legacy --retrofit）に戻された Feature か。"""
    return (feature.get("legacy") or {}).get("decision") == "retrofit"


def _test_analysis_path(feature_id: str) -> Path:
    """独立分析（run-test-analysis）の出力の置き場所。"""
    return REPO_ROOT / "runs" / "reports" / f"test-analysis-{feature_id}.yaml"


def _catalog_features() -> list[dict]:
    """機能一覧の機能として扱うFeature（結合テスト計画を除く）。"""
    return [f for f in _all_entities("feature") if not _is_integration(f.get("feature_id"))]


def cmd_init(args: argparse.Namespace) -> int:
    for d in ENTITY_DIRS.values():
        d.mkdir(parents=True, exist_ok=True)
        keep = d / ".gitkeep"
        if not any(d.iterdir()):
            keep.touch()
    print(f"初期化しました: {LEDGER_DIR}")
    return 0


def _dep_satisfied(task_id: str) -> bool:
    dep = load_entity("task", task_id)
    return bool(dep and dep.get("status") == "completed")


def _unblock_dependents() -> None:
    """依存先がすべてcompletedになったblockedのTaskをreadyへ変更する。"""
    for task in _all_entities("task"):
        if task.get("status") != "blocked":
            continue
        if all(_dep_satisfied(d) for d in task.get("depends_on") or []):
            _set_task_status(task, "ready")
            print(f"  Task {task['id']} の依存が満たされたため、readyへ変更しました")


def _is_gate_item(item: dict) -> bool:
    return GATE_VERIFIER in (item.get("verified_by") or [])


def _item_test_case_ids(item: dict) -> list[str]:
    """Checklistの項目を確かめるTest Case ID（verified_by のうち、review・gate 以外のもの）。書かれた順。"""
    return [v for v in item.get("verified_by") or [] if TEST_CASE_ID_RE.match(v or "")]


def _pending_gates(task: dict) -> list[str]:
    """必須のゲート項目のうち、有効（valid）かつpassedのEvidenceがまだ無いものを返す。"""
    evidences = _all_entities("evidence")
    pending = []
    for item in task.get("checklist", []):
        if not item.get("required", True) or not _is_gate_item(item):
            continue
        ok = any(
            e.get("related_checklist_id") == item["id"]
            and e.get("validity") == "valid" and e.get("result") == "passed"
            for e in evidences
        )
        if not ok:
            pending.append(item["id"])
    return pending


def _complete_task(task: dict) -> None:
    _set_task_status(task, "completed")
    _unblock_dependents()


def _validate_transition(kind: str, states_key: str, from_status: str | None, to_status: str, *, replan: bool = False) -> None:
    """from_status→to_statusがledger_rules.yamlのtransitions（またはreplan）に無ければ拒否する。
    from_statusがNone（新規作成）、または同一状態への再設定（べき等な再実行。例：validateの
    再実行でTaskが再びverification・failedになる）のときは検証しない。"""
    if from_status is None or from_status == to_status:
        return
    rules = load_rules()[states_key]
    if replan:
        replan_rule = rules.get("replan") or {}
        allowed_from = set(replan_rule.get("from", []))
        allowed_to = replan_rule.get("to", [])
        allowed_to = {allowed_to} if isinstance(allowed_to, str) else set(allowed_to)
        if from_status not in allowed_from or to_status not in allowed_to:
            raise LedgerStateError(
                f"{kind}: {from_status} から {to_status} への計画やり直し（replan）は許可されていません"
                f"（許可: {sorted(allowed_from)} から {sorted(allowed_to)}。ledger_rules.yamlの{states_key}.replan参照）"
            )
        return
    allowed = set(rules["transitions"].get(from_status, []))
    if to_status not in allowed:
        raise LedgerStateError(
            f"{kind}: {from_status} から {to_status} への遷移はledger_rules.yamlに定義されていません"
            f"（{from_status}から許可された遷移: {sorted(allowed) or 'なし（終端状態）'}）"
        )


def _set_task_status(task: dict, status: str) -> None:
    """状態を検証してから設定し、直ちに保存する。Task側の呼び出し箇所は状態変更の後に
    他のフィールドを続けて変更しないため、都度保存してよい。"""
    _validate_transition("Task", "task_states", task.get("status"), status)
    task["status"] = status
    save_yaml(entity_path("task", task["id"]), task)


def _replannable_task_states() -> set[str]:
    """import-planが登録し直してよいTaskの状態（ledger_rules.yamlのtask_states.replan.from）。"""
    return set((load_rules()["task_states"].get("replan") or {}).get("from", []))


def _replan_task_status(existing: dict | None, unmet_dependencies: list[str]) -> str:
    """import-planで登録するTaskの状態を決める。既にあるTaskはtask_states.replanの検査を、新しいTaskは
    draft（作成の中でだけ経由する。ledger_rules.yamlのtask_states.meaning）からの通常の遷移の検査を通す。"""
    status = "blocked" if unmet_dependencies else "ready"
    if existing is None:
        _validate_transition("Task", "task_states", "draft", status)
        return status
    if status == "ready" and existing.get("status") == "failed":
        status = "failed"     # 失敗の事実を残す（runの再実行も、作業ツリーの修正だけでのvalidateの再実行もできる）
    _validate_transition("Task", "task_states", existing.get("status"), status, replan=True)
    return status


def _set_feature_status(feature: dict, status: str, *, replan: bool = False) -> None:
    """状態を検証してから設定する。呼び出し側が他のフィールド（plan_gates・last_review等）を
    続けて変更してから最後にまとめてsave_yamlする既存の流儀に合わせ、ここでは保存しない。"""
    _validate_transition("Feature", "feature_states", feature.get("status"), status, replan=replan)
    feature["status"] = status


def _rework_next_steps(feature_id: str) -> str:
    """差し戻し（rework）の後の次の手の案内文。rework は終端で、状態は戻らない（ledger_rules.yaml の feature_states の
    transitions）。計画へ戻す規則の正本は ledger_rules.yaml の feature_states.replan（ここには規則を写さず、手順の名前だけを並べる）。
    run-review・import-review・human-gate の拒否文と、次の一手（next）が使う。"""
    return (f"{feature_id} は差し戻し（rework）です。rework は終端で、状態は戻りません。計画へ戻します："
            "import-plan <計画> --reason-ref <DEC> --pattern <型>（先に record-sweep で同種の洗い出しを記録する。型に当たらなければ --no-pattern <理由>。内容を変えないときも）→ plan-gate（再承認。計画に加える要素が無い決定は "
            "--exempt-decision）→ run-review（差分が大きいときは --base で範囲を絞る）。"
            "規則の正本は tools/ledger_rules.yaml の feature_states.replan です")


def _print_rework_hint(feature: dict, feature_id: str, *, error: bool = False) -> None:
    """Feature が rework のときだけ、次の手（`_rework_next_steps`）を1行で出す。error=True は標準エラー（拒否文の続き）。"""
    if feature.get("status") == "rework":
        print(f"  次の手：{_rework_next_steps(feature_id)}", file=sys.stderr if error else sys.stdout)


def _test_tasks_without_lint(tasks: list[dict]) -> list[str]:
    """completion_checks に lint が無い Test Task の ID。"""
    return [
        t["id"] for t in tasks
        if str(t.get("id", "")).startswith("TST-") and "lint" not in (t.get("completion_checks") or [])
    ]


def _task_scope_paths(task: dict, cwd: Path, check: str | None = None, part: str = "all") -> list[str]:
    """Taskの担当範囲のうち、cwd配下の実在するパスを、cwdからの相対パスで返す
    （project_scope.yamlのtask_scoped_checksに挙げたlint・type_checkを、Taskの担当範囲に絞るため。
    テスト先行では、まだ実装されていない後続Taskのテストが同じコマンドの対象に入り、
    そのTaskの担当外の指摘で検証が止まるのを避ける）。globは展開する。1つも無ければ空（絞らない）。
    担当範囲は、Taskのallowed_scopeに、Dev Taskでは対のTest Task（depends_onのTST-*）のallowed_scope
    （テストファイル）を足したもの。実装が揃った時点で、そのテストのlint・型が初めて確かめられる
    （テスト先行のTest Taskは、実装前に型が解決しないため、型を確かめられない）。
    type_checkでは、他の未完了Dev Taskと対のTest Taskも変更するテストファイルを除く（後続Task分のテストが
    未実装の呼び出し先を参照し、担当外の型エラーで不合格になるため。そのファイルは最後のDev Taskが確かめる）。
    partは、all＝上の全部（版2の動き）、own＝Taskのallowed_scopeだけ（テストを見ないWorkerの確認の範囲）、paired＝対のTest Taskの
    テストファイルだけ（テスト側の静的検査の範囲）。"""
    import glob
    patterns = list(task.get("allowed_scope") or []) if part != "paired" else []
    if part != "own" and not str(task.get("id", "")).startswith("TST-"):
        later = _later_paired_test_files(task) if check == "type_check" else set()
        for dep in task.get("depends_on") or []:
            if str(dep).startswith("TST-"):
                paired = load_entity("task", dep)
                if paired:
                    patterns += [p for p in (paired.get("allowed_scope") or []) if p not in later]
    found: list[str] = []
    for pattern in patterns:
        for hit in glob.glob(str(REPO_ROOT / pattern), recursive=True):
            try:
                rel = Path(hit).resolve().relative_to(cwd.resolve())
            except ValueError:
                continue
            found.append(rel.as_posix())
    return sorted(set(found))


def _later_paired_test_files(task: dict) -> set[str]:
    """このTask以外の、まだ完了していないDev Taskと対のTest Task（depends_onのTST-*）のallowed_scope。"""
    later: set[str] = set()
    for other in _all_entities("task"):
        oid = str(other.get("id", ""))
        if oid == task.get("id") or oid.startswith("TST-"):
            continue
        if other.get("status") not in _UNFINISHED_DEV_STATES:
            continue
        for dep in other.get("depends_on") or []:
            if str(dep).startswith("TST-"):
                paired = load_entity("task", dep)
                if paired:
                    later.update(paired.get("allowed_scope") or [])
    return later


def _feature_process_version(feature: dict) -> int:
    """Featureが、どの手順の版で進んでいるか（着手の時点の版。着手のたびに記録され、途中で切り替わらない）。"""
    value = (feature or {}).get("process_version")
    return int(value) if value is not None else _UNRECORDED_PROCESS_VERSION


def _version_to_record_at_close(feature: dict, feature_id: str) -> int:
    """Featureを閉じるときに記録する版。着手の時点の版を保つ。記録の無いFeatureは、閉じるときの現在の版ではなく、版2として閉じる
    （その手順で進めたため）。結合テスト計画（INT-*）は、最初の取り込みで版を記録する。記録の無い結合テスト計画
    （記録を始める前に取り込んだもの）は、閉じるときの現在の版。"""
    if (feature or {}).get("process_version") is not None:
        return int(feature["process_version"])
    return _current_process_version() if _is_integration(feature_id) else _UNRECORDED_PROCESS_VERSION


def _blind_worker(task: dict) -> bool:
    """このDev Taskで、Workerはテストを見ず・実行しないか（FeatureのDev Taskで、Featureの版が`blind_worker`の指定の版以上）。
    Test Task（tester）は、テストを書くので、対象外。"""
    if not str(task.get("id", "")).startswith("DEV-"):
        return False
    required = (load_rules().get("blind_worker") or {}).get("required_from_process_version")
    if not required:
        return False
    return _feature_process_version(load_entity("feature", task.get("feature_id", "")) or {}) >= int(required)


def _latest_execution(task_id: str) -> dict | None:
    found = _numbered_files("execution", f"EXEC-{task_id}")
    return load_yaml(found[-1][1]) if found else None


def _is_retrofit(task: dict) -> bool:
    return task.get("test_mode") == TEST_MODE_RETROFIT


def _paired_dev_tasks(test_task_id: str) -> list[dict]:
    """このTest Taskに依存する（対の）Dev Task。"""
    return [t for t in _all_entities("task") if str(t.get("id", "")).startswith("DEV-") and test_task_id in (t.get("depends_on") or [])]


def _is_reopened(task: dict) -> bool:
    """完了後に、テストコードだけの不備の直しのために開き直された（reopen-test-task）Test Taskか。"""
    return bool(task.get("reopen_history"))


def _reopen_impl_present(task: dict) -> bool:
    """開き直したTest Taskで、対のDev Taskが完了している（実装が入っている）か。入っていれば、確認は「通る」こと、
    入っていなければ、今までどおり「実装前に失敗する」こと。開き直していないTest Taskは、常にFalse（確認を変えない）。"""
    return _is_reopened(task) and any(dev.get("status") == "completed" for dev in _paired_dev_tasks(task["id"]))


def _exclude_latest_execution(task_id: str, reason: str = "テストコードの敵対レビューの不合格による再実行") -> None:
    """Workerに原因が無い失敗（テストコードの敵対レビューのゲートの不合格、実装のずれ以外の失敗の仕分け）で再実行になるとき、
    直前の実行を「試行に数えない」にする。"""
    found = _numbered_files("execution", f"EXEC-{task_id}")
    if not found:
        return
    latest = found[-1][1]
    execution = load_yaml(latest) or {}
    execution["excluded_from_attempts"] = True
    execution["excluded_reason"] = reason
    save_yaml(latest, execution)
    print(f"  実行 {execution.get('execution_id', latest.stem)} は、試行（max_attempts）に数えません（{reason}）")


def _next_attempt(task_id: str) -> int:
    return _next_number("execution", f"EXEC-{task_id}")


def _counted_attempts(task_id: str) -> int:
    # max_attemptsの算入対象。status=cancelled（実装作業に一切着手できないままAPIエラー等で
    # 打ち切られ、コミットも無かった実行）は、Workerが実際に試みた回とはみなさず除外する
    # （プロキシ接続エラー等、実装作業に一切着手できない失敗が無関係にmax_attemptsを消費する問題への対策）。
    return _count_attempts([load_yaml(p) for _, p in _numbered_files("execution", f"EXEC-{task_id}")])


def _count_attempts(executions: list[dict | None]) -> int:
    """試行に数える実行の数。cancelledに加え、テストコードの敵対レビューのゲートの不合格で再実行になった実行
    （excluded_from_attempts。Workerに原因が無い）は数えない。周回の上限は、別に数える。"""
    return sum(1 for e in executions if e and e.get("status") != "cancelled" and not e.get("excluded_from_attempts"))


def _agent_for_task(task_id: str) -> str | None:
    """結合テスト計画のTest Task（TST-INT-*）は、既存の実装に対してテストを書くintegration-testerで起動する
    （testerはテスト先行が前提のため）。修正Task（DEV-INT-*）はdev-worker。"""
    if task_id.startswith("TST-" + INTEGRATION_PREFIX):
        return INTEGRATION_TESTER
    prefix = task_id.split("-")[0]
    return AGENT_FOR_TASK_PREFIX.get(prefix)


def _is_unit_test_first_task(task: dict) -> bool:
    """テストコードの敵対レビューの対象：単体のTest Task（結合テストのTST-INT-*を除く）で、テスト先行（後付けは失敗確認が無いため対象外）。"""
    task_id = str(task.get("id", ""))
    return (task_id.startswith("TST-") and not task_id.startswith("TST-" + INTEGRATION_PREFIX)
            and task.get("test_mode", "test_first") != "retrofit")


def _task_test_files(task: dict) -> list[str]:
    """Test Taskのallowed_scopeに当たる、実在するテストファイル（ワークスペース直下からの相対パス）。"""
    import glob
    found: set[str] = set()
    for pattern in task.get("allowed_scope") or []:
        # 角括弧のパス（Next.jsの動的ルート[loan_id]等）は、globが文字クラスと解釈して何にも一致しないため、実在するパスはそのまま使う
        literal = REPO_ROOT / pattern
        hits = [str(literal)] if literal.is_file() else glob.glob(str(literal), recursive=True)
        found |= {Path(hit).resolve().relative_to(REPO_ROOT.resolve()).as_posix() for hit in hits if Path(hit).is_file()}
    return sorted(found)


def _test_docs(feature_id: str) -> dict:
    """仕様書・結果の置き場所・名前・文書ID。結合テスト計画（INT-*）は結合テスト（DOC-F6-*）、それ以外は単体テスト（DOC-F5-*）。"""
    # ファイル名はプロジェクト定義書フォームが固定する正本パスに従う：単体テストはFeatureごと（<名前>_<FUNC>.md）、
    # 結合テストは案件に1つ（結合テスト計画は1案件に1つのため、IDを付けない）
    if _is_integration(feature_id):
        return {"dir": INTEGRATION_SPEC_DIR, "spec": "結合テスト仕様書", "spec_id": "DOC-F6-001",
                "result": "結合テスト結果", "result_id": "DOC-F6-002",
                "spec_file": "結合テスト仕様書.md", "result_file": "結合テスト結果.md"}
    return {"dir": UNIT_SPEC_DIR, "spec": "単体テスト仕様書", "spec_id": "DOC-F5-001",
            "result": "単体テスト結果", "result_id": "DOC-F5-002",
            "spec_file": f"単体テスト仕様書_{feature_id}.md", "result_file": f"単体テスト結果_{feature_id}.md"}


def _feature_scope(feature_id: str) -> tuple[dict, list[dict], list[dict], list[dict]]:
    feature = load_entity("feature", feature_id)
    if feature is None:
        raise ValueError(f"Feature {feature_id} がLedgerに存在しません")
    fus = [fu for fu in _all_entities("functional_unit") if fu.get("feature_id") == feature_id]
    fu_ids = {fu["id"] for fu in fus}
    tasks = sorted((t for t in _all_entities("task") if t.get("feature_id") == feature_id), key=lambda t: t["id"])
    tcs = sorted((tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in fu_ids), key=lambda t: t["id"])
    return feature, fus, tasks, tcs


def _tasks_verifying(tc_id: str, tasks: list[dict], prefix: str) -> list[str]:
    return [t["id"] for t in tasks if t["id"].startswith(prefix)
            and any(tc_id in (i.get("verified_by") or []) for i in t.get("checklist", []))]


def _is_manual(tc: dict) -> bool:
    """手で確かめる（結果は `record-check` で記録する）IT・業務シナリオか。テストコードで確かめるもの（automated・
    browser_automation）は、`validate`・`rerun-integration` で結果を記録する。業務シナリオ（system）は手で確かめる。"""
    return (tc.get("verification_method") or "automated") not in TEST_CODE_METHODS or tc.get("test_level") == "system"


def _is_unit_test_case_id(test_case_id: str) -> bool:
    return str(test_case_id).startswith("UT-")


def _dev_tasks_verifying(test_case_id: str) -> list[dict]:
    """Checklistの`verified_by`に、このTest Caseを挙げているDev Task（テストで確かめる実装のTask）。"""
    return sorted((t for t in _all_entities("task") if str(t.get("id", "")).startswith("DEV-")
                   and any(test_case_id in (item.get("verified_by") or []) for item in t.get("checklist") or [])),
                  key=lambda t: t["id"])


def _feature_of_test_case(tc: dict) -> str | None:
    fu = load_entity("functional_unit", tc.get("functional_unit_id") or "") or {}
    return fu.get("feature_id")


def _current_process_version() -> int:
    return int(load_rules().get("process", {}).get("current_version", 1))
