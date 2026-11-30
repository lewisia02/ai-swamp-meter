# 契約の照合（Test Taskのvalidateの4段め）で、基準のcommitに既にある公開の名前を、契約の外でも認める（記録だけ残す）ことの回帰テスト。
# 認めないと、既存の部品を使うたびに、契約を足す計画の取り直し（敵対検証・再承認）になる。認めるのは、基準のcommitで確かめられた名前だけ。
# 基準を読めないときは、認めない（「無い」として読まない）。
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import patch_ledger
from test_interface_contract import BAD, CONTRACT, LOANS, Harness, converter, ledger  # noqa: F401

REAL_ROOT = Path(__file__).resolve().parents[2]
TS_ADAPTER = REAL_ROOT / "scripts" / "code_checks" / "ts_adapter.js"     # 案件側の変換器。無い案件では、それを使うテストを飛ばす
# 変換器の代役：渡されたファイルの、先頭が _ でない最上位の def・class を、共通の形で出す。渡されたファイルの中身を読むので、
# どの時点の内容を渡されたかが結果に出る（本物の変換器は案件側にあり、コピー単位に無い）。
SYMBOLS_STANDIN = textwrap.dedent('''
    import json, re, sys
    from pathlib import Path
    symbols = []
    for path in sys.argv[2:]:
        for kind, name in re.findall(r"^(def|class) ([A-Za-z]\\w*)", Path(path).read_text(encoding="utf-8"), re.M):
            symbols.append({"path": path, "name": name, "kind": "function" if kind == "def" else "class"})
    print(json.dumps({"symbols": symbols}))
''')


def _refs(*names):
    return [{"file": "src/backend/tests/test_loans.py",
             "imports": [{"path": LOANS, "name": n, "kind": "function"} for n in names], "markers": []}]


# --- 照合（純粋な部分） ----------------------------------------------------------------------------


def test_an_existing_public_name_outside_the_contract_is_allowed_and_recorded():
    found, existing_uses = ledger._contract_reference_findings(CONTRACT, [LOANS], {"loan-submit"}, _refs("cancel_loan"),
                                                               {(LOANS, "cancel_loan")})
    assert found == [] and len(existing_uses) == 1 and "cancel_loan" in existing_uses[0] and "契約の外" in existing_uses[0]


def test_a_name_that_was_not_there_at_the_base_is_still_a_violation():
    found, existing_uses = ledger._contract_reference_findings(CONTRACT, [LOANS], {"loan-submit"}, _refs("cancel_loan", "brand_new"),
                                                               {(LOANS, "cancel_loan")})
    assert len(found) == 1 and "brand_new" in found[0] and len(existing_uses) == 1


def test_an_existing_name_of_another_file_does_not_allow_the_same_name_here():
    found, _ = ledger._contract_reference_findings(CONTRACT, [LOANS], {"loan-submit"}, _refs("cancel_loan"),
                                                   {("src/backend/app/routers/other.py", "cancel_loan")})
    assert len(found) == 1


@pytest.mark.parametrize("existing", [None, set()])
def test_without_a_readable_base_nothing_extra_is_allowed(existing):
    found, existing_uses = ledger._contract_reference_findings(CONTRACT, [LOANS], {"loan-submit"}, _refs("cancel_loan"), existing)
    assert len(found) == 1 and existing_uses == []


def test_the_violation_list_wrapper_keeps_its_old_behaviour():
    assert len(ledger._contract_reference_violations(CONTRACT, [LOANS], {"loan-submit"}, _refs("cancel_loan"))) == 1
    assert ledger._contract_reference_violations(CONTRACT, [LOANS], {"loan-submit"}, _refs("cancel_loan"), {(LOANS, "cancel_loan")}) == []


# --- 基準のcommitの公開の名前（本物のgitと、変換器の代役） ------------------------------------


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=root, check=True, capture_output=True, encoding="utf-8").stdout.strip()


