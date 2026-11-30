"""ヘッドレスのAgentの起動に共通する処理（環境変数・ターン数の上限・読み取り専用の分析・差分の分割・入力の組み立て）。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ledgerlib.agents import run_end
from ledgerlib.domain.plan_diff import _diff_by_fingerprint
from ledgerlib.domain.review import QUALITY_REVIEW_POINT, _entity_fingerprint, _extract_last_yaml_block, _plan_entities
from ledgerlib.gitops import _git_text, _run_tree, executor_fields
from ledgerlib.paths import REPO_ROOT, SCHEMA_FILES
from ledgerlib.scope import load_headless_env_extra, load_test_runner
from ledgerlib.store import _all_entities, load_rules, load_yaml, now_iso, save_yaml, validate_against_schema


HEADLESS_ENV_VAR = "LEDGER_HEADLESS"

_PATH_REQUIRED_NOTE = "（path を省く、またはリポジトリ全体を指定すると Hook が拒否します）"   # 読み取り専用の役への、Grep・Glob の注意


def _env_allowlist() -> list[str]:
    """子に渡す環境変数の許可リスト：基本（ledger_rules.yaml の headless_execution.env_allowlist）に、案件の追加
    （project_scope.yaml の headless_env_extra）を足したもの。基本の一覧が無いときは、親の環境を丸ごと渡さず、止める。
    書式は名前、または末尾が * の前方一致（`*` だけは、全部を渡すことになるため認めない）。"""
    base = load_rules().get("headless_execution", {}).get("env_allowlist")
    if not base:
        raise ValueError("tools/ledger_rules.yaml の headless_execution.env_allowlist がありません（子に渡す環境変数を決められません）")
    allowlist = [*base, *load_headless_env_extra()]
    for entry in allowlist:
        if not isinstance(entry, str) or not entry.strip().rstrip("*"):
            raise ValueError(f"環境変数の許可リストの項目が正しくありません: {entry!r}（名前、または末尾が * の前方一致。* だけは使えません）")
    return allowlist


def _env_name_allowed(name: str, allowlist: list[str]) -> bool:
    """Windows は名前の大文字・小文字を区別しないため、大文字にそろえて比べる。"""
    upper = name.upper()
    for entry in allowlist:
        pattern = entry.strip().upper()
        if upper.startswith(pattern[:-1]) if pattern.endswith("*") else upper == pattern:
            return True
    return False


def _headless_env() -> dict[str, str]:
    """`claude -p` をヘッドレスで起動するときの環境変数：許可リスト（_env_allowlist）にある名前だけを、親の環境から写す
    （DB の接続情報・親のセッションに結び付いた変数など、子が要らない秘密を渡さないため）。印（LEDGER_HEADLESS=1）を付ける。
    Hook（enforce_scope.py）は、この印があるときに限って、サブエージェントのBashを明示的にallowする。
    ヘッドレス（dontAsk）では、明示的にallowされないBashは確認なしで拒否される。対話のサブエージェントには
    印が無く、通常の確認に任せる。起動する箇所はすべてこの関数を通すこと（test_headless_marker.pyが検査する）。"""
    allowlist = _env_allowlist()
    env = {name: value for name, value in os.environ.items() if _env_name_allowed(name, allowlist)}
    env[HEADLESS_ENV_VAR] = "1"
    return env


# 起動に失敗したとき、環境変数を落としたせいかを疑う手がかりとして、名前を挙げる系（認証・クラウド・プロキシ・証明書）
_ENV_HINT_RE = re.compile(r"(?i)anthropic|bedrock|vertex|aws_|azure|google|proxy|cert|ca_bundle|claude_code_use|claude_config")


def _dropped_env_note(dropped: list[str]) -> str:
    """子に渡さなかった環境変数の名前を、失敗したときに知らせる文（値は出さない。関係の薄い名前は数だけ）。"""
    hints = sorted(name for name in dropped if _ENV_HINT_RE.search(name))
    note = (f"参考：許可リストに無い環境変数 {len(dropped)} 個を、子（claude -p）に渡していません"
            "（tools/ledger_rules.yaml の headless_execution.env_allowlist。案件ごとの追加は project_scope.yaml の headless_env_extra）。"
            "起動・認証・接続で失敗しているときは、必要な名前を足してください。")
    return note + (f"認証・接続に関わりそうな名前：{', '.join(hints)}" if hints else "")


def _max_turns_args() -> list[str]:
    """claude -p のターン数の上限（headless_execution.max_turns）。未設定なら付けない。
    金額（max_budget_usd）では止まらない、ターン数が多い安価な暴走の歯止め。"""
    max_turns = load_rules().get("headless_execution", {}).get("max_turns")
    return ["--max-turns", str(max_turns)] if max_turns else []


def _turn_limit_note(result_json: object) -> str | None:
    """ターン数の上限に達して打ち切られたときの案内。それ以外はNone。
    上限到達は、終了コード1・subtype=error_max_turns・terminal_reason=max_turns・is_error=true で終わる（実測）。"""
    if isinstance(result_json, dict) and result_json.get("terminal_reason") == "max_turns":
        limit = load_rules().get("headless_execution", {}).get("max_turns")
        return (f"ターン数の上限（{limit}）に達して打ち切られました（num_turns={result_json.get('num_turns')}）。"
                "同じことを繰り返していないか、Taskの粒度が大きすぎないかを、会話記録（実行記録のtranscript_ref）で"
                "確かめてください。正常な実行が上限に届く場合は、tools/ledger_rules.yamlのheadless_execution.max_turnsを見直します")
    return None


TIMEOUT_REASON = "timeout"            # 時間の上限で止めたときの terminal_reason（claude -p の値 max_turns・api_error と並ぶ）
DEFAULT_HEADLESS_TIMEOUT_SEC = 5400


def _headless_timeout() -> int:
    """claude -p の1回の実行の時間の上限（秒）。ledger_rules.yaml の headless_execution.timeout_sec、無ければ既定値。"""
    return int(load_rules().get("headless_execution", {}).get("timeout_sec") or DEFAULT_HEADLESS_TIMEOUT_SEC)


_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Markdown の先頭の frontmatter（--- で囲んだ YAML）と本文に分ける。frontmatter が無ければ空の辞書と全文。"""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    data = yaml.safe_load(m.group(1))
    return (data if isinstance(data, dict) else {}), text[m.end():]


