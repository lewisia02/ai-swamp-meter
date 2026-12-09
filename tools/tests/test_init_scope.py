# ledger.py init-scope（定義書 1.7 から project_scope.yaml の雛形を作る。環境準備フェーズの実行計画 順3）の回帰テスト。
#
# 止める入力（古い形の 1.7・節が無い・列が無い・名前がキーにならない・名前の重なり・雛形に置き換える行が無い）では、何も書かない。
# 既にある project_scope.yaml は上書きしない。作った雛形は、言語プロファイルの commands をそのまま写し、雛形のコメントを残す。
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import TOOLS_DIR, copy_tools, load_ledger

REAL_ROOT = TOOLS_DIR.parent

NEW_FORM = """# 定義書

## 1.7 技術構成

### コンポーネント

| コンポーネント | 役割 | 言語 | フレームワーク |
|---|---|---|---|
| web | Web画面 | TypeScript | Next.js |
| api | API | python | FastAPI |
| tool | CLI | Go | 未定 |
| batch | Batch | 未定 | 未定 |

### データベース

| 種類 |
|---|
| PostgreSQL |

## 1.8 技術・開発上の制約

なし
"""

OLD_FORM = """## 1.7 技術構成

| 区分 | 内容 |
|---|---|
| Frontend | Next.js / React / TypeScript |
| Backend | FastAPI / Python |

## 1.8 技術・開発上の制約
"""


@pytest.fixture()
def repo(tmp_path):
    copy_tools(tmp_path / "tools")
    (tmp_path / ".claude" / "hooks").mkdir(parents=True)
    shutil.copy(REAL_ROOT / ".claude" / "hooks" / "check_environment.py", tmp_path / ".claude" / "hooks" / "check_environment.py")
    return tmp_path


def _definition(root: Path, text: str) -> Path:
    path = root / "docs" / "00_ProjectInfo" / "プロジェクト定義書.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace")


def _profile(name: str) -> dict:
    return yaml.safe_load((TOOLS_DIR / "env_profiles" / f"{name}.yaml").read_text(encoding="utf-8"))


# --- 作る -------------------------------------------------------------------------------------------


def test_writes_components_from_the_table_with_the_profile_commands(repo):
    _definition(repo, NEW_FORM)

    proc = _ledger(repo, "init-scope")

    assert proc.returncode == 0, proc.stderr
    scope = yaml.safe_load((repo / "project_scope.yaml").read_text(encoding="utf-8"))
    components = scope["test_runner"]["components"]
    assert list(components) == ["web", "api", "tool", "batch"]                       # 表の順
    assert components["web"] == {"cwd": "src/web", "commands": _profile("typescript")["commands"]}
    assert components["api"] == {"cwd": "src/api", "commands": _profile("python")["commands"],   # 言語の大文字・小文字は区別しない
                                 "no_tests_exit_code": 5}                                         # プロファイルにあれば写す（TypeScript には無い）
    assert components["tool"] == {"cwd": "src/tool"}                                  # プロファイルの無い言語：commands を作らない
    assert components["batch"] == {"cwd": "src/batch"}                                # 未定
    assert scope["test_runner"]["default_component"] == "web"                         # プロファイルのある最初のもの
    assert "tool：言語「Go」の言語プロファイルが無い" in proc.stdout
    lines = proc.stdout.splitlines()
    tool_note = next(line for line in lines if "tool：" in line)
    batch_note = next(line for line in lines if "batch：言語「未定」" in line)
    assert "先に仕組みのリポジトリで作ってもらうか、手で書くかを選ぶ（/00-project-setup で選ぶ" in tool_note   # 道は2つ
    assert "/00-project-setup" not in batch_note                                     # 未定は、決まってから


def test_default_component_skips_leading_components_without_a_profile(repo):
    _definition(repo, "## 1.7 技術構成\n\n### コンポーネント\n\n| コンポーネント | 役割 | 言語 | フレームワーク |\n|---|---|---|---|\n"
                      "| tool | CLI | Go | 未定 |\n| api | API | Python | FastAPI |\n")

    assert _ledger(repo, "init-scope").returncode == 0

    scope = yaml.safe_load((repo / "project_scope.yaml").read_text(encoding="utf-8"))
    assert scope["test_runner"]["default_component"] == "api"