@pytest.fixture()
def base_repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "master")
    (tmp_path / "app").mkdir()
    loans = tmp_path / "app" / "loans.py"
    loans.write_text("def existing_fn():\n    pass\n\n\nclass Existing:\n    pass\n\n\ndef _private():\n    pass\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    # 基準の後に足した名前・新しいファイル（基準には無い）
    loans.write_text(loans.read_text(encoding="utf-8") + "\n\ndef added_later():\n    pass\n", encoding="utf-8")
    (tmp_path / "app" / "new_file.py").write_text("def in_new_file():\n    pass\n", encoding="utf-8")
    # 変換器の道具は、今の作業ツリーにある
    (tmp_path / "symbols_standin.py").write_text(SYMBOLS_STANDIN, encoding="utf-8")
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    component = {"cwd": ".", "commands": {"symbol_index": [sys.executable, "symbols_standin.py", "symbols"]}}
    return tmp_path, base, component


def test_base_public_names_are_read_from_the_base_commit_not_the_working_tree(base_repo):
    _, base, component = base_repo

    names, why = ledger._base_public_names("backend", component, ["app/loans.py", "app/new_file.py"], base)

    assert why is None
    assert names == {("app/loans.py", "existing_fn"), ("app/loans.py", "Existing")}      # 後から足した名前・新しいファイル・非公開は含まない


def test_base_public_names_report_why_when_the_base_or_the_converter_is_unusable(base_repo):
    _, base, component = base_repo

    names, why = ledger._base_public_names("backend", component, ["app/loans.py"], "0" * 40)
    assert names is None and "基準のcommit" in why
    names, why = ledger._base_public_names("backend", {"cwd": ".", "commands": {}}, ["app/loans.py"], base)
    assert names is None and "symbol_index" in why
    broken = {"cwd": ".", "commands": {"symbol_index": [sys.executable, "-c", "import sys; sys.exit(3)"]}}
    names, why = ledger._base_public_names("backend", broken, ["app/loans.py"], base)
    assert names is None and why


def test_a_file_that_did_not_exist_at_the_base_adds_nothing_and_is_not_an_error(base_repo):
    _, base, component = base_repo

    assert ledger._base_public_names("backend", component, ["app/new_file.py"], base) == (set(), None)


@pytest.mark.skipif(not TS_ADAPTER.is_file() or not (REAL_ROOT / "src" / "frontend" / "node_modules" / "typescript").is_dir() or not shutil.which("node"),
                    reason="案件側の変換器（ts_adapter.js）か、frontendの依存（node_modules/typescript）か、nodeが無い")
def test_base_public_names_of_a_typescript_file_are_read_although_the_extracted_place_has_no_node_modules(tmp_path, monkeypatch):
    # 基準のcommitを取り出す一時の場所には node_modules が無い。変換器は、コンポーネントの作業場所の typescript を探して動く
    _git(tmp_path, "init", "-q", "-b", "master")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "Screen.tsx").write_text("export function ExistingScreen(): number {\n  return 1;\n}\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "scripts" / "code_checks").mkdir(parents=True)
    shutil.copy(TS_ADAPTER, tmp_path / "scripts" / "code_checks" / "ts_adapter.js")
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
    component = {"cwd": str(REAL_ROOT / "src" / "frontend"),      # 絶対パスは、REPO_ROOT / cwd でそのまま使われる
                 "commands": {"symbol_index": ["node", "scripts/code_checks/ts_adapter.js", "symbols"]}}

    names, why = ledger._base_public_names("frontend", component, ["web/Screen.tsx"], base)

    assert why is None
    assert names == {("web/Screen.tsx", "ExistingScreen")}


# --- Test Taskの照合に組み込む（変換器・基準の読み取りは差し替え） -----------------------------------


def _check(monkeypatch, tmp_path, base, names_result):
    h = Harness(monkeypatch, tmp_path, command=converter(tmp_path, BAD))      # テストは cancel_loan を使う（契約に無い）
    patch_ledger(monkeypatch, ledger, "_base_public_names", lambda *a: names_result)
    return ledger._contract_check(h.test_task, base)


def test_check_passes_and_records_an_existing_name_when_the_base_has_it(monkeypatch, tmp_path):
    status, detail = _check(monkeypatch, tmp_path, "abc1234", ({(LOANS, "cancel_loan")}, None))
    assert status == "ok" and any("cancel_loan" in d and "契約の外" in d for d in detail)


def test_check_fails_when_the_base_does_not_have_the_name(monkeypatch, tmp_path):
    status, detail = _check(monkeypatch, tmp_path, "abc1234", (set(), None))
    assert status == "ng" and "cancel_loan" in " ".join(detail)


def test_check_fails_and_says_why_when_the_base_cannot_be_read(monkeypatch, tmp_path):
    status, detail = _check(monkeypatch, tmp_path, "abc1234", (None, "symbol_indexが未設定です"))
    text = " ".join(detail)
    assert status == "ng" and "cancel_loan" in text and "読めなかった" in text and "symbol_indexが未設定" in text


def test_check_fails_without_a_base_revision(monkeypatch, tmp_path):
    status, detail = _check(monkeypatch, tmp_path, None, ({(LOANS, "cancel_loan")}, None))
    assert status == "ng"
