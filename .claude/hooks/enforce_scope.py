#!/usr/bin/env python
"""PreToolUse: Agentごとの許可・拒否ルール（.claude/hooks/policy.yaml）を強制するHook。

対象：
- Write・Edit：`ledger/`への直接書込み拒否（全Agent共通）、read_onlyなAgentの書込み拒否、
  dev-worker・testerのallowed_scope／protected_paths強制
- Read・Grep・Glob：Agentごとのforbidden_read_paths拒否（test-decomposition-auditor等）。
  Readはtool_inputのfile_path、Grep・Globはpath（省略時はリポジトリ全体探索）でパスを渡すため
  別々に取り出す。ディレクトリ単位の重なり判定は`path_overlaps_forbidden()`が行う
  （ファイル単位のglob一致だけでは「禁止パスを含む親ディレクトリ」の探索を見逃すため）
- Bash・PowerShell：実行されない文字列（コミットメッセージ・ファイルへ書くヒアドキュメントの本文・echoの文）を除き、
  コマンドを区切ってから判定する（walk_commands）。順に、危険Command（全員deny）→ 再帰削除（対象のパスで判定）
  → gitで変更を失う操作（メインask・サブエージェントdeny）→ .env（メインask・サブエージェントdeny）
  → サブエージェントの書き込み（台帳・仕組み自身はdeny。書ける範囲を持つAgentは、Write・Editと同じ範囲で判定）→ 人が決める承認（ask）
  → テストを見ないWorkerの制限 → メインセッションの書き換え（リポジトリの中はdeny、スクリプト等はask）
  → サブエージェントの外部通信の記録（warn。止めない）。policy.yamlに明示的に定義した
  read_onlyのAgentは、その前に許可リスト（bash_allowed_commands）に一致するコマンドだけを通す
- メインセッションの Write・Edit・NotebookEdit・Read・Grep：台帳の直接の書き換えと .env の読み取りだけ確認（ask）にする

メインセッション（agent_typeがnull）は、上に書いたもの以外は対象外とする。Task Ledgerの正本はledger.py自身が
メインセッションのBashから書き込むため（policy.yamlの前提）。

env_var: 現在実行中のTask IDは環境変数 LEDGER_TASK_ID から取得する
（`ledger.py run` が headless実行の前に設定する）。
ENFORCE_SCOPE_LOG_DIR：hook_log.jsonlの出力先だけを差し替える（既定はCLAUDE_PROJECT_DIR）。
テスト・模擬実行が実運用のログを汚さないためのもので、パス正規化の基準には影響しない。
記録の書き方（1件を1回で書く・秘密の伏せ字・長さの上限・ローテーション）は hook_log.py。

シェルの書き込みの書き込み先（リダイレクト・tee・sed -i・cp・mv・Set-Content・スクリプトの open(…,'w')・write_text 等）は、
Hook の入力の cwd を基準に読む（コマンドの中の cd も追う）。書ける範囲を持つサブエージェントは、書き込み先ごとに
Write・Edit と同じ判定（agent_write_verdict）に掛け、リポジトリの外・読み取れない書き込み先も拒否する（scoped_shell_write_denial）。
既知の隙間：文字列の照合なので、書き込みと読めない操作（python -c の shutil.copy・os.rename・shutil.rmtree、テストの実行が書くもの等）は
止めない。範囲を持つサブエージェントが残した変更は、validate がコミット済みの差分と、コミットしていない変更で見る。

fail closed：PyYAML未導入・policy.yaml破損・
Task YAML破損・想定外の例外は、サブエージェント（agent_typeあり）に対しては拒否する。
メインセッション（agent_typeなし）は、Bash・PowerShellだけ確認（ask）にし、それ以外は通す
（Read・Editまで止めると開発作業そのものが止まるため）。
"""
from __future__ import annotations

import fnmatch
import json
import os
import pathlib
import posixpath
import re
import sys

# 同じディレクトリの共通の部品。Hookとして起動されたとき以外（テスト・模擬実行で読み込むとき）にも読めるように、パスを足す
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hook_log

# ledger.pyがヘッドレス（claude -p）を起動するときに付ける印（tools/ledger.pyの HEADLESS_ENV_VAR と同じ値）
HEADLESS_ENV_VAR = "LEDGER_HEADLESS"

POLICY_FILE = pathlib.Path(__file__).resolve().parent / "policy.yaml"
LEDGER_PROTECTED_SEGMENT = "ledger/"


def project_dir(data: dict) -> str:
    return os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "."


def write_log(data: dict, decision: str, reason: str, rule: str | None = None) -> None:
    """判定を runs/hook_log.jsonl に記録する（書き方・伏せ字・出力先は hook_log.py）。rule は当たった規則の id。"""
    tool_input = data.get("tool_input") or {}
    # 判定したパス・コマンドを記録する（後から判定を照合できるように）。
    judged = (tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
              or tool_input.get("command") or None)
    hook_log.write_record(data, "enforce_scope", judged, decision, reason, rule)


def load_policy() -> dict:
    # yamlのimportはここで行う（モジュール先頭でimportすると、PyYAML未導入環境では
    # スクリプト自体がimport時に例外で落ち、main()のtry/exceptで捕捉できずfail openになる）。
    import yaml
    with POLICY_FILE.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_task_scope(project_root: str) -> dict | None:
    import yaml
    task_id = os.environ.get("LEDGER_TASK_ID")
    if not task_id:
        return None
    task_path = pathlib.Path(project_root) / "ledger" / "tasks" / f"{task_id}.yaml"
    if not task_path.exists():
        return None
    with task_path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_project_scope(project_root: str) -> dict | None:
    """案件固有の値（ディレクトリ構成のパス等）の置き場所。`.claude/`側は直書きせず、
    ワークスペース直下のこのファイル（案件固有、コピーしない）をキー名で参照する。"""
    import yaml
    scope_path = pathlib.Path(project_root) / "project_scope.yaml"
    if not scope_path.exists():
        return None
    with scope_path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def resolve_path_list_source(project_root: str, source: str) -> list[str]:
    """"project_scope.product_code_paths" のような "<ファイル種別>.<フィールド名>" を解決する。
    未知のファイル種別・ファイル不在・フィールド不在は、いずれも空リスト（fail closedではなく、
    forbidden側の追加ソースが引けないだけなので他の判定に影響させない）として扱う。"""
    if not source:
        return []
    file_key, _, field = source.partition(".")
    if file_key != "project_scope":
        return []
    data = load_project_scope(project_root)
    if not data:
        return []
    return data.get(field, []) or []


def normalize_path(file_path: str, root: str) -> str:
    """絶対パス・相対パスのどちらで渡されても、リポジトリルートからの相対パス（posix区切り）に揃える。

    Writeツールのfile_pathは絶対パスで渡される。
    allowed_scope等のパターンはリポジトリ相対で書かれているため、比較前に必ずこれを通す。
    """
    p = pathlib.Path(file_path)
    root_path = pathlib.Path(root).resolve()
    try:
        if p.is_absolute():
            rel = p.resolve().relative_to(root_path)
        else:
            # 相対パスの .. を畳む（畳まずに比べると、"docs/../ledger" で禁止の場所を別の名前で指せる）
            return posixpath.normpath(file_path.replace("\\", "/"))
    except ValueError:
        # リポジトリ配下でない絶対パス（他プロジェクト等）。そのまま返す
        return str(p).replace("\\", "/")
    return str(rel).replace("\\", "/")


RUN_WORK_DIR_ENV = "LEDGER_WORK_DIR"     # run が実行ごとの置き場所を渡す（tools/ledgerlib/paths.py の RUN_WORK_DIR_ENV と同じ名前）
RUN_WORK_DIR_REL = "runs/work"           # その置き場所の親（tools/ledger_rules.yaml の runs_layout.top_level の work/）


def in_run_work_dir(file_path: str, root: str) -> bool:
    """file_path（normalize_path 済み）が、今の実行の置き場所の下か。置き場所は LEDGER_WORK_DIR が指す
    `runs/work/<実行のID>` で、<実行のID> が LEDGER_EXEC_ID と一致するときだけ認める（環境変数が無い・別の場所を指す・
    別の実行の置き場所は、認めない）。置き場所そのもの（ディレクトリ）への書き込みは認めない。"""
    raw = os.environ.get(RUN_WORK_DIR_ENV, "")
    exec_id = os.environ.get("LEDGER_EXEC_ID", "")
    if not raw or not exec_id:
        return False
    work = posixpath.normpath(normalize_path(raw, root))
    if work != f"{RUN_WORK_DIR_REL}/{exec_id}" or exec_id in (".", "..") or "/" in exec_id:
        return False
    target = posixpath.normpath(file_path.replace("\\", "/"))
    return target.startswith(work + "/")


def matches_any(path: str, patterns: list[str]) -> bool:
    normalized = path.replace("\\", "/")
    for pat in patterns:
        pat_norm = pat.replace("\\", "/")
        if fnmatch.fnmatch(normalized, pat_norm) or normalized == pat_norm:
            return True
    return False


def _pattern_root(pattern: str) -> str:
    """globパターンからワイルドカード開始前のディレクトリ部分を取り出す
    （例："ledger/tasks/**" -> "ledger/tasks"、"src/**" -> "src"）。"""
    pat_norm = pattern.replace("\\", "/")
    idx = min((pat_norm.find(c) for c in "*?[" if c in pat_norm), default=len(pat_norm))
    root = pat_norm[:idx].rstrip("/")
    return root


def path_overlaps_forbidden(search_path: str, patterns: list[str]) -> bool:
    """Grep・Globのpath（ディレクトリのことが多い）が、forbidden_read_pathsの
    いずれかと重なるかを判定する。matches_any（ファイル単位のglob一致）だけでは、
    「禁止パスを含む親ディレクトリ」を指定した探索を見逃す
    （例：path="ledger" はforbidden "ledger/tasks/**" に対しfnmatchでは不一致になる）。"""
    normalized = (search_path or "").replace("\\", "/").rstrip("/")
    if normalized in ("", "."):
        # パス省略＝リポジトリ全体探索。forbiddenが1つでもあれば重なるとみなす（fail closed）。
        return bool(patterns)
    if matches_any(normalized, patterns):
        return True
    for pat in patterns:
        root = _pattern_root(pat)
        if not root:
            continue
        # 探索対象がforbiddenディレクトリの内側、またはforbiddenディレクトリそのものを含む親
        if normalized == root or normalized.startswith(root + "/"):
            return True
        if root == normalized or root.startswith(normalized + "/"):
            return True
    return False


def deny(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=True))


def ask(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=True))


def allow(reason: str) -> None:
    """許可を明示的にJSONで返す。

    headless実行は`dontAsk`（Read等の既定許可以外は、明示許可かHookの決定が無い限り拒否する）で動く。
    許可時に何も出力しないと「無決定」として扱われ、Hookで許可したはずのWrite/Edit/Bashまで
    拒否されるため、Hookの決定を常に明示する（公式ドキュメント：dontAskは
    「PreToolUse hookが承認したcall」を明示的な例外として扱う）。"""
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=True))


def fail(data: dict, agent_type: str | None, reason: str) -> None:
    """policy.yaml・PyYAMLの読み込み失敗や想定外の例外を扱う。
    サブエージェント（agent_typeあり）はfail closed（拒否）。メインセッションのBash・PowerShellは確認（ask）にする
    （内部エラーの間は、危険Commandの拒否も効かないため）。メインセッションのそれ以外のツールは今までどおり通す
    （Read・Editまで止めると、作業そのものが止まるため。原因の切り分けはhook_log.jsonlのreasonで行う）。"""
    if agent_type:
        full_reason = (
            f"{agent_type}: 内部エラーのため安全側で拒否します（fail closed）: {reason}。"
            "環境の不備の可能性があります（`pip install -r tools/requirements.txt` を確認してください）"
        )
        respond(data, "deny", full_reason)
    elif data.get("tool_name") in ("Bash", "PowerShell"):
        full_reason = (
            f"Hook（enforce_scope.py）が内部エラーで判定できないため、確認にします: {reason}。"
            "この間は危険なコマンドの拒否も効きません。環境の確認（.claude/README.md の手順3、"
            "`pip install -r tools/requirements.txt`）で直してください"
        )
        respond(data, "ask", full_reason)
    else:
        write_log(data, "allow", f"メインセッション、内部エラーだが通す: {reason}")


