"""ledger.py init-scope：プロジェクト定義書.md の 1.7 から、project_scope.yaml の雛形を作る（環境準備フェーズ）。

最初の基準は、フォームが出力した定義書.md（人が手で直したものを含む）。作った後は、機械が読む値の正本は project_scope.yaml。
1.7 の取り決め（フォームが固定で出す。フォームの出力との突き合わせはテストにある）：

    ### コンポーネント
    | コンポーネント | 役割 | 言語 | フレームワーク |

言語に言語プロファイル（tools/env_profiles/<言語>.yaml）があれば、commands の雛形を写す。無い言語・「その他」・「未定」は
commands を作らず、手で書くと書き添える。作業場所（cwd）は仮に src/<名前> とする（決めるのは開発ルールのディレクトリ構成）。
雛形の文章（tools/project_scope.template.yaml）は、コメントを残すため、2行（default_component・components）だけを置き換える。

1.12 開発の基盤（「| 項目 | 内容 |」の表）があれば、integration_branch（主ブランチ名）・network_allow（リポジトリのURLと
チケット管理のホスト名。agents は main だけ）・telemetry.send（開発の記録の送信）を、雛形の末尾に足す。git remote・今のブランチとの
食い違いは知らせるだけ（書き換えない）。1.12 の無い定義書は、これらを書かずに進む。秘密は 1.12 にも project_scope.yaml にも書かない。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import yaml

from ledgerlib.paths import PROJECT_SCOPE_FILE, REPO_ROOT, TOOLS_DIR
from ledgerlib.text import _cells

DEFINITION_FILE = REPO_ROOT / "docs" / "00_ProjectInfo" / "プロジェクト定義書.md"   # 00-project-setup が固定で参照する置き場所
TEMPLATE_FILE = TOOLS_DIR / "project_scope.template.yaml"
PROFILE_DIR = TOOLS_DIR / "env_profiles"

# 1.7 の取り決め（フォームとの契約）
COMPONENTS_HEADING = "### コンポーネント"
DATABASE_HEADING = "### データベース"
COMPONENT_COLUMNS = ("コンポーネント", "役割", "言語", "フレームワーク")
# 雛形の中で置き換える2行（無ければ止める。雛形を変えたら、ここも直す）
TEMPLATE_DEFAULT_LINE = '  default_component: ""  # componentsのキーのいずれか'
TEMPLATE_COMPONENTS_LINE = "  components: {}"
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_UNDECIDED = ("未定", "")
# プロファイルの無い言語の案内（道は2つ。選ぶ場は /00-project-setup の Step 1。手順の正本は tools/env_profiles/README.md）
NO_PROFILE_ROUTES = ("先に仕組みのリポジトリで作ってもらうか、手で書くかを選ぶ（/00-project-setup で選ぶ。手順は tools/env_profiles/README.md）")
# 下書きから入り、人がまだ確かめていない欄の節（フォームとの契約）。行があれば止める（/00-project-setup の Step 1 も止まる）
DRAFT_UNCONFIRMED_HEADING = "下書きから入り、確かめていない欄"

# 1.12 の取り決め（フォームとの契約）：「| 項目 | 内容 |」の表。項目名は次のとおり
FOUNDATION_SECTION = "1.12"
FOUNDATION_ITEMS = ("リポジトリの置き場所", "リポジトリのURL", "主ブランチ名", "チケット管理", "チケット管理のホスト名", "開発の記録の送信")
TELEMETRY_CHOICES = {"送る": True, "送らない": False}     # それ以外（未定）は telemetry を書かない
TICKET_NOT_USED = "使わない"
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*")
_BRANCH_RE = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._/-]*")
_SCP_RE = re.compile(r"[^@/\s]+@([^:/\s]+):")                  # git@host:path の形
GIT_TIMEOUT = 15

GitRunner = Callable[[list[str]], str | None]


def _scope_git(args: list[str]) -> str | None:
    """git の出力（前後の空白を除く）。失敗・git が無いときは None（呼び出し側が「確かめられなかった」と知らせる）。"""
    try:
        proc = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


class InitScopeError(Exception):
    """定義書・雛形が読めない（何も書かずに止める）。"""


def _section(text: str, number: str) -> str | None:
    """「## <number> 」の節の本文（次の「## 」の手前まで）。無ければ None。"""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"## {number} ") or line.strip() == f"## {number}":
            body = []
            for rest in lines[i + 1:]:
                if rest.startswith("## "):
                    break
                body.append(rest)
            return "\n".join(body)
    return None