def test_keeps_the_rest_of_the_template_including_comments(repo):
    _definition(repo, NEW_FORM)
    template = (repo / "tools" / "project_scope.template.yaml").read_text(encoding="utf-8")

    assert _ledger(repo, "init-scope").returncode == 0

    text = (repo / "project_scope.yaml").read_text(encoding="utf-8")
    scope = yaml.safe_load(text)
    assert {k: v for k, v in scope.items() if k != "test_runner"} == \
        {k: v for k, v in yaml.safe_load(template).items() if k != "test_runner"}
    kept = [line for line in template.splitlines() if line.startswith("#")]
    assert kept and all(line in text for line in kept)                                # 先頭のコメントは全部残る
    assert "データベース（定義書 1.7）：PostgreSQL" in text
    assert "commands：言語「Go」の言語プロファイルが無いため、作らなかった。先に仕組みのリポジトリで作ってもらうか" in text


def test_the_written_scope_is_what_check_env_then_reports_on(repo):
    """雛形のコメントが案内するとおり、仮の cwd とプロファイルの無いコンポーネントを、check-env が知らせる。"""
    _definition(repo, NEW_FORM)
    assert _ledger(repo, "init-scope").returncode == 0

    proc = _ledger(repo, "check-env", "--stage", "presence")

    assert proc.returncode == 1
    assert "tool：使う道具：未定義" in proc.stdout and "batch：使う道具：未定義" in proc.stdout
    assert "作業場所：まだありません" in proc.stdout          # 雛形のコメントと init-scope の案内の言葉
    text = (repo / "project_scope.yaml").read_text(encoding="utf-8")
    assert "「作業場所：まだありません」と知らせる" in text


# --- 止める・書かない -------------------------------------------------------------------------------


@pytest.mark.parametrize("text, message", [
    (OLD_FORM, "古い形（区分ごとの表）"),
    ("## 1.8 制約\n", "「## 1.7」の節がありません"),
    ("## 1.7 技術構成\n\n| 区分 | 値 |\n|---|---|\n| a | b |\n", "「### コンポーネント」がありません"),
    ("## 1.7 技術構成\n\n### コンポーネント\n\n（表なし）\n", "表の行がありません"),
    ("## 1.7 技術構成\n\n### コンポーネント\n\n| コンポーネント | 言語 |\n|---|---|\n| api | Python |\n", "列 役割・フレームワーク がありません"),
    ("## 1.7 技術構成\n\n### コンポーネント\n\n| コンポーネント | 役割 | 言語 | フレームワーク |\n|---|---|---|---|\n| 画面 | Web画面 | TypeScript | 未定 |\n",
     "英字で始まる英数字"),
    ("## 1.7 技術構成\n\n### コンポーネント\n\n| コンポーネント | 役割 | 言語 | フレームワーク |\n|---|---|---|---|\n"
     "| api | API | Python | 未定 |\n| api | Batch | Python | 未定 |\n", "名前が重なっています：api"),
])
def test_stops_without_writing(repo, text, message):
    _definition(repo, text)

    proc = _ledger(repo, "init-scope")

    assert proc.returncode == 1
    assert message in proc.stderr and "何も書いていません" in proc.stderr
    assert not (repo / "project_scope.yaml").exists()


def test_old_form_message_shows_the_new_table_to_add(repo):
    _definition(repo, OLD_FORM)

    proc = _ledger(repo, "init-scope")

    assert "### コンポーネント" in proc.stderr and "| コンポーネント | 役割 | 言語 | フレームワーク |" in proc.stderr


def test_does_not_overwrite_an_existing_scope(repo):
    _definition(repo, NEW_FORM)
    (repo / "project_scope.yaml").write_text("# 手で直した\nproduct_code_paths: [src/app/**]\n", encoding="utf-8")

    proc = _ledger(repo, "init-scope")

    assert proc.returncode == 1
    assert (repo / "project_scope.yaml").read_text(encoding="utf-8") == "# 手で直した\nproduct_code_paths: [src/app/**]\n"
    assert "既にあるため、書いていません" in proc.stderr
    assert yaml.safe_load(proc.stdout)["test_runner"]["components"]["api"]["cwd"] == "src/api"   # 写す元は画面に出す


def test_writes_to_another_file_with_output(repo):
    _definition(repo, NEW_FORM)

    assert _ledger(repo, "init-scope", "--output", "draft.yaml").returncode == 0
    assert (repo / "draft.yaml").is_file() and not (repo / "project_scope.yaml").exists()


