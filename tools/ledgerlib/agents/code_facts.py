"""run-plan の前段：既存のコードの事実を fact-checker に調べさせ、検査して、計画役へ渡す項目だけを取り出す。
計画役は製品コードを読めない（Hook）。渡すのは置き場所・公開の名前・引数と戻り値・呼び出し元・設計要素の ID・部品の能力の答えまでで、
根拠の引用（関数の本文を含みうる）は渡さない（coding-authoring の cycle.md「渡す範囲」）。"""
from __future__ import annotations

import posixpath
import sys
from pathlib import Path

from ledgerlib.agents.common import (
    _PATH_REQUIRED_NOTE, FACT_CHECKER_AGENT, _attempt_prompt_path, _invalid_report_path, _retry_exec_record_path, _retry_prompt, _run_readonly_analysis_once,
)
from ledgerlib.checks.audit import _audit_failure_label, _audit_readonly_transcript
from ledgerlib.domain.review import _quote_in_text
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _load_project_scope, _matches_any
from ledgerlib.store import load_schema, load_yaml

FACT_QUESTION_TAG = "[既存のコードの事実]"   # 計画役が、事実の問いの先頭に付ける印（印の無い問いは設計の不足として扱う）

_FACT_ATTEMPTS = 2     # 報告の形・検査の誤りの差し戻しを含む起動の回数

_ANSWER_LABELS = {"can": "できる", "cannot": "できない", "unknown": "分からない"}


def _product_paths() -> list[str]:
    return list((_load_project_scope() or {}).get("product_code_paths") or [])


def _required_for(fact_schema: dict, field: str) -> str:
    """その項目を必須にしている kind の並び（Schema の allOf から）。"""
    return "・".join(rule["if"]["properties"]["kind"]["const"] for rule in fact_schema["allOf"] if field in rule["then"]["required"])


def _output_sections(feature_id: str) -> list[str]:
    """報告の形（語彙・必須・長さの上限は Schema から写す）。"""
    definitions = load_schema("code_facts_report")["$defs"]
    fact_schema = definitions["fact"]
    fact = fact_schema["properties"]
    caller = definitions["caller"]["properties"]

    def required(field: str) -> str:
        return f"{_required_for(fact_schema, field)} は必須"

    def within(properties: dict, field: str) -> str:
        return f"{properties[field]['maxLength']}文字以内"

    return [
        "## 調べ方",
        f"製品コードの置き場所：{', '.join(_product_paths())}",
        f"Grep・Glob の path には、調べるフォルダかファイルを指定してください{_PATH_REQUIRED_NOTE}。",
        "テストコードは事実の根拠にしません。推測は書かず、確かめられないことは `answer: unknown` にしてください。",
        "",
        "## 報告",
        "この応答の最後に、次の形の YAML のコードブロック（```yaml ... ```）を1つだけ置いてください。",
        "```yaml",
        f"feature_id: {feature_id}",
        "facts:",
        f"  - target: <調べた対象（設計要素の ID か名前。{within(fact, 'target')}）>",
        f"    kind: <{'／'.join(fact['kind']['enum'])}>",
        f"    path: <定義しているファイル（リポジトリ直下からのパス。{required('path')}）>",
        f"    name: <公開の名前（{required('name')}。{within(fact, 'name')}）>",
        f"    signature: <引数と戻り値。同期か非同期かを含む。関数の本文は書かない。{within(fact, 'signature')}>",
        "    design_element: <この定義が属する設計要素の ID（SCR-*・API-*・MOD-* など。FU-*・Task の ID は書かない。分からなければ省く）>",
        f"    callers:   # {required('callers')}",
        f"      - {{path: <呼び出し元のファイル>, name: <関数名。{within(caller, 'name')}>, design_element: <呼び出し元の設計要素の ID（同じ。分からなければ省く）>}}",
        f"    question: <{required('question')}。既存の部品で<書式>を実現できるか。{within(fact, 'question')}>",
        f"    answer: <{required('answer')}。{'／'.join(fact['answer']['enum'])}>",
        f"    searched: <{required('searched')}。探した語と場所（{within(fact, 'searched')}）>",
        f"    evidence: {{file: <根拠のファイル>, line: <行>, quote: <その行の引用>}}   # {required('evidence')}",
        "```",
        "`kind` に応じて不要な項目は省いてください。",
    ]