def _agent_skills(agent_file: Path) -> list[str]:
    """エージェント定義の frontmatter の `skills:`（カンマ区切りの文字列か一覧）の Skill の名前。無ければ空。"""
    meta, _ = _split_frontmatter(agent_file.read_text(encoding="utf-8"))
    skills = meta.get("skills") or []
    if isinstance(skills, str):
        skills = skills.split(",")
    return [str(s).strip() for s in skills if str(s).strip()]


def _agent_skill_prompt(agent: str) -> str:
    """エージェント定義（.claude/agents/<agent>.md）の `skills:` の Skill の本文を、起動時に足す文にする。`skills:` が無ければ空。
    `claude -p --agent` の起動では `skills:` の本文が読み込まれないため、ヘッドレスの起動だけが使う（対話のサブエージェントでは
    Claude Code が読み込む）。定義が無いときは空（起動の側が知らせる）。
    指定された Skill が読めないときは ValueError（手順を受け取らないまま動かさない）。"""
    agent_file = REPO_ROOT / ".claude" / "agents" / f"{agent}.md"
    if not agent_file.exists():
        return ""
    parts = []
    for name in _agent_skills(agent_file):
        skill_rel = f".claude/skills/{name}/SKILL.md"
        try:
            text = (REPO_ROOT / skill_rel).read_text(encoding="utf-8")
        except OSError as e:
            raise ValueError(f"{agent} の定義の skills: にある Skill {name} を読めません（{skill_rel}: {e}）") from e
        _, body = _split_frontmatter(text)
        parts.append(f"## Skill `{name}`（{skill_rel}）\n\n{body.strip()}\n")
    if not parts:
        return ""
    return ("# このエージェントの Skill\n\n定義の `skills:` にある Skill の本文です（ledger.py が起動時に渡しています）。"
            "定義の指示と合わせて従ってください。\n\n" + "\n".join(parts))


# claude の --effort が受け付ける値（claude 2.1.322 の警告の文面で確かめた）。語彙の外の値を渡すと、claude は警告だけ出して
# 既定の深さで動き、終了コードは0になる。黙って既定で動かないよう、起動の前にここで止める。
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


