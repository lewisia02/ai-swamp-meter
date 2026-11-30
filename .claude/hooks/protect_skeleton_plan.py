#!/usr/bin/env python
"""PreToolUse: skeleton-builder による skeleton/plan/ への書き込みを拒否する。

skeleton-builder は plan/ だけを入力にスケルトンを作るエージェントであり、
plan/ を書き換えてしまうと「plan だけで作れるか」の検証が成立しなくなる。
エージェント定義には文章で禁止と書いてあるが、機械的な歯止めが無かった。

メインセッション（skeleton-build スキル）は plan/ を正当に更新するため、
agent_type が skeleton-builder のときだけ拒否する。

既知の隙間：Bash 経由の書き込み（リダイレクト等）は防げない。
Write・Edit・NotebookEdit のみを対象にしている。全経路の封鎖は orchestrator 側の
enforce_scope.py で扱う（skeleton/plan/ の保護は policy.yaml にも二重に定義している）。

受け取った入力の判定は runs/hook_log.jsonl に記録する（書き方は hook_log.py）。
"""
import json
import pathlib
import sys

# 同じディレクトリの共通の部品（記録の書き方）
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hook_log

PROTECTED_SEGMENT = "/skeleton/plan/"
PROTECTED_AGENT = "skeleton-builder"


def main():
    try:
        # Windows では sys.stdin の既定が cp932 になり、日本語を含むパスの
        # デコードに失敗して歯止めが黙って外れる。UTF-8 と明示して読む。
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001  入力の異常は、下の理由で通す
        # 入力を解釈できないときは判断せず通す
        sys.exit(0)

    tool_input = data.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    # 相対パス（skeleton/plan/x.md）でも一致するよう、先頭に区切りを足して比べる
    normalized = "/" + file_path.replace("\\", "/").lower().lstrip("/")
    blocked = (
        data.get("agent_type") == PROTECTED_AGENT
        and PROTECTED_SEGMENT in normalized
    )

    hook_log.write_record(data, "protect_skeleton_plan", file_path, "deny" if blocked else "allow")

    if blocked:
        # ensure_ascii=True（既定）のまま出す。Windows既定のcp932でstdoutへ書くと
        # 日本語が化けるため、\uXXXX へエスケープして経路の文字コードに依存させない。
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "skeleton-builder は skeleton/plan/ を変更できません。"
                    "plan/ の修正は依頼元（skeleton-build スキル）が行います。"
                    "plan/ の記述に不足・矛盾があった場合は、書き換えずに報告してください。"
                ),
            }
        }))

    sys.exit(0)


if __name__ == "__main__":
    main()
