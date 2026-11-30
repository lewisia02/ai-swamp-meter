"""テストを外したWorkerの会話記録の監査（Hookの判定を再利用する）と、テスト側の静的検査の記録。"""
from __future__ import annotations

import importlib.util
import json

from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _claude_project_dir, _session_id_of
from ledgerlib.store import entity_path, now_iso, save_yaml


_ENFORCE_SCOPE_MODULE = None


def _enforce_scope_module():
    """Hook（enforce_scope.py）の判定の関数を、そのまま使う（監査とHookで、同じ規則を2か所に持たない）。"""
    global _ENFORCE_SCOPE_MODULE
    if _ENFORCE_SCOPE_MODULE is None:
        spec = importlib.util.spec_from_file_location("enforce_scope_for_audit", REPO_ROOT / ".claude" / "hooks" / "enforce_scope.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _ENFORCE_SCOPE_MODULE = module
    return _ENFORCE_SCOPE_MODULE


def _transcript_tool_calls(session_id: str | None) -> tuple[list[tuple[str, dict]] | None, str]:
    """会話記録（session_idの jsonl）から、道具の呼び出しを（名前, 入力）で返す。Hookが拒否した試み（結果がエラー）は除く。
    会話記録を特定できない・見つからないときは (None, 理由) を返す（呼ぶ側は「問題なし」にしない）。"""
    if not session_id:
        return None, "実行記録にsession_idがありません（会話記録を特定できません）"
    project_dir = _claude_project_dir()
    path = project_dir / f"{session_id}.jsonl" if project_dir else None
    if path is None or not path.is_file():
        return None, f"会話記録が見つかりません（session_id={session_id}）。別の端末で実行した場合は、会話記録が無い"
    calls: list[tuple[str, dict, str]] = []
    errored: set[str] = set()
    seen: set[str] = set()
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            content = (record.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                # 同じ呼び出し（同じ id）が2行に記録されることがある（実測）。1回として数える
                if block.get("type") == "tool_use" and not (block.get("id") and block["id"] in seen):
                    seen.add(block.get("id", ""))
                    calls.append((block.get("name", ""), block.get("input") or {}, block.get("id", "")))
                elif block.get("type") == "tool_result" and block.get("is_error"):
                    errored.add(block.get("tool_use_id", ""))
    return [(name, tool_input) for name, tool_input, call_id in calls if call_id not in errored], ""


def _audit_blind_transcript(execution: dict) -> tuple[str, list[str]]:
    """テストを見ないWorkerの実行の会話記録を読み、テストの実行・履歴からの読み出し・禁止パスの読み取り（Hookと同じ規則）を挙げる。
    返す状態は、ok／violation／unavailable（会話記録が見つからない。「問題なし」にはしない）。Hookが拒否した試み（結果がエラー）は、数えない。"""
    calls, reason = _transcript_tool_calls(_session_id_of(execution or {}))
    if calls is None:
        return "unavailable", [reason]
    hook = _enforce_scope_module()
    policy = hook.load_policy()
    rules = policy.get("agents", {}).get("dev-worker", {})
    root = str(REPO_ROOT)
    forbidden = hook.blind_forbidden_paths(rules, root)
    findings: list[str] = []
    for name, tool_input in calls:
        if name in ("Bash", "PowerShell"):
            command = str(tool_input.get("command") or "")
            denial = hook.blind_bash_denial(command, rules, policy, root)
            if denial:
                findings.append(f"{name}：{denial}（{command[:100]}）")
        else:
            finding = _forbidden_read(hook, name, tool_input, forbidden, root)
            if finding:
                findings.append(finding)
    return ("violation" if findings else "ok"), findings


def _read_target(hook, name: str, tool_input: dict, root: str) -> str | None:
    """Read・Grep・Globが触れた場所（リポジトリ相対）。Grep・Globのpathの省略は ""（リポジトリ全体）。それ以外の道具は None。"""
    if name == "Read":
        return hook.normalize_path(str(tool_input.get("file_path") or ""), root)
    if name in ("Grep", "Glob"):
        raw = str(tool_input.get("path") or "")
        return hook.normalize_path(raw, root) if raw else ""
    return None


def _forbidden_read(hook, name: str, tool_input: dict, forbidden: list[str], root: str) -> str | None:
    """Read・Grep・Globが禁止のパスに触れたか（Hookと同じ判定：禁止の場所の中、または禁止の場所を含む親）。"""
    target = _read_target(hook, name, tool_input, root)
    if target is None or not hook.path_overlaps_forbidden(target, forbidden):
        return None
    if name == "Read":
        return f"Read：禁止のパスを読んだ（{target}）"
    return f"{name}：禁止のパスを含む範囲を探した（path={target or '省略＝リポジトリ全体'}）"


def _audit_failure_label(status: str) -> str:
    """会話記録の監査が通らなかったときの、理由の文言（`_audit_readonly_transcript` の status から）。"""
    return "違反があった" if status == "violation" else "会話記録を確かめられない"


def _audit_readonly_transcript(session_id: str | None, agent: str) -> tuple[str, list[str]]:
    """読み取り専用のエージェント（policy.yaml の read_only）の実行の会話記録を読み、許された道具（policy.yaml の tools）の外の
    呼び出しと、禁止のパス（Agentごとの禁止と、全Agent共通の .env。Hookと同じ一覧）の読み取りを挙げる。
    返す状態は ok／violation／unavailable。会話記録が見つからない・道具の呼び出しが1件も無い（記録の取り違えか空）・
    禁止の一覧を組み立てられないときは unavailable（「問題なし」にしない）。Hookが拒否した試みは数えない。"""
    calls, reason = _transcript_tool_calls(session_id)
    if calls is None:
        return "unavailable", [reason]
    if not calls:
        return "unavailable", [f"会話記録に道具の呼び出しが1件もありません（session_id={session_id}。記録の取り違えか、空の記録）"]
    hook = _enforce_scope_module()
    policy = hook.load_policy()
    rules = policy.get("agents", {}).get(agent)
    if not rules or not rules.get("read_only"):
        return "unavailable", [f"{agent} は policy.yaml に読み取り専用（read_only）として定義されていません"]
    root = str(REPO_ROOT)
    forbidden, unresolved = hook.agent_forbidden_read_paths(rules, root)
    if unresolved:
        return "unavailable", [f"{unresolved} を解決できません（禁止の一覧を組み立てられない）"]
    exceptions = policy.get("forbidden_read_all_agents_exceptions", [])
    global_forbidden = policy.get("forbidden_read_all_agents", [])
    allowed_tools = set(rules.get("tools") or [])
    findings: list[str] = []
    for name, tool_input in calls:
        if name not in allowed_tools:
            findings.append(f"許されていない道具を使った（{name}）")
            continue
        finding = _forbidden_read(hook, name, tool_input, forbidden, root)
        if not finding and not hook.matches_any(_read_target(hook, name, tool_input, root) or "", exceptions):
            finding = _forbidden_read(hook, name, tool_input, global_forbidden, root)
        if finding:
            findings.append(finding)
    return ("violation" if findings else "ok"), findings


def _test_side_waiting(task: dict) -> bool:
    return (task.get("test_side_check") or {}).get("status") == "ng"


def _record_test_side_check(task: dict, status: str, detail: list[str]) -> None:
    task["test_side_check"] = {"status": status, "detail": list(detail), "checked_at": now_iso()}
    save_yaml(entity_path("task", task["id"]), task)
