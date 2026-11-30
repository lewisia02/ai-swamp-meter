# ledger.py stale の書き換えの範囲の回帰テスト。
#
# - 引数なしは、書き換えずに一覧するだけ（「見るだけ」のつもりの実行で、全 Feature の Evidence を書き換えた事故が3回あった）。
# - 書き換えるのは --feature を付けたときだけで、その Feature の Evidence だけ。
# - git が失敗した Evidence は「変更なし」とせず、「判定できない」として書き換えずに数え、終了コードを1にする。
#
# REPO_ROOT は ledger.py 内で `__file__` から固定されるため、tools/一式を一時ディレクトリへ複写し、
# 独立したLedger・gitリポジトリで検証する（実データを汚さない）。
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, encoding="utf-8", errors="replace",
    ).stdout.strip()


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
    )


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _evidence(evd_id: str, item_id: str, ref: str, revision: str) -> dict:
    return {
        "evidence_id": evd_id,
        "claim": item_id,
        "subject_revision": revision,
        "method": "manual_review",
        "source": "メインセッション：code-review",
        "result": "passed",
        "artifact_refs": [ref],
        "validity": "valid",
        "related_checklist_id": item_id,
    }


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """Feature A・B に Evidence を1件ずつ置き、どちらの対象ファイルも、その後のコミットで変える。"""
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    ledger(tmp_path, "init")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("v = 1\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("v = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "first")
    first = _git(tmp_path, "rev-parse", "HEAD")
    for fid, task_id, ref in (("FUNC-901", "DEV-901-01", "src/a.py"), ("FUNC-902", "DEV-902-01", "src/b.py")):
        _write_yaml(tmp_path / "ledger" / "features" / f"{fid}.yaml", {"feature_id": fid, "status": "executing"})
        _write_yaml(tmp_path / "ledger" / "tasks" / f"{task_id}.yaml", {
            "id": task_id, "feature_id": fid, "status": "completed",
            "checklist": [{"id": f"{task_id}-C01", "required": True, "verified_by": ["review"]}],
        })
    _write_yaml(tmp_path / "ledger" / "evidence" / "EVD-001.yaml", _evidence("EVD-001", "DEV-901-01-C01", "src/a.py", first))
    _write_yaml(tmp_path / "ledger" / "evidence" / "EVD-002.yaml", _evidence("EVD-002", "DEV-902-01-C01", "src/b.py", first))
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "ledger")
    (tmp_path / "src" / "a.py").write_text("v = 2\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("v = 2\n", encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "change")
    return tmp_path


def _validity(repo: Path, evd_id: str) -> str:
    return yaml.safe_load((repo / "ledger" / "evidence" / f"{evd_id}.yaml").read_text(encoding="utf-8"))["validity"]


def _ledger_bytes(repo: Path) -> dict[str, bytes]:
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in sorted((repo / "ledger").rglob("*")) if p.is_file()}


def test_without_feature_lists_but_does_not_write(repo):
    before = _ledger_bytes(repo)
    r = ledger(repo, "stale")
    assert r.returncode == 0, r.stderr
    assert "EVD-001" in r.stdout and "EVD-002" in r.stdout      # 両方の Feature の対象を一覧する
    assert "書き換えていません" in r.stdout
    assert "--feature" in r.stdout                               # 書き換える方法を案内する
    assert _ledger_bytes(repo) == before


def test_with_feature_writes_only_that_features_evidence(repo):
    r = ledger(repo, "stale", "--feature", "FUNC-901")
    assert r.returncode == 0, r.stderr
    e1 = yaml.safe_load((repo / "ledger" / "evidence" / "EVD-001.yaml").read_text(encoding="utf-8"))
    assert e1["validity"] == "stale"
    assert "..HEAD" in e1["stale_reason"] and "src/a.py" in e1["stale_reason"]   # carry-over が受け付ける形
    assert _validity(repo, "EVD-002") == "valid"
    assert "EVD-002" not in r.stdout


def test_written_evidence_can_be_carried_over(repo):
    """段7の手順（stale --feature → carry-over → stale --feature で0件）を、そのとおりに実行して状態が変わること。"""
    assert ledger(repo, "stale", "--feature", "FUNC-901").returncode == 0
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "git logで既知の修正だけと確認")
    assert r.returncode == 0, r.stderr
    r = ledger(repo, "stale", "--feature", "FUNC-901")
    assert r.returncode == 0, r.stderr
    assert "stale化: 0件" in r.stdout


def test_unknown_feature_is_rejected_without_writing(repo):
    before = _ledger_bytes(repo)
    r = ledger(repo, "stale", "--feature", "FUNC-999")
    assert r.returncode == 1
    assert "FUNC-999" in r.stderr
    assert _ledger_bytes(repo) == before