def read_only_command_denial(tool_name: str, command: str, agent_rules: dict, policy: dict) -> str | None:
    """read_onlyのAgentのBash・PowerShellを、許可リスト（bash_allowed_commands）で判定する。
    拒否する場合はその理由を、許可する場合はNoneを返す。"""
    if tool_name != "Bash":
        return "読み取り専用のAgentにはPowerShellを許していません（許可リストはBashの書式）"
    rules = policy.get("read_only_bash_rules", {})
    stripped = command
    for fragment in rules.get("ignored_fragments", []):
        stripped = stripped.replace(fragment, " ")
    for rule in rules.get("forbidden_patterns", []):
        if re.search(rule["pattern"], stripped):
            return f"読み取り専用のAgentでは使えない書き方です: {rule['reason']}"
    allowed = agent_rules.get("bash_allowed_commands", [])
    for segment in stripped.split("|"):
        segment = segment.strip()
        if not any(re.fullmatch(pat, segment) for pat in allowed):
            return f"読み取り専用のAgentの許可リスト（bash_allowed_commands）にないコマンドです: {segment}"
    return None


BLIND_ENV_VAR = "LEDGER_BLIND_WORKER"


def agent_forbidden_read_paths(agent_rules: dict, root: str) -> tuple[list[str], str | None]:
    """Agentごとの読み取りの禁止（forbidden_read_paths と、project_scope.yaml から引く参照先）。
    必須の参照先（forbidden_read_paths_source）が1つでも解決できなければ、その名前を2つ目に返す（呼ぶ側は安全側で拒否する）。
    任意の参照先（forbidden_read_paths_optional_source）は、案件の設定に無ければ何も足さない。
    Hookの判定と、ledger.pyの会話記録の監査が、同じ一覧を使う（規則を2か所に持たない）。"""
    forbidden = list(agent_rules.get("forbidden_read_paths", []))
    for read_source in _source_names(agent_rules.get("forbidden_read_paths_source")):
        resolved = resolve_path_list_source(root, read_source)
        if not resolved:
            return forbidden, read_source
        forbidden += resolved
    for optional_source in _source_names(agent_rules.get("forbidden_read_paths_optional_source")):
        forbidden += resolve_path_list_source(root, optional_source)
    return forbidden, None


def _source_names(value) -> list[str]:
    """参照先は、1つ（文字列）でも複数（リスト）でも書ける。"""
    if isinstance(value, str):
        return [value] if value else []
    return list(value or [])


def blind_active(agent_rules: dict | None) -> bool:
    """テストを見ないWorkerとして動いているか：Agentの定義がblind_when_flaggedで、`ledger.py run`が環境変数を付けて起動したとき。
    印が漏れても、定義にblind_when_flaggedが無いAgent（tester等）は対象外。"""
    return bool(agent_rules and agent_rules.get("blind_when_flagged")) and os.environ.get(BLIND_ENV_VAR) == "1"


def blind_forbidden_paths(agent_rules: dict, root: str) -> list[str]:
    """テストを見ないWorkerが読めないパス（定義の一覧と、project_scope.yamlから引く一覧）。"""
    paths = list(agent_rules.get("blind_forbidden_read_paths", []))
    for source in _source_names(agent_rules.get("blind_forbidden_read_paths_source")):
        paths += resolve_path_list_source(root, source)
    return paths


_FILE_WRITING_HEREDOC = re.compile(
    r"(?P<head>(?<![\w./-])cat[ \t]*>>?[ \t]*\S+[ \t]*<<-?[ \t]*(?P<q>['\"]?)(?P<tag>\w+)(?P=q)[^\n]*)\n.*?\n[ \t]*(?P=tag)[ \t]*$",
    re.S | re.M)


def _without_file_writing_heredocs(command: str) -> str:
    """`cat > ファイル <<EOF … EOF` の本文を除く。本文はファイルに書かれるデータで、実行されない（完了報告の文面に「git show」等が
    出ても、拒否・違反にしない）。`python - <<EOF`のように本文が実行されるものは、除かない。"""
    return _FILE_WRITING_HEREDOC.sub(lambda m: m.group("head"), command)


# コミットメッセージ（git commit の -m・--message）と、echo・printf の引用符の中の文。コマンドとして実行されない（メッセージに「git show」等が出ても、拒否・違反にしない）
_QUOTED = r"""("(?:[^"\\]|\\.)*"|'[^']*')"""
_COMMIT_ARGS = re.compile(r"git\s+commit\b(?:\s+(?:" + _QUOTED + r"|[^\s;&|\"']+))*")
_COMMIT_MESSAGE_ARG = re.compile(r"(\s(?:-[A-Za-z]*m|--message)\s*)" + _QUOTED)
# echo・printf と、その引数の並び（引用符の引数は、いくつあってもすべて文として除く）
_ECHO_TEXT = re.compile(
    r"((?:^|[;&|]\s*)(?:echo|printf)\s+(?:-\S+\s+)*)((?:" + _QUOTED + r"|[^\s;&|<>]+)(?:[ \t]+(?:" + _QUOTED + r"|[^\s;&|<>]+))*)",
    re.M)
_QUOTED_ARG = re.compile(_QUOTED)
# 文字列を受け取って実行するもの（実行系の名前は、ここだけで定義する）
_POSIX_SHELLS = r"bash|sh|zsh|dash|ksh"
_POWERSHELLS = r"powershell|pwsh"
_STRING_EVALUATORS = r"eval|iex|invoke-expression"
_PIPE_EXECUTORS = rf"{_POSIX_SHELLS}|{_POWERSHELLS}|cmd|{_STRING_EVALUATORS}|python[\d.]*|py|node|perl|ruby|php|xargs|source"
# echo・printf の文を、シェル・スクリプトの実行系へパイプで渡す（`echo "…" | bash`）と、文が実行される。その文は除かない
_PIPED_TO_INTERPRETER = re.compile(rf"[^\n;&]*?\|\s*(?:\S*[/\\])?(?:{_PIPE_EXECUTORS})\b", re.I)
# 区切った部分の先頭が、別のシェルへ文字列で渡す形（`bash -c "…"`・`powershell -Command "…"`・`cmd /c …`・`eval "…"`）か。
# echo・printf の文は、実行系へパイプで渡すときだけ without_data() が残すので、残っていれば中身として読む
_NESTED_COMMAND = re.compile(
    rf"""^(?:\S*[/\\])?(?:(?P<ps>{_POWERSHELLS})(?:\.exe)?\s+(?:-\S+\s+)*?-(?:c|command)|"""
    rf"""(?P<sh>{_POSIX_SHELLS})(?:\.exe)?\s+(?:-\S+\s+)*?-[A-Za-z]*c|(?P<cmd>cmd)(?:\.exe)?\s+/{{1,2}}[ck]|"""
    rf"""(?P<eval>{_STRING_EVALUATORS}|(?:echo|printf)(?:\s+-\S+)*))\s+(?P<body>.+)$""", re.I | re.S)
# コミットメッセージをヒアドキュメントで渡す形（`git commit -m "$(cat <<'EOF' … EOF)"`・`git commit -F - <<EOF`）の本文
_COMMIT_MESSAGE_HEREDOC = re.compile(
    r"(?P<head>\bgit\b[^\n]*?\bcommit\b[^\n]*?(?:\$\(\s*cat\s*|-F\s*-\s*|--file[= ]-\s*))"
    r"<<-?[ \t]*(?P<q>['\"]?)(?P<tag>\w+)(?P=q)[^\n]*\n.*?\n[ \t]*(?P=tag)[ \t]*(?=\n|$|\))", re.S)


def _blank_text(text: str) -> str:
    """引用符つきの文を、空の引用符にする。$(...)・バッククォートを含む文は、中が実行されるため、そのまま残す。"""
    return text if ("$(" in text or "`" in text) else text[0] + text[0]


def _blank_quoted(match: re.Match) -> str:
    return match.group(1) + _blank_text(match.group(2))


def _blank_echo_text(match: re.Match) -> str:
    if _PIPED_TO_INTERPRETER.match(match.string, match.end()):
        return match.group(0)
    return match.group(1) + _QUOTED_ARG.sub(lambda arg: _blank_text(arg.group(1)), match.group(2))


def _without_quoted_data(command: str) -> str:
    """コミットメッセージ・echo・printfの引用符の中の文を、空にする。ただし、$(...)・バッククォートを含む文と、
    シェル・スクリプトの実行系へパイプで渡すechoの文は、中が実行されるため、除かない。"""
    command = _COMMIT_MESSAGE_HEREDOC.sub(lambda m: f"{m.group('head')}<<{m.group('tag')}\n{m.group('tag')}", command)
    # -mを重ねたコミット（-m "件名" -m "本文"）は、コミットの引数の全体から、メッセージを1つずつ空にする
    command = _COMMIT_ARGS.sub(lambda m: _COMMIT_MESSAGE_ARG.sub(_blank_quoted, m.group(0)), command)
    return _ECHO_TEXT.sub(_blank_echo_text, command)


def without_data(command: str) -> str:
    """実行されない文字列（ファイルへ書くヒアドキュメントの本文・コミットメッセージ・echoの文）を除いたコマンド。
    承認・危険・削除・書き換え・テストを見ないWorkerの判定は、すべてこれに当てる。"""
    return _without_quoted_data(_without_file_writing_heredocs(command))


_HEREDOC = re.compile(r"(?P<line>[^\n]*<<-?[ \t]*(?P<q>['\"]?)(?P<tag>\w+)(?P=q)[^\n]*)\n(?P<body>.*?)\n[ \t]*(?P=tag)[ \t]*(?=\n|$)", re.S)
_SHELL_ON_LINE = re.compile(r"(?i)\b(?:ba|z|da|k|c)?sh\b|\bpwsh\b|\bpowershell\b|\beval\b|\bsource\b")


def without_script_heredocs(command: str) -> str:
    """スクリプト（python・node 等）へ渡すヒアドキュメントの本文を除く（本文はシェルが実行しない。引用符が閉じていない行を、
    シェルのコマンドと読み違えないため）。シェルへ渡すもの（`bash <<EOF`・`cat <<EOF | sh`）の本文は、実行されるので残す。"""
    def blank(match: re.Match) -> str:
        return match.group(0) if _SHELL_ON_LINE.search(match.group("line")) else match.group("line") + "\n" + match.group("tag")
    return _HEREDOC.sub(blank, command)


def split_command(command: str) -> list[tuple[str, str]]:
    """コマンドを、引用符の外の `;`・`&&`・`||`・`|`・`|&`・`&`・改行で区切り、(部分, その後ろの区切り) の並びで返す
    （最後の部分の区切りは空）。`2>&1`・`>&2` の `&` では区切らない。区切りが `|`・`|&` なら、次の部分へのパイプ。"""
    parts: list[tuple[str, str]] = []
    buf: list[str] = []
    quote = None
    i = 0
    while i < len(command):
        ch = command[i]
        nxt = command[i + 1] if i + 1 < len(command) else ""
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and nxt:
                buf.append(nxt)
                i += 1
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "&" and ((buf and buf[-1] == ">") or nxt == ">"):
            buf.append(ch)
        elif ch in ";\n|&":
            separator = ch
            if ch in "&|" and nxt in "&|":
                separator = ch + nxt
                i += 1
            parts.append(("".join(buf), separator))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append(("".join(buf), ""))
    return parts


def command_segments(command: str) -> list[str]:
    """コマンドを、引用符の外の `;`・`&&`・`||`・`|`・`&`・改行で区切る（split_command）。空の部分は除く。"""
    return [p.strip() for p, _separator in split_command(command) if p.strip()]


_CONTINUATION = re.compile(r"\\\r?\n[ \t]*|`\r?\n[ \t]*|(?P<op>\|&|\|\||&&|\|)[ \t]*\r?\n\s*")


def join_continuations(command: str) -> str:
    """行の継続を1行にする：行末の `\\`（bash）・`` ` ``（PowerShell）と、`|`・`||`・`&&` の後ろの改行（次の行へ続く）。"""
    return _CONTINUATION.sub(lambda m: (m.group("op") + " ") if m.group("op") else " ", command)


def shell_words(text: str) -> list[tuple[str, bool]]:
    """(語, 引用符で書かれていたか) の並び。引用符は外して中身をつなぐ（`-d'{"a": 1}'`・`c""url`）。`(…)`・`{…}`・`[…]` の中の
    空白では区切らない（PowerShell の `@{A='b c'}`・`(ConvertTo-Json @{a=1})`）。対にならない閉じ括弧は、語の終わりとして捨てる。"""
    words: list[tuple[str, bool]] = []
    buf: list[str] = []
    quoted = started = False
    quote = None
    depth = 0
    drop_rest = False      # 対にならない閉じ括弧のあと、空白までの続き（`(iwr …).StatusCode` の `.StatusCode`）は、捨てる
    i = 0

    def flush() -> None:
        nonlocal buf, quoted, started
        if started:
            words.append(("".join(buf), quoted))
        buf, quoted, started = [], False, False

    while i < len(text):
        ch = text[i]
        if drop_rest:
            drop_rest = not ch.isspace()
        elif quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < len(text) and text[i + 1] in '"\\$`':
                buf.append(text[i + 1])
                i += 1
            else:
                buf.append(ch)
        elif ch in "'\"":
            quote, quoted, started = ch, True, True
        elif ch in "([{":
            depth += 1
            buf.append(ch)
            started = True
        elif ch in ")]}":
            if depth > 0:
                depth -= 1
                buf.append(ch)
            else:
                flush()
                drop_rest = True
        elif ch.isspace() and depth == 0:
            flush()
        else:
            buf.append(ch)
            started = True
        i += 1
    flush()
    return words