def _agent_effort_args(agent: str) -> list[str]:
    """エージェント定義の frontmatter の `effort:` を `--effort <値>` にする。書かれていない・定義が無いときは空（claude の既定）。
    定義の `effort:` が `--agent` の起動で効くかは公式の資料に無いため、引数で確実に渡す。
    語彙（EFFORT_LEVELS）の外の値は ValueError（起動しない）。"""
    agent_file = REPO_ROOT / ".claude" / "agents" / f"{agent}.md"
    if not agent_file.exists():
        return []
    meta, _ = _split_frontmatter(agent_file.read_text(encoding="utf-8"))
    effort = meta.get("effort")
    if effort is None:
        return []
    if str(effort) not in EFFORT_LEVELS:
        raise ValueError(f"{agent} の定義の effort: {effort!r} は、claude の --effort の値（{'・'.join(EFFORT_LEVELS)}）にありません")
    return ["--effort", str(effort)]


@dataclass
class HeadlessResult:
    """`claude -p` の1回の実行の結果。result_json は、出力がJSONの辞書として読めなかったときは空の辞書。
    時間の上限で止めたときは、terminal_reason（TIMEOUT_REASON）だけを持つ。"""
    stdout: str
    stderr: str
    result_json: dict[str, Any]
    is_error: bool
    result_text: str
    started_at: str
    finished_at: str

    def record_fields(self) -> dict[str, Any]:
        """実行記録に残す、費用・使用量・打ち切りの理由（値が無い項目はNone）。"""
        j = self.result_json
        return {"usage": j.get("usage"), "model_usage": j.get("modelUsage"), "total_cost_usd": j.get("total_cost_usd"),
                "session_id": j.get("session_id"), "num_turns": j.get("num_turns"), "terminal_reason": j.get("terminal_reason")}


def _run_claude_headless(agent: str, prompt: str, extra_env: dict[str, str] | None = None,
                         on_start=None, max_budget_usd: float | None = None) -> HeadlessResult | None:
    """`claude -p --agent <agent>` をヘッドレスで1回起動し、出力のJSONを読む。`claude -p` を起動する入口はここだけにする
    （起動の仕方・例外の扱い・出力の読み方を、呼ぶ側ごとに違えないため）。claude コマンドが無いときは、知らせてNoneを返す。
    出力がJSONの辞書として読めないとき（空・壊れたJSON・辞書でない値）は、エラー終了として扱う。
    on_start は、claude を起動した直後に、そのpidを渡して呼ぶ（_run_tree）。
    max_budget_usd は、1回の実行の費用の上限。省くと headless_execution.max_budget_usd。"""
    try:
        env = _headless_env()
        skill_prompt = _agent_skill_prompt(agent)
        effort_args = _agent_effort_args(agent)
    except ValueError as e:   # 許可リストが無い・正しくない、Skill が読めない、effort が語彙の外：起動しない
        print(f"エラー: {e}", file=sys.stderr)
        return None
    dropped = sorted(set(os.environ) - set(env))
    env.update(extra_env or {})
    if max_budget_usd is None:
        max_budget_usd = load_rules().get("headless_execution", {}).get("max_budget_usd")
    cmd = [
        "claude", "-p",
        "--agent", agent,
        *effort_args,
        # bypassPermissionsではなくdontAsk：Read等の既定許可と、enforce_scope.pyが明示的にallowしたものだけが通り、
        # それ以外（Hookの想定外のツール種別・fail closedでdeny/無決定になったもの）は自動で拒否される。
        # bypassPermissionsは何もかも許可するため、Hookに穴があっても気づけなかった。
        # 読み取り専用Agentでは、Read/Grep/Globの既定許可と、forbidden_read_pathsによる拒否だけが働く。
        "--permission-mode", "dontAsk",
        "--output-format", "json",
    ]
    if max_budget_usd:
        cmd += ["--max-budget-usd", str(max_budget_usd)]
    cmd += _max_turns_args()
    skill_file = None
    if skill_prompt:
        # Skill の本文はファイルで渡す（引数では、依頼文と同じくコマンドライン長の上限に掛かる。Skill は1つで1万字を超える）
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", prefix=f"skills_{agent}_", delete=False) as f:
            f.write(skill_prompt)
        skill_file = Path(f.name)
        cmd += ["--append-system-prompt-file", str(skill_file)]
    timeout = _headless_timeout()
    started_at = now_iso()
    try:
        # 依頼文は標準入力で渡す。引数で渡すと、Windowsのコマンドライン長の上限（32,767文字）を
        # 超えたときにFileNotFoundError（WinError 206）になる（Test Caseの多いTaskで発生した）
        result = _run_tree(cmd, cwd=REPO_ROOT, env=env, input_text=prompt, timeout=timeout, on_start=on_start)
    except FileNotFoundError:
        print("エラー: claude コマンドが見つかりません", file=sys.stderr)
        return None
    except subprocess.TimeoutExpired:
        # 固まった実行は、人が止めるまで待ち続ける。上限で、起動した子のプロセスまで止める（_run_tree）
        print(f"エラー: claude -p が、時間の上限（{timeout}秒。ledger_rules.yaml の headless_execution.timeout_sec）までに"
              "終わらなかったため、起動した子のプロセスまで止めました", file=sys.stderr)
        return HeadlessResult("", "", {"terminal_reason": TIMEOUT_REASON}, True, "", started_at, now_iso())
    finally:
        if skill_file is not None:
            skill_file.unlink(missing_ok=True)
    finished_at = now_iso()
    if result.returncode != 0 and dropped:
        print(_dropped_env_note(dropped), file=sys.stderr)

    try:
        result_json = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        result_json = None
    if not isinstance(result_json, dict):
        print("警告: claude -p の出力をJSONとして解釈できませんでした", file=sys.stderr)
        print((result.stdout or "")[-2000:], file=sys.stderr)
        print((result.stderr or "")[-2000:], file=sys.stderr)
        return HeadlessResult(result.stdout or "", result.stderr or "", {}, True, "", started_at, finished_at)
    result_text = result_json.get("result", "")
    return HeadlessResult(result.stdout, result.stderr or "", result_json, bool(result_json.get("is_error", True)),
                          result_text if isinstance(result_text, str) else str(result_text), started_at, finished_at)