def test_stops_when_the_template_lacks_the_lines_to_replace(repo):
    mod = load_ledger(repo / "tools" / "ledger.py")
    template = (repo / "tools" / "project_scope.template.yaml").read_text(encoding="utf-8")

    with pytest.raises(mod.InitScopeError, match="置き換える行"):
        mod.render(NEW_FORM, template.replace("  components: {}", "  components: {}  # 変えた"))


# --- 1.12 開発の基盤 -----------------------------------------------------------------------------------


def _foundation(**values: str) -> str:
    """1.12 の表（フォームが出す形）。値を渡した項目だけ行を作る。"""
    rows = "".join(f"| {k} | {v} |\n" for k, v in values.items())
    return NEW_FORM + f"\n## 1.12 開発の基盤\n\n| 項目 | 内容 |\n|---|---|\n{rows}\n> 秘密は書かない。\n"


FULL = {"リポジトリの置き場所": "GitHub", "リポジトリのURL": "https://github.com/example/repo", "主ブランチ名": "main",
        "チケット管理": "Azure DevOps", "チケット管理のホスト名": "dev.azure.com", "開発の記録の送信": "送る"}


def _git_answers(remote: str | None = "https://github.com/example/repo.git", branch: str | None = "main"):
    answers = {("remote", "get-url", "origin"): remote, ("branch", "--show-current"): branch}
    return lambda args: answers[tuple(args)]


@pytest.fixture(scope="module")
def mod():
    return load_ledger(TOOLS_DIR / "ledger.py")


@pytest.fixture(scope="module")
def template():
    return (TOOLS_DIR / "project_scope.template.yaml").read_text(encoding="utf-8")


def _render(mod, template, git=None, **values):
    text, notes = mod.render(_foundation(**values), template, git or _git_answers())
    return yaml.safe_load(text), notes


def test_foundation_writes_branch_hosts_and_telemetry(mod, template):
    scope, notes = _render(mod, template, **FULL)

    assert scope["integration_branch"] == "main"
    assert scope["network_allow"] == [{"host": "github.com", "agents": ["main"]}, {"host": "dev.azure.com", "agents": ["main"]}]
    assert scope["telemetry"] == {"send": True}
    assert any(".env.telemetry に書き" in n for n in notes)
    assert not any("違います" in n or "確かめられません" in n for n in notes)


@pytest.mark.parametrize("choice, expected", [("送る", {"send": True}), ("送らない", {"send": False}), ("未定", None)])
def test_telemetry_follows_the_choice(mod, template, choice, expected):
    scope, notes = _render(mod, template, **{**FULL, "開発の記録の送信": choice})

    assert scope.get("telemetry") == expected
    assert any("telemetry を書いていません" in n for n in notes) == (expected is None)


@pytest.mark.parametrize("url, host", [
    ("https://github.com/example/repo", "github.com"),
    ("https://GitHub.com:8443/example/repo", "github.com"),          # ポートは除き、小文字にする
    ("git@gitlab.example.com:group/repo.git", "gitlab.example.com"),  # git@ホスト:パス の形
])
def test_repository_host_is_read_from_the_url(mod, template, url, host):
    scope, _ = _render(mod, template, _git_answers(remote=url), **{**FULL, "リポジトリのURL": url, "チケット管理": "使わない"})

    assert scope["network_allow"] == [{"host": host, "agents": ["main"]}]


@pytest.mark.parametrize("url", ["github.com/example/repo", "example/repo", "https://", "file:///c/repo"])
def test_unreadable_repository_url_is_not_written(mod, template, url):
    """誤って通す入力：スキームの無いURL・パスだけ・ホストの無いURLを、ホストとして書かない。"""
    scope, notes = _render(mod, template, **{**FULL, "リポジトリのURL": url, "チケット管理": "使わない"})

    assert "network_allow" not in scope
    assert any("ホストを読めない" in n for n in notes)


@pytest.mark.parametrize("ticket_host", ["dev.azure.com/org", "https://dev.azure.com", "dev.azure.com:443", "dev azure"])
def test_ticket_host_must_be_a_bare_host(mod, template, ticket_host):
    scope, notes = _render(mod, template, **{**FULL, "チケット管理のホスト名": ticket_host})

    assert scope["network_allow"] == [{"host": "github.com", "agents": ["main"]}]
    assert any("ホスト名だけ" in n for n in notes)


