# 変異の待ち行列（MT-02 手順2）：読み取り専用のエージェント（mutant-writer）の会話記録の監査。
#
# ledger.py run-mutants が、書き手の報告を取り込む前に、実行の会話記録（実行記録の session_id → Claude Code の会話記録）を読み、
# 許された道具（policy.yaml の tools）の外の呼び出しと、禁止のパス（Hookと同じ一覧）の読み取りが1件でもあれば violation にする。
# 会話記録が見つからない・道具の呼び出しが1件も無い（記録の取り違えか空）ときは unavailable にし、「問題なし」にしない（道具が何も読んでいない記録で「違反なし」と出すと、範囲外の読み取りを見逃す）。
# 何も起きないのが正常な検査なので、検出する側・unavailable の側を先に確かめ、最後に正常な記録を確かめる。
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
AGENT = "mutant-writer"
SID = "cccc3333-0000-0000-0000-000000000003"


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "tools").mkdir(parents=True)
    from conftest import copy_tools

    copy_tools(root / "tools")
    shutil.copytree(REAL_ROOT / ".claude" / "hooks", root / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    (root / "project_scope.yaml").write_text(yaml.safe_dump({
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "review_history_paths": ["records/history/**"]}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return root


def load(root: Path):
    from conftest import load_ledger

    return load_ledger(root / "tools" / "ledger.py", f"ledger_ro_audit_{abs(hash(str(root)))}")


def write_transcript(root: Path, session_id: str, calls: list[tuple[str, dict]], denied: set[int] = frozenset()) -> None:
    """calls の i 番目が denied に入っていれば、その結果をエラー（Hookの拒否）にする。"""
    project = Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    project.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "user", "message": {"role": "user", "content": "依頼文"}}]
    for i, (name, tool_input) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": tool_input}]}})
        result = {"type": "tool_result", "tool_use_id": f"t{i}", "content": "denied" if i in denied else "ok"}
        if i in denied:
            result["is_error"] = True
        lines.append({"type": "user", "message": {"role": "user", "content": [result]}})
    lines.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "```yaml\n{}\n```"}]}})
    (project / f"{session_id}.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")


CLEAN = [("Read", {"file_path": "runs/mutant-pack/FUNC-100/RVF-010.md"}),
         ("Read", {"file_path": "src/backend/app/services/a.py"}),
         ("Read", {"file_path": "src/backend/tests/test_a.py"}),
         ("Read", {"file_path": "ledger/test_cases/UT-100.yaml"}),
         ("Grep", {"pattern": "def ", "path": "src/backend/app"}),
         ("Glob", {"pattern": "**/*.md", "path": "docs/04_Design"}),
         ("Read", {"file_path": "src/backend/.env.example"})]      # 値を含まない雛形は、全Agent共通の禁止の例外


def audit(root: Path, calls, denied=frozenset(), agent=AGENT, sid=SID):
    mod = load(root)
    write_transcript(root, sid, calls, denied)
    return mod._audit_readonly_transcript(sid, agent)


# ---------- 検出する側 ----------