# ledger.py がヘッドレスで起動する確認（verify-rejects・run-failure-review・run-fact-check）の調査役。Worker が書いたテストを
# 実行しない（定義は .claude/agents/fact-checker.md、許可は policy.yaml。対話の調査は investigator）
FACT_CHECKER_AGENT = "fact-checker"


def _invalid_report_path(report_path: Path) -> Path:
    """形の合わない報告を残す置き場所（`<名前>.invalid.yaml`。後段が report_path の不正な報告を読まないため、別の名前にする）。"""
    return report_path.with_name(report_path.stem + ".invalid.yaml")


def _retry_exec_record_path(exec_record_path: Path, attempt: int) -> Path:
    """やり直しの実行記録の置き場所（1回目は exec_record_path のまま。費用の集計で、やり直しの分も数えられるよう別に残す）。"""
    return exec_record_path if attempt == 1 else exec_record_path.with_name(f"{exec_record_path.stem}-retry{attempt - 1}.yaml")


def _attempt_prompt_path(pack_dir: Path, stem: str, attempt: int) -> Path:
    """依頼文を残す置き場所（1回目は `<stem>.md`、やり直しは `<stem>-retry<回>.md`）。"""
    return pack_dir / (f"{stem}.md" if attempt == 1 else f"{stem}-retry{attempt - 1}.md")


def _retry_prompt(prompt: str, problems: list[str]) -> str:
    """報告の書式が合わなかったときの、やり直しの依頼文：元の依頼文に、読めなかった理由を足す。"""
    return "\n".join([
        prompt, "",
        "## やり直し（前回の報告を、呼び出し元が読めませんでした）",
        "前回の実行の報告の YAML は、次の理由で使えませんでした。調べ直してかまいませんが、報告は指定の形と語彙のとおりに書いてください。",
        *[f"- {p}" for p in problems],
        "自由文の値は、コロン（:）や引用符を含んでも壊れないよう、ブロック形式（`key: |` の次の行から字下げして書く）で書いてください。",
    ])


