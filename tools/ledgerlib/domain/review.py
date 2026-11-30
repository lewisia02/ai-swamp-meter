"""レビューの周回・上書き・計画の指紋・引用の照合（レビュー系の Agent が共通で使う判定）。"""
from __future__ import annotations

import argparse
import re
import sys

import yaml

from ledgerlib.domain.decisions_link import _decisions_module
from ledgerlib.paths import ENTITY_DIRS, REPO_ROOT
from ledgerlib.store import _all_entities, entity_path, load_entity, load_rules, now_iso, save_yaml
from ledgerlib.text import _cell, _digest
from ledgerlib.vocab import _LEDGER_OWNED_TASK_FIELDS, _LEDGER_OWNED_TEST_CASE_FIELDS


FAILURE_REVIEW_POINT = "failure_review"


def _extract_last_yaml_block(text: str, required_key: str) -> tuple[str | None, str | None]:
    """応答テキストから最後のYAMLコードブロックを取り出し、読み込めて必須キーを
    持つことを確認する（説明文中の例示ブロックを誤って保存しないため）。
    戻り値は (YAML本文, エラー理由)。成功時は (yaml_text, None)。"""
    blocks = re.findall(r"```yaml\s*\n(.*?)```", text, re.DOTALL)
    if not blocks:
        return None, "応答にYAMLコードブロックが見つかりません"
    yaml_text = blocks[-1]
    try:
        parsed = yaml.safe_load(yaml_text)
    except yaml.YAMLError as e:
        return None, f"YAMLとして読み込めません: {e}"
    if not isinstance(parsed, dict) or required_key not in parsed:
        return None, f"{required_key}が出力にありません"
    return yaml_text, None


ADVERSARY_REVIEW_POINT = "plan_adversary"


FEATURE_REVIEW_POINT = "feature_review"


_TRIAGE_ACTIONS = ("fix_test_design", "fix_test_code", "fix_plan", "design_gap", "reject", "queue_mutation")


_FINGERPRINT_EXCLUDED = {"status", *_LEDGER_OWNED_TEST_CASE_FIELDS, *_LEDGER_OWNED_TASK_FIELDS}


def _report_already_imported(feature: dict, report: dict) -> bool:
    """指摘のある報告を、同じ中身で取り込み済みなら、そう知らせてTrueを返す（呼ぶ側は何も変えずに終了コード0で終える）。
    指摘0件の報告は判定しない：別々の実行でも中身が同じになり、正当な2回目の周回を数えなくなるため。"""
    if not report.get("findings"):
        return False
    digest = _digest(report)
    done = next((r for r in feature.get("imported_reports") or [] if r.get("digest") == digest), None)
    if done is None:
        return False
    print(f"同じ中身の報告は取り込み済みです（{done.get('command')}、{done.get('at')}。"
          f"{'、'.join(done.get('findings') or [])}）。何も変えません")
    return True


def _record_imported_report(feature: dict, report: dict, command: str, findings: list[str]) -> None:
    """指摘のある報告の指紋を、Featureに残す。指摘・周回などをすべて書き、Featureを保存する直前に呼ぶ
    （途中で止まった取り込みを、取り込み済みにしない）。"""
    if report.get("findings"):
        feature.setdefault("imported_reports", []).append(
            {"digest": _digest(report), "command": command, "at": now_iso(), "findings": list(findings)})


def _entity_fingerprint(entity: dict) -> str:
    """計画の要素の中身の指紋。ledger.pyだけが書く項目（状態・実行結果など）は除く（計画の中身の変化だけを見るため）。"""
    body = {k: v for k, v in entity.items() if k not in _FINGERPRINT_EXCLUDED}
    return _digest(body)[:16]


def _plan_entities(feature_id: str, feature: dict) -> dict[str, dict]:
    fu_ids = set(feature.get("functional_units") or [])
    entities: dict[str, dict] = {}
    for fid in sorted(fu_ids):
        fu = load_entity("functional_unit", fid)
        if fu:
            entities[fid] = fu
    for t in _all_entities("task"):
        if t.get("feature_id") == feature_id:
            entities[t["id"]] = t
    for tc in _all_entities("test_case"):
        if tc.get("functional_unit_id") in fu_ids:
            entities[tc["id"]] = tc
    return entities