def facts_prompt(feature_id: str, entry: dict, docs: list[str]) -> str:
    """計画の前の調査の依頼文。"""
    extends, uses = entry.get("extends") or [], entry.get("uses") or []
    return "\n".join([
        f"Feature {feature_id} の計画の前に、既存のコードの状態を調べて事実を報告してください（主張の確かめではなく、状態を調べる依頼です）。",
        "",
        "## 調べる対象",
        f"- 手を加える既存の設計要素：{', '.join(extends)}",
        "  - ① 定義しているファイルと公開の名前、引数と戻り値（`definition`）",
        "  - ② 変える関数・部品の呼び出し元と、その呼び出し元が属する設計要素の ID（`caller`）",
        f"- 利用する設計要素：{', '.join(uses) or 'なし'}",
        "  - 定義の置き場所（`definition`）と、手を加える要素からの使われ方だけ。既存の部品で設計の書式を実現できるかは `capability` に書く",
        "- 無いと確かめたものは `absent` に書く",
        "",
        f"機能一覧の記述：{entry.get('note') or '（無し）'}",
        "",
        "設計要素と実装の対応は、次の文書で探せます。",
        *[f"- `{d}`" for d in docs],
        "",
        *_output_sections(feature_id),
    ])


def questions_prompt(feature_id: str, questions: list[str], docs: list[str]) -> str:
    """計画役が返した、既存のコードの事実の問いへの調査の依頼文。"""
    return "\n".join([
        f"Feature {feature_id} の計画役が、既存のコードの事実について次の問いを返しました。問いごとに事実を調べて報告してください（主張の確かめではなく、状態を調べる依頼です）。",
        "",
        "## 問い",
        *[f"- {q}" for q in questions],
        "",
        "設計要素と実装の対応は、次の文書で探せます。",
        *[f"- `{d}`" for d in docs],
        "",
        *_output_sections(feature_id),
    ])


def is_fact_question(question: object) -> bool:
    return isinstance(question, str) and question.strip().startswith(FACT_QUESTION_TAG)


def _path_problem(label: str, path: str, patterns: list[str]) -> str | None:
    """製品コードの下にある、実在のファイルか（テストコード・リポジトリの外・絶対パスを拒否する）。"""
    normalized = posixpath.normpath(str(path).replace("\\", "/"))
    if normalized.startswith("..") or posixpath.isabs(normalized) or ":" in normalized:
        return f"{label}：{path} は、リポジトリ直下からのパスで書いてください"
    if not _matches_any(normalized, patterns):
        return f"{label}：{path} は製品コードの置き場所（{', '.join(patterns)}）にありません（テストコードは事実にしません）"
    if not (REPO_ROOT / normalized).is_file():
        return f"{label}：{path} は実在しません"
    return None


def _evidence_problem(label: str, evidence: dict) -> str | None:
    """根拠の引用が、挙げたファイルに実在するか。"""
    path = REPO_ROOT / posixpath.normpath(str(evidence["file"]).replace("\\", "/"))
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return f"{label}：根拠のファイル {evidence['file']} を読めません"
    return None if _quote_in_text(text, evidence["quote"]) else f"{label}：根拠の引用が {evidence['file']} に見つかりません"