def _run_readonly_analysis(agent: str, subject_id: str, prompt: str, report_path: Path, exec_record_path: Path,
                           required_key: str, next_message: str, schema_name: str | None = None,
                           extra_record: dict[str, Any] | None = None, max_budget_usd: float | None = None,
                           retry_on_invalid: bool = False) -> int:
    """読み取り専用の分析役（独立分析・レビュー）をheadless実行し、応答の最後のYAMLを取り出してreport_pathへ保存する。
    分析役はWriteツールを持たない（読み取り専用が独立性の担保）ため、保存はledger.pyが行う。
    schema_nameを渡すと、取り出した報告をSchemaで検査し、合わなければ失敗にする。報告は調べられるよう
    _invalid_report_path に残し、report_pathには保存しない（後段が不正な報告を読まないため）。
    retry_on_invalidなら、報告が取り出せない・Schemaに合わないとき、理由を依頼文に足して1回だけ起動し直す
    （実行のエラー終了はやり直さない。やり直しても合わなければ、同じく失敗にする）。
    extra_recordは、実行記録に足す項目。max_budget_usdは、1回の実行の費用の上限（省くと既定）。"""
    attempts = 2 if retry_on_invalid else 1
    for attempt in range(1, attempts + 1):
        problems = _run_readonly_analysis_once(agent, subject_id, prompt, report_path, _retry_exec_record_path(exec_record_path, attempt),
                                               required_key, schema_name, {**(extra_record or {}), **({"attempt": attempt} if attempt > 1 else {})},
                                               max_budget_usd)
        if problems is None:
            return 1
        if not problems:
            if attempt > 1:   # 前の回の合わなかった報告は、やり直しで置き換わった（残すと、どちらが使われたか紛らわしい）
                _invalid_report_path(report_path).unlink(missing_ok=True)
            print(f"=== {agent}: succeeded ===")
            print(f"出力: {report_path}（実行記録: {_retry_exec_record_path(exec_record_path, attempt)}）")
            if next_message:
                print(next_message)
            return 0
        if attempt < attempts:
            print(f"報告の書式が合わないため、理由を添えて1回だけ起動し直します（{attempt + 1}回目）", file=sys.stderr)
            prompt = _retry_prompt(prompt, problems)
    return 1


def _run_readonly_analysis_once(agent: str, subject_id: str, prompt: str, report_path: Path, exec_record_path: Path,
                                required_key: str, schema_name: str | None, extra_record: dict[str, Any],
                                max_budget_usd: float | None) -> list[str] | None:
    """1回起動して報告を保存する。返す値：保存できたら空の一覧、報告の書式が合わなければその理由の一覧（やり直せる）、
    起動・実行が失敗したら None（やり直さない）。"""
    print(f"=== {agent}を開始します（headless: claude -p --agent {agent}） ===")
    result = _run_claude_headless(agent, prompt, max_budget_usd=max_budget_usd)
    if result is None:
        return None

    # 実行記録（費用・session_id）を残す。Task Ledgerのexecution.schema.jsonは
    # DEV-*/TST-*のTask実行専用のため、これとは別の軽量な記録として置く。
    record = {
        "feature_id": subject_id,
        "agent_type": agent,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "is_error": result.is_error,
        **executor_fields(),
        **result.record_fields(),
        **extra_record,
    }
    save_yaml(exec_record_path, record)
    run_end.notify_run_end("local", record, exec_record_path.stem)

    if result.is_error:
        print(f"=== {agent}: failed（実行がエラー終了しました） ===", file=sys.stderr)
        if result.result_text:
            print(result.result_text[-1000:], file=sys.stderr)
        limit_note = _turn_limit_note(result.result_json)
        if limit_note:
            print(f"注意：{limit_note}", file=sys.stderr)
        return None
    result_text = result.result_text

    # 分析役はWriteツールを持たない（読み取り専用が独立性の担保）ため、
    # 応答テキスト中のYAMLコードブロックをledger.py自身が取り出して保存する
    # （dev-plannerの出力をメインセッションが保存するのと同じ考え方）。
    yaml_text, error = _extract_last_yaml_block(result_text, required_key=required_key)
    if error or yaml_text is None:
        print(f"=== {agent}: failed（{error}） ===", file=sys.stderr)
        print(result_text[-2000:], file=sys.stderr)
        return [str(error)]
    if schema_name:
        schema_errors = validate_against_schema(yaml.safe_load(yaml_text), schema_name, agent)
        if schema_errors:
            invalid_path = _invalid_report_path(report_path)
            invalid_path.write_text(yaml_text, encoding="utf-8")
            print(f"=== {agent}: failed（報告がSchema（{SCHEMA_FILES[schema_name]}）に合いません） ===", file=sys.stderr)
            for e in schema_errors:
                print(f"  {e}", file=sys.stderr)
            print(f"報告は {invalid_path} に残しました（後段では使いません）", file=sys.stderr)
            return [f"Schema（{SCHEMA_FILES[schema_name]}）に合わない：{e}" for e in schema_errors]
    report_path.write_text(yaml_text, encoding="utf-8")
    return []