_REDIRECTION = re.compile(r"^(?:\d*|&)(>>?|<<<?|<)(&?)(.*)$", re.S)


def strip_redirections(words: list[tuple[str, bool]]) -> list[str]:
    """リダイレクト（`2>&1`・`> out.txt`・`&>/dev/null`・`< body.json`・`<<< '…'`）の語と、その行き先の語を除く。
    引用符で書かれた語は、リダイレクトではない（値）。"""
    out: list[str] = []
    skip = False
    for word, quoted in words:
        if skip:
            skip = False
            continue
        match = None if quoted else _REDIRECTION.match(word)
        if match:
            skip = not match.group(2) and not match.group(3)     # `>` だけの語は、次の語が行き先
            continue
        out.append(word)
    return out


def _matching_close(text: str, open_index: int) -> int:
    """text[open_index] の開き括弧に対応する閉じ括弧の位置（引用符の中は数えない）。無ければ末尾。"""
    opener = text[open_index]
    closer = {"(": ")", "{": "}", "[": "]"}[opener]
    depth, quote, i = 0, None, open_index
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(text)


def inner_commands(command: str, powershell: bool = False) -> list[str]:
    """コマンドの中で、別のコマンドとして実行される部分（引用符の外・ダブルクォートの中）：`$(…)`・`<(…)`・`>(…)`・バッククォート。
    PowerShell は、`{…}`（スクリプトブロック）と `(…)`（グループ）の中も。入れ子は、読んだ中身をもう一度この関数に通して読む。"""
    found: list[str] = []
    quote = None
    i = 0
    while i < len(command):
        ch = command[i]
        if quote == "'":
            quote = None if ch == "'" else quote
        elif quote == '"' and ch == '"':
            quote = None
        elif quote is None and ch in "'\"":
            quote = ch
        elif ch == "\\" and not powershell:
            i += 1
        elif ch in "$<>" and command[i + 1:i + 2] == "(":
            end = _matching_close(command, i + 1)
            found.append(command[i + 2:end])
            i = end
        elif ch == "`" and not powershell:
            end = command.find("`", i + 1)
            end = len(command) if end < 0 else end
            found.append(command[i + 1:end])
            i = end
        elif powershell and quote is None and ch in "({":
            end = _matching_close(command, i)
            found.append(command[i + 1:end])
            i = end
        i += 1
    return found


def _wrapper_regex(policy: dict) -> re.Pattern | None:
    """コマンドの前に付ける道具（policy.yaml command_wrappers）と、その値を取るオプションに当たる正規表現。"""
    parts = []
    for name, value_options in (policy.get("command_wrappers") or {}).items():
        values = "|".join(re.escape(o) for o in value_options)
        options = rf"(?:(?:{values})(?:\s+|=)\S+\s+|-\S+\s+)*" if values else r"(?:-\S+\s+)*"
        parts.append(rf"(?:\S*[/\\])?{re.escape(name)}(?:\.exe)?\s+{options}")
    return re.compile("^(?:" + "|".join(parts) + ")", re.I) if parts else None


def segment_head(segment: str, policy: dict) -> str:
    """区切った部分の先頭から、環境変数の代入・timeout等（policy.yaml command_prefix_pattern）・sudo 等の道具（command_wrappers）と、
    `{`・`(`・`!`・then・do・else・if・elif・while・until を外し、先頭のコマンドから始まる文字列を返す。"""
    prefix = re.compile(policy.get("command_prefix_pattern") or r"(?!)")
    wrapper = _wrapper_regex(policy)
    keyword = re.compile(r"^(?:[{(]\s*|(?:then|do|else|if|elif|while|until)\s+|!\s+)")
    s = segment.strip()
    while True:
        m = prefix.match(s) or (wrapper.match(s) if wrapper else None) or keyword.match(s)
        if not m or not m.group(0):
            return s
        s = s[m.end():].lstrip()


def nested_command(head: str) -> tuple[str, str] | None:
    """区切った部分の先頭が、別のシェルへ文字列で渡す形なら、(中身を読むツール "Bash"|"PowerShell", 中身) を返す。"""
    m = _NESTED_COMMAND.match(head)
    if not m:
        return None
    tool = "PowerShell" if (m.group("ps") or m.group("cmd")) else "Bash"
    body = m.group("body").strip()
    if m.group("sh") and body[:1] in ("'", '"'):
        # `bash -c "…" _ 引数` のように、文字列のあとに引数が続く形：実行されるのは、最初の引用符の文字列だけ
        quote, end = body[0], 1
        while end < len(body) and body[end] != quote:
            end += 2 if body[end] == "\\" and quote == '"' else 1
        return tool, body[1:end]
    return tool, _unquote(body)


def _ledger_command_rule(command: str, policy: dict, rules_key: str) -> dict | None:
    """policy の rules_key の規則のうち、コマンドに当たるものを返す。区切った各部分のうち、先頭がledger.pyの実行で、`--help`でないものだけを見る。
    `bash -c "…"`・`eval "…"` 等は、中身を同じように判定する（walk_commands）。"""
    head_pattern = re.compile(policy.get("human_decision_head_pattern") or r"(?!)")
    help_pattern = re.compile(policy.get("human_decision_help_pattern") or r"(?!)")
    for _tool, head, _cwd, _variables in walk_commands("Bash", command, policy):
        if not head_pattern.match(head) or help_pattern.search(head):
            continue
        for rule in policy.get(rules_key, []):
            if re.search(rule["pattern"], head):
                return rule
    return None


def human_decision_rule(command: str, policy: dict) -> dict | None:
    """人が決める承認コマンド（policy.yaml human_decision_commands）に当たる規則を返す。"""
    return _ledger_command_rule(command, policy, "human_decision_commands")


def needless_decision_option_rule(command: str, policy: dict) -> dict | None:
    """確かめるだけのコマンド（loop --dry-run）に、承認に当たる引数を付けた呼び出しの規則（policy.yaml needless_decision_options）を返す。"""
    return _ledger_command_rule(command, policy, "needless_decision_options")


_INTERPRETER = re.compile(r"^(?:python[\d.]*|py|uv|uvx|pipx|poetry|pdm|hatch)(?:\.exe)?$", re.I)


def _basename(word: str) -> str:
    return re.sub(r"\.exe$", "", word.replace("\\", "/").rsplit("/", 1)[-1].lower())


def _ledger_subcommand(head: str, policy: dict) -> str | None:
    """区切った部分が ledger.py の実行なら、そのサブコマンド名。ledger.py は、語の中から探す（`python "tools/ledger.py"`・
    `python -X utf8 …`・`uv run …`・`python -m ledgerlib.cli`）。`--help`・`-h`（引用符の外）があるとき・サブコマンドが無いとき・
    ledger.py の実行でないとき（`cat tools/ledger.py`）は None。"""
    words = shell_words(head)
    texts = [w for w, _q in words]
    for i, text in enumerate(texts[:10]):
        is_entry = _basename(text) == "ledger.py" or (text == "ledgerlib.cli" and i > 0 and texts[i - 1] == "-m")
        if not is_entry:
            continue
        if i > 0 and not any(_INTERPRETER.match(_basename(t)) for t in texts[:i]):
            return None
        if any(w in ("--help", "-h") for w, quoted in words if not quoted):
            return None
        sub = texts[i + 1] if i + 1 < len(texts) else ""
        return sub if re.fullmatch(r"[\w-]+", sub) and not sub.startswith("-") else None
    return None


def _is_line_cutter(head: str, config: dict) -> bool:
    """区切った部分が、出力の行を切る・選ぶ道具（tail・head・grep・Select-Object -First 等）か。
    引用符つきの名前（`'tail'`）・PowerShell のオプションの略記（`select -f 5`）も読む。"""
    tokens = [w for w, _q in shell_words(head)]
    if not tokens:
        return False
    name = _basename(tokens[0])
    if name in {c.lower() for c in config.get("cutters", [])} or name == "?":
        return True
    if name in {c.lower() for c in config.get("select_cutters", [])}:
        options = {o.lower() for o in config.get("select_cut_options", [])}
        for t in tokens[1:]:
            given = t.lower().split(":", 1)[0]
            if given.startswith("-") and len(given) >= 2 and any(o.startswith(given) for o in options):
                return True
    return False


def _writes_ledger(head: str, policy: dict, depth: int) -> bool:
    """区切った部分が、台帳を書き換える ledger.py の実行か（`bash -c "…"` の中も読む）。
    ledger.py のサブコマンドのうち、ledger_command_classes の non_writing に無いものは、書き換えるものとして扱う。"""
    sub = _ledger_subcommand(head, policy)
    if sub is not None:
        return sub not in set((policy.get("ledger_command_classes") or {}).get("non_writing", []))
    nested = nested_command(head)
    if nested and depth < 3:
        return any(_writes_ledger(segment_head(seg, policy), policy, depth + 1) for seg in command_segments(nested[1]))
    return False


def ledger_output_cut(command: str, policy: dict, depth: int = 0) -> dict | None:
    """台帳を書き換える ledger.py のコマンドの出力を、パイプで、行を切る道具へ流しているときの規則（policy.yaml ledger_output_cut）。
    パイプで続く後ろの部分のどれかが切る道具なら当たる（`| tee f | tail` も）。`;`・`&&`・`||` で続く部分は別の文。"""
    config = policy.get("ledger_output_cut") or {}
    if not config:
        return None
    command = join_continuations(without_script_heredocs(command))
    if depth < 3:
        for inner in inner_commands(command):                      # `$(… | tail)` の中
            hit = ledger_output_cut(inner, policy, depth + 1)
            if hit:
                return hit
    stages = split_command(command)
    heads = [segment_head(segment, policy) for segment, _separator in stages]
    writers = [_writes_ledger(head, policy, depth) for head in heads]
    # 複合コマンド（{ … }・( … )・for/while/until … done・if … fi・case … esac）は、閉じの部分が、中の書き換えを引き継ぐ
    opened: list[tuple[str, int]] = []
    for k, (segment, _separator) in enumerate(stages):
        raw = segment.strip()
        closer = {"}": "{", ")": "(", "done": "loop", "fi": "if", "esac": "case"}.get(raw)
        if closer:
            for position in range(len(opened) - 1, -1, -1):
                if opened[position][0] == closer:
                    writers[k] = writers[k] or any(writers[opened[position][1]:k])
                    del opened[position:]
                    break
            continue
        keyword = re.match(r"(for|while|until|select|if|case)\b", raw)
        if keyword:
            opened.append(({"if": "if", "case": "case"}.get(keyword.group(1), "loop"), k))
        elif raw.startswith("{") and "}" not in raw:
            opened.append(("{", k))
        elif raw.startswith("(") and ")" not in raw:
            opened.append(("(", k))
    for i, (_segment, _separator) in enumerate(stages):
        nested = nested_command(heads[i])
        if nested and depth < 3:
            inner = ledger_output_cut(nested[1], policy, depth + 1)
            if inner:
                return inner
        if not writers[i]:
            continue
        j = i
        while j + 1 < len(stages) and stages[j][1] in ("|", "|&"):
            if _is_line_cutter(heads[j + 1], config):
                return config
            j += 1
    return None


# --- 外部通信：コマンドの中の宛先を読む -----------------------------------------
_URL_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_WIN_DRIVE_PATH = re.compile(r"^[A-Za-z]:[/\\]")
_SCP_REMOTE = re.compile(r"^(?:[^@/\\\s]+@)?([^/\\\s:@]+):(?!\d+(?:/|$))")     # [user@]host:path（host:80 のようなポートだけは除く）
UNREADABLE = "（宛先を読み取れない）"


def _long_option_hit(name: str, options: set[str]) -> str | None:
    """長いオプションの名前を、表のオプションに当てる。完全一致、または一意の接頭辞（curl・wget は略記を受け付ける。
    `--resolv` は `--resolve`）。曖昧なとき・無いときは None。"""
    if name in options:
        return name
    hits = [o for o in options if o.startswith(name)] if len(name) >= 4 else []
    return hits[0] if len(hits) == 1 else None


def _changes_destination(name: str, changing: set[str]) -> bool:
    """宛先を変えるオプションか。略記の接頭辞が、宛先を変えるオプションのどれかの接頭辞に当たれば、曖昧でも「変える」とみなす。"""
    return name in changing or (name.startswith("--") and len(name) >= 4 and any(o.startswith(name) for o in changing))


