# この案件の変換器（案件側の`scripts/code_checks/`）が、案件の正解データに合格し続けるかの回帰テスト。
#
# 変換器と正解データは案件側にあり、別案件へコピーする単位（`.claude/`・`tools/`）には入らない。変換器が無い案件では、このテストは飛ばす。
# 実際の`ledger.py adapter-test`を、この案件の`project_scope.yaml`・ソースに対して動かす（規約：tools/adapter_conventions.md）。
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "scripts" / "code_checks" / "fixtures"

CASES = [(c, k) for c in ("backend", "frontend") for k in ("test_references", "symbol_index") if (FIXTURES / c / k).is_dir()]


@pytest.mark.skipif(not CASES, reason="この案件に変換器の正解データ（scripts/code_checks/fixtures）が無い")
@pytest.mark.parametrize("component, kind", CASES)
def test_the_projects_adapters_pass_their_fixtures(component, kind):
    if component == "frontend" and not (ROOT / "src" / "frontend" / "node_modules" / "typescript").is_dir():
        pytest.skip("frontendの依存（node_modules/typescript）が入っていない")
    if component == "frontend" and not shutil.which("node"):
        pytest.skip("nodeが無い")
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "ledger.py"), "adapter-test", "--kind", kind, "--component", component,
         "--fixtures", str(FIXTURES / component / kind)],
        cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr


BACKEND_ADAPTER = ROOT / "scripts" / "code_checks" / "python_adapter.py"
ASYNC_SAMPLES = ["src/backend/app/common/employee_client.py",   # async def：bulk_fetch・check_connectivity
                 "src/backend/app/common/database.py"]          # 同期の def：get_database_url・get_engine（デコレーターつき）


@pytest.mark.skipif(not BACKEND_ADAPTER.exists() or not all((ROOT / p).exists() for p in ASYNC_SAMPLES),
                    reason="この案件にbackendの変換器・見本が無い")
def test_the_python_adapter_marks_async_functions_in_the_signature():
    # 規約（tools/adapter_conventions.md の symbol_index）：戻り値の型で非同期と分からない言語は、署名の先頭に「async 」を付ける。
    # 適合テスト（adapter-test）は署名を比べないため、ここで確かめる
    import json
    import os
    result = subprocess.run([sys.executable, str(BACKEND_ADAPTER), "symbols", *ASYNC_SAMPLES], cwd=ROOT, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=120, env={**os.environ, "PYTHONUTF8": "1"})
    assert result.returncode == 0, result.stderr
    sigs = {s["name"]: s.get("signature", "") for s in json.loads(result.stdout)["symbols"] if s["kind"] == "function"}
    assert sigs["bulk_fetch"].startswith("async (")
    assert sigs["check_connectivity"].startswith("async (")
    assert sigs["get_database_url"].startswith("(")          # 同期の関数には付けない
    assert sigs["get_engine"].startswith("(")