def _normalize_quote(text: str) -> str:
    # 「\」も除く：Markdownの表の中の「\|」は、引用では「|」と書かれるため（同じ文字として比べる）
    return re.sub(r"[\s*`\"'「」『』\\]", "", str(text))


_PLAN_ENTITY_KINDS = ("functional_unit", "task", "test_case")


def _plan_entity_in_ref(ref: str) -> tuple[str, str] | None:
    """引用元の書き方（ID、文書名とIDの組み合わせ、チェックリスト項目のID）から、計画の要素の（種類、ID）を探す。無ければ None。
    文書名とIDを組み合わせた書き方（例：「画面設計 3.x SCR-XXX（遷移表）」）にも対応するため、IDは文中からも探す。
    チェックリスト項目のID（例：DEV-XXX-01-C05）は、Taskの台帳ファイルの中にある。"""
    m = re.search(r"(?<![A-Z0-9])((FU|DEV|TST|UT|IT|ST)-[A-Z0-9-]*[0-9])", ref)
    if not m:
        return None
    entity_id = re.sub(r"-C[0-9]+$", "", m.group(1))
    for kind in _PLAN_ENTITY_KINDS:
        if (ENTITY_DIRS[kind] / f"{entity_id}.yaml").exists():
            return kind, entity_id
    return "", entity_id


def _doc_path_in_ref(ref: str) -> str | None:
    """引用元の書き方から、文書・台帳のファイルのパス（.md・.yaml）を取り出す。無ければ None。"""
    m = re.search(r"[\w./\\-]+\.(?:md|yaml)", str(ref))
    return m.group(0) if m else None


def _quote_source_text(ref: str) -> str:
    """引用元（ID、または文書のパスと見出し）の本文。見つからなければ空。"""
    ref = str(ref).strip()
    doc_path = _doc_path_in_ref(ref)
    if doc_path:
        p = REPO_ROOT / doc_path
        return p.read_text(encoding="utf-8") if p.exists() else ""
    found = _plan_entity_in_ref(ref)
    if found:
        kind, entity_id = found
        return (ENTITY_DIRS[kind] / f"{entity_id}.yaml").read_text(encoding="utf-8") if kind else ""
    m = re.search(r"(?<![A-Z0-9])((DEC|TBD)-[0-9]+)", ref)
    if m:
        table = REPO_ROOT / _decisions_module().LEDGER
        if not table.exists():
            return ""
        return "\n".join(line for line in table.read_text(encoding="utf-8").splitlines() if f"| {m.group(1)} |" in line)
    m = re.search(r"(?<![A-Z0-9])([A-Z]{2,5}-[0-9]+)", ref)
    if m and (REPO_ROOT / "docs").exists():
        return "\n".join(p.read_text(encoding="utf-8") for p in (REPO_ROOT / "docs").rglob("*.md")
                         if m.group(1) in p.read_text(encoding="utf-8"))
    return ""


def _quote_found(ref: str, quote: str) -> bool:
    """引用が引用元に実在するか（空白・記号の違いは無視。「…」で省略した引用は、各断片がすべて含まれるか）。"""
    return _quote_in_text(_quote_source_text(ref), quote)


def _quote_in_text(text: str, quote: str) -> bool:
    """引用が本文に実在するか（空白・記号の違いは無視。「…」で省略した引用は、各断片がすべて含まれるか）。"""
    source = _normalize_quote(text)
    fragments = [f for f in re.split(r"…|\.\.\.", _normalize_quote(quote)) if f]
    return bool(source) and bool(fragments) and all(f in source for f in fragments)


def review_round_limit() -> int:
    """レビューの周回の上限（ledger_rules.yaml の headless_execution.max_review_rounds）。値が無い古いコピーは、決めた値の3周。
    上限の確認（_check_review_round）と、進み具合の画面の「n/上限」が、同じ値を読む。"""
    return int(load_rules().get("headless_execution", {}).get("max_review_rounds", 3))


def _bump_round(feature: dict, point: str) -> None:
    rounds = feature.setdefault("review_rounds", {})
    rounds[point] = int(rounds.get(point, 0)) + 1


