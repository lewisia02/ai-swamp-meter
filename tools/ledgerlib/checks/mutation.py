"""変異の待ち行列：変異（mutant）を、HEAD から作った隔離した作業ツリーに当ててテストを流し、結果を記録する（apply-mutants）。

主の作業ツリーは書き換えない（実行の前後で、製品コード・テストコードの置き場所の状態が同じことを確かめる）。
実行は直列で、ロック（runs/.mutation.lock）を取る。止まった実行（pid が動いていない）のロックと作業ツリーは、次のコマンドの最初に片付ける。
中断（Ctrl+C）では、テストのプロセスを子まで止め（_run_tree）、作業ツリーとロックを片付けてから中断を通す。結果は記録しない。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

from ledgerlib.checks.adapters import CheckTimeout, _run_check_full
from ledgerlib.domain.mutant import (
    SCOPE_MATCH, _apply_edits_to_texts, _can_change_mutant_status, _classify_run, _edit_target_problem, _faithful, _feature_mutants,
    _latest_mutant, _mutation_rules, _queued_for_mutation, _record_ruling,
)
from ledgerlib.gitops import _current_head, _pid_alive
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _env_file, _load_project_scope, load_test_runner
from ledgerlib.store import entity_path, load_entity, now_iso, save_yaml
from ledgerlib.vocab import MUTANT_RERUNNABLE_STATUSES

LOCK_PATH = REPO_ROOT / "runs" / ".mutation.lock"
WORKTREE_PATH = REPO_ROOT / "runs" / "mutation-worktree"
_FAILED_SHOWN = 20          # 結果に残す、落ちたテストの件数の上限
_MESSAGE_CHARS = 300        # 落ちたテストの message を残す長さ


def _git(*args: str, cwd: Path = REPO_ROOT, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", errors="replace")
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} が失敗しました：{result.stderr.strip()}")
    return result.stdout


def _remove_worktree() -> None:
    if WORKTREE_PATH.exists():
        _git("worktree", "remove", "--force", str(WORKTREE_PATH), check=False)
        if WORKTREE_PATH.exists():
            shutil.rmtree(WORKTREE_PATH, ignore_errors=True)
    _git("worktree", "prune", check=False)


def _take_lock() -> str | None:
    """ロックを取る。動いている実行のロックがあれば、その理由を返す。止まった実行のロックと作業ツリーは片付けてから取る。"""
    if LOCK_PATH.exists():
        held = yaml.safe_load(LOCK_PATH.read_text(encoding="utf-8")) or {}
        pid = int(held.get("pid") or 0)
        if pid and _pid_alive(pid):
            return f"別の apply-mutants が動いています（pid {pid}、{held.get('started_at', '開始時刻の記録なし')}）。終わってから実行してください"
        print(f"止まった実行（pid {pid}）のロックと作業ツリーを片付けます")
        _remove_worktree()
        LOCK_PATH.unlink()
    elif WORKTREE_PATH.exists():
        _remove_worktree()
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return "同時に別の apply-mutants がロックを取りました。終わってから実行してください"
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(yaml.safe_dump({"pid": os.getpid(), "worktree": WORKTREE_PATH.relative_to(REPO_ROOT).as_posix(),
                                "started_at": now_iso()}, allow_unicode=True))
    return None


def _release() -> None:
    _remove_worktree()
    LOCK_PATH.unlink(missing_ok=True)


def _component_of(mutant: dict, components: dict) -> str | None:
    """編集の対象のファイルを含むコンポーネント（cwd の下にある）。"""
    files = [e["file"].replace("\\", "/") for e in mutant.get("edits") or []]
    for name, comp in components.items():
        base = str(comp.get("cwd") or "").strip("/")
        if base and files and all(f.startswith(base + "/") for f in files):
            return name
    return None


def _tree_state(paths: list[str]) -> str:
    """主の作業ツリーの、コンポーネントの置き場所の状態（未コミットの変更・追跡外のファイル）。"""
    return _git("status", "--porcelain", "--untracked-files=all", "--", *paths)


def _run_tests(component_name: str, component: dict) -> tuple[list[dict | None], bool, float]:
    """隔離した作業ツリーで、コンポーネントの単体テスト全体を流す。返す値は（落ちたテスト, 時間切れか, 秒）。"""
    failures: list[dict | None] = []
    started = time.monotonic()
    rel = str(component.get("cwd") or ".")
    # 環境のファイル（.env）は git の外なので、HEAD から作った作業ツリーに無い。テストが直接読むこともあるため、
    # 流すたびに主の作業ツリーから写す（validate と同じ条件にする。作業ツリーを戻す git clean が消しても、次の実行の前に戻る）
    source = _env_file(REPO_ROOT / rel)
    if source.is_file():
        shutil.copyfile(source, _env_file(WORKTREE_PATH / rel))
    # Python のバイトコードの控え（__pycache__）は、git の無視の対象で、作業ツリーを戻す git clean が消さない。ソースの更新時刻（秒）と
    # 大きさが前の版と同じ変異（a + b → a - b など）は、前の版の控えが使われ、変異が効かずに survived になる。流すたびに消す
    for cache in (WORKTREE_PATH / rel).rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    try:
        _run_check_full(WORKTREE_PATH / rel, component, "unit_test", resolve_from=REPO_ROOT / rel,
                        timeout=int(_mutation_rules()["test_timeout_seconds"]), failures=failures)
    except CheckTimeout:
        return failures, True, time.monotonic() - started
    return failures, False, time.monotonic() - started


def _restore_worktree() -> None:
    _git("checkout", "--", ".", cwd=WORKTREE_PATH)
    _git("clean", "-fdq", cwd=WORKTREE_PATH)
    left = _git("status", "--porcelain", cwd=WORKTREE_PATH)
    if left.strip():
        raise RuntimeError(f"隔離した作業ツリーを元に戻せませんでした（以降の変異の結果が混ざるため止めます）：{left.strip()[:300]}")


def _apply_to_worktree(mutant: dict, product_paths: list[str], test_paths: list[str]) -> str | None:
    """編集を作業ツリーに当てる。当てられなければ理由を返し、何も書き換えない。"""
    edits = mutant.get("edits") or []
    for e in edits:
        problem = _edit_target_problem(e["file"], product_paths, test_paths)
        if problem:
            return problem
    texts = {}
    for e in edits:
        rel = os.path.normpath(e["file"]).replace("\\", "/")
        path = WORKTREE_PATH / rel
        if path.is_file():
            texts[rel] = path.read_bytes().decode("utf-8")
    problem = _apply_edits_to_texts(texts, edits)
    if problem:
        return problem
    for rel, text in texts.items():
        (WORKTREE_PATH / rel).write_bytes(text.encode("utf-8"))
    return None


def _result(head: str, component_name: str, failures: list[dict | None], seconds: float | None, note: str) -> dict:
    failed = [{"test": f["test"], "message": (f["message"] or f["detail"])[:_MESSAGE_CHARS]} for f in failures if f][:_FAILED_SHOWN]
    result = {"base_revision": head, "tests": [f"component:{component_name}"], "failed": failed, "ran_at": now_iso(), "note": note}
    if seconds is not None:
        result["seconds"] = round(seconds, 1)
    return result


def _record(mutant: dict, status: str, result: dict) -> None:
    """変異の結果を記録し、指摘に反映する（killed で解消、この変異で解消した指摘が killed でなくなれば開き直す）。"""
    if not _can_change_mutant_status(mutant["status"], status):
        print(f"注意：{mutant['id']} を {mutant['status']} から {status} に変えられないため、記録しません", file=sys.stderr)
        return
    # 反例より広く壊した変異は、関係ない別のテストに捕まって killed に見えることがある。書き手が「一致」と申告したときだけ、
    # 指摘を自動で解消する。それ以外は、人が編集を読んで、解消する（resolve-finding）か作り直すかを決める
    faithful = _faithful(mutant)
    if status == "killed" and not faithful:
        result["note"] += f"。scope_check が「{SCOPE_MATCH}」でない（{mutant.get('scope_check')}）ため、指摘は解消しない（人が確かめる）"
    # 人の裁定（等価・受け入れ）は、裁定した時点の結果に対するもの。やり直した結果には引き継がない
    ruled = mutant.pop("resolution", None)
    mutant["status"], mutant["result"] = status, result
    save_yaml(entity_path("mutant", mutant["id"]), mutant)
    rf = load_entity("review_finding", mutant["finding_id"]) or {}
    if rf.get("resolved_by_mutant") == mutant["id"] and (ruled or status != "killed"):
        rf["status"] = "open"
        for key in ("resolved_by_mutant", "resolution", "accepted_by", "accepted_at", "accepted_ref"):
            rf.pop(key, None)
        save_yaml(entity_path("review_finding", rf["id"]), rf)
    if status == "killed" and faithful and rf.get("status") == "open":
        rf["status"] = "resolved"
        rf["resolved_by_mutant"] = mutant["id"]
        rf["resolution"] = (f"変異 {mutant['id']} をテストが捕まえた（{result['base_revision']}、"
                            f"落ちたテスト：{', '.join(f['test'] for f in result['failed'][:3]) or '—'}）")
        save_yaml(entity_path("review_finding", rf["id"]), rf)
    print(f"{mutant['id']}（{mutant['finding_id']}）：{status}　{result['note']}")


def _targets(feature_id: str, head: str) -> list[dict]:
    """流す変異：待ち行列の指摘の最後の試行の変異のうち、やり直せる状態で、今の HEAD での結果が無いもの（baseline_failed は、
    同じ HEAD でも流す）。前の試行は、作り直しで置き換わった履歴なので流さない。"""
    out = []
    mutants = _feature_mutants(feature_id)
    for m in sorted(mutants, key=lambda m: m["id"]):
        rf = load_entity("review_finding", m.get("finding_id") or "") or {}
        if not _queued_for_mutation(rf) or m.get("status") not in MUTANT_RERUNNABLE_STATUSES:
            continue
        if (_latest_mutant(m.get("finding_id") or "", mutants) or {}).get("id") != m["id"]:
            continue
        # 同じ HEAD の結果があれば流さない。ただし baseline_failed は環境の問題（コードは変わらない）なので、直した後に流し直せる
        if (m.get("result") or {}).get("base_revision") == head and m.get("status") != "baseline_failed":
            continue
        out.append(m)
    return out


def cmd_resolve_mutant(args: argparse.Namespace) -> int:
    """テストを通り抜けた変異を、等価（振る舞いが変わらない）と裁定する。ユーザーだけが行う（settings.json の ask）。"""
    mutant = load_entity("mutant", args.mutant_id)
    if mutant is None:
        print(f"エラー: 変異 {args.mutant_id} が見つかりません", file=sys.stderr)
        return 1
    if mutant.get("status") not in ("survived", "equivalent_suspected"):
        print(f"エラー: {args.mutant_id} は status={mutant.get('status')} です。等価の裁定は、テストを通り抜けた変異"
              "（survived・equivalent_suspected）に限ります", file=sys.stderr)
        return 1
    latest = _latest_mutant(mutant["finding_id"], _feature_mutants(mutant["feature_id"]))
    if latest is None or latest["id"] != mutant["id"]:
        print(f"エラー: {args.mutant_id} は、指摘 {mutant['finding_id']} の最後の試行ではありません（最後は {latest and latest['id']}）",
              file=sys.stderr)
        return 1
    reason = (args.reason or "").strip()
    if not reason:
        print("エラー: --reason（等価と判断した理由）が必要です", file=sys.stderr)
        return 1
    _record_ruling(mutant, "equivalent", args.by, "resolved", reason=reason)
    print(f"{args.mutant_id}：等価と裁定しました（{args.by}）。指摘 {mutant['finding_id']} を解消しました")
    return 0


def cmd_apply_mutants(args: argparse.Namespace) -> int:
    """待ち行列の変異を、隔離した作業ツリーに直列で当ててテストを流し、結果を記録する。"""
    feature_id = args.feature_id
    if load_entity("feature", feature_id) is None:
        print(f"エラー: Feature {feature_id} が見つかりません", file=sys.stderr)
        return 1
    head = _current_head()
    if not head:
        print("エラー: HEAD を読めません", file=sys.stderr)
        return 1
    targets = _targets(feature_id, head)
    if not targets:
        print(f"Feature {feature_id}：流す変異はありません（待ち行列の変異は、今の HEAD {head} で結果があるか、やり直せない状態です）")
        return 0
    components = load_test_runner().get("components") or {}
    scope = _load_project_scope() or {}
    product_paths, test_paths = list(scope.get("product_code_paths") or []), list(scope.get("test_code_paths") or [])
    groups: dict[str, list[dict]] = {}
    for m in targets:
        name = _component_of(m, components)
        if name is None or not (components.get(name) or {}).get("mutation"):
            _record(m, "apply_failed", _result(head, name or "?", [], None,
                                               "編集の対象が、変異の実行に対応したコンポーネント（mutation: true）の置き場所の中にない"))
            continue
        groups.setdefault(name, []).append(m)
    if not groups:
        return 0
    places = [str(components[n].get("cwd") or ".") for n in groups]
    before = _tree_state(places)
    if before.strip():
        print("エラー: 製品コード・テストコードの置き場所に、未コミットの変更か追跡外のファイルがあります。変異は HEAD に当てるため、"
              f"コミットしてから実行してください：\n{before.strip()[:500]}", file=sys.stderr)
        return 1
    problem = _take_lock()
    if problem:
        print(f"エラー: {problem}", file=sys.stderr)
        return 1
    print("注意：テストが使う資源（テスト用のDBなど）を、ほかの処理が同時に使っていないことを確かめてから実行してください")
    unrecorded = []
    try:
        _git("worktree", "add", "--detach", "-q", str(WORKTREE_PATH), "HEAD")
        for name, mutants in groups.items():
            component = components[name]
            failures, timed_out, seconds = _run_tests(name, component)
            if timed_out or failures:
                note = ("変異を当てる前に、テストが時間の上限までに終わらなかった" if timed_out
                        else "変異を当てる前に、テストが通らない（環境・テストの問題。変異の結果にしない）")
                for m in mutants:
                    _record(m, "baseline_failed", _result(head, name, failures, seconds, note))
                continue
            for m in mutants:
                problem = _apply_to_worktree(m, product_paths, test_paths)
                if problem:
                    _record(m, "apply_failed", _result(head, name, [], None, problem))
                    continue
                try:
                    failures, timed_out, seconds = _run_tests(name, component)
                finally:
                    _restore_worktree()
                status, note = _classify_run(failures, timed_out, bool(m.get("equivalent_reason")))
                if status is None:
                    print(f"エラー: {m['id']}：{note}。結果を記録しません", file=sys.stderr)
                    unrecorded.append(m["id"])
                    continue
                _record(m, status, _result(head, name, failures, seconds, note))
    finally:
        _release()
    after = _tree_state(places)
    if after != before:
        print(f"エラー: 主の作業ツリーの製品コード・テストコードの置き場所が、実行の前と変わりました：\n{after.strip()[:500]}", file=sys.stderr)
        return 1
    if unrecorded:
        print(f"結果を記録できなかった変異：{', '.join(unrecorded)}（同じコマンドで、やり直せます）", file=sys.stderr)
        return 1
    print("次は、生き残った変異（survived・equivalent_suspected）と、作れなかった・壊れていた変異を確かめます")
    return 0
