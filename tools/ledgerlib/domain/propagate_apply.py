"""決定の波及：書き手の修正案を検査し、通ったときだけ文書に当てる（propagate-apply）。

検査は全件を先に行い、1つでも落ちたら何も書かない（全部かゼロ）。書くのは「書いてよい」種別の文書だけで、台帳・生成される文書・
過去の記録・検索の範囲の外は、書き手が指定しても拒否する。承認済みの文書は status を変えず、版を上げ、変更履歴に承認者が
`（承認待ち）` の新しい行を足す（人が承認した後に、メインが書き換える）。
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ledgerlib.domain.decisions_link import _RELATED_ID_RE, _load_decisions
from ledgerlib.domain.propagate import (
    PropagationError, document_state, kind_of, propagation_config, read_bytes, searchable_files, version_step_problems,
)
from ledgerlib.paths import PROPAGATION_DIR, REPO_ROOT
from ledgerlib.store import load_yaml, validate_against_schema
from ledgerlib.text import _truncate
from ledgerlib.vocab import PROPAGATION_APPROVAL_PENDING, PROPAGATION_WRITABLE

ANSWER_NAME = "answer.yaml"
_BOM = b"\xef\xbb\xbf"


@dataclass
class Plan:
    """検査を通った（または落ちた）修正案。new は書く内容（相対パス → 原文の改行コードのままのバイト列）。"""
    new: dict[str, bytes] = field(default_factory=dict)
    old: dict[str, bytes] = field(default_factory=dict)
    versions: dict[str, tuple[str, str]] = field(default_factory=dict)   # 版を上げた文書の（前, 後）
    problems: list[str] = field(default_factory=list)


def known_ids(files: list[str]) -> set[str]:
    """編集の前のリポジトリ（検索の範囲）に1回でも出てくるID。"""
    found: set[str] = set()
    for rel in files:
        raw = read_bytes(rel)
        if raw is None:
            continue
        try:
            found.update(_RELATED_ID_RE.findall(raw.decode("utf-8")))
        except UnicodeDecodeError:
            continue
    return found


def _bad_path(rel: str) -> bool:
    path = Path(rel)
    return path.is_absolute() or rel.startswith("/") or ".." in path.parts


def _file_problems(rel: str, text: str, edits: list[dict], known: set[str]) -> tuple[str | None, list[str]]:
    """1つの文書への編集をすべて当てた結果の文章（当てられなければ None）と、検査の誤り。"""
    problems: list[str] = []
    spans: list[tuple[int, int, str]] = []
    for n, edit in enumerate(edits, 1):
        old, new = edit["old_string"].replace("\r\n", "\n"), edit["new_string"].replace("\r\n", "\n")
        label = f"{rel}（{n}番目の編集：{_truncate(old.strip(), 30)}）"
        count = text.count(old)
        if count != 1:
            problems.append(f"{label}：old_string が文書に{count}回現れます（ちょうど1回にしてください）")
            continue
        if old == new:
            problems.append(f"{label}：old_string と new_string が同じです")
            continue
        start = text.index(old)
        spans.append((start, start + len(old), new))
        unknown = sorted(set(_RELATED_ID_RE.findall(new)) - set(_RELATED_ID_RE.findall(old)) - known)
        if unknown:
            problems.append(f"{label}：リポジトリに無いIDを新しく書いています（{', '.join(unknown)}）。作れないIDは書かず、人への問いに返してください")
    spans.sort()
    for (_, end, _), (start, _, _) in zip(spans, spans[1:]):
        if start < end:
            problems.append(f"{rel}：編集の old_string が重なっています")
            break
    if problems:
        return None, problems
    out = text
    for start, end, new in reversed(spans):
        out = out[:start] + new + out[end:]
    return out, []


def _state_problems(rel: str, before: str, after: str) -> tuple[list[str], tuple[str, str] | None]:
    """編集の前後の、status・版・変更履歴・形式の検査。版を上げたときは（前, 後）も返す。"""
    problems: list[str] = []
    old_state, new_state = document_state(before), document_state(after)
    if (old_state is None) != (new_state is None) or (old_state and new_state and old_state.status != new_state.status):
        problems.append(f"{rel}：Front Matter の status を変えています（{old_state and old_state.status or 'なし'}→{new_state and new_state.status or 'なし'}）。status は人だけが変えます")
    if rel.endswith((".yml", ".yaml")):
        try:
            yaml.safe_load(after)
        except yaml.YAMLError as exc:
            problems.append(f"{rel}：編集の後に YAML として読めません（{type(exc).__name__}）")
    if not (old_state and new_state):
        return problems, None
    problems += version_step_problems(rel, old_state, new_state)
    problems += [f"{rel}：{p}" for p in new_state.problems]
    if new_state.latest is not None and new_state.latest.get("承認者", PROPAGATION_APPROVAL_PENDING) != PROPAGATION_APPROVAL_PENDING:
        problems.append(f"{rel}：変更履歴の最新の行の承認者は「{PROPAGATION_APPROVAL_PENDING}」にしてください（承認は人が行い、その後にメインが書きます）")
    return problems, (old_state.version, new_state.version)


def build_plan(answer: dict, conf: dict[str, list[str]], searchable: list[str], known: set[str]) -> Plan:
    plan = Plan()
    by_file: dict[str, list[dict]] = {}
    for edit in answer["edits"]:
        by_file.setdefault(edit["file"].replace("\\", "/"), []).append(edit)
    for rel, edits in by_file.items():
        if _bad_path(rel):
            plan.problems.append(f"{rel}：リポジトリの外を指すパスです")
            continue
        if rel not in searchable:
            plan.problems.append(f"{rel}：検索の範囲（project_scope.yaml の propagation.searchable_paths）の外か、存在しない文書です")
            continue
        kind = kind_of(rel, conf)
        if kind != PROPAGATION_WRITABLE:
            plan.problems.append(f"{rel}：書いてよい文書ではありません（{kind}）。台帳側の手順か、人への問いに回してください")
            continue
        raw = read_bytes(rel)
        if raw is None or raw.startswith(_BOM):
            plan.problems.append(f"{rel}：読めない文書か、BOM つきの文書です")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            plan.problems.append(f"{rel}：UTF-8 の文書ではありません")
            continue
        crlf = "\r\n" in text
        text = text.replace("\r\n", "\n")
        result, problems = _file_problems(rel, text, edits, known)
        plan.problems += problems
        if result is None:
            continue
        state_problems, versions = _state_problems(rel, text, result)
        plan.problems += state_problems
        if versions:
            plan.versions[rel] = versions
        plan.old[rel] = raw
        plan.new[rel] = (result.replace("\n", "\r\n") if crlf else result).encode("utf-8")
    return plan


def write_plan(plan: Plan) -> None:
    """検査を通った内容を書く。途中で失敗したら、書いた分を元に戻して例外を上げる。書いた後に読み直して確かめる。"""
    written: list[str] = []
    tmp: Path | None = None
    try:
        for rel, data in plan.new.items():
            target = REPO_ROOT / rel
            tmp = target.with_name(target.name + ".propagate.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
            tmp = None
            written.append(rel)
        wrong = [rel for rel, data in plan.new.items() if read_bytes(rel) != data]
        if wrong:
            raise OSError(f"書いた内容を読み直すと食い違います：{', '.join(wrong)}")
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)       # 置き換えに失敗した文書の、書きかけの一時ファイルを残さない
        for rel in written:
            (REPO_ROOT / rel).write_bytes(plan.old[rel])
        raise


def _load_answer(path: Path) -> dict:
    if not path.is_file():
        raise PropagationError(f"修正案がありません：{path}")
    try:
        data = load_yaml(path)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise PropagationError(f"修正案を YAML として読めません（{type(exc).__name__}）。書き手に、行頭のインデントを含む文字列を引用符で囲んで、直させてください") from None
    if not isinstance(data, dict):
        raise PropagationError("修正案が、項目を持つ形ではありません")
    return data


def check_answer(decision_id: str, path: Path) -> tuple[dict, Plan]:
    """修正案のファイルを読み、Schema・決定・設定を確かめて、文書への当て方を検査する（書かない）。
    読めない・Schema に合わない・決定が違うときは PropagationError。内容の誤りは Plan.problems に集める。"""
    answer = _load_answer(path)
    errors = validate_against_schema(answer, "propagation_report", "修正案")
    if errors:
        raise PropagationError("修正案が Schema（propagation_report.schema.json）に合いません：\n" + "\n".join(f"  {e}" for e in errors))
    if answer["decision_id"] != decision_id:
        raise PropagationError(f"修正案の decision_id（{answer['decision_id']}）が、指定した {decision_id} と違います")
    if not any(d["id"] == decision_id for d in _load_decisions()):
        raise PropagationError(f"{decision_id} は意思決定管理表にありません")
    conf = propagation_config()
    searchable, _ = searchable_files(conf["searchable_paths"])
    return answer, build_plan(answer, conf, searchable, known_ids(searchable))


def cmd_propagate_apply(args: argparse.Namespace) -> int:
    decision_id = (args.decision_id or "").strip().upper()
    path = Path(args.answer) if args.answer else PROPAGATION_DIR / decision_id / ANSWER_NAME
    try:
        answer, plan = check_answer(decision_id, path)
    except PropagationError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    if plan.problems:
        print(f"エラー: 修正案が検査に通りません（{len(plan.problems)}件）。何も書いていません。書き手に、次を直させてください：", file=sys.stderr)
        for problem in plan.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    if not args.check:
        try:
            write_plan(plan)
        except OSError as exc:
            print(f"エラー: 書き込みに失敗しました（{exc}）。書いた分は元に戻しました", file=sys.stderr)
            return 1
    verb = "検査に通りました（--check のため書いていません）" if args.check else "書きました"
    print(f"{decision_id}：{len(answer['edits'])}件の編集を{verb}（{len(plan.new)}文書）")
    for rel in plan.new:
        version = plan.versions.get(rel)
        print(f"  {rel}" + (f"　版 {version[0]}→{version[1]}（承認者は{PROPAGATION_APPROVAL_PENDING}）" if version else "　（Front Matter なし）"))
    guesses = [e for e in answer["edits"] if not e["derivable"]]
    if guesses:
        print("決定の本文から導けないと書き手が言う編集（設計の判断を含む。承認の場で確かめる）：")
        for e in guesses:
            print(f"  - {e['file']}：{e['reason']}")
    for item in answer["not_changed"]:
        print(f"直さなかった文書：{item['file']}（{item['reason']}）")
    for q in answer["open_questions"]:
        print(f"人への問い{'' if not q['derivable'] else '（決定から導けるはずのもの）'}：{q['question']}")
    return 0