@pytest.mark.parametrize("ticket", ["使わない", "未定"])
def test_ticket_host_is_ignored_when_tickets_are_not_used(mod, template, ticket):
    scope, notes = _render(mod, template, **{**FULL, "チケット管理": ticket})

    assert scope["network_allow"] == [{"host": "github.com", "agents": ["main"]}]
    assert not any("AZURE_DEVOPS" in n for n in notes)


def test_same_host_is_written_once(mod, template):
    scope, _ = _render(mod, template, **{**FULL, "チケット管理": "GitHub Issues", "チケット管理のホスト名": "GitHub.com"})

    assert scope["network_allow"] == [{"host": "github.com", "agents": ["main"]}]


def test_git_differences_are_reported_not_fixed(mod, template):
    _, notes = _render(mod, template, _git_answers(remote="https://gitlab.com/x/y.git", branch="master"), **FULL)

    assert any("「github.com」と、git remote（origin）のホスト「gitlab.com」が違います" in n for n in notes)
    assert any("今のブランチ「master」は、主ブランチ「main」と違います" in n for n in notes)


def test_git_failure_is_reported_as_unchecked_not_as_absent(mod, template):
    scope, notes = _render(mod, template, _git_answers(remote=None, branch=None), **FULL)

    assert scope["integration_branch"] == "main"
    assert any("git remote（origin）を確かめられませんでした" in n for n in notes)
    assert any("今のブランチを確かめられませんでした" in n for n in notes)


@pytest.mark.parametrize("branch", ["-main", "main branch", "主"])
def test_branch_that_is_not_a_branch_name_is_not_written(mod, template, branch):
    scope, notes = _render(mod, template, **{**FULL, "主ブランチ名": branch})

    assert "integration_branch" not in scope
    assert any("ブランチ名の形でない" in n for n in notes)


def test_undecided_values_write_nothing(mod, template):
    scope, notes = _render(mod, template, **{k: "未定" for k in FULL})

    assert not {"integration_branch", "network_allow", "telemetry"} & set(scope)


def test_definition_without_1_12_writes_none_of_the_foundation_keys(mod, template):
    text, notes = mod.render(NEW_FORM, template, _git_answers())

    assert not {"integration_branch", "network_allow", "telemetry"} & set(yaml.safe_load(text))
    assert any("「## 1.12」（開発の基盤）がありません" in n for n in notes)


def test_stops_when_the_template_already_has_an_active_foundation_key(mod, template):
    with pytest.raises(mod.InitScopeError, match="既にあります"):
        mod.render(_foundation(**FULL), template + "\nintegration_branch: develop\n", _git_answers())


def test_cli_reads_1_12_and_reports_git_it_could_not_check(repo):
    """origin の無いリポジトリ：食い違いは「確かめられなかった」と知らせ、書く値は変わらない。
    （一時の場所の上の階層が git の管理下のことがあるため、自分で git init して、外のリポジトリを読まない）"""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    _definition(repo, _foundation(**FULL))

    proc = _ledger(repo, "init-scope")

    assert proc.returncode == 0, proc.stderr
    scope = yaml.safe_load((repo / "project_scope.yaml").read_text(encoding="utf-8"))
    assert scope["integration_branch"] == "main" and scope["telemetry"] == {"send": True}
    assert "git remote（origin）を確かめられませんでした" in proc.stdout


# --- 取り決めの側 -------------------------------------------------------------------------------------


def test_the_template_has_the_lines_to_replace():
    mod = load_ledger(TOOLS_DIR / "ledger.py")
    template = (TOOLS_DIR / "project_scope.template.yaml").read_text(encoding="utf-8")

    assert template.count(mod.TEMPLATE_DEFAULT_LINE) == 1 and template.count(mod.TEMPLATE_COMPONENTS_LINE) == 1


@pytest.mark.parametrize("path", sorted((TOOLS_DIR / "env_profiles").glob("*.yaml")), ids=lambda p: p.name)
def test_each_profile_has_a_language_and_junit_for_test_commands(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert isinstance(data["language"], str) and data["language"]
    assert {"language", "commands"} <= set(data) <= {"language", "commands", "no_tests_exit_code"}   # 版・cwd・変換器は持たない（README）
    if "no_tests_exit_code" in data:
        assert type(data["no_tests_exit_code"]) is int and data["no_tests_exit_code"] != 0
    for kind in ("unit_test", "integration_test"):
        if kind in data["commands"]:
            assert any("{junit}" in str(a) for a in data["commands"][kind]), (path.name, kind)