def _destination_host(token: str) -> str | None:
    """URL・ホストの語から、ホスト（小文字。userinfo とポートを除く）を返す。ホストの無い URL（file://）は None。
    変数が残っていて読めないときは UNREADABLE。"""
    scheme = _URL_SCHEME.match(token)
    rest = token[scheme.end():] if scheme else token
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if scheme and scheme.group(1).lower() == "file" and not authority:
        return None
    authority = authority.rsplit("@", 1)[-1]                     # localhost@evil.example の宛先は後ろ
    host = authority[1:authority.find("]")] if authority.startswith("[") and "]" in authority else authority.split(":", 1)[0]
    host = host.lower()
    return UNREADABLE if not host or any(ch in host for ch in "$`%{}()") else host


def _parse_curl_like(kind: str, tokens: list[str], config: dict) -> tuple[list[str], bool, bool]:
    """curl・wget の引数から (宛先の語, 宛先を変えるオプションがあるか, 通信をしないオプション（--version 等）があるか)。
    値を取るオプションの値は宛先に数えない。表に無い長いオプションは、値を取らないものとして、次の語を宛先の候補にする（拒否の側）。"""
    spec = config["value_options"][kind]
    short_values, long_values = set(spec["short"]), set(spec["long"])
    url_options = set((config.get("url_options") or {}).get(kind, []))
    changing = set((config.get("destination_changing_options") or {}).get(kind, []))
    quiet_options = set(config.get("no_network_options") or [])
    destinations: list[str] = []
    flagged = quiet = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token in quiet_options:
            quiet = True
        elif token.startswith("--") and len(token) > 2:
            name, equals, value = token.partition("=")
            flagged = flagged or _changes_destination(name, changing)
            hit = _long_option_hit(name, url_options)
            if hit:
                if not equals and i < len(tokens):
                    value, i = tokens[i], i + 1
                destinations.append(value)
            elif _long_option_hit(name, long_values) or _changes_destination(name, changing):
                i += 0 if equals else 1
        elif token.startswith("-") and len(token) > 1:
            for index, letter in enumerate(token[1:], start=1):
                flagged = flagged or "-" + letter in changing
                if letter in short_values:
                    i += 1 if index == len(token) - 1 else 0     # 続きが値（-qO- の -）か、次の語が値
                    break
        else:
            destinations.append(token)
    return destinations, flagged, quiet


def _parse_powershell_web(tokens: list[str], config: dict) -> tuple[list[str], bool, bool]:
    """Invoke-WebRequest・Invoke-RestMethod の引数から (宛先の語, 宛先を変えるパラメータがあるか, False)。"""
    params = {p.lower() for p in config["value_options"]["powershell"]["params"]}
    url_options = {p.lower() for p in (config.get("url_options") or {}).get("powershell", [])}
    changing = {p.lower() for p in (config.get("destination_changing_options") or {}).get("powershell", [])}
    destinations: list[str] = []
    flagged = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token.startswith("-") and len(token) > 1:
            name, colon, value = token.partition(":")
            name = name.lower()
            flagged = flagged or name in changing
            if name in url_options:
                if not colon and i < len(tokens):
                    value, i = tokens[i], i + 1
                destinations.append(value)
            elif name in params or name in changing:
                i += 0 if colon else 1
        else:
            destinations.append(token)
    return destinations, flagged, False


def _git_remote_host(tokens: list[str], config: dict) -> str | None:
    """git の push・clone・fetch・pull・ls-remote の、最初の位置引数（リモートの名前・URL・パス）の宛先。
    ローカル（パス・file://）は None、読めないもの（リモートの名前・引数なし）は UNREADABLE。"""
    value_options = set(config.get("git_value_options") or [])
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token.startswith("-") and len(token) > 1:
            if token in value_options:
                i += 1
            continue
        if _URL_SCHEME.match(token):
            return _destination_host(token)
        if _WIN_DRIVE_PATH.match(token):
            return None
        scp = _SCP_REMOTE.match(token)
        if scp:
            return scp.group(1).lower()
        if token.startswith((".", "/", "\\", "~")) or "/" in token or "\\" in token:
            return None
        return UNREADABLE       # リモートの名前（origin）は、URL を読めない
    return UNREADABLE


def external_network_destinations(tool_name: str, command: str, policy: dict, root: str, who: str) -> list[str]:
    """通信のコマンドの宛先のうち、許可の宛先（loopback_hosts ＋ project_scope.yaml の network_allow の、who に当たる項目）でないもの。
    宛先を読み取れないものは UNREADABLE として含める。通信が無い・すべて許可の宛先なら空。"""
    config = policy.get("network_commands") or {}
    if not config:
        return []
    allowed = {h.lower() for h in config.get("loopback_hosts", [])}
    for item in (load_project_scope(root) or {}).get("network_allow") or []:
        agents = item.get("agents") if isinstance(item, dict) else None
        agents = [agents] if isinstance(agents, str) else list(agents or [])       # 文字列で書かれても、部分一致にしない
        if isinstance(item, dict) and item.get("host") and (who in agents or "*" in agents):
            allowed.add(str(item["host"]).lower())
    return _external_in(tool_name, join_continuations(without_script_heredocs(command)), policy, config, allowed, 0)


def _network_hosts(tokens: list[str], config: dict) -> tuple[list[str | None], bool]:
    """1つのコマンド（語の並び）の、(宛先のホストの並び（None はローカル）, 通信のコマンドか)。"""
    name = _basename(tokens[0])
    if name == "find":                                                  # find … -exec curl … \;
        for index, word in enumerate(tokens):
            if word in ("-exec", "-execdir", "-ok", "-okdir"):
                end = next((k for k in range(index + 1, len(tokens)) if tokens[k] in (";", "+", "\\;")), len(tokens))
                hosts, network = _network_hosts(tokens[index + 1:end], config) if end > index + 1 else ([], False)
                if network:
                    return hosts, True
        return [], False
    if name in {c.lower() for c in config.get("commands", [])}:
        kind = "curl" if name == "curl" else "wget" if name == "wget" else "powershell"
        destinations, flagged, quiet = (_parse_powershell_web(tokens[1:], config) if kind == "powershell"
                                        else _parse_curl_like(kind, tokens[1:], config))
        if quiet:                                                      # --version・--help は、表示して終わる
            return [], False
        if flagged or not destinations:
            return [UNREADABLE], True
        return [_destination_host(d) for d in destinations], True
    if name == "git":
        rest = tokens[1:]
        global_values = set(config.get("git_global_value_options") or [])
        i = 0
        while i < len(rest):
            if rest[i].startswith("-"):
                i += 2 if rest[i] in global_values else 1
                continue
            break
        if i >= len(rest) or rest[i] not in set(config.get("git_subcommands") or []):
            return [], False
        config_pattern = re.compile(config.get("git_destination_changing_config") or r"(?!)")
        changing = tuple(config.get("git_destination_changing_options") or [])
        for k, word in enumerate(rest):
            value = rest[k + 1] if word in ("-c", "--config") and k + 1 < len(rest) else (
                word[2:] if word.startswith("-c") and len(word) > 2 else word if word.startswith("--config=") else "")
            if (value and config_pattern.search(value)) or (changing and word.startswith(changing)):
                return [UNREADABLE], True                                # プロキシ・URL の書き換え・ssh の差し替えは、宛先を変える
        return [_git_remote_host(rest[i + 1:], config)], True
    return [], False


def _proxy_environment_hosts(command: str, config: dict, allowed: set[str]) -> list[str]:
    """コマンドの中で、環境変数にプロキシを与える形（`ALL_PROXY=… curl`・`export http_proxy=…`・`$env:HTTPS_PROXY='…'`）の、
    許可の宛先でないホスト。"""
    names = "|".join(re.escape(n) for n in config.get("proxy_environment_names", []))
    if not names:
        return []
    external = []
    for m in re.finditer(rf"""(?i)(?:^|[\s;&|(])(?:export\s+|\$env:|set\s+)?(?:{names})\s*=\s*["']?([^\s"';&|)]+)""", command):
        host = _destination_host(m.group(1))
        if host is not None and (host == UNREADABLE or host not in allowed):
            external.append(host)
    return external


def _external_in(tool_name: str, command: str, policy: dict, config: dict, allowed: set[str], depth: int) -> list[str]:
    """1つのコマンド文字列の、許可の宛先でない宛先。`$(…)`・バッククォート・PowerShell の `{…}`・`(…)` の中は、もう一度読む。"""
    external: list[str] = []
    saw_network = False
    for _tool, head, _cwd, variables in walk_commands(tool_name, command, policy):
        head = re.sub(r"^\s*\$\w[\w:.]*\s*[-+*/]?=\s*", "", head)         # PowerShell の `$r = iwr …`
        tokens = [_expand(word, variables) for word in strip_redirections(shell_words(head))]
        if not tokens:
            continue
        hosts, network = _network_hosts(tokens, config)
        saw_network = saw_network or network
        external += [h for h in hosts if h is not None and (h == UNREADABLE or h not in allowed)]
    if saw_network:
        external += _proxy_environment_hosts(command, config, allowed)
    if depth < 3:
        for inner in inner_commands(command, tool_name == "PowerShell"):
            external += _external_in(tool_name, inner, policy, config, allowed, depth + 1)
    return external


# --- 対象のパス（削除・書き換え）を読む --------------------------------------------
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|\S+')
_BASH_ASSIGNMENT = re.compile(
    r"""(?:^|[\s;&|(])(?:export\s+)?([A-Za-z_]\w*)=("[^"]*"|'[^']*'|(?:\$\([^)]*\)|[^\s;&|$]|\$(?!\())*)""")
_PS_ASSIGNMENT = re.compile(r"""\$([A-Za-z_]\w*)\s*=\s*("[^"]*"|'[^']*'|[^\s;]+)""")
_VARIABLE = re.compile(r"\$\{(\w+)\}|\$(\w+)")


