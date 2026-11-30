"""1ページの「判断してほしいこと」（brief）。承認系の停止の場で、人が読むもの。

読み取りだけ：台帳は変えず、runs/reports/brief-<FEATURE>.md（計画の承認以外は brief-<FEATURE>-<種類>.md）を作る。種類は4つ：
計画の承認（plan_approval）・人の最終承認（final_approval）・重要な指摘の受け入れ（accept_major）・設計の不足（design_gap）。
中身は、既にある部品の結果を並べたもの（前回承認した版からの差分＝仕様書と同じ表示、承認の前提＝plan-gate --check・human-gate と同じ検査）と、
判断軸の表（tools/ledger_rules.yaml の decision_support。出典つきの固定の表）で、ここに判定は持たない。
承認系の停止では、AI は推奨を出さず、この出力（確認してほしいこと・判断軸・軸が割れる点）を示す。
"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.domain.decisions_link import _feature_decisions
from ledgerlib.domain.fact_check import fact_check_lines
from ledgerlib.domain.feature import _is_integration, _test_docs
from ledgerlib.domain.gates import _blocks_human_gate
from ledgerlib.domain.human_gate import _human_gate_problems
from ledgerlib.domain.mutant import _queued_for_mutation
from ledgerlib.domain.plan_diff import _approved_plan_gates
from ledgerlib.domain.review import ADVERSARY_REVIEW_POINT, TEST_CODE_REVIEW_POINT
from ledgerlib.domain.plan_gate_check import _awaiting_confirmation_ids, _plan_gate_problems, _plan_spec_problem
from ledgerlib.domain.waits import unanswered_waits
from ledgerlib.gitops import _current_head
from ledgerlib.paths import REPO_ROOT
from ledgerlib.reporting.plan_diff_view import _plan_diff_lines
from ledgerlib.store import _all_entities, load_entity, load_rules, now_iso
from ledgerlib.text import _truncate


_DETAIL_LIMIT = 110
KINDS = ("plan_approval", "final_approval", "accept_major", "design_gap")


def _short_problem(problem: str, full_from: str = "plan-gate --check") -> str:
    """承認の前提の問題を、1ページに収まるように縮める。2行目からの詳細（決定の本文が1行に入っている）だけを縮め、
    1行目（何をすればよいか・コマンド）は縮めない。全文は、同じ検査を出すコマンド（full_from）にある。"""
    head, *details = problem.split("\n")
    return "\n".join([head] + [_truncate(d, _DETAIL_LIMIT, f"…（全文は `{full_from}`）") for d in details])


def _support(kind: str) -> dict:
    """判断軸の表（ledger_rules.yaml の decision_support）。無い・種類が無いときは、空として扱わず止める（ValueError）。"""
    support = load_rules().get("decision_support") or {}
    entry = (support.get("kinds") or {}).get(kind)
    if not support.get("rules") or not entry or not entry.get("axes"):
        raise ValueError(f"tools/ledger_rules.yaml の decision_support に、{kind} の判断軸の表（rules・kinds.{kind}.axes）がありません。"
                         "判断軸を示せないため、止めました")
    return {"rules": support["rules"], **entry}


def brief_kind_for_stop(stop: str) -> str | None:
    """`next` の止める理由（stop）のうち、判断軸の表（decision_support.kinds.<種類>.brief_stops）が、その種類の brief を指すもの。
    表が無い・読めないときは None（`next` は、判断の材料の1行を出さないだけで止めない。brief の側は、表が無いと止まる）。"""
    kinds = (load_rules().get("decision_support") or {}).get("kinds") or {}
    return next((k for k, v in kinds.items() if stop and stop in (v.get("brief_stops") or [])), None)


def _rule_lines(kind: str) -> list[str]:
    return [f"> {r}" for r in _support(kind)["rules"]] + [""]


def _axes_lines(kind: str, number: int) -> list[str]:
    """判断軸の節。表は固定（出典つき）。AI が足す軸は、ここに「追加」と明示して並べる。"""
    entry = _support(kind)
    lines = [f"## {number}. 判断軸", "", f"{entry['label']}の判断軸（固定の表。`tools/ledger_rules.yaml` の `decision_support`）。", ""]
    for a in entry["axes"]:
        extra = f"。意図：{a['intent']}" if a.get("intent") else ""
        lines.append(f"- **{a['axis']}**：事実の取り方＝{a['how']}（出典：{a['source']}{extra}）")
    lines.append("- AI が足す軸は、「追加」と明示して、この下に並べる（無ければ、上の表だけ）。")
    return lines + [""]


def _split_lines(kind: str, number: int) -> list[str]:
    return [f"## {number}. 軸が割れる点", "", " ".join(_support(kind)["split"].split()), ""]


def _frame(feature_id: str, feature: dict, kind: str, body: list[str]) -> str:
    head = [
        f"# 判断してほしいこと　{feature_id}　{feature.get('title', '')}", "",
        f"生成：{now_iso()}（{_current_head() or '-'}）。Task Ledger から生成（`ledger.py brief`。台帳は変えていない）。", "",
        *_rule_lines(kind),
    ]
    return "\n".join(head + body).rstrip("\n") + "\n"


def _render_brief(feature_id: str, feature: dict) -> str:
    """計画の承認（plan_approval）。"""
    docs = _test_docs(feature_id)
    approvals = _approved_plan_gates(feature)
    spec_path = (feature.get("unit_spec") or {}).get("path") or f"{docs['dir']}/{docs['spec_file']}"
    # 承認の前提：plan-gate --check と同じ検査（承認の確認・免除・受け入れの指定は付けない状態）
    problems, _, _, _ = _plan_gate_problems(feature_id, feature, argparse.Namespace(), _plan_spec_problem(feature_id, feature))
    confirm = _awaiting_confirmation_ids(feature)
    approve = f"python tools/ledger.py plan-gate {feature_id} --approve --by <承認する人の役割（STK-XX）>"
    if confirm:
        approve += f" --confirm-decision {','.join(confirm)}"
    body = [
        "## 1. 何の承認か", "",
        f"- {feature_id}（{feature.get('title', '')}）の計画（{docs['spec']}・実装チェックリスト）の承認。計画版 {feature.get('plan_version')}"
        f"、これまでの承認：{len(approvals)}回。",
        "- 承認すると、Task を実行できる状態（executing）に進む。",
        f"- {docs['spec']}の全体は、求められたら示す：`{spec_path}`（最新でなければ、`ledger.py unit-spec {feature_id}` で作り直す）。", "",
        *_plan_diff_lines(feature_id, feature, "review", "## 2. 前回承認した版からの差分"),
        "## 3. 承認の前提", "",
        "確認してほしいこと。`ledger.py plan-gate --check` と同じ検査の結果。", "",
    ]
    if problems:
        body += [f"満たしていない点が{len(problems)}件ある。", ""] + [f"- {_short_problem(p)}" for p in problems]
    else:
        body.append("満たしています。")
    # 取り込みで「免除の予定」と明示された決定（免除ではない。免除するか計画に足すかは、承認の前に決める）
    acknowledged = [a for a in feature.get("acknowledged_gaps") or [] if a.get("plan_version") == feature.get("plan_version")]
    if acknowledged:
        ids = sorted({d for a in acknowledged for d in a.get("decisions") or []})
        body += ["", f"取り込みで「免除の予定」と明示された決定（計画に対応が無いまま通した）：{', '.join(ids)}。明示は免除ではない。"
                 "承認するには、ユーザーが明言して `--exempt-decision` で免除するか、計画に足して取り込み直す。"]
    queued = sorted(rf["id"] for rf in _all_entities("review_finding")
                    if rf.get("feature_id") == feature_id and rf.get("status") == "open" and _queued_for_mutation(rf))
    if queued:
        body += ["", f"変異の待ち行列（queue_mutation）の指摘：{len(queued)}件（{', '.join(queued)}）。計画の承認は止めない。"
                 "実装の後に run-mutants・apply-mutants で、テストが反例を捕まえるかを確かめる（捕まえるまで、Feature の承認は止まる）。"]
    body += _fact_check_section([rf for rf in _feature_findings(feature_id) if rf.get("review_point") == ADVERSARY_REVIEW_POINT])
    body += ["", *_axes_lines("plan_approval", 4), *_split_lines("plan_approval", 5), "## 6. 選択肢と承認のコマンド", ""]
    if problems:
        body += ["承認の前提が満たされていない。上の点を直してから、次の選択をしてもらう（直したら、もう一度 `ledger.py brief` を実行する）。", ""]
    body += [
        "承認と差し戻しは、人が明言した場合に限って実行する（AI の判断で実行しない）。", "",
        f"- **承認する**：`{approve}`",
        f"- **差し戻す**（計画を直す前提で記録する）：`python tools/ledger.py plan-gate {feature_id} --reject --by <役割（STK-XX）> --note <理由>`",
        f"- **計画を直す**：計画を作り直し、`ledger.py import-plan` で取り込む（敵対検証・{docs['spec']}も作り直す）。",
    ]
    if confirm:
        body += ["", f"確認待ちの決定（{', '.join(confirm)}）は、本文を読んで確認したうえで、承認のコマンドの `--confirm-decision` に入れる。"]
    return _frame(feature_id, feature, "plan_approval", body)


def _feature_findings(feature_id: str) -> list[dict]:
    return sorted((rf for rf in _all_entities("review_finding") if rf.get("feature_id") == feature_id), key=lambda rf: rf["id"])


def _fact_check_section(findings: list[dict]) -> list[str]:
    """指摘の事実確認（仕分けの前に fact-checker が確かめた、反例の判定と根拠の頭）。仕分けと判定が逆向きの指摘を、人が読み直すための材料。
    付随する事実（反例とは別の事実）は、計画・テストの小さな直しの候補として、続く行に出す。対象の指摘が無ければ何も出さない。"""
    lines = fact_check_lines(findings)
    if not lines:
        return []
    return ["", "指摘の事実確認（仕分けの前に別の AI が現物で確かめたもの。括弧の中は重大度・仕分け。仕分けと判定の向きが逆のものは、"
            "根拠を読み直してほしい。全文は `ledger.py show fact_check <FCK>`）：", *lines]


def _finding_line(rf: dict) -> str:
    return (f"- {rf['id']}（{rf.get('type')}・{rf.get('severity')}・{rf.get('status')}）："
            f"{_truncate(' '.join(str(rf.get('description') or '').split()), _DETAIL_LIMIT, '…（全文は `ledger.py show review_finding ' + rf['id'] + '`）')}")


def _render_final_approval(feature_id: str, feature: dict) -> str:
    """人の最終承認（締め）。承認の前提は、human-gate --approve が止める理由と同じ検査。"""
    problems, _ = _human_gate_problems(feature_id, feature, argparse.Namespace())
    findings = _feature_findings(feature_id)
    blocking = [rf for rf in findings if _blocks_human_gate(rf)]
    unverified = [rf for rf in findings if rf.get("type") == "unverified" and rf.get("status") == "open"]
    confirm = _awaiting_confirmation_ids(feature)
    approve = f"python tools/ledger.py human-gate {feature_id} --approve --by <承認する人の役割（STK-XX）>"
    if unverified:
        approve += f" --accept-unverified {','.join(rf['id'] for rf in unverified)}"
    if confirm:
        approve += f" --confirm-decision {','.join(confirm)}"
    body = [
        "## 1. 何の承認か", "",
        f"- {feature_id}（{feature.get('title', '')}）の人の最終承認。承認すると、閉じる（closed）。差し戻すと、rework（終端。計画へ戻す）。",
        f"- 提出物の全体は、求められたら示す：`python tools/ledger.py report {feature_id}`。", "",
        "## 2. 承認の前提", "",
        "確認してほしいこと。`ledger.py human-gate --approve` が止める理由と同じ検査の結果。", "",
    ]
    body += ([f"満たしていない点が{len(problems)}件ある。", ""] + [f"- {_short_problem(p, 'human-gate --approve の拒否の出力')}" for p in problems]) if problems else ["満たしています。"]
    body += ["", f"未解決の致命的・重要の指摘：{len(blocking)}件。", *(_finding_line(rf) for rf in blocking)]
    body += ["", f"確認できなかった範囲（unverified。open）：{len(unverified)}件。", *(_finding_line(rf) for rf in unverified)]
    body += _fact_check_section([rf for rf in findings if rf.get("review_point") == TEST_CODE_REVIEW_POINT])
    body += [""]
    body += [*_axes_lines("final_approval", 3), *_split_lines("final_approval", 4), "## 5. 選択肢と記録のコマンド", "",
             "承認と差し戻しは、人が明言した場合に限って実行する（AI の判断で実行しない）。", "",
             f"- **承認する**：`{approve}`",
             f"- **差し戻す**：`python tools/ledger.py human-gate {feature_id} --reject --by <役割（STK-XX）> --note <理由>`"
             "（rework になる。計画へ戻す：`import-plan <計画> --reason-ref <DEC> --pattern <型>`（先に `record-sweep` で同種の洗い出しを記録する。型に当たらなければ --no-pattern <理由>） → `plan-gate` → `run-review`）",
             "- **先に直す**：満たしていない点を直し、`ledger.py brief` を作り直す。"]
    return _frame(feature_id, feature, "final_approval", body)


def _render_accept_major(feature_id: str, feature: dict) -> str:
    """重要な指摘の受け入れ（human-gate の --accept-major）。"""
    blocking = [rf for rf in _feature_findings(feature_id) if _blocks_human_gate(rf)]
    ids = ",".join(rf["id"] for rf in blocking)
    body = [
        "## 1. 何の判断か", "",
        f"- {feature_id}（{feature.get('title', '')}）の、未解決の致命的・重要の指摘を、直すか、未決事項に登録して受け入れるか。"
        "受け入れるには、未決事項・意思決定管理表に TBD を登録し、`--accept-major-ref` に指定する。", "",
        "## 2. 確認してほしいこと", "",
        f"未解決の致命的・重要の指摘：{len(blocking)}件。", *(_finding_line(rf) for rf in blocking),
    ]
    if not blocking:
        body += ["受け入れる対象は無い（未解決の致命的・重要の指摘が無い）。"]
    body += ["", *_axes_lines("accept_major", 3), *_split_lines("accept_major", 4), "## 5. 選択肢と記録のコマンド", "",
             "受け入れ・差し戻しは、人が明言した場合に限って実行する（AI の判断で実行しない）。", "",
             f"- **受け入れる**：`python tools/ledger.py human-gate {feature_id} --approve --by <役割（STK-XX）> --accept-major {ids or '<RVF-XXX>'} "
             "--accept-major-ref <TBD-XXX>`（承認の前提が他に満たされているときだけ通る）",
             "- **直す**：直したうえで `python tools/ledger.py resolve-finding <RVF-XXX> --resolution <根拠> --pattern <型>`（型に当たらなければ --no-pattern <理由>）",
             f"- **差し戻す**：`python tools/ledger.py human-gate {feature_id} --reject --by <役割（STK-XX）> --note <理由>`"]
    return _frame(feature_id, feature, "accept_major", body)


def _render_design_gap(feature_id: str, feature: dict) -> str:
    """設計の不足（待ちの種類 design_gap）。待ちの対象は、未決事項・決定の ID（Feature に結び付いていない）。"""
    related = {d["id"] for d in _feature_decisions(feature)}
    waits = [w for w in unanswered_waits() if w.get("kind") == "design_gap"]
    body = [
        "## 1. 何の判断か", "",
        f"- {feature_id}（{feature.get('title', '')}）の作業で見つかった、設計の不足・矛盾の扱い。実装側で辻褄を合わせて進めず、"
        "未決事項・意思決定管理表に登録して、決める人に返す。", "",
        "## 2. 確認してほしいこと", "",
        f"開いている設計の不足の待ち：{len(waits)}件（待ちの対象は未決事項・決定の ID で、Feature には結び付いていない。"
        "下の「この Feature に関係」は、決定の関連項目と、この Feature の設計要素の一致で見ている）。", "",
    ]
    for w in waits:
        tid = w["target"]["id"]
        mark = "この Feature に関係" if tid in related else "この Feature との関係は、管理表の関連項目で確かめる"
        body.append(f"- {w['id']}　対象 {tid}（{mark}）：{w.get('note') or '（note なし）'}")
    if not waits:
        body.append("開いている設計の不足の待ちは無い。見つけたら、`ledger.py wait-open <TBD・DEC> --kind design_gap` で記録する。")
    body += ["", *_axes_lines("design_gap", 3), *_split_lines("design_gap", 4), "## 5. 選択肢と記録のコマンド", "",
             "決めるのは、管理表の担当・承認区分に書かれた人（AI の判断で決めない）。", "",
             "- **決める**：未決事項・意思決定管理表に TBD・決定を登録し（`decisions.py`）、承認された決定を文書へ反映する（`ledger.py propagate-run <DEC>`）。"
             "計画に影響するときは `ledger.py gaps --decision <DEC>` で、計画に対応が無くなる Feature を確かめる。",
             "- **待ちを閉じる**：決まった後、`python tools/ledger.py wait-resolve <WAIT-XXX> --answer-ref <参照>`。"]
    return _frame(feature_id, feature, "design_gap", body)


def _render(kind: str, feature_id: str, feature: dict) -> str:
    if kind == "plan_approval":
        return _render_brief(feature_id, feature)
    if kind == "final_approval":
        return _render_final_approval(feature_id, feature)
    if kind == "accept_major":
        return _render_accept_major(feature_id, feature)
    return _render_design_gap(feature_id, feature)


def _awaits_final_approval(feature_id: str, feature: dict) -> bool:
    """人の最終承認の場にある状態：承認待ち（human_review）。結合テスト計画は、締めの実行中（executing）も。"""
    return feature.get("status") == "human_review" or (_is_integration(feature_id) and feature.get("status") == "executing")


def _default_kind(feature_id: str, feature: dict) -> str | None:
    """種類を省いたとき：計画中は計画の承認、承認待ち（結合テスト計画は、締めの実行中も）は人の最終承認。"""
    if feature.get("status") == "planning":
        return "plan_approval"
    if _awaits_final_approval(feature_id, feature):
        return "final_approval"
    return None


def _kind_problem(feature_id: str, feature: dict, kind: str) -> str | None:
    """種類ごとに作れる状態。作れないときの理由。"""
    status = feature.get("status")
    if kind == "plan_approval" and status != "planning":
        return "計画の承認は、計画中（planning）に限り作ります"
    if kind == "final_approval" and not _awaits_final_approval(feature_id, feature):
        return "人の最終承認は、承認待ち（human_review。結合テスト計画は、実行中も）に限り作ります"
    if kind == "accept_major" and status not in ("executing", "human_review", "rework"):
        return "重要な指摘の受け入れは、実行中・承認待ち・差し戻し（executing・human_review・rework）に限り作ります"
    if kind == "design_gap" and status == "closed":
        return "設計の不足は、閉じていない Feature に限り作ります"
    return None


def cmd_brief(args: argparse.Namespace) -> int:
    feature = load_entity("feature", args.feature_id)
    if feature is None:
        print(f"エラー: Feature {args.feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    kind = getattr(args, "kind", None) or _default_kind(args.feature_id, feature)
    if kind is None:
        print(f"エラー: Feature {args.feature_id} はstatus={feature.get('status')}です。種類（--kind）を省くと、計画中（planning）は"
              "計画の承認、承認待ち（human_review）は人の最終承認だけ作れます。重要な指摘の受け入れ・設計の不足は --kind で指定します"
              f"（{' / '.join(KINDS)}）", file=sys.stderr)
        return 1
    problem = _kind_problem(args.feature_id, feature, kind)
    if problem:
        print(f"エラー: Feature {args.feature_id} はstatus={feature.get('status')}です。{problem}", file=sys.stderr)
        return 1
    try:
        content = _render(kind, args.feature_id, feature)
    except ValueError as e:  # 台帳の要素が読めていない（差分の計算が止めた）・判断軸の表が無い
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (f"brief-{args.feature_id}.md" if kind == "plan_approval" else f"brief-{args.feature_id}-{kind}.md")
    out_path.write_text(content, encoding="utf-8")
    print(f"生成しました: {out_path}")
    print(content)
    return 0