def _plan_diff(feature_id: str, feature: dict) -> dict[str, list[str]] | None:
    """前回の取り込みで記録した指紋と今の指紋を比べ、変わった・増えた・消えた計画の要素を返す。指紋が無ければNone。"""
    previous = (feature.get("adversary") or {}).get("fingerprints")
    if not previous:
        return None
    now = {eid: _entity_fingerprint(e) for eid, e in _plan_entities(feature_id, feature).items()}
    return _diff_by_fingerprint(previous, now)


def _max_test_cases_per_run() -> int:
    """1回に渡すTest Caseの上限。ledger_rules.yaml の headless_execution.max_test_cases_per_run、無い古いコピーは決めた値（tests/ で設定と比べる）。"""
    return int(load_rules().get("headless_execution", {}).get("max_test_cases_per_run", 40))


def _plan_chunks(feature: dict, tasks: list[dict], test_cases: list[dict]) -> list[dict]:
    """1回に渡すTest Caseの上限（headless_execution.max_test_cases_per_run）を超えるFeatureを、Functional Unitの単位で
    まとまりに分ける。FUと、そのTask・Test Caseを同じまとまりに入れる。上限以下なら1つのまとまり（全体）。
    1つのFUだけで上限を超えるときは、そのFUを単独のまとまりにする（FUは分けない）。"""
    limit = _max_test_cases_per_run()
    fu_ids = list(feature.get("functional_units") or [])
    groups: list[list[str]] = []
    size = 0
    for fu in fu_ids:
        count = sum(1 for tc in test_cases if tc.get("functional_unit_id") == fu)
        if groups and size + count <= limit:
            groups[-1].append(fu)
            size += count
        else:
            groups.append([fu])
            size = count
    groups = groups or [[]]
    chunks = []
    for i, fus in enumerate(groups, start=1):
        in_chunk = set(fus)
        chunks.append({
            "index": i, "total": len(groups), "fus": fus,
            # FUを持たないTaskは、最初のまとまりに入れる（どのまとまりにも入らないTaskを作らない）
            "tasks": [t for t in tasks if in_chunk & set(t.get("functional_units") or []) or (i == 1 and not t.get("functional_units"))],
            "test_cases": [tc for tc in test_cases if tc.get("functional_unit_id") in in_chunk],
        })
    return chunks


def _chunk_note(chunk: dict) -> list[str]:
    """分けて動かすときの、依頼文の範囲の説明（1つのまとまりなら無し）。"""
    if chunk["total"] <= 1:
        return []
    return [f"## 範囲（まとまり{chunk['index']}/{chunk['total']}）",
            f"このFeatureは大きいため、Functional Unitの単位で{chunk['total']}個のまとまりに分けて動かしています。"
            f"これはそのうちのまとまり{chunk['index']}で、対象は Functional Unit {', '.join(chunk['fus'])} と、そのTask・Test Caseだけです。"
            "ほかのまとまりは別の実行で見るため、ここでは見ないでください。", ""]


