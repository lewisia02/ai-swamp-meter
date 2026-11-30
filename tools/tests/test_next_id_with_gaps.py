# ledger.py の自動採番（Evidence・Execution attempt・Review Finding）が、欠番があっても
# 既存ファイルと衝突しない番号を返すことの回帰テスト。
#
# 件数（len(glob(...))）で次の番号を決めると、番号の欠番（削除・再登録等で発生する）が
# あるだけで、まだ使われていない番号ではなく既存ファイルと同じ番号を返し、上書きしてしまう
# （実データで、別Taskの検証が既存Evidenceを上書きする形で発覚した）。
# 最大番号+1で決めれば、欠番があっても衝突しない。
#
# 各テストは新規のPythonプロセスでledger.pyをimportする（`python -c`）ため、sys.modulesの
# キャッシュを気にせず、コピー先（tmp_path）を自身のREPO_ROOTとして正しく解決する。
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def fake_repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)

    subprocess.run(
        [sys.executable, str(tools_dst / "ledger.py"), "init"],
        cwd=tmp_path, check=True, capture_output=True, encoding="utf-8",
    )
    return tmp_path, tools_dst / "ledger.py"


def _write_yaml(path: Path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def _run_snippet(ledger_py: Path, tmp_path: Path, expr: str) -> str:
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ledger_py.parent)!r})
        sys.path.append({str(Path(__file__).resolve().parent)!r})
        import ledger
        from conftest import add_package_names
        add_package_names(ledger)
        print({expr})
    """)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


def test_next_evidence_num_skips_gap_left_by_deleted_file(fake_repo):
    tmp_path, ledger_py = fake_repo
    evidence_dir = tmp_path / "ledger" / "evidence"

    # EVD-001〜005を作り、001〜003を削除する（欠番の再現：件数=2件、最大番号=005）。
    for n in range(1, 6):
        _write_yaml(evidence_dir / f"EVD-{n:03d}.yaml", {
            "evidence_id": f"EVD-{n:03d}", "claim": "DUMMY-C01", "subject_revision": "abc123",
            "method": "automated_test", "source": "dummy", "result": "passed",
            "artifact_refs": [], "validity": "valid", "related_checklist_id": "DUMMY-C01",
        })
    for n in range(1, 4):
        (evidence_dir / f"EVD-{n:03d}.yaml").unlink()

    out = _run_snippet(ledger_py, tmp_path, "ledger._next_evidence_num()")
    # 件数（2）+1=3 ならEVD-003（既存の004・005より前の番号を再利用してしまう危険な値）。
    # 最大番号（5）+1=6が正しい。
    assert out == "6", f"expected 6 (max+1), got {out} (len+1 would be 3)"


def test_next_attempt_skips_gap_left_by_deleted_file(fake_repo):
    tmp_path, ledger_py = fake_repo
    exec_dir = tmp_path / "ledger" / "executions"

    for n in range(1, 4):
        _write_yaml(exec_dir / f"EXEC-DEV-100-01-{n:02d}.yaml", {
            "execution_id": f"EXEC-DEV-100-01-{n:02d}", "task_id": "DEV-100-01",
            "attempt": n, "status": "failed",
        })
    (exec_dir / "EXEC-DEV-100-01-01.yaml").unlink()

    out = _run_snippet(ledger_py, tmp_path, 'ledger._next_attempt("DEV-100-01")')
    # 件数（2）+1=3 なら既存のEXEC-DEV-100-01-03と衝突する。最大番号（3）+1=4が正しい。
    assert out == "4", f"expected 4 (max+1), got {out} (len+1 would collide with attempt 3)"


def test_counted_attempts_excludes_cancelled(fake_repo):
    # プロキシ接続エラー等で実装作業に一切着手できないまま打ち切られた実行（status=cancelled）は、
    # max_attemptsの算入対象から除外する。
    tmp_path, ledger_py = fake_repo
    exec_dir = tmp_path / "ledger" / "executions"

    _write_yaml(exec_dir / "EXEC-DEV-100-01-01.yaml", {
        "execution_id": "EXEC-DEV-100-01-01", "task_id": "DEV-100-01",
        "attempt": 1, "status": "cancelled",
    })
    _write_yaml(exec_dir / "EXEC-DEV-100-01-02.yaml", {
        "execution_id": "EXEC-DEV-100-01-02", "task_id": "DEV-100-01",
        "attempt": 2, "status": "cancelled",
    })
    _write_yaml(exec_dir / "EXEC-DEV-100-01-03.yaml", {
        "execution_id": "EXEC-DEV-100-01-03", "task_id": "DEV-100-01",
        "attempt": 3, "status": "failed",
    })

    out = _run_snippet(ledger_py, tmp_path, 'ledger._counted_attempts("DEV-100-01")')
    assert out == "1", f"expected 1 (cancelled x2 excluded), got {out}"