def _add_override_args(s: argparse.ArgumentParser) -> None:
    s.add_argument("--override", action="store_true",
                   help="周回の上限（headless_execution.max_review_rounds）に達した地点で、ユーザーが判断して次の周回を行う。"
                        "--by・--reasonが必要で、記録して提出物に出す。ユーザーが明言した場合に限る")
    s.add_argument("--by", default=None, help="--overrideの判断をした人（役割。例：STK-XX）")
    s.add_argument("--reason", default=None, help="--overrideの理由")


def _check_review_round(feature: dict, feature_id: str, point: str, args: argparse.Namespace) -> bool:
    """レビューの地点ごとの周回の上限の検査。上限に達した地点は、--override --by --reasonで人が判断したときだけ進める
    （上書きは、使ったときだけ記録する）。進めてよければTrue。"""
    override = bool(getattr(args, "override", False))
    if override and not (getattr(args, "by", None) and getattr(args, "reason", None)):
        print("エラー: --overrideには、判断した人（--by）と理由（--reason）が必要です", file=sys.stderr)
        return False
    limit = review_round_limit()
    done = int((feature.get("review_rounds") or {}).get(point, 0))
    if done < limit:
        return True
    if not override:
        print(f"エラー: {feature_id} の「{point}」は、周回の上限（{limit}）に達しています（{done}周済み）。"
              f"{done + 1}周目に進めるかは人の判断です。進めるときは --override --by <STK-*> --reason <理由> を付けてください"
              "（記録して提出物に出ます）", file=sys.stderr)
        return False
    record = {"point": point, "round": done + 1, "by": args.by, "reason": args.reason}
    overrides = feature.setdefault("review_overrides", [])
    # 上限を超える周回が失敗して、同じ判断で同じコマンドをやり直したときは、同じ周回についての同じ判断なので、重ねて記録しない
    if not any({k: o.get(k) for k in record} == record for o in overrides):
        overrides.append({**record, "at": now_iso()})
        save_yaml(entity_path("feature", feature_id), feature)
    print(f"周回の上限（{limit}）を上書きして、{point} の{done + 1}周目に進みます（{args.by}：{args.reason}）")
    return True


def _render_override_lines(feature: dict) -> list[str]:
    """周回の上限を人の判断で上書きした記録（提出物に出す）。無ければ何も出さない。"""
    overrides = feature.get("review_overrides") or []
    if not overrides:
        return []
    lines = ["周回の上限の上書き（人の判断で、上限を超えて検証・レビューを行った記録）：", "",
             "| 地点 | 周回 | 判断者 | 理由 | 日時 |", "|---|---|---|---|---|"]
    lines += [f"| {o.get('point')} | {o.get('round')}周目 | {o.get('by')} | {_cell(o.get('reason'))} | {o.get('at')} |"
              for o in overrides]
    return lines + [""]


TEST_CODE_REVIEW_POINT = "test_code_adversary"
# 仕分け（triage-adversary）を持つ地点と、その報告の Schema（paths.SCHEMA_FILES のキー）
TRIAGE_REVIEW_POINTS = (ADVERSARY_REVIEW_POINT, TEST_CODE_REVIEW_POINT)
REPORT_SCHEMA_BY_POINT = {ADVERSARY_REVIEW_POINT: "adversary_report", TEST_CODE_REVIEW_POINT: "test_code_review_report"}
# 報告の指摘の項目名と、台帳の指摘の項目名の違い（取り込みが名前を替える。ほかの項目は同じ名前で移す）
REPORT_TO_LEDGER_FIELDS = {"kind": "type", "summary": "description"}


def _finding_from_report(f: dict) -> dict:
    """報告の指摘1件を、台帳の指摘の項目名にする（取り込みの共通の写し方。種類・重大度・要約を先頭に置く）。"""
    first = ("kind", "severity", "summary")
    out = {REPORT_TO_LEDGER_FIELDS.get(k, k): f[k] for k in first}
    out.update({k: v for k, v in f.items() if k not in first})
    return out


def _test_code_review_round_point(task_id: str) -> str:
    return f"{TEST_CODE_REVIEW_POINT}:{task_id}"


QUALITY_REVIEW_POINT = "quality_check"


def _failure_review_round_point(test_case_id: str) -> str:
    return f"{FAILURE_REVIEW_POINT}:{test_case_id}"