def _run_in_chunks(agent: str, feature_id: str, chunks: list[dict], make_prompt: Any, report_path: Path, reports_dir: Path,
                   required_key: str, next_message: str, schema_name: str, chunk_key: Any = None) -> int:
    """まとまりごとに読み取り専用の分析役を動かし、報告をまとめて、Schemaで検査して保存する。
    1つでも失敗したら、全体を失敗にする（統合した報告は作らない）。ただし、完了したまとまりの報告は、
    「何に対して動かしたか」の鍵（chunk_key(まとまり)）と一緒に残す。同じコマンドをもう一度実行すると、鍵が一致し、
    Schemaに合う報告は再利用し、失敗したまとまりだけを動かす（計画・HEAD・分け方が変わっていれば、鍵が合わず、やり直す）。
    まとまりが1つなら、そのまま1回動かす。"""
    stem = report_path.stem
    if len(chunks) == 1:
        return _run_readonly_analysis(agent, feature_id, make_prompt(chunks[0]), report_path, reports_dir / f"{stem}-exec.yaml",
                                      required_key, next_message, schema_name=schema_name)
    parts: list[Path] = []

    def key_file(part: Path) -> Path:
        return part.with_name(part.stem + ".key.yaml")

    def discard(paths: list[Path]) -> None:
        for p in paths:
            for f in (p, key_file(p), _invalid_report_path(p)):
                if f.exists():
                    f.unlink()

    for chunk in chunks:
        part = reports_dir / f"{stem}.part{chunk['index']}.yaml"
        key = chunk_key(chunk) if chunk_key else ""
        label = "横断（FU間の整合）" if chunk.get("cross") else f"まとまり{chunk['index']}/{chunk['total']}"
        print(f"--- {label}（Functional Unit {', '.join(chunk['fus'])}） ---")
        if (key and part.exists() and key_file(part).exists() and (load_yaml(key_file(part)) or {}).get("key") == key
                and not validate_against_schema(load_yaml(part), schema_name, agent)):
            print(f"  前回の実行で完了した報告を再利用します（同じ計画・同じ範囲に対するもの）: {part.name}")
            parts.append(part)
            continue
        discard([part])
        rc = _run_readonly_analysis(agent, feature_id, make_prompt(chunk), part, reports_dir / f"{stem}-part{chunk['index']}-exec.yaml",
                                    required_key, "", schema_name=schema_name)
        if rc != 0:
            print(f"エラー: {label}が失敗したため、全体を失敗にします（統合した報告は作りません）。"
                  "完了したまとまりの報告は残してあります。もう一度同じコマンドを実行すると、失敗したまとまりだけをやり直します", file=sys.stderr)
            return 1
        if key:
            save_yaml(key_file(part), {"key": key})
        parts.append(part)
    reports = [load_yaml(p) or {} for p in parts]
    merged = {k: v for k, v in reports[0].items() if k not in ("findings", "notes")}
    for r in reports[1:]:
        for key_name in ("feature_id", "plan_version"):
            if r.get(key_name) != merged.get(key_name):
                print(f"エラー: まとまりの報告の{key_name}が食い違っています（{merged.get(key_name)}／{r.get(key_name)}）。"
                      "全体を失敗にします（残したまとまりの報告は捨てました。全体をやり直してください）", file=sys.stderr)
                discard(parts)
                return 1
    merged["findings"] = [f for r in reports for f in r.get("findings") or []]
    notes = [n for r in reports for n in r.get("notes") or []]
    crosses = sum(1 for c in chunks if c.get("cross"))
    merged["notes"] = notes + [f"{len(chunks) - crosses}個のまとまり（Functional Unitの単位）"
                               + (f"と、FU間の整合を見る横断{crosses}回" if crosses else "") + "に分けて実行した報告をまとめた"]
    errors = validate_against_schema(merged, schema_name, agent)
    if errors:
        print("エラー: まとめた報告がSchemaに合いません: " + "; ".join(errors[:3]) + "（残したまとまりの報告は捨てました）", file=sys.stderr)
        discard(parts)
        return 1
    save_yaml(report_path, merged)
    discard(parts)
    print(f"=== {agent}: succeeded（{len(chunks)}個のまとまりをまとめました） ===")
    print(f"出力: {report_path}")
    print(next_message)
    return 0


def _cross_chunk(feature: dict, tasks: list[dict], total: int) -> dict:
    """FU単位に分けた実行とは別に、FUをまたぐ食い違いだけを見る「横断」の1回の範囲。全FUと、全DEV Task（Test Caseは渡さない）。"""
    return {"index": total + 1, "total": total, "cross": True, "fus": list(feature.get("functional_units") or []),
            "tasks": [t for t in tasks if not t["id"].startswith("TST-")], "test_cases": []}


