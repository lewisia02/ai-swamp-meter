"""案件の課題の一覧（`ledger.py issues`）。読むだけ。台帳・管理表は書き換えない。

案件の問題点の正本は、未決事項・意思決定管理表（`TBD-*`）と台帳の2か所にある。ここでは新しい正本を作らず、正本から
閉じていないものを読み、**1行を問題点1件**にまとめる。1つの問題点が、ID でつながった複数の記録に現れる
（指摘 → 仕分けの `--ref` の `TBD-*` → その `TBD-*` を指す design_gap の待ち）ので、元の記録を1つ選び、
ほかは `related_ids`・`waiting` に入れる。待ち（`WAIT-*`）は「人の番」の印なので、指す先の行に付け、
指す先が一覧に無いとき（計画の承認・環境の用意など）だけ、待ちを元にした行にする。

1行の項目は、後でチケット管理へ写すときの1件の項目に合わせる（`ledger_id` が照合の鍵）。チケット管理とはつながない。
正本を読めないときは、その種類を「読めなかった」として出す（読めないことを「課題が無い」と読まない）。
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field

import yaml

from ledgerlib.domain.decisions_link import _decisions_module
from ledgerlib.domain.feature import _feature_of_test_case
from ledgerlib.domain.gates import _legacy_features
from ledgerlib.domain.plan_import import _unimported_feature_its
from ledgerlib.domain.propagate import PropagationError, open_tbds
from ledgerlib.domain.waits import feature_of_wait, unanswered_waits
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, entity_path, now_iso
from ledgerlib.text import _cell
from ledgerlib.vocab import _BLOCKING_SEVERITIES

# 元の記録の種類（表示の順）。待ちを元にした行は、指す先が一覧に無い待ちだけ
ISSUE_KINDS = {
    "decision": "決めること（未決事項）",
    "finding": "未解決の指摘",
    "task": "失敗した Task",
    "handover": "結合テストへ未取り込みの観点",
    "legacy": "旧い手順で閉じた機能の扱い",
    "wait": "人の番（ほかの行に当たらない待ち）",
}
CLOSE = {   # (閉じる条件, 閉じるコマンドの雛形)
    "decision": ("管理表で決定（DEC-*）になり、状態が Closed になったとき", "decisions.py で決定を登録・承認し、TBD の状態を Closed にする"),
    "finding": ("直して解消したか、人が受け入れたとき",
                "python tools/ledger.py resolve-finding <ID> --resolution <根拠>（受け入れるときは、承認のコマンド "
                "python tools/ledger.py human-gate <親> --approve --by <STK-*> --accept-unverified <ID> など）"),
    "task": ("再実行して完了したか、中止したとき",
             "python tools/ledger.py run <ID>（中止するときは "
             "python tools/ledger.py cancel <ID> --by <STK-*> --reason <理由>）"),
    "handover": ("結合テスト計画に取り込まれたとき（元の ID を origin_test_case_id に持つ Test Case）", "結合テスト計画を直して python tools/ledger.py import-plan <計画> --reason-ref <ID>"),
    "legacy": ("受け入れるか、後付けで検証すると決めたとき", "python tools/ledger.py legacy <ID> --accept|--retrofit --by <STK-*> --reason <理由>"),
    "wait": ("答えのコマンドが成功し、待ちに答えが結び付いたとき", "待ちの answers にあるコマンド"),
}
FINDING_KEY_TYPES = {"unverified"}


@dataclass
class Issue:
    ledger_id: str
    kind: str
    title: str
    parent: str | None
    source: str
    close_when: str
    close_by: str
    related_ids: list[str] = field(default_factory=list)
    waiting: list[dict] = field(default_factory=list)       # [{id, kind}]
    opened_at: str | None = None


def _rel(path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _issue(kind: str, ledger_id: str, title: str, parent: str | None, source: str, opened_at: str | None = None) -> Issue:
    when, by = CLOSE[kind]
    return Issue(ledger_id, kind, _cell(title)[:80], parent, source, when, by.replace("<ID>", ledger_id), opened_at=opened_at)


def _is_open_finding(rf: dict) -> bool:
    if rf.get("status") != "open":
        return False
    return rf.get("severity") in _BLOCKING_SEVERITIES or rf.get("type") in FINDING_KEY_TYPES


def collect_issues() -> tuple[list[Issue], list[str]]:
    """(問題点の一覧, 読めなかった正本の説明)。"""
    unreadable: list[str] = []
    issues: dict[str, Issue] = {}

    try:
        tbd_source = _decisions_module().LEDGER.as_posix()
        for row in open_tbds():
            if not row["body"].strip():      # フォームが項目の無いときに作る、中身の空の初期行は課題にしない
                continue
            issues[row["id"]] = _issue("decision", row["id"], row["body"], None, tbd_source)
    except PropagationError as exc:
        unreadable.append(f"{ISSUE_KINDS['decision']}：{exc}")

    for rf in sorted(_all_entities("review_finding"), key=lambda r: r.get("id", "")):
        if not _is_open_finding(rf):
            continue
        ref = str((rf.get("triage") or {}).get("ref") or "")
        if (rf.get("triage") or {}).get("action") == "design_gap" and ref in issues:   # 同じ話：元は未決事項
            issues[ref].related_ids.append(rf["id"])
            continue
        issues[rf["id"]] = _issue("finding", rf["id"], f"[{rf.get('severity')}・{rf.get('type')}] {rf.get('description', '')}",
                                  rf.get("feature_id"), _rel(entity_path("review_finding", rf["id"])))

    for task in sorted(_all_entities("task"), key=lambda t: t.get("id", "")):
        if task.get("status") == "failed":
            issues[task["id"]] = _issue("task", task["id"], task.get("title") or task.get("objective") or "",
                                        task.get("feature_id"), _rel(entity_path("task", task["id"])))

    for tc in _unimported_feature_its():
        issues[tc["id"]] = _issue("handover", tc["id"], tc.get("condition") or "", _feature_of_test_case(tc),
                                  _rel(entity_path("test_case", tc["id"])))

    for feature, state in _legacy_features():
        if state == "未決":
            fid = feature["feature_id"]
            issues[fid] = _issue("legacy", fid, f"{feature.get('title', '')}（旧い手順の版で閉じた）", fid, _rel(entity_path("feature", fid)))

    for wait in unanswered_waits():
        target = wait["target"]["id"]
        mark = {"id": wait["id"], "kind": wait["kind"]}
        host = issues.get(target)
        if host is None:      # 指摘が未決事項の行にまとまっているとき、指摘を指す待ちもその行に付ける
            host = next((i for i in issues.values() if target in i.related_ids), None)
        if host is not None:
            host.waiting.append(mark)
            continue
        issues[wait["id"]] = _issue("wait", wait["id"], f"{wait['kind']}：{wait['target']['kind']} {target}", feature_of_wait(wait),
                                    _rel(entity_path("wait", wait["id"])), opened_at=wait.get("opened_at"))
        issues[wait["id"]].related_ids.append(target)

    order = list(ISSUE_KINDS)
    return sorted(issues.values(), key=lambda i: (order.index(i.kind), i.parent or "", i.ledger_id)), unreadable


def render_issues(issues: list[Issue], unreadable: list[str]) -> str:
    lines = ["# 案件の課題の一覧", "", f"生成：{now_iso()}。未決事項の管理表と台帳から、閉じていないものを集めた（読むだけ）。", ""]
    if unreadable:
        lines += ["## 読めなかった正本（この種類は確かめていない）", ""] + [f"- {u}" for u in unreadable] + [""]
    lines += [f"全{len(issues)}件"]
    for kind, label in ISSUE_KINDS.items():
        rows = [i for i in issues if i.kind == kind]
        if not rows:
            continue
        lines += ["", f"## {label}（{len(rows)}）", ""]
        for i in rows:
            extra = []
            if i.parent:
                extra.append(f"親：{i.parent}")
            if i.related_ids:
                extra.append(f"関係：{'・'.join(i.related_ids)}")
            if i.waiting:
                extra.append("人の番：" + "・".join(f"{w['id']}（{w['kind']}）" for w in i.waiting))
            lines.append(f"- {i.ledger_id}　{i.title}" + (f"　（{'／'.join(extra)}）" if extra else ""))
    return "\n".join(lines) + "\n"


def cmd_issues(args: argparse.Namespace) -> int:
    """閉じていない問題点を1つの一覧にし、画面と runs/reports/issues.yaml（機械が読む形）に出す。読めない正本があれば終了コード1。"""
    issues, unreadable = collect_issues()
    print(render_issues(issues, unreadable), end="")
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    data = {"generated_at": now_iso(), "unreadable": unreadable, "issues": [asdict(i) for i in issues]}
    (out_dir / "issues.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    print(f"\n（機械が読む形：{_rel(out_dir / 'issues.yaml')}）")
    return 1 if unreadable else 0