def facts_problems(report: dict, feature_id: str) -> list[str]:
    """Schema では見られない、報告の誤りの一覧。"""
    if report.get("feature_id") != feature_id:
        return [f"feature_id（{report.get('feature_id')}）が、依頼した {feature_id} と違います"]
    patterns = _product_paths()
    problems: list[str] = []
    for index, fact in enumerate(report["facts"]):
        label = f"facts[{index}]（{fact['target']}）"
        paths = [p for p in [fact.get("path"), *[c["path"] for c in fact.get("callers") or []]] if p]
        problems += [problem for p in paths if (problem := _path_problem(label, p, patterns))]
        if fact.get("evidence") and (problem := _evidence_problem(label, fact["evidence"])):
            problems.append(problem)
    return problems


def _render_fact(fact: dict) -> str:
    """計画役へ渡す1行。決めた項目だけを書き出す（evidence・searched は渡さない）。"""
    target = fact["target"]
    element = f"（{fact['design_element']}）" if fact.get("design_element") else ""
    signature = fact.get("signature") or ""
    joined = f"{fact.get('name')}{signature}" if signature.startswith("(") or not signature else f"{fact.get('name')} {signature}"   # 説明の文で書かれた signature は名前に続けない
    place = f"`{fact.get('path')}` の `{joined}`{element}"
    if fact["kind"] == "definition":
        return f"- {target}：定義は {place}"
    if fact["kind"] == "caller":
        callers = "、".join(f"`{c['path']}` の `{c['name']}`" + (f"（{c['design_element']}）" if c.get("design_element") else "") for c in fact["callers"])
        return f"- {target}：{place} の呼び出し元は {callers}"
    if fact["kind"] == "capability":
        return f"- {target}：{fact['question']} → {_ANSWER_LABELS[fact['answer']]}"
    return f"- {target}：既存のコードにありません"


def run_fact_finding(feature_id: str, prompt: str, stem: str) -> list[str] | None:
    """fact-checker を動かし、計画役へ渡す行を返す。形・検査の誤りは1回だけやり直す。起動の失敗・監査の不合格・やり直しても合わないときは None。"""
    if not _product_paths():
        print("エラー: project_scope.yaml に product_code_paths がなく、既存のコードの事実を確かめられません", file=sys.stderr)
        return None
    pack_dir = REPO_ROOT / "runs" / "plan-pack" / feature_id
    reports_dir = REPO_ROOT / "runs" / "reports"
    for directory in (pack_dir, reports_dir):
        directory.mkdir(parents=True, exist_ok=True)
    report_path: Path = pack_dir / f"{stem}.yaml"
    invalid_path = _invalid_report_path(report_path)
    exec_path = reports_dir / f"plan-{feature_id}-{stem}-exec.yaml"
    for old in (report_path, invalid_path):
        old.unlink(missing_ok=True)
    for attempt in range(1, _FACT_ATTEMPTS + 1):
        attempt_exec = _retry_exec_record_path(exec_path, attempt)
        _attempt_prompt_path(pack_dir, stem, attempt).write_text(prompt, encoding="utf-8")
        problems = _run_readonly_analysis_once(FACT_CHECKER_AGENT, feature_id, prompt, report_path, attempt_exec, "facts", "code_facts_report",
                                               {"role": "facts", "attempt": attempt}, None)
        if problems is None:
            return None
        if not problems:
            status, findings = _audit_readonly_transcript((load_yaml(attempt_exec) or {}).get("session_id"), FACT_CHECKER_AGENT)
            if status != "ok":
                report_path.replace(invalid_path)
                print(f"エラー: {FACT_CHECKER_AGENT} の会話記録の監査で、{_audit_failure_label(status)}ため、事実を使いません", file=sys.stderr)
                for finding in findings:
                    print(f"  - {finding}", file=sys.stderr)
                return None
            report = load_yaml(report_path) or {}
            problems = facts_problems(report, feature_id)
            if not problems:
                invalid_path.unlink(missing_ok=True)
                return [_render_fact(fact) for fact in report["facts"]]
            report_path.replace(invalid_path)
            print(f"=== {feature_id}：既存のコードの事実の報告を使えません（{attempt}回目） ===", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
        prompt = _retry_prompt(prompt, problems)     # 形の誤りの理由は、取り出しの処理がすでに出している
    return None