def _render_quality_findings(feature_id: str) -> str:
    """Featureレビューのパックに載せる、品質チェックの指摘とその扱い（Featureレビュー自身の既知の指摘は載せない）。"""
    rows = sorted((rf for rf in _all_entities("review_finding")
                   if rf.get("feature_id") == feature_id and rf.get("review_point") == QUALITY_REVIEW_POINT),
                  key=lambda rf: rf.get("id", ""))
    lines = ["# 実装後の品質チェックの指摘と扱い", ""]
    if not rows:
        return "\n".join(lines + ["品質チェックは行われていない（指摘の記録が無い）。", ""])
    lines += ["| ID | 種類 | 重大度 | 内容 | 状態 | 扱い |", "|---|---|---|---|---|---|"]
    for rf in rows:
        how = rf.get("resolution") or rf.get("accepted_reason") or ""
        desc = str(rf.get("description", "")).replace("\n", " ").replace("|", "｜")
        lines.append(f"| {rf['id']} | {rf.get('type')} | {rf.get('severity')} | {desc} | {rf.get('status')} | {how} |")
    return "\n".join(lines) + "\n"


# 差分から外す生成物。glob の印を付け、どの階層にあっても外す（印が無いと、ワークスペース直下のものしか外れない）
_DIFF_EXCLUDE_PREFIX = ":(exclude,glob)"
_REVIEW_DIFF_EXCLUDES = [f"{_DIFF_EXCLUDE_PREFIX}**/{name}" for name in ("*.tsbuildinfo", "package-lock.json", "uv.lock")]


def _review_base_revision(feature: dict, override: str | None) -> tuple[str | None, str]:
    """差分の起点を決める。Featureの着手（selection.selected_at）より前の最後のコミット。
    手指定（--base）は、着手時刻が無い旧いFeature用で、パックの目録に手指定だったことを残す。"""
    if override:
        rc, out = _git_text("rev-parse", "--short", f"{override}^{{commit}}")
        if rc != 0:
            return None, f"--base {override} はコミットとして解決できません"
        return out.strip(), f"手指定（--base {override}）"
    selected_at = (feature.get("selection") or {}).get("selected_at")
    if not selected_at:
        return None, "Featureにselection.selected_atが無く、差分の起点を決められません（--baseで指定してください）"
    rc, out = _git_text("rev-list", "-1", f"--before={selected_at}", "HEAD")
    rev = out.strip()
    if rc != 0 or not rev:
        return None, f"着手（{selected_at}）より前のコミットが見つかりません（--baseで指定してください）"
    rc, short = _git_text("rev-parse", "--short", rev)
    return short.strip(), f"Featureの着手（selection.selected_at={selected_at}）より前の最後のコミット"


def _review_component_dirs() -> list[str]:
    """差分の対象＝project_scope.yamlのtest_runnerに定義された各componentの作業ディレクトリ（製品コードもテストも含む）。"""
    runner = load_test_runner()
    dirs = []
    for comp in (runner.get("components") or {}).values():
        cwd = str(comp.get("cwd", "")).strip().strip("/")
        if cwd and cwd != "." and cwd not in dirs:
            dirs.append(cwd)
    return dirs


def _render_review_test_cases(feature_id: str) -> str:
    fu_ids = {fu["id"] for fu in _all_entities("functional_unit") if feature_id in (fu.get("feature_id"), fu.get("feature"))}
    if not fu_ids:
        fu_ids = {fu["id"] for fu in _all_entities("functional_unit")
                  if any(fu["id"] in (t.get("functional_units") or []) for t in _all_entities("task") if t.get("feature_id") == feature_id)}
    tcs = sorted((tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in fu_ids), key=lambda tc: tc["id"])
    lines = [f"# Test Case 一覧（{feature_id}）", "",
             "確認内容・期待結果は単体テスト仕様書を参照。ここは、適用の区分と失敗確認（red）の記録だけ。", "",
             "| ID | FU | 観点 | 適用 | 理由の種類 | レベル | red_confirmed_revision | 実行結果 |", "|---|---|---|---|---|---|---|---|"]
    for tc in tcs:
        lines.append(
            f"| {tc['id']} | {tc.get('functional_unit_id')} | {tc.get('viewpoint')} | {tc.get('applicability')} | "
            f"{tc.get('applicability_reason_type', '-')} | {tc.get('test_level')} | "
            f"{tc.get('red_confirmed_revision', '-')} | {tc.get('execution_result', 'not_run')} |"
        )
    return "\n".join(lines) + "\n"