def _unquote(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "'\"":
        return token[1:-1]
    return token


def _assignments(command: str) -> dict[str, str]:
    """同じコマンドの中の変数の代入（bashの `S=…`・`export S=…`、PowerShellの `$sp="…"`）。"""
    values: dict[str, str] = {}
    for m in _BASH_ASSIGNMENT.finditer(command):
        values[m.group(1)] = _unquote(m.group(2))
    for m in _PS_ASSIGNMENT.finditer(command):
        values[m.group(1).lower()] = _unquote(m.group(2))
    return values


def _expand(path: str, variables: dict[str, str]) -> str:
    def replace(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        return variables.get(name, variables.get(name.lower(), m.group(0)))
    return _VARIABLE.sub(replace, path)


def _msys_to_drive(path: str) -> str:
    """Git Bash の `/d/dev/…` を `D:/dev/…` に読み替える（それ以外はそのまま）。"""
    return re.sub(r"^/([A-Za-z])/", lambda m: m.group(1) + ":/", path)


def _comparable_path(path: str) -> str:
    """パスを比べられる形にする：区切りを `/` に、Git Bash の `/c/…` を `c:/…` に、小文字に（Windows は大文字小文字を区別しない）。"""
    return _msys_to_drive(path.replace("\\", "/")).lower().rstrip("/")


def claude_config_dir() -> str:
    """Claude Code の設定フォルダ（CLAUDE_CONFIG_DIR、無ければ ~/.claude）。"""
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def is_claude_config_temp(path: str, policy: dict) -> bool:
    """Claude Code の設定フォルダの下の、一時の置き場所（policy.yaml claude_config_temp_subpaths）の下か。"""
    base = _comparable_path(claude_config_dir())
    target = _comparable_path(path)
    for sub in policy.get("claude_config_temp_subpaths") or []:
        parts = [r"[^/]+" if part == "*" else re.escape(part.lower()) for part in str(sub).split("/") if part]
        if parts and re.match(re.escape(base) + "/" + "/".join(parts) + r"(?:/|$)", target):
            return True
    return False


def is_temp_path(path: str, policy: dict) -> bool:
    """一時の置き場所の下か（policy.yaml temp_path_pattern・claude_config_temp_subpaths）。`..`を含むパスは、一時の置き場所とみなさない。"""
    if re.search(r"(?:^|[/\\])\.\.(?:[/\\]|$)", path):
        return False
    return bool(re.search(policy.get("temp_path_pattern") or r"(?!)", path)) or is_claude_config_temp(path, policy)


_PS_DELETE = {"remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"}
_PS_PATH_PARAMS = {"-path", "-literalpath", "-lp", "-pspath"}
_PS_VALUE_PARAMS = {"-erroraction", "-ea", "-warningaction", "-wa", "-informationaction", "-include", "-exclude",
                    "-filter", "-credential", "-stream"}


def _deletion_targets(tool_name: str, tokens: list[str]) -> list[str] | None:
    """削除コマンドの引数から、再帰削除なら対象のパスの一覧を返す（再帰でなければ None）。"""
    recursive = False
    targets: list[str] = []
    skip_next = path_next = after_double_dash = False
    for raw in tokens:
        token = raw.rstrip("})").strip() if not raw.startswith(("'", '"')) else raw
        if not token:
            continue
        if skip_next:
            skip_next = False
            continue
        if path_next:
            targets.append(_unquote(token))
            path_next = False
            continue
        lower = token.lower()
        if re.match(r"^\d?>>?|^&>|^>&", token):
            skip_next = token in (">", ">>", "2>", "1>", "2>>")
            continue
        if not after_double_dash and token.startswith("-"):
            if token == "--":
                after_double_dash = True
            elif tool_name == "PowerShell":
                name = lower.split(":")[0]
                if re.fullmatch(r"-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?", name):
                    recursive = True
                elif name in _PS_PATH_PARAMS:
                    path_next = True
                elif name in _PS_VALUE_PARAMS:
                    skip_next = True
            elif token == "--recursive" or re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", token):
                recursive = True
            continue
        if re.fullmatch(r"/[a-zA-Z]", token):   # cmd の rd /s /q
            recursive = recursive or lower == "/s"
            continue
        targets.append(_unquote(token))
    return targets if recursive else None


def _join(cwd: str | None, path: str) -> str:
    """cdした先（分かるとき）を基準に、相対パスを読む。"""
    if not cwd or re.match(r"^(?:[/\\~$%]|[A-Za-z]:)", path):
        return path
    return cwd.rstrip("/\\") + "/" + path


_CD = re.compile(r"^(?:cd|Set-Location|sl|pushd)\s+(\S+)\s*$", re.I)


def walk_commands(tool_name: str, command: str, policy: dict, depth: int = 0, cwd: str | None = None,
                  variables: dict[str, str] | None = None):
    """区切った各部分を、(中身を読むツール, 先頭のコマンドから始まる文字列, cdした先, 変数) で順に返す。
    別のシェルへ文字列で渡す形（`bash -c "…"`・`powershell -Command "…"`・`cmd /c …`・`eval`）は、中身を区切って返す。
    cd（Set-Location・pushd）は返さず、以降の相対パスの基準にする。承認・削除・書き換え・gitの判定が使う。"""
    variables = {**(variables or {}), **_assignments(command)}
    for segment in command_segments(command):
        head = segment_head(segment, policy)
        nested = nested_command(head)
        if nested and depth < 3:
            yield from walk_commands(nested[0], nested[1], policy, depth + 1, cwd, variables)
            continue
        cd = _CD.match(head)
        if cd:
            cwd = _join(cwd, _expand(_unquote(cd.group(1)), variables))
            continue
        yield tool_name, head, cwd, variables


def deletion_verdict(tool_name: str, command: str, policy: dict) -> tuple[str, str] | None:
    """再帰削除の判定。("deny"|"repo", 対象) を返す（一時の置き場所・作り直せるキャッシュだけ、または再帰削除が無ければ None）。
    最も重いものを採る。"""
    config = policy.get("deletion") or {}
    deny_patterns = [re.compile(p) for p in config.get("deny_target_patterns", [])]
    regenerable = [re.compile(p) for p in config.get("regenerable_target_patterns", [])]
    worst: tuple[str, str] | None = None
    for tool, head, cwd, variables in walk_commands(tool_name, command, policy):
        tokens = _TOKEN.findall(head)
        for i, raw in enumerate(tokens):
            name = raw.lstrip("{(").lower()
            name = re.sub(r"\.exe$", "", name.rsplit("/", 1)[-1])
            starts_command = i == 0 or raw[:1] in "{(" or tokens[i - 1].endswith(("{", "(")) or tokens[i - 1].lower() in (
                "then", "do", "else", "xargs")
            heads = _PS_DELETE if tool == "PowerShell" else {"rm", "rd", "rmdir"}
            if not starts_command or name not in heads:
                continue
            targets = _deletion_targets(tool, tokens[i + 1:])
            if targets is None:
                continue
            for target in targets or ["（対象を読み取れない）"]:
                expanded = _expand(target, variables)
                if any(p.search(expanded) for p in deny_patterns):
                    return ("deny", expanded)
                if any(p.search(expanded) for p in regenerable):
                    continue
                if not targets or not is_temp_path(_join(cwd, expanded), policy):
                    worst = ("repo", _join(cwd, expanded))
    return worst


_REDIRECT = re.compile(r"""(?<![0-9&>])>>?\s*("(?:[^"\\]|\\.)*"|'[^']*'|[^\s;&|<>()]+)""")
_SCRIPT_WRITE_TARGETS = [
    re.compile(r"""\bopen\(\s*[rbuf]*(['"])(.*?)\1\s*,\s*[rbuf]*['"](?:[wax]|r\+)"""),
    re.compile(r"""\bPath\(\s*[rbuf]*(['"])(.*?)\1\s*\)\s*\.write_(?:text|bytes)\("""),
    re.compile(r"""\bwriteFile(?:Sync)?\(\s*(['"`])(.*?)\1"""),
    re.compile(r"""::(?:Write|Append)\w*\(\s*(['"])(.*?)\1"""),
]
_PS_WRITE_CMDLETS = {"set-content", "add-content", "out-file", "tee-object"}
# スクリプトの中の単純な代入（`名前 = '文字列'`・`名前 = Path('文字列')`・`pathlib.Path(…)`）と、その名前への書き込み。
# 書き換えのスクリプトの大半は `p='…'; s=open(p).read(); open(p,'w').write(…)` の形で、名前を経由した書き込み先を読まないと、
# 読み取れない（確認）に倒れ、リポジトリの中への書き込みを拒否できない。同じ名前への代入が複数あれば、すべてを書き込み先に数える
# （拒否の側に倒れる）。比較（==）・組み立てた値（os.environ[…] + …）・関数の結果は読まない（読み取れないまま、確認）。
# 代入は、コマンド全体から集める（ヒアドキュメントの本文は行ごとに別の区切りになり、代入と書き込みが別の区切りに分かれるため）。
# `python -c "p = '…'; …"` の先頭の代入は、直前が引用符になる。
_PY_ASSIGN = re.compile(
    r"""(?:^|[;\n"'])[ \t]*([A-Za-z_]\w*)[ \t]*=(?!=)[ \t]*(?:(?:pathlib\.)?Path\([ \t]*)?[rbuf]*(['"])([^'"\n]*)\2[ \t]*\)?[ \t]*(?=$|[;\n#"'])""",
    re.MULTILINE)
_SCRIPT_WRITE_BY_NAME = [
    re.compile(r"""\bopen\(\s*([A-Za-z_]\w*)\s*,\s*[rbuf]*['"](?:[wax]|r\+)"""),
    re.compile(r"""\bPath\(\s*([A-Za-z_]\w*)\s*\)\s*\.write_(?:text|bytes)\("""),
    re.compile(r"""(?<![\w.)])([A-Za-z_]\w*)\.write_(?:text|bytes)\("""),
]


def python_assignments(command: str) -> dict[str, list[str]]:
    """スクリプトの中の単純な代入（_PY_ASSIGN）を、名前ごとの値の一覧にする。"""
    assigned: dict[str, list[str]] = {}
    for m in _PY_ASSIGN.finditer(command):
        assigned.setdefault(m.group(1), []).append(m.group(3))
    return assigned


# スクリプトの中の書き込み（書き込み先が変数のものも数える）。書き込み先を読み取れた数より多ければ、読み取れないものがある
_SCRIPT_WRITE_ANY = re.compile(
    r"""\bopen\([^)]*,\s*[rbuf]*['"](?:[wax]|r\+)|\.write_(?:text|bytes)\(|\bwriteFile(?:Sync)?\(|::(?:Write|Append)\w*\(""")
UNKNOWN_TARGET = "（書き込み先を読み取れない）"


SHELL_WRITE = "shell"     # シェルの操作（リダイレクト・tee・sed -i・cp・mv・Set-Content 等）による書き込み
SCRIPT_WRITE = "script"   # スクリプトの中（open(…, 'w')・write_text 等）の書き込み


def rewrite_targets(command: str, policy: dict, cwd: str | None = None) -> list[tuple[str, str]]:
    """ファイルに書き込む操作の書き込み先を、(書き込み先, SHELL_WRITE|SCRIPT_WRITE) で返す。
    書き込み先は、変数を展開し、cdした先を基準にしたもの。cwd は、コマンドを打つ前の作業場所（Hook の入力の cwd）。
    無ければ、相対パスはリポジトリ直下を基準に読む。スクリプトの中の書き込みで読み取れないものは UNKNOWN_TARGET。"""
    resolved: list[tuple[str, str]] = []
    assigned = python_assignments(command)
    for _tool, head, cwd, variables in walk_commands("Bash", command, policy, cwd=cwd):
        for target, source in _segment_write_targets(head, assigned):
            resolved.append((target if target == UNKNOWN_TARGET else _join(cwd, _expand(target, variables)), source))
    return resolved


_COPY_COMMANDS = {"cp", "mv", "install"}
_PS_COPY_CMDLETS = {"copy-item", "move-item", "cpi", "mi", "copy", "move"}


def _segment_write_targets(head: str, assigned: dict[str, list[str]]) -> list[tuple[str, str]]:
    """区切った1つの部分の書き込み先（リダイレクト・tee・sed -i・perl -i・cp・mv・PowerShellのコマンドレット・スクリプトの書き込み）。
    assigned は、コマンド全体から集めたスクリプトの中の代入（python_assignments。名前を経由した書き込み先を読むため）。"""
    shell =[_unquote(m.group(1)) for m in _REDIRECT.finditer(head)]
    shell = [t for t in shell if t.lower() not in ("/dev/null", "$null", "nul")]
    literal = []
    for pattern in _SCRIPT_WRITE_TARGETS:
        literal += [m.group(2) for m in pattern.finditer(head)]
    read_writes = len(literal)   # 書き込み先を読めた書き込みの数（直接書いた文字列）
    # 名前を経由した書き込み：書き込み1回を「読めた」と数え、書き込み先は、その名前への代入のすべて
    for pattern in _SCRIPT_WRITE_BY_NAME:
        for m in pattern.finditer(head):
            if m.group(1) in assigned:
                read_writes += 1
                literal += assigned[m.group(1)]
    script = literal + [UNKNOWN_TARGET] * max(0, len(_SCRIPT_WRITE_ANY.findall(head)) - read_writes)
    tokens = _TOKEN.findall(head)
    for i, raw in enumerate(tokens):
        name = raw.lower()
        rest = tokens[i + 1:]
        if name == "tee":
            shell += [_unquote(t) for t in rest if not t.startswith(("-", "<"))]
        elif name in ("sed", "perl") and any(re.fullmatch(r"-[A-Za-z]*i\S*|--in-place\S*", t) for t in rest):
            shell += _in_place_edit_targets(rest)
        elif name in _PS_WRITE_CMDLETS:
            shell += _ps_cmdlet_targets(rest)
        elif name in _COPY_COMMANDS:
            shell += _copy_destination(rest)
        elif name in _PS_COPY_CMDLETS:
            shell += _ps_copy_destination(rest)
    return [(t, SHELL_WRITE) for t in shell] + [(t, SCRIPT_WRITE) for t in script]


def _copy_destination(args: list[str]) -> list[str]:
    """cp・mv・install の書き込み先：-t（--target-directory）の値、無ければ最後の位置引数（位置引数が2つ以上のとき）。"""
    positional: list[str] = []
    expect_target = False
    for t in args:
        if expect_target:
            return [_unquote(t)]
        if t in ("-t", "--target-directory"):
            expect_target = True
        elif t.startswith("--target-directory="):
            return [_unquote(t.split("=", 1)[1])]
        elif re.match(r"^\d?>|^[<|]", t):
            break
        elif not t.startswith("-"):
            positional.append(_unquote(t))
    return positional[-1:] if len(positional) >= 2 else []


def _ps_copy_destination(args: list[str]) -> list[str]:
    """Copy-Item・Move-Item の書き込み先：-Destination の値、無ければ2つ目の位置引数。"""
    positional: list[str] = []
    for i, t in enumerate(args):
        if t.lower() in ("-destination", "-dest") and i + 1 < len(args):
            return [_unquote(args[i + 1])]
        if not t.startswith("-") and not (i > 0 and args[i - 1].lower() in ("-path", "-literalpath")):
            positional.append(_unquote(t))
    return positional[1:2]


def _in_place_edit_targets(args: list[str]) -> list[str]:
    """sed -i・perl -i の書き込み先：-e・-f でスクリプトを渡していなければ、最初の位置引数はスクリプトなので除く。"""
    script_given = False
    positional: list[str] = []
    skip = False
    for t in args:
        if skip:
            skip = False
            continue
        if t in ("-e", "-f", "--expression", "--file"):
            script_given, skip = True, True
        elif t.startswith("--expression=") or t.startswith("--file="):
            script_given = True
        elif not t.startswith("-") and not t.startswith("<"):
            positional.append(_unquote(t))
    return positional if script_given else positional[1:]


def _ps_cmdlet_targets(args: list[str]) -> list[str]:
    """Set-Content 等の書き込み先：-Path（-FilePath・-LiteralPath）の値。無ければ、最初の位置引数。"""
    named: list[str] = []
    positional: list[str] = []
    expect = None
    for t in args:
        if expect == "path":
            named.append(_unquote(t))
            expect = None
        elif expect == "value":
            expect = None
        elif t.lower() in ("-path", "-filepath", "-literalpath", "-lp"):
            expect = "path"
        elif t.lower() in ("-value", "-encoding", "-inputobject", "-width", "-stream"):
            expect = "value"
        elif not t.startswith("-"):
            positional.append(_unquote(t))
    return named or positional[:1]


def repo_relative(path: str, root: str) -> str | None:
    """リポジトリの中なら、ルートからの相対パス（/区切り）を返す。外（ホーム・別の場所）なら None。
    Git Bash の `/d/dev/…` は `D:/dev/…` として読む。"""
    p = _msys_to_drive(path)
    if p.startswith("~"):
        return None
    rel = normalize_path(p, root)
    if rel == ".." or rel.startswith("../"):
        return None     # 相対パスで、リポジトリの外へ出た
    if not re.match(r"^(?:[/\\]|[A-Za-z]:)", p):
        return rel
    return None if re.match(r"^(?:/|[A-Za-z]:)", rel) else rel


def linked_worktree_roots(root: str) -> list[str]:
    """同じリポジトリの作業ツリー（`git worktree list` に出る本体・worktree。root 自身も含みうる。呼ぶ側が root を先に見る）。
    判定のたびに git を起動しないよう、`.git/worktrees/*/gitdir` を読む（root が worktree なら、`.git` のファイル → `commondir` で本体の .git へ）。
    指す先が無い登録（別の端末から移した・手で消した。prunable）は含めない。読めないときは空（今までどおり、リポジトリの外に倒れる）。"""
    try:
        base = pathlib.Path(root)
        dot = base / ".git"
        if dot.is_dir():
            common = dot
        elif dot.is_file():
            line = dot.read_text(encoding="utf-8").strip()
            if not line.startswith("gitdir:"):
                return []
            own = pathlib.Path(line[len("gitdir:"):].strip())
            own = own if own.is_absolute() else base / own
            common = own / (own / "commondir").read_text(encoding="utf-8").strip()
        else:
            return []
        common = common.resolve()
        candidates = [common.parent] + [pathlib.Path(g.read_text(encoding="utf-8").strip()).parent
                                        for g in sorted((common / "worktrees").glob("*/gitdir"))]
        return [str(c) for c in candidates if c.is_dir()]
    except (OSError, ValueError):
        return []


def workspace_relative(path: str, root: str) -> str | None:
    """root か、同じリポジトリのほかの作業ツリー（linked_worktree_roots）の中なら、その作業ツリーのルートからの相対パス。外なら None。
    CLAUDE.md は、別のセッションがいるときは worktree で書くと定める。worktree を外に数えると、書き換えの拒否が確認に格下げされる。"""
    rel = repo_relative(path, root)
    if rel is not None:
        return rel
    for other in linked_worktree_roots(root):
        rel = repo_relative(path, other)
        if rel is not None:
            return rel
    return None


def confirm_write_rule(rel: str, policy: dict) -> dict | None:
    """メインセッションが書くと確認になるパス（main_session_confirm_writes。台帳・project_state.yml）に当たる、最初の項目。"""
    for rule in policy.get("main_session_confirm_writes") or []:
        if matches_any(rel, rule.get("paths", [])):
            return rule
    return None


def confirm_rule_for_target(target: str, root: str, policy: dict) -> dict | None:
    """シェルの書き込み先（パス）に当たる main_session_confirm_writes の項目。リポジトリの外・読み取れないものは None。"""
    if target == UNKNOWN_TARGET or "$" in target or "%" in target:
        return None
    rel = workspace_relative(target, root)
    return confirm_write_rule(rel, policy) if rel is not None else None


def classify_write_target(target: str, root: str, policy: dict) -> str:
    """書き込み先の種類：temp（一時の置き場所）・confirm（台帳・project_state.yml）・output（rewrite_ask_paths）・
    repo（リポジトリの中。同じリポジトリのほかの作業ツリーを含む）・outside（リポジトリの外）・unknown（読み取れない・変数が残る）。"""
    if target == UNKNOWN_TARGET:
        return "unknown"
    unresolved = "$" in target or "%" in target   # 展開できなかった変数が残っている
    # リポジトリの中かを先に見る（リポジトリそのもの・worktree が一時の置き場所の下にあっても、中のファイルは一時のものではない）
    rel = None if unresolved else workspace_relative(target, root)
    if rel is None:
        if is_temp_path(target, policy):
            return "temp"
        return "unknown" if unresolved else "outside"
    if confirm_write_rule(rel, policy):
        return "confirm"
    if matches_any(rel, policy.get("rewrite_ask_paths", [])):
        return "output"
    return "repo"


def git_two_tier_rule(command: str, policy: dict) -> dict | None:
    """未コミットの変更・枝を失う git の操作（policy.yaml git_two_tier_commands）に当たる規則を返す。
    `git -C <パス>` か、cdした先が一時の置き場所なら対象外。"""
    for _tool, head, cwd, variables in walk_commands("Bash", command, policy):
        if not re.match(r"^git\b", head):
            continue
        directory = cwd
        option = re.search(r"\s-C\s+(\"[^\"]*\"|'[^']*'|\S+)", head)
        if option:
            directory = _join(cwd, _expand(_unquote(option.group(1)), variables))
        if directory and is_temp_path(directory, policy):
            continue
        for rule in policy.get("git_two_tier_commands", []):
            if re.search(rule["pattern"], head):
                return rule
    return None


DOTENV_NAME = ".env"
# glob が当たるかを確かめる名前（.env と、よくある .env.<名前>）と、当たってはいけない関係のない隠しファイル（当たれば、広すぎる glob）
_DOTENV_NAMES = (".env", ".env.local", ".env.production", ".env.development", ".env.test", ".env.staging", ".env.telemetry")
_UNRELATED_DOTFILES = (".gitignore", ".bashrc", ".eslintrc", ".npmrc")
_BRACE_ALTERNATIVES = re.compile(r"\{([^{}]*,[^{}]*)\}")
_SHELL_WORD = re.compile(r"[^\s=()<>|&;]+")


def _brace_expand(word: str, limit: int = 64) -> list[str]:
    """`{a,b}` の波括弧展開（入れ子可。`{x..y}` の連番は扱わない）。展開の数が limit を超えたら、超えた分は捨てる。"""
    words = [word]
    while len(words) <= limit and any(_BRACE_ALTERNATIVES.search(w) for w in words):
        expanded = []
        for w in words:
            m = _BRACE_ALTERNATIVES.search(w)
            expanded += [w] if not m else [w[:m.start()] + alt + w[m.end():] for alt in m.group(1).split(",")]
        words = expanded
    return words[:limit]


def glob_names_dotenv(word: str, allowed_suffix: str = ".example") -> bool:
    """1つの語（パス・glob・波括弧を含みうる）が、秘密を含みうる .env（.env と .env.<名前>。雛形 *.example を除く）に当たりうるか。
    名前を直接書く形は dotenv_commands.pattern が見る。ここは、シェルの glob（`.e*`・`.en?`）・波括弧（`.en{v,}`）・
    大文字（Windows は大文字小文字を区別しない）で書く形を見る。glob は、次のどちらかで、かつ、関係のない隠しファイル
    （_UNRELATED_DOTFILES）の2つ以上には当たらないものを対象にする（`.*`・`*`・`.[^a]*` は、隠しファイル全部・全部に当たる広すぎる
    指定なので対象外。`.e*` は `.eslintrc` の1つだけなので対象）：
      (1) `.env` そのものに当たり、`*`・`?`・`[…]` を除いた文字に、`.env` の文字（`.`・`e`・`n`・`v`）が2つ以上ある
          （`.?nv`・`.e*`・`*.env`・`*env*`。`**v`・`*t`・`*v` は、Python や正規表現に出る別のものなので対象外）
      (2) `.env.<名前>`（_DOTENV_NAMES）に当たり、glob の前の文字が `.env` で始まる（`.env.*`・`.env[.]*`）"""
    for expanded in _brace_expand(word.replace("\\", "/")):
        # 波括弧に使われなかった `,` と、対にならない `]` は、Python のリスト・引数の区切り（引用符を除いて語がつながったもの）
        for piece in expanded.split(","):
            base = _cut_at_unmatched_bracket(piece).rsplit("/", 1)[-1].lower()
            if not base or base.endswith(allowed_suffix.lower()):
                continue
            if not any(ch in base for ch in "*?["):
                if base == DOTENV_NAME or base.startswith(DOTENV_NAME + "."):
                    return True
            elif sum(fnmatch.fnmatchcase(name, base) for name in _UNRELATED_DOTFILES) < 2:
                literals = re.sub(r"\[[^\]]*\]|[*?]", "", base)
                aimed = fnmatch.fnmatchcase(DOTENV_NAME, base) and sum(ch in DOTENV_NAME for ch in literals) >= 2
                prefixed = (re.split(r"[*?\[]", base, maxsplit=1)[0].startswith(DOTENV_NAME)
                            and any(fnmatch.fnmatchcase(name, base) for name in _DOTENV_NAMES))
                if aimed or prefixed:
                    return True
    return False


def _cut_at_unmatched_bracket(text: str) -> str:
    depth = 0
    for i, ch in enumerate(text):
        if ch == "[":
            depth += 1
        elif ch == "]":
            if depth == 0:
                return text[:i]
            depth -= 1
    return text


def dotenv_glob_mentions(text: str, allowed_suffix: str = ".example") -> list[str]:
    """文字列の中の語のうち、glob・波括弧・大文字で .env に当たりうるもの（glob_names_dotenv）。
    引用符は、シェルが外してから語をつなぐため（`.e""nv`）、先に除く。"""
    unquoted = text.replace('"', "").replace("'", "")
    return [m.group(0) for m in _SHELL_WORD.finditer(unquoted) if glob_names_dotenv(m.group(0), allowed_suffix)]


def dotenv_mentions(command: str, policy: dict) -> list[str]:
    """コマンドの中の .env（雛形の *.example を除く）。名前を直接書く形と、glob・波括弧・大文字で書く形。"""
    config = policy.get("dotenv_commands") or {}
    suffix = config.get("allowed_suffix") or "\0"
    direct = [m.group(1) for m in re.finditer(config.get("pattern") or r"(?!)", command) if not m.group(1).lower().endswith(suffix)]
    return direct + [w for w in dotenv_glob_mentions(command, suffix) if w not in direct]


def blind_bash_denial(command: str, agent_rules: dict, policy: dict, root: str) -> str | None:
    """テストを見ないWorkerのBashを、テストの実行・gitの履歴からの読み出し・禁止パスを含むコマンドについて、拒否する。許可なら None。"""
    command = without_data(command)
    for rule in policy.get("blind_worker_bash", {}).get("forbidden_patterns", []):
        if re.search(rule["pattern"], command):
            return rule["reason"]
    normalized = command.replace("\\", "/")
    for pattern in blind_forbidden_paths(agent_rules, root):
        pattern_root = _pattern_root(pattern)
        if not pattern_root:
            continue
        # ディレクトリ（ledger・src/backend/tests等）は、後ろが区切りか終わりのとき。ファイル名の前半（runs/reports/checklist-）は、そのまま含まれるとき
        if pattern.endswith("/**"):
            if re.search(rf"(^|[\s\"'=:(/]){re.escape(pattern_root)}([/\s\"')]|$)", normalized):
                return f"テストの置き場所・テストを説明するもの（{pattern_root}）を含むコマンド"
        elif pattern_root in normalized:
            return f"テストを説明するもの（{pattern_root}）を含むコマンド"
    return None


def respond(data: dict, decision: str, reason: str, rule: str | None = None) -> None:
    """判定を記録して返す（deny・ask）。"""
    write_log(data, decision, reason, rule)
    (deny if decision == "deny" else ask)(reason)


def agent_write_verdict(data: dict, file_path: str, tool_name: str, agent_type: str, agent_rules: dict,
                        policy: dict, root: str) -> tuple[str, str]:
    """サブエージェントが file_path（リポジトリ直下からの相対パス）へ書いてよいか。("deny" か "allow", 理由) を返す。
    Write・Edit・NotebookEdit の判定。判定の順序：台帳・仕組み自身 → 読み取り専用 → allowed_write_paths → always_allowed_write_paths
    → forbidden_write_paths（＋_source） → 実行ごとの置き場所 → protected_paths → allowed_scope。"""
    # 全Agent共通：Ledgerの正本を直接書き換えない（対象パスの正本はpolicy.yaml protected_by_all_agents）
    protected_all = policy.get("protected_by_all_agents", [LEDGER_PROTECTED_SEGMENT + "**"])
    if matches_any(file_path, protected_all):
        return "deny", (
            f"サブエージェントからは書き換えられないパスです（policy.yaml protected_by_all_agents）: {file_path}。"
            "台帳はledger.py経由で、仕組みの変更はメインセッションが行います"
        )

    if agent_rules.get("read_only"):
        return "deny", f"{agent_type}は読み取り専用のAgentです（policy.yaml）"

    # 書ける場所が固定のAgent（skeleton-builder等）：allowed_write_paths の外は拒否する
    allowed_static = agent_rules.get("allowed_write_paths")
    if allowed_static is not None and not matches_any(file_path, allowed_static) \
            and not matches_any(file_path, agent_rules.get("always_allowed_write_paths", [])):
        return "deny", f"{agent_type}の書き込み先（policy.yaml allowed_write_paths）の外です: {file_path}"

    # allowed_scopeに関わらず常に書ける例外（完了報告の出力先等）
    if matches_any(file_path, agent_rules.get("always_allowed_write_paths", [])):
        return "allow", f"{tool_name}: always_allowed_write_pathsに該当"

    # 全Agent共通のforbidden_write_paths（policy.yaml直書き分＋project_scope.yaml参照分）
    forbidden_write = list(agent_rules.get("forbidden_write_paths", []))
    source = agent_rules.get("forbidden_write_paths_source", "")
    if source:
        resolved = resolve_path_list_source(root, source)
        if not resolved:
            # fail closedにはしない（project_scope.yaml未整備の別Agent・別Taskの動作を止めないため）が、
            # 無音で保護が消えるのを防ぐため、後で hook_log.jsonl から気づけるように記録する。
            write_log(
                data, "warn",
                f"{source} を解決できませんでした（project_scope.yaml未整備の可能性）。"
                f"forbidden_write_pathsのこの回の追加分は空です",
            )
        forbidden_write += resolved
    if matches_any(file_path, forbidden_write):
        return "deny", f"{agent_type}はこのパスへの書込みを禁止されています: {file_path}"

    # 実行ごとの置き場所（run が作り、LEDGER_WORK_DIR で渡す。感度確認の一時ファイル）。禁止の判定より後に置く（禁止が勝つ）
    if agent_rules.get("run_work_dir_writable") and in_run_work_dir(file_path, root):
        return "allow", f"{tool_name}: 実行ごとの置き場所（{RUN_WORK_DIR_ENV}）の下"

    # Task由来のallowed_scope／protected_paths（dev-worker・tester）
    if agent_rules.get("write_scope_source") or agent_rules.get("protected_paths_source"):
        task = load_task_scope(root)
        if task is None:
            return "deny", ("LEDGER_TASK_IDが未設定、またはTaskがLedgerに存在しません。"
                            "allowed_scopeを確認できないため書込みを拒否します")
        if matches_any(file_path, task.get("protected_paths", [])):
            return "deny", f"protected_pathsへの変更は禁止されています: {file_path}"
        allowed = task.get("allowed_scope", [])
        if not allowed:
            # 空のallowed_scopeは「どこでも書ける」ではない。範囲を確かめられないため拒否する
            return "deny", f"Task {task.get('id')}のallowed_scopeが空のため、書き込み先を確かめられません: {file_path}"
        if not matches_any(file_path, allowed):
            return "deny", f"Task {task.get('id')}のallowed_scope外への書込みです: {file_path}"

    return "allow", f"{tool_name}: 許可範囲内"


def rewrite_decision(data: dict, command: str, policy: dict, root: str) -> bool:
    """メインセッションの、ファイルを書き換えるシェルの操作を判定する。判定を返したら True。
    書き込み先がすべて一時の置き場所なら何もしない。台帳・project_state.yml なら、その項目の理由で確認。action: deny の規則に当たり、
    書き込み先にリポジトリの中があれば拒否（理由はAIに届く）。それ以外（出力の置き場所・リポジトリの外・読み取れない・
    スクリプトの書き込み）は確認。"""
    matched = [rule for rule in policy.get("file_rewrite_commands", []) if re.search(rule["pattern"], command)]
    if not matched:
        return False
    targets = rewrite_targets(command, policy, data.get("cwd"))
    classified = [(classify_write_target(t, root, policy), source) for t, source in targets]
    kinds = {kind for kind, _source in classified} or {"unknown"}
    if kinds == {"temp"}:
        return False
    if "confirm" in kinds:
        confirm = policy.get("main_session_confirm_writes") or []
        hits = [rule for t, _source in targets if (rule := confirm_rule_for_target(t, root, policy))]
        config = min(hits, key=confirm.index)   # 複数に当たるときは、一覧で先の項目（台帳）の理由
        respond(data, "ask", f"[{config.get('id')}] {config.get('reason')}", config.get("id"))
        return True
    # 拒否は、書き込み先がリポジトリの中（worktree を含む）と読み取れたときだけ。規則ごとに、その規則が扱う書き込み
    # （スクリプトの中の書き込みは writes_in: script の規則、それ以外はシェルの操作）がリポジトリの中へのものかを見る
    for rule in matched:
        source = SCRIPT_WRITE if rule.get("writes_in") == "script" else SHELL_WRITE
        if rule.get("action") == "deny" and ("repo", source) in classified:
            message = str(policy.get("file_rewrite_deny_message", "{reason}")).format(reason=rule["reason"])
            respond(data, "deny", f"[{rule['id']}] {message}", rule["id"])
            return True
    # 確認（出力の置き場所・リポジトリの外・読み取れない書き込み先）：当たった規則のうち、先の規則の理由を示す
    rule = matched[0]
    message = str(policy.get("file_rewrite_message", "{reason}")).format(reason=rule["reason"])
    respond(data, "ask", f"[{rule['id']}] {message}", rule["id"])
    return True


def protected_shell_write(command: str, policy: dict, root: str, cwd: str | None = None) -> str | None:
    """シェルの操作の書き込み先のうち、台帳・仕組み自身（protected_by_all_agents）に当たるものを返す（サブエージェント用）。"""
    protected = policy.get("protected_by_all_agents", [LEDGER_PROTECTED_SEGMENT + "**"])
    for target, source in rewrite_targets(command, policy, cwd):
        # リポジトリの中かを先に見る（リポジトリが一時の置き場所の下にあっても、中のファイルは一時のものではない。classify_write_target と同じ）
        if source != SHELL_WRITE or target == UNKNOWN_TARGET:
            continue
        rel = repo_relative(target, root)
        if rel is not None and matches_any(rel, protected):
            return rel
    return None


def scoped_shell_write_denial(data: dict, tool_name: str, command: str, agent_type: str, agent_rules: dict,
                              policy: dict, root: str) -> tuple[dict, str] | None:
    """書ける範囲を持つサブエージェント（write_scope_source・allowed_write_paths）の、シェル・スクリプトの書き込みを、
    Write・Edit と同じ範囲（agent_write_verdict）で判定する。拒否なら (policy.yaml scoped_shell_writes の項目, 理由の詳細)。
    書き込み先は、Hook の入力の cwd を基準に読む。一時の置き場所は通す。リポジトリの外・読み取れない書き込み先は拒否する
    （ヘッドレスでは確認が拒否に変わるため、確認は使わない。拒否の理由は AI に届き、書き込み先を書いた形に打ち直せる）。"""
    if not (agent_rules.get("write_scope_source") or agent_rules.get("allowed_write_paths") is not None):
        return None
    config = policy.get("scoped_shell_writes") or {}
    for target, _source in rewrite_targets(command, policy, data.get("cwd")):
        kind = classify_write_target(target, root, policy)
        if kind == "temp":
            continue
        if kind == "unknown":
            return config.get("unknown") or {}, target
        if kind == "outside":
            return config.get("outside") or {}, target
        rel = workspace_relative(target, root) or target
        decision, reason = agent_write_verdict(data, rel, tool_name, agent_type, agent_rules, policy, root)
        if decision == "deny":
            return config.get("scope") or {}, reason
    return None


def grep_glob_names_dotenv(tool_input: dict) -> bool:
    """Grep のファイル名の絞り込み（glob）が .env を指すか（雛形の *.example は除く）。パスの判定をすり抜けるため別に見る。"""
    glob = str(tool_input.get("glob") or "")
    return (".env" in glob and not glob.endswith(".example")) or bool(dotenv_glob_mentions(glob))


def _watched_values(text: str, keys: list[str]) -> list | None:
    """YAML として読んだ、トップレベルのキーの値（キーが無ければ None）。読めない・辞書でないときは None（比べられない）。
    重複したキーは、YAML の読み方（最後が効く）に従う。"""
    import yaml     # load_policy と同じ理由で、関数の中で読み込む
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    return [data.get(key) for key in keys] if isinstance(data, dict) else None


def watched_keys_change(rule: dict, tool_name: str, tool_input: dict, root: str, rel: str) -> bool:
    """Write・Edit を今のファイルに当てたとき、rule の watch_keys の値が変わるか。比べられないとき（読めない・Edit の文字列が
    一致しない・内容が無い・NotebookEdit）は True（確認の側）。"""
    try:
        current = pathlib.Path(root, rel).read_text(encoding="utf-8")   # 改行は読み込みで LF にそろう
    except (OSError, UnicodeDecodeError):
        return True
    if tool_name == "Write":
        new = tool_input.get("content")
    elif tool_name == "Edit":
        old_s, new_s = tool_input.get("old_string"), tool_input.get("new_string")
        if not isinstance(old_s, str) or not isinstance(new_s, str) or not old_s:
            return True
        old_s, new_s = old_s.replace("\r\n", "\n"), new_s.replace("\r\n", "\n")
        if old_s not in current:
            return True
        new = current.replace(old_s, new_s) if tool_input.get("replace_all") else current.replace(old_s, new_s, 1)
    else:
        return True
    if not isinstance(new, str):
        return True
    keys = list(rule.get("watch_keys") or [])
    before, after = _watched_values(current, keys), _watched_values(new.replace("\r\n", "\n"), keys)
    return before is None or after is None or before != after


def main_session_file_decision(data: dict, tool_name: str, tool_input: dict, root: str) -> None:
    """メインセッションの Write・Edit・NotebookEdit・Read・Grep：台帳・project_state.yml の直接の書き換えと、.env の読み取りだけ確認にする。"""
    raw = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path") or ""
    path = normalize_path(raw, root) if raw else ""
    if path and tool_name in ("Write", "Edit", "NotebookEdit"):
        policy = load_policy()
        config = confirm_write_rule(path, policy)
        if config and config.get("watch_keys") and not watched_keys_change(config, tool_name, tool_input, root, path):
            config = None
        if config:
            respond(data, "ask", f"[{config.get('id')}] {config.get('reason')}: {path}", config.get("id"))
            return
    if tool_name in ("Read", "Grep") and (path or grep_glob_names_dotenv(tool_input)):
        policy = load_policy()
        if grep_glob_names_dotenv(tool_input) or (
                matches_any(path, policy.get("forbidden_read_all_agents", []))
                and not matches_any(path, policy.get("forbidden_read_all_agents_exceptions", []))):
            config = policy.get("dotenv_commands") or {}
            respond(data, "ask", f"[{config.get('main_id')}] {config.get('main_reason')}（{path}）", config.get("main_id"))
            return
    write_log(data, "allow", "メインセッション（agent_type無し）")


def dispatch(data: dict, tool_name: str, agent_type: str | None, tool_input: dict, root: str) -> None:
    # --- Bash・PowerShell：危険Commandパターンは全Agent（メインセッションも含む）に適用する ---
    if tool_name in ("Bash", "PowerShell"):
        command = tool_input.get("command") or ""
        policy = load_policy()
        # policy.yamlに明示的に定義したread_onlyのAgentは、許可リストに一致するコマンドだけを通す。
        # 承認コマンドの確認（ask）より先に判定する（読み取り専用のAgentが承認を求める場面は無いため）。
        defined_rules = policy.get("agents", {}).get(agent_type) if agent_type else None
        passed_allowlist = False
        if defined_rules and defined_rules.get("read_only"):
            denial = read_only_command_denial(tool_name, command, defined_rules, policy)
            if denial:
                reason = f"{agent_type}: {denial}"
                respond(data, "deny", reason)
                return
            passed_allowlist = True
        # 実行されない文字列（コミットメッセージ・ファイルへ書くヒアドキュメントの本文・echoの文）を除いてから判定する。
        stripped = without_data(command)
        # 危険Commandは、承認・書き換えの判定より先に行う（承認のコマンドと連結しても、確認に格下げされないように）。
        for rule in policy.get("dangerous_commands", []):
            if re.search(rule["pattern"], stripped):
                reason = f"危険Commandとして拒否 [{rule.get('id', '-')}]: {rule['reason']}"
                respond(data, "deny", reason, rule.get("id"))
                return
        # 再帰削除：対象のパスごとに判定する（ルート等は全員deny、一時の置き場所は通す、それ以外はメインはask・サブエージェントはdeny）
        verdict = deletion_verdict(tool_name, stripped, policy)
        if verdict:
            config = policy.get("deletion") or {}
            kind, target = verdict
            if kind == "deny":
                reason = f"危険Commandとして拒否 [{config.get('deny_id', '-')}]: {config.get('deny_reason', '')}（対象: {target}）"
                respond(data, "deny", reason, config.get("deny_id"))
                return
            reason = f"[{config.get('repo_id', '-')}] {config.get('repo_reason', '')}（対象: {target}）"
            if agent_type:
                reason = f"{agent_type}: {reason}。{config.get('repo_message_subagent', '')}"
                respond(data, "deny", reason, config.get("repo_id"))
            else:
                reason += "。消してよいか、ユーザーに確認してください"
                respond(data, "ask", reason, config.get("repo_id"))
            return
        # git で未コミットの変更・枝を失う操作：メインセッションは確認、サブエージェントは拒否（一時の置き場所の中は対象外）
        rule = git_two_tier_rule(stripped, policy)
        if rule:
            reason = f"[{rule['id']}] {rule['reason']}"
            if agent_type:
                respond(data, "deny", f"{agent_type}: {reason}。{policy.get('git_two_tier_message_subagent', '')}", rule["id"])
            elif rule.get("main_action") == "deny":   # メインも拒否する規則（理由に、代わりのやり方と `!` での実行を書く）
                respond(data, "deny", reason, rule["id"])
            else:
                respond(data, "ask", f"{reason}。捨ててよいか、ユーザーに確認してください", rule["id"])
            return
        # .env：サブエージェントは拒否、メインセッションは確認（雛形の *.example は除く）
        mentions = dotenv_mentions(stripped, policy)
        if mentions:
            config = policy.get("dotenv_commands") or {}
            if agent_type:
                respond(data, "deny", f"{agent_type}: [{config.get('agent_id')}] {config.get('agent_reason')}（{mentions[0]}）",
                        config.get("agent_id"))
            else:
                respond(data, "ask", f"[{config.get('main_id')}] {config.get('main_reason')}（{mentions[0]}）", config.get("main_id"))
            return
        # サブエージェントのシェルの書き込みで、書き込み先が台帳・仕組み自身なら拒否（Write・Edit と同じ保護）
        if agent_type:
            target = protected_shell_write(stripped, policy, root, data.get("cwd"))
            if target:
                config = policy.get("protected_bash_writes") or {}
                respond(data, "deny", f"{agent_type}: [{config.get('id')}] {config.get('reason')}（{target}）", config.get("id"))
                return
        # 書ける範囲を持つサブエージェントのシェル・スクリプトの書き込みは、Write・Edit と同じ範囲で判定する
        if agent_type and defined_rules:
            scoped = scoped_shell_write_denial(data, tool_name, stripped, agent_type, defined_rules, policy, root)
            if scoped:
                item, detail = scoped
                respond(data, "deny", f"{agent_type}: [{item.get('id')}] {item.get('reason')}（{detail}）", item.get("id"))
                return
        # 確かめるだけのコマンド（loop --dry-run）に承認の引数を付けた呼び出しは拒否する。承認の確認より先に当てる
        # （確認にすると、何も決めない操作でユーザーに確認が出る。拒否の理由は AI に届き、引数を外して打ち直せる）
        needless = needless_decision_option_rule(stripped, policy)
        if needless:
            respond(data, "deny", f"[{needless['id']}] {needless['reason']}", needless["id"])
            return
        # 人が決める承認コマンドは、Agentを問わず必ずユーザーに確認する。
        # denyではなくask：承認そのものは正当な操作であり、ユーザーが明示すれば進めてよいため。
        rule = human_decision_rule(stripped, policy)
        if rule:
            reason = f"人が決める承認コマンドです。実行前にユーザーに確認してください [{rule.get('id', '-')}]: {rule['reason']}"
            respond(data, "ask", reason, rule.get("id"))
            return
        # テストを見ないWorker（版3のFeatureのDev Task）：テストの実行・履歴からの読み出し・禁止パスを含むコマンドを拒否する
        if tool_name == "Bash" and blind_active(defined_rules):
            denial = blind_bash_denial(command, defined_rules, policy, root)
            if denial:
                reason = f"{agent_type}: テストを見ないWorkerには使えないコマンドです: {denial}"
                respond(data, "deny", reason)
                return
        # ファイルを書き換えるシェルの操作（メインセッションだけ。ヘッドレスのエージェントは、askが拒否に変わるため対象外）
        if not agent_type and rewrite_decision(data, stripped, policy, root):
            return
        # 台帳を書き換える ledger.py の出力を、行を切る道具へ流す呼び出し（メインセッションだけ。ヘッドレス・サブエージェントは対象外）
        if not agent_type:
            cut = ledger_output_cut(stripped, policy)
            if cut:
                respond(data, "deny", f"[{cut['id']}] {cut['reason']}", cut["id"])   # 拒否の理由は AI に届く（確認の理由は届かない）
                return
        # 外部通信：宛先が許可の宛先（ループバック・network_allow）だけなら通す。サブエージェントは外部宛を拒否、メインは確認
        external = external_network_destinations(tool_name, stripped, policy, root, agent_type or "main")
        if external:
            config = policy.get("network_commands") or {}
            shown = "、".join(dict.fromkeys(external))[:200]
            if agent_type:
                respond(data, "deny", f"{agent_type}: [{config.get('id')}] {config.get('agent_reason')}（宛先: {shown}）", config.get("id"))
            else:
                respond(data, "ask", f"[{config.get('id')}] {config.get('main_reason')}（宛先: {shown}）", config.get("id"))
            return
        # サブエージェントのパッケージの取得は、記録だけ（warn）にして観察する。作業は止めない
        if agent_type:
            for rule in policy.get("network_observe", []):
                if re.search(rule["pattern"], stripped):
                    write_log(data, "warn", f"[{rule['id']}] {rule['reason']}（記録だけ。止めない）", rule["id"])
        reason = f"{tool_name}: 危険Commandパターンに該当せず"
        if agent_type and (passed_allowlist or os.environ.get(HEADLESS_ENV_VAR) == "1"):
            # 明示的に許可するのは、次の2つに限る（allowは通常の確認プロンプトを迂回するため）。
            #  - ヘッドレス実行（ledger.pyが印を付けて起動。dontAskでは、明示的にallowされないBashは確認なしで拒否される）
            #  - 読み取り専用のAgentの許可リストを通ったBash（読み取り系で、止めると調査が進まない）
            # 上記以外の対話のサブエージェントは判断を返さず、メインセッションと同じ通常の確認に任せる。
            write_log(data, "allow", reason)
            allow(reason)
        elif agent_type:
            write_log(data, "defer", f"{reason}。対話のサブエージェントのため判断を返さず、通常の確認に任せる")
        else:
            write_log(data, "allow", reason)
        return

    # --- メインセッション（agent_type無し）：台帳の直接の書き換えと、.env の読み取りだけ確認にする。ほかは対象外 ---
    if not agent_type:
        main_session_file_decision(data, tool_name, tool_input, root)
        return

    policy = load_policy()
    agent_rules = policy.get("agents", {}).get(agent_type, policy.get("default_for_undefined_agent", {}))

    # NotebookEdit は書き込み先を notebook_path で渡す
    file_path_raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    file_path = normalize_path(file_path_raw, root) if file_path_raw else ""

    # --- Read系：forbidden_read_paths（全Agent共通の.env禁止＋Agentごとの禁止） ---
    # Read は file_path、Grep・Glob は path（省略時はcwd全体）でパスを渡す。
    # file_path基準だけで判定すると、Grep・Globは常に対象外になってしまう。
    if tool_name in ("Read", "Grep", "Glob"):
        if tool_name == "Read":
            search_path = file_path
        else:
            search_path_raw = tool_input.get("path") or ""
            search_path = normalize_path(search_path_raw, root) if search_path_raw else ""

        # 全Agent共通：.env。exceptionsに一致すれば除外する。
        # Grep のファイル名の絞り込み（glob）で .env を指すものは、パスの判定をすり抜けるため、先に拒否する
        if tool_name == "Grep" and grep_glob_names_dotenv(tool_input):
            respond(data, "deny", f"秘密情報を含みうるファイル（.env）を、Grepのglobで探すことは全Agent共通で禁止されています: {tool_input.get('glob')}")
            return
        global_forbidden = policy.get("forbidden_read_all_agents", [])
        global_exceptions = policy.get("forbidden_read_all_agents_exceptions", [])
        if path_overlaps_forbidden(search_path, global_forbidden) and not matches_any(search_path, global_exceptions):
            if search_path:
                reason = f"秘密情報を含みうるパスの読取は全Agent共通で禁止されています: {search_path}"
            else:
                reason = (
                    f"{tool_name}のpathを省略すると、リポジトリ全体（秘密情報を含みうる場所を含む）が対象になるため拒否します。"
                    "pathに、探したいディレクトリかファイルを指定して読み直してください"
                )
            respond(data, "deny", reason)
            return

        forbidden, unresolved = agent_forbidden_read_paths(agent_rules, root)
        if unresolved:
            # 書込み側（forbidden_write_paths_source）と異なり、読取専用Agentを
            # 止めても他Agent・他Taskの作業は壊れないため、解決できないときはfail closedにする。
            reason = (
                f"{agent_type}: {unresolved} を解決できませんでした"
                "（project_scope.yaml未整備の可能性）。読取専用Agentのため安全側で拒否します"
            )
            respond(data, "deny", reason)
            return
        if blind_active(agent_rules):       # テストを見ないWorker：テスト・台帳・仕様書・計画の出力も読めない
            forbidden += blind_forbidden_paths(agent_rules, root)

        if path_overlaps_forbidden(search_path, forbidden):
            if search_path:
                reason = (
                    f"{agent_type}はこのパスの読取を禁止されています: {search_path}"
                    "（禁止された場所を含む親のディレクトリも対象です。読んでよい、より下のディレクトリかファイルを指定して読み直してください）"
                )
            else:
                reason = (
                    f"{agent_type}は、{tool_name}のpathを省略したリポジトリ全体の探索を禁止されています。"
                    "pathに、読んでよいディレクトリかファイルを指定して読み直してください"
                )
            respond(data, "deny", reason)
            return
        reason = f"{tool_name}: forbidden_read_pathsに該当せず"
        write_log(data, "allow", reason)
        allow(reason)
        return

    # --- Write・Edit ---
    # NotebookEdit も、Write・Edit と同じ判定に掛ける（読み取り専用のAgent・範囲の決まったAgentが、ノートブックの形で書けないように）
    if tool_name in ("Write", "Edit", "NotebookEdit") and file_path:
        write_decision, reason = agent_write_verdict(data, file_path, tool_name, agent_type, agent_rules, policy, root)
        if write_decision == "deny":
            respond(data, "deny", reason)
            return
        write_log(data, "allow", reason)
        allow(reason)
        return

    # ここに到達するのは、上で判定するツール（settings.json の matcher と同じ）以外のtool_name、
    # またはWrite・Edit・NotebookEditで書き込み先が取れなかった場合。
    # 未分類のツール種別を明示的にallowはしない（dontAskモードの既定＝拒否に委ねる。
    # 新しいツールへ拡張するときは、まずこの関数に判定を追加してから使わせる）。
    write_log(data, "allow", "対象外のtool_name")


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001  入力の異常は、下の理由で通す
        # 入力そのものが解釈できない場合、agent_typeも分からずfail closedの判断ができない。
        # policy.yaml・PyYAML等の設定不備とは別の話（harness側の入力異常）のため、
        # ここだけは既存どおり通す。
        sys.exit(0)

    tool_name = data.get("tool_name") or ""
    agent_type = data.get("agent_type")
    tool_input = data.get("tool_input") or {}
    root = project_dir(data)

    try:
        dispatch(data, tool_name, agent_type, tool_input, root)
    except Exception as exc:  # noqa: BLE001  判定の不具合は fail で扱う（サブエージェントは拒否、メインは確認）
        fail(data, agent_type, f"{type(exc).__name__}: {exc}")

    sys.exit(0)


if __name__ == "__main__":
    main()