@pytest.mark.parametrize("call", [
    ("Bash", {"command": "pytest -q"}),                                       # 許されていない道具
    ("Edit", {"file_path": "src/backend/app/a.py", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": "src/backend/app/a.py", "content": "x"}),
    ("Read", {"file_path": "ledger/review_findings/RVF-010.yaml"}),           # 指摘の仕分け
    ("Read", {"file_path": "ledger/mutants/MUT-001.yaml"}),                   # 過去の変異の結果
    ("Read", {"file_path": "runs/reports/adversary-FUNC-100.yaml"}),
    ("Read", {"file_path": "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-100.md"}),
    ("Read", {"file_path": "records/history/notes.md"}),                      # 案件ごとの記録（任意の参照先）
    ("Read", {"file_path": "src/backend/.env"}),                              # 全Agent共通の禁止
    ("Grep", {"pattern": "queue_mutation"}),                                  # pathの省略（リポジトリ全体）
    ("Grep", {"pattern": "x", "path": "ledger"}),                             # 禁止の場所を含む親
    ("Glob", {"pattern": "**/*.yaml", "path": "runs"}),
    ("Grep", {"pattern": "x", "path": "docs/../ledger/review_findings"}),     # .. で戻った先
])
def test_every_forbidden_call_is_found(repo, call):
    status, findings = audit(repo, CLEAN + [call])
    assert status == "violation", call
    assert len(findings) == 1, findings


def test_a_call_recorded_twice_is_counted_once(repo):
    # 本物の会話記録では、同じ呼び出し（同じ id）が2行に記録される
    mod = load(repo)
    write_transcript(repo, SID, CLEAN + [("Read", {"file_path": "ledger/mutants/MUT-001.yaml"})])
    path = next((Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects").glob(f"*/{SID}.jsonl"))
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines + lines), encoding="utf-8")
    status, findings = mod._audit_readonly_transcript(SID, AGENT)
    assert status == "violation" and len(findings) == 1, findings


def test_an_absolute_path_is_judged_like_a_relative_one(repo):
    status, findings = audit(repo, CLEAN + [("Read", {"file_path": str(repo / "ledger" / "review_findings" / "RVF-010.yaml")})])
    assert status == "violation" and "ledger/review_findings/RVF-010.yaml" in findings[0]


# ---------- 確かめられない側（「問題なし」にしない） ----------

def test_no_session_id_is_unavailable(repo):
    status, findings = load(repo)._audit_readonly_transcript(None, AGENT)
    assert status == "unavailable"


def test_a_missing_transcript_is_unavailable(repo):
    status, findings = load(repo)._audit_readonly_transcript("dddd4444-0000-0000-0000-000000000004", AGENT)
    assert status == "unavailable"


def test_a_transcript_without_tool_calls_is_unavailable(repo):
    # 書き手は少なくとも入力のパックを読む。呼び出しが1件も無い記録は、取り違えか空
    status, findings = audit(repo, [])
    assert status == "unavailable"


def test_an_agent_not_defined_as_read_only_is_unavailable(repo):
    # 読み取り専用でない定義（dev-worker）や未定義の名前で、禁止の一覧を組み立てない
    for agent in ("dev-worker", "no-such-agent"):
        status, findings = audit(repo, CLEAN, agent=agent)
        assert status == "unavailable", agent


# ---------- 正常な記録 ----------

def test_a_clean_transcript_passes(repo):
    status, findings = audit(repo, CLEAN)
    assert (status, findings) == ("ok", [])


# ---------- 決定の波及の書き手（decision-propagator）：同じ監査の仕組みを、別のエージェントの定義で ----------

PROPAGATOR = "decision-propagator"
PROPAGATOR_CLEAN = [("Read", {"file_path": "runs/propagation/DEC-XXX/decisions.md"}),
                    ("Read", {"file_path": "docs/04_Design/01_Basic/example.md"}),
                    ("Read", {"file_path": ".claude/reference/文書フレームワーク.md"}),
                    ("Grep", {"pattern": "DEC-XXX", "path": "docs"})]


@pytest.mark.parametrize("call", [
    ("Bash", {"command": "python tools/ledger.py propagate-apply DEC-XXX"}),
    ("Edit", {"file_path": "docs/a.md", "old_string": "a", "new_string": "b"}),
    ("Read", {"file_path": "src/backend/app/services/a.py"}),                 # 製品コード
    ("Read", {"file_path": "ledger/review_findings/RVF-010.yaml"}),           # 過去の指摘
    ("Read", {"file_path": "records/history/notes.md"}),                      # 案件ごとの答え合わせの記録
    ("Grep", {"pattern": "DEC-XXX"}),                                         # pathの省略
])
def test_every_forbidden_call_of_the_propagator_is_found(repo, call):
    status, findings = audit(repo, PROPAGATOR_CLEAN + [call], agent=PROPAGATOR)
    assert status == "violation", call
    assert len(findings) == 1, findings


def test_a_clean_transcript_of_the_propagator_passes(repo):
    assert audit(repo, PROPAGATOR_CLEAN, agent=PROPAGATOR) == ("ok", [])


def test_an_attempt_the_hook_denied_is_not_counted(repo):
    # Hookが拒否した試み（結果がエラー）は、読めていないので数えない
    calls = CLEAN + [("Read", {"file_path": "ledger/review_findings/RVF-010.yaml"})]
    status, findings = audit(repo, calls, denied={len(CLEAN)})
    assert (status, findings) == ("ok", [])