def test_git_failure_is_not_counted_as_unchanged(repo):
    """存在しない subject_revision では git diff が失敗する。今までは「変更なし」として valid のまま残った。"""
    _write_yaml(repo / "ledger" / "evidence" / "EVD-003.yaml",
                _evidence("EVD-003", "DEV-901-01-C01", "src/a.py", "0123456789abcdef0123456789abcdef01234567"))
    r = ledger(repo, "stale", "--feature", "FUNC-901")
    assert r.returncode == 1
    assert "EVD-003" in r.stdout and "判定できません" in r.stdout
    assert _validity(repo, "EVD-003") == "valid"              # 判定できないものは書き換えない
    assert _validity(repo, "EVD-001") == "stale"              # 判定できたものは書き換える
    r = ledger(repo, "stale")
    assert r.returncode == 1
    assert "EVD-003" in r.stdout and "判定できません" in r.stdout


def test_literal_head_revision_is_not_counted_as_unchanged(repo):
    """記録の時に HEAD が取れないと subject_revision は "HEAD" という文字になる。HEAD..HEAD は git が通り、
    いつまでも「変更なし」になるため、判定できないものとして数える。"""
    _write_yaml(repo / "ledger" / "evidence" / "EVD-003.yaml", _evidence("EVD-003", "DEV-901-01-C01", "src/a.py", "HEAD"))
    r = ledger(repo, "stale", "--feature", "FUNC-901")
    assert r.returncode == 1
    assert "EVD-003" in r.stdout and "判定できません" in r.stdout
    assert _validity(repo, "EVD-003") == "valid"


# --- 日本語のパス：git の既定（core.quotepath=true）では、git の出力のパスが "docs/\350..." の形にエスケープされる ---
# 端末のグローバル設定に左右されないよう、一時リポジトリで quotepath を true にしてから確かめる。

def _japanese_evidence(repo: Path, validity: str = "valid") -> Path:
    """日本語の名前の文書を対象にした Evidence（EVD-003）を置き、その後で文書を書き換える（コミットはしない）。"""
    _git(repo, "config", "core.quotepath", "true")
    doc = repo / "docs" / "設計書.md"
    doc.parent.mkdir()
    doc.write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "doc")
    item = "DEV-901-01-C01" if validity == "valid" else "DEV-901-01-C02"   # stale のときは、valid な記録の無い項目にする
    data = _evidence("EVD-003", item, "docs/設計書.md", _git(repo, "rev-parse", "HEAD"))
    if validity == "stale":
        data |= {"validity": "stale", "stale_reason": "x..HEADで対象ファイルが変更された: docs/設計書.md"}
    _write_yaml(repo / "ledger" / "evidence" / "EVD-003.yaml", data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "evidence")
    doc.write_text("v2\n", encoding="utf-8")
    return doc


def test_stale_reason_names_japanese_file_with_quotepath_true(repo):
    _japanese_evidence(repo)
    _git(repo, "commit", "-q", "-am", "doc v2")
    r = ledger(repo, "stale", "--feature", "FUNC-901")
    assert r.returncode == 0, r.stderr
    reason = yaml.safe_load((repo / "ledger" / "evidence" / "EVD-003.yaml").read_text(encoding="utf-8"))["stale_reason"]
    assert "docs/設計書.md" in reason, reason


def test_ledger_passes_unquoted_paths_to_git_text_output(repo):
    """`-z` を使わない git の出力（carry-over の、未コミットの変更の一覧）も、ledger.py が起動時に渡す設定で日本語のまま出る。"""
    _japanese_evidence(repo, validity="stale")      # 文書の変更はコミットしない（未コミットの変更として拒否される）
    r = ledger(repo, "carry-over", "EVD-003", "--checked", "git logで既知の修正だけと確認")
    assert r.returncode == 1
    assert "docs/設計書.md" in r.stderr, r.stderr


def _unquote(repo: Path, env: dict) -> dict:
    code = ("import sys, json; sys.path.insert(0, 'tools'); from ledgerlib.gitops import _unquote_paths_for_children; "
            "env = json.loads(sys.argv[1]); _unquote_paths_for_children(env); _unquote_paths_for_children(env); "
            "print(json.dumps(env))")
    out = subprocess.run([sys.executable, "-c", code, json.dumps(env)], cwd=repo,
                         capture_output=True, encoding="utf-8", check=True).stdout
    return json.loads(out)


@pytest.mark.parametrize(("before", "added_index"), [
    ({}, 0),                                                                                    # 設定が無い
    ({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "x"}, 1),  # 既にある設定は残す
])
def test_unquote_setting_is_added_once_without_dropping_existing_ones(repo, before, added_index):
    env = _unquote(repo, before)
    assert env["GIT_CONFIG_COUNT"] == str(added_index + 1)                 # 2回呼んでも1つだけ足す
    assert env[f"GIT_CONFIG_KEY_{added_index}"] == "core.quotePath"
    assert env[f"GIT_CONFIG_VALUE_{added_index}"] == "false"
    for k, v in before.items():
        if k != "GIT_CONFIG_COUNT":
            assert env[k] == v


def test_unquote_setting_leaves_a_malformed_count_alone(repo):
    """数でない GIT_CONFIG_COUNT は、git がそもそも失敗する。足すと、どの設定が効くか分からなくなるので触らない。"""
    assert _unquote(repo, {"GIT_CONFIG_COUNT": "x"}) == {"GIT_CONFIG_COUNT": "x"}