def _subsection(section: str, heading: str) -> str | None:
    lines = section.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == heading:
            body = []
            for rest in lines[i + 1:]:
                if rest.startswith("### "):
                    break
                body.append(rest)
            return "\n".join(body)
    return None


def _table(body: str) -> list[dict[str, str]]:
    """本文の最初の表を、見出しの名前 → 値の行の並びにする。区切りの行（|---|）は飛ばす。"""
    header: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in body.splitlines():
        if not line.lstrip().startswith("|"):
            if header is not None:
                break
            continue
        cells = _cells(line)
        if header is None:
            header = cells
        elif all(re.fullmatch(r":?-+:?", c) for c in cells if c):
            continue
        else:
            rows.append(dict(zip(header, cells)))
    return rows


def _profiles() -> dict[str, dict]:
    """言語（小文字）→ プロファイル。"""
    found = {}
    for path in sorted(PROFILE_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(data.get("language"), str) and isinstance(data.get("commands"), dict):
            found[data["language"].strip().lower()] = data
    return found


def read_components(definition: str) -> tuple[list[dict[str, str]], str | None]:
    """定義書の本文から、(1.7 のコンポーネントの行, データベースの種類)。形が違えば InitScopeError。"""
    section = _section(definition, "1.7")
    if section is None:
        raise InitScopeError("定義書に「## 1.7」の節がありません")
    components = _subsection(section, COMPONENTS_HEADING)
    if components is None:
        if "| 区分 | 内容 |" in section:
            raise InitScopeError(
                "定義書の 1.7 が古い形（区分ごとの表）です。init-scope は、コンポーネントごとの行を読みます。1.7 に次の形を足してください"
                f"（フォームの新しい版が出す形）：\n\n{COMPONENTS_HEADING}\n\n| {' | '.join(COMPONENT_COLUMNS)} |\n|---|---|---|---|\n"
                "| backend | API | Python | FastAPI |\n\n"
                "コンポーネントの名前は、英字で始まる英数字・_・-（project_scope.yaml のキーになる）")
        raise InitScopeError(f"定義書の 1.7 に「{COMPONENTS_HEADING}」がありません")
    rows = _table(components)
    if not rows:
        raise InitScopeError(f"1.7 の「{COMPONENTS_HEADING}」に表の行がありません")
    missing = [c for c in COMPONENT_COLUMNS if c not in rows[0]]
    if missing:
        raise InitScopeError(f"1.7 の「{COMPONENTS_HEADING}」の表に、列 {'・'.join(missing)} がありません（列：{' | '.join(COMPONENT_COLUMNS)}）")
    names = [r["コンポーネント"] for r in rows]
    bad = [n for n in names if not _NAME_RE.fullmatch(n)]
    if bad:
        raise InitScopeError(f"コンポーネントの名前は、英字で始まる英数字・_・-にしてください（project_scope.yaml のキーになる）：{'、'.join(bad)}")
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise InitScopeError(f"コンポーネントの名前が重なっています：{'、'.join(dupes)}")
    database = None
    db_body = _subsection(section, DATABASE_HEADING)
    if db_body is not None:
        db_rows = _table(db_body)
        database = next(iter(db_rows[0].values()), None) if db_rows else None
    return rows, database


def read_foundation(definition: str) -> dict[str, str] | None:
    """1.12 開発の基盤の表（項目 → 内容。「未定」・空は除く）。節が無ければ None（1.12 の無い古い定義書）。"""
    section = _section(definition, FOUNDATION_SECTION)
    if section is None:
        return None
    values = {}
    for row in _table(section):
        item, value = row.get("項目", ""), row.get("内容", "")
        if item in FOUNDATION_ITEMS and value not in _UNDECIDED:
            values[item] = value
    return values


def _host_of_url(url: str) -> str | None:
    """リポジトリのURL（https://host/… か git@host:…）のホスト（小文字）。読めなければ None。"""
    host = urlsplit(url).hostname if "://" in url else None
    if host is None:
        m = _SCP_RE.match(url)
        host = m.group(1) if m else None
    return host.lower() if host and _HOST_RE.fullmatch(host) else None


def foundation_settings(foundation: dict[str, str] | None, git: GitRunner) -> tuple[dict, list[str]]:
    """1.12 から project_scope.yaml に足す値（integration_branch・network_allow・telemetry）と、人への案内。"""
    if foundation is None:
        return {}, [f"定義書に「## {FOUNDATION_SECTION}」（開発の基盤）がありません。integration_branch・network_allow・telemetry は書いていません"
                    "（必要なら手で書く。説明は雛形のコメント）"]
    settings: dict = {}
    notes: list[str] = []
    hosts: list[str] = []
    url = foundation.get("リポジトリのURL")
    if url:
        host = _host_of_url(url)
        if host is None:
            notes.append(f"リポジトリのURL「{url}」からホストを読めないため、network_allow に足していません（https://ホスト/… か git@ホスト:… の形）")
        else:
            hosts.append(host)
            remote = git(["remote", "get-url", "origin"])
            remote_host = _host_of_url(remote) if remote else None
            if remote is None:
                notes.append("git remote（origin）を確かめられませんでした（origin が無いか、git が使えない）。リポジトリのURLとの食い違いは見ていません")
            elif remote_host != host:
                notes.append(f"定義書 1.12 のリポジトリのホスト「{host}」と、git remote（origin）のホスト「{remote_host or remote}」が違います。"
                             "どちらかを直してください（init-scope は git remote を書き換えません）")
    ticket = foundation.get("チケット管理")
    ticket_host = foundation.get("チケット管理のホスト名")
    if ticket and ticket != TICKET_NOT_USED and ticket_host:
        if _HOST_RE.fullmatch(ticket_host):
            hosts.append(ticket_host.lower())
        else:
            notes.append(f"チケット管理のホスト名「{ticket_host}」は、ホスト名だけ（dev.azure.com など。組織・プロジェクト・ポート・https:// を含めない）"
                         "ではないため、network_allow に足していません")
    if hosts:
        settings["network_allow"] = [{"host": h, "agents": ["main"]} for h in dict.fromkeys(hosts)]
    branch = foundation.get("主ブランチ名")
    if branch:
        if _BRANCH_RE.fullmatch(branch):
            settings["integration_branch"] = branch
            current = git(["branch", "--show-current"])
            if current is None:
                notes.append("今のブランチを確かめられませんでした（git が使えない）")
            elif current != branch:
                notes.append(f"今のブランチ「{current or '（ブランチの外）'}」は、主ブランチ「{branch}」と違います。ledger.py run は主ブランチの上でしか動きません"
                             "（主ブランチを作って移るか、定義書 1.12 と integration_branch を直す）")
        else:
            notes.append(f"主ブランチ名「{branch}」はブランチ名の形でないため、integration_branch を書いていません")
    telemetry = TELEMETRY_CHOICES.get(foundation.get("開発の記録の送信", ""))
    if telemetry is None:
        notes.append("開発の記録の送信が未定のため、telemetry を書いていません（決めたら telemetry.send を書く。書かない間は、接続文字列が端末にあり、作業ツリー直下の .env.telemetry に "
                     "TELEMETRY_SEND_FROM_HERE=true があれば送る）")
    else:
        settings["telemetry"] = {"send": telemetry}
        if telemetry:
            notes.append("開発の記録を送る：接続文字列をホーム直下の .env.telemetry に書き（リポジトリには書かない）、"
                         "送る作業ツリーの直下の .env.telemetry に TELEMETRY_SEND_FROM_HERE=true を書き（worktree・複製には写らない）、"
                         "pip install -r tools/requirements-telemetry.txt で部品を入れる。check-env が揃っているかを確かめる")
    if ticket == "Azure DevOps":
        notes.append("Work Item の確認に使う名前（AZURE_DEVOPS_ORG・AZURE_DEVOPS_PROJECT・AZURE_DEVOPS_PAT）は、ホーム直下の .env.telemetry に書く（定義書には書かない）")
    return settings, notes


def _component_block(row: dict[str, str], profile: dict | None) -> list[str]:
    name, language = row["コンポーネント"], row["言語"]
    about = "・".join(v for v in (row.get("役割"), language, row.get("フレームワーク")) if v and v not in _UNDECIDED)
    lines = [f"    {name}:   # {about}" if about else f"    {name}:",
             "      # cwd は仮。開発ルールのディレクトリ構成で決まったら直す（作業場所ができるまで、ledger.py check-env が「作業場所：まだありません」と知らせる）",
             f"      cwd: src/{name}"]
    if profile is None:
        if language in _UNDECIDED:
            lines.append("      # commands：言語が未定のため、作らなかった。手で書く（tools/env_profiles/README.md）")
        else:
            lines.append(f"      # commands：言語「{language}」の言語プロファイルが無いため、作らなかった。{NO_PROFILE_ROUTES}")
        return lines
    dumped = yaml.safe_dump({"commands": profile["commands"]}, allow_unicode=True, sort_keys=False, default_flow_style=None, width=1000)
    lines.append(f"      # commands：言語プロファイル tools/env_profiles の {profile['language']} から写した")
    lines += ["      " + line for line in dumped.rstrip().splitlines()]
    if "no_tests_exit_code" in profile:
        lines.append(f"      no_tests_exit_code: {int(profile['no_tests_exit_code'])}  # テストが0件のときの test_collection の終了コード（check-env が合格に数える）")
    return lines


def unconfirmed_draft_fields(definition: str) -> list[str]:
    """下書き（/00-project-draft）から入り、人がまだ確かめていない欄（「章 欄」の一覧）。節が無ければ空。"""
    section = _section(definition, DRAFT_UNCONFIRMED_HEADING)
    if section is None:
        return []
    return [f"{row.get('章', '')} {row.get('欄', '')}".strip() for row in _table(section)]


def render(definition: str, template: str, git: GitRunner = _scope_git) -> tuple[str, list[str]]:
    """(project_scope.yaml の本文, 人への案内)。"""
    unconfirmed = unconfirmed_draft_fields(definition)
    if unconfirmed:
        raise InitScopeError(f"定義書に「{DRAFT_UNCONFIRMED_HEADING}」の行があります（{len(unconfirmed)}件：{'、'.join(unconfirmed)}）。"
                             "定義書フォームで下書きを読み込んだ欄を確かめ（直すか「このままでよい」を押す）、定義書を出力し直してください")
    rows, database = read_components(definition)
    settings, foundation_notes = foundation_settings(read_foundation(definition), git)
    template_lines = template.splitlines()
    if template_lines.count(TEMPLATE_DEFAULT_LINE) != 1 or template_lines.count(TEMPLATE_COMPONENTS_LINE) != 1:
        raise InitScopeError("雛形（tools/project_scope.template.yaml）に、置き換える行（default_component・components）がありません。"
                             "仕組み一式をコピーし直すか、ledgerlib/scope_init.py の取り決めを雛形に合わせてください")
    profiles = _profiles()
    notes: list[str] = []
    block = ["  components:"]
    if database and database not in _UNDECIDED:
        block.append(f"    # データベース（定義書 1.7）：{database}。接続先の環境変数の名前は requires.env か test_env、サーバーは requires.services に書く")
    with_profile = []
    for row in rows:
        profile = profiles.get(row["言語"].strip().lower())
        block += _component_block(row, profile)
        if profile is None:
            notes.append(f"{row['コンポーネント']}：言語「{row['言語'] or '（空）'}」の言語プロファイルが無いため、commands を作りませんでした。"
                         + (NO_PROFILE_ROUTES if row["言語"] not in _UNDECIDED else "言語が決まったら手で書いてください"))
        else:
            with_profile.append(row["コンポーネント"])
    default = (with_profile or [rows[0]["コンポーネント"]])[0]
    # 行ごとに置き換える（同じ文字列を含む別の行・コメントを置き換えない）
    replaced = {TEMPLATE_DEFAULT_LINE: f"  default_component: {default}  # componentsのキーのいずれか",
                TEMPLATE_COMPONENTS_LINE: "\n".join(block)}
    text = "\n".join(replaced.get(line, line) for line in template_lines) + "\n"
    if settings:
        # 雛形では、この3つはコメント（説明）だけ。有効な行が既にあると、足した値と重なる（YAML は後の値で黙って上書きする）
        taken = [k for k in settings if k in (yaml.safe_load(text) or {})]
        if taken:
            raise InitScopeError(f"雛形に、定義書 1.12 から書く項目（{'・'.join(taken)}）が既にあります。雛形を直してください（仕組みの誤り）")
        text += (f"\n# プロジェクト定義書 {FOUNDATION_SECTION}（開発の基盤）から ledger.py init-scope が書いた（説明は上のコメント）\n"
                 + yaml.safe_dump(settings, allow_unicode=True, sort_keys=False, default_flow_style=None, width=1000))
    parsed = yaml.safe_load(text) or {}       # 作ったものが読めること（読めなければ、仕組みの誤り）
    if list(((parsed.get("test_runner") or {}).get("components") or {})) != [r["コンポーネント"] for r in rows]:
        raise InitScopeError("作った雛形の test_runner.components が、定義書のコンポーネントと一致しません（仕組みの誤り）")
    if {k: parsed.get(k) for k in settings} != settings:
        raise InitScopeError("作った雛形の 1.12 の値が、読み取った値と一致しません（仕組みの誤り）")
    notes += foundation_notes
    notes.append("cwd（作業場所）は仮です。開発ルールのディレクトリ構成で決まったら直してください")
    notes.append("python tools/ledger.py check-env で確かめてください。作業場所ができるまでは「作業場所：まだありません」と出ますが、"
                 "コーディング工程の開発ルールまでは正常です（セッション開始では知らせません）。全段の合格は、実装の入口で前提にします")
    return text, notes


def cmd_init_scope(args: argparse.Namespace) -> int:
    definition_path = Path(args.definition) if args.definition else DEFINITION_FILE
    output = Path(args.output) if args.output else PROJECT_SCOPE_FILE
    try:
        definition = definition_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"エラー: 定義書を読めません（{definition_path}：{type(exc).__name__}）", file=sys.stderr)
        return 1
    try:
        text, notes = render(definition, TEMPLATE_FILE.read_text(encoding="utf-8"))
    except InitScopeError as exc:
        print(f"エラー: {exc}（何も書いていません）", file=sys.stderr)
        return 1
    if output.exists():
        # 上書きしない（手で直した値・コメントが消える）。差は人が見て写す
        print(text)
        print(f"\n{output} は既にあるため、書いていません。上に出した雛形から、必要な部分（test_runner.components）を手で写してください。"
              "別のファイルに書くときは --output を使います", file=sys.stderr)
        return 1
    output.write_text(text, encoding="utf-8", newline="\n")
    print(f"{output} を作りました。")
    for note in notes:
        print(f"- {note}")
    return 0
