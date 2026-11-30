"""指摘の事実確認（run-fact-check）：計画の敵対検証・テストコードの敵対レビューの指摘を、取り込みの後・仕分けの前に、
fact-checker（ヘッドレス。テストを実行しない）が指摘ごとに1回、現物で確かめ、台帳に記録する（FCK-*）。

依頼文は固定で、メインセッションの見立て（仕分け・理由）を入れない。報告の書式が合わなければ、理由を添えて1回だけ起動し直す。
指紋（指摘の中身と、引く記述の今の中身）が同じ記録があれば、流し直さない。仕分けは記録しない（判断は人。triage-adversary）。
"""
from __future__ import annotations

import argparse
import sys

import yaml

from ledgerlib.agents.common import FACT_CHECKER_AGENT, _invalid_report_path, _retry_exec_record_path, _run_readonly_analysis
from ledgerlib.domain.fact_check import (
    CANNOT_TELL, DOES_NOT_HOLD, FACT_CHECK_POINTS, HOLDS, LINE_LIMIT, VERDICT_LABELS, current_fact_check, fact_check_fingerprint, fact_check_targets,
    finding_claim, finding_report_schema, is_fact_checkable, next_fact_check_id,
)
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import entity_path, load_entity, load_schema, load_yaml, now_iso, save_yaml, validate_against_schema
from ledgerlib.text import _truncate


def _kind_meaning(rf: dict) -> str:
    """指摘の種類の意味（報告の Schema の kind の説明。レビュアーに渡した語彙と同じもの）。"""
    return finding_report_schema(rf)["$defs"]["finding"]["properties"]["kind"]["description"]


def fact_check_prompt(rf: dict) -> str:
    """依頼文（固定の形）。渡すのは指摘の中身だけで、仕分け・理由・状態は渡さない。語彙は Schema から写す。"""
    vocab = load_schema("fact_check_report")["properties"]["counterexample_holds"]
    body = yaml.safe_dump({"finding_id": rf["id"], **finding_claim(rf)}, allow_unicode=True, sort_keys=False)
    return "\n".join([
        "次のレビューの指摘1件について、指摘の中心の主張（反例・食い違い）が、このリポジトリの今の現物で成り立つかを確かめてください。",
        "確かめ方は Skill claim-verification（「指摘を確かめるとき」の節を含む）に従ってください。",
        "仕分け（直す・採らない）は決めません。推奨・対策も書きません。成果物は変更しないでください。",
        "",
        "## 指摘",
        "```yaml", body.rstrip(), "```",
        "",
        f"指摘の種類（type）の意味：{_kind_meaning(rf)}",
        "",
        "## 中心の主張と、付随する事実を分ける",
        "- `counterexample_holds` には、指摘の中心の主張（反例が設計を破り、テストや計画がそれを捕まえない、計画が設計と食い違う、など、"
        "種類の意味に書かれた主張）が成り立つかだけを書く。",
        "- 中心の主張とは別に見つけた事実（文面の抜け・記述の不正確さ・指摘の一部の誤り）は `side_facts` に、1件ずつ根拠を付けて書く。"
        "付随する事実があっても、中心の主張の判定は変えない。",
        "- 書かれた反例そのものは成り立たなくても、**指摘が述べる誤りの一部・より狭い形で、設計を破るのにテスト・計画が捕まえない実装・状態が"
        f"1つでもあれば {HOLDS}** にし、その形を evidence に書く（例：反例は「上限と下限の両方を1ずらす実装」で、下限のずれは別のテストが"
        f"捕まえるが、上限だけずらす実装は捕まえない → {HOLDS}）。{DOES_NOT_HOLD} は、指摘が述べる誤りのどの形も、設計どおりか、テスト・計画が"
        f"捕まえるときだけ。決められなければ {CANNOT_TELL}。",
        "",
        "## 報告の形",
        "報告の文は日本語で書く（引用は原文のまま）。",
        f"応答の最後に、次の形の YAML のコードブロックを1つだけ置く。`counterexample_holds` は {'・'.join(vocab['enum'])} のどれかを、そのまま使う"
        f"（{vocab['description']}）。",
        "自由文の値は、ブロック形式（`key: |` の次の行から字下げ）で書く（コロンや引用符を含んでも壊れないように）。",
        "```yaml",
        f"finding_id: {rf['id']}",
        f"counterexample_holds: {DOES_NOT_HOLD}",
        "evidence: |",
        "  中心の主張の判定の根拠（ファイルと行の引用、または実行したコマンドと出力の要点）",
        "side_facts:",
        "  - fact: |",
        "      中心の主張とは別に見つけた事実（無ければ side_facts: [] ）",
        "    evidence: |",
        "      その根拠",
        "alternative_views: |",
        "  別の見方（無ければ「なし」と、検討したことを1行）",
        "```",
    ])


def _fact_check_record(rf: dict, fingerprint: str, report: dict, attempts: int, exec_path: str) -> dict:
    return {
        "id": next_fact_check_id(), "finding_id": rf["id"], "feature_id": rf["feature_id"], "fingerprint": fingerprint,
        "counterexample_holds": report["counterexample_holds"], "evidence": report["evidence"],
        "side_facts": report.get("side_facts") or [], "alternative_views": report["alternative_views"],
        "checked_at": now_iso(), "attempts": attempts, "execution": exec_path,
    }


def _check_one(rf: dict) -> str | None:
    """指摘1件を確かめて記録する。記録した・使い回した行を返す。失敗したら None。"""
    fingerprint = fact_check_fingerprint(rf)
    existing = current_fact_check(rf)
    if existing is not None:
        return f"{rf['id']}：前の事実確認 {existing['id']} を使い回す（指摘も引く記述も変わっていない）。反例は{VERDICT_LABELS[existing['counterexample_holds']]}"
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"fact-check-{rf['id']}.yaml"
    exec_path = reports_dir / f"fact-check-{rf['id']}-exec.yaml"
    retry_exec_path = _retry_exec_record_path(exec_path, 2)
    for old in (report_path, _invalid_report_path(report_path), retry_exec_path):
        old.unlink(missing_ok=True)   # 前の回の報告・やり直しの記録を、今回のものとして読まない（記録は台帳の FCK-* に残っている）
    rc = _run_readonly_analysis(FACT_CHECKER_AGENT, rf["feature_id"], fact_check_prompt(rf), report_path, exec_path,
                                "counterexample_holds", "", schema_name="fact_check_report",
                                extra_record={"finding_id": rf["id"]}, retry_on_invalid=True)
    if rc != 0:
        return None
    report = load_yaml(report_path) or {}
    if report.get("finding_id") != rf["id"]:
        print(f"エラー: 報告の finding_id（{report.get('finding_id')}）が、対象（{rf['id']}）と違います。記録しません", file=sys.stderr)
        return None
    attempts = 2 if retry_exec_path.exists() else 1
    record = _fact_check_record(rf, fingerprint, report, attempts, exec_path.relative_to(REPO_ROOT).as_posix())
    errors = validate_against_schema(record, "fact_check", "fact_check")
    if errors:
        print("エラー: 事実確認の記録が Schema に合いません：" + "; ".join(errors), file=sys.stderr)
        return None
    save_yaml(entity_path("fact_check", record["id"]), record)
    evidence = _truncate(" ".join(str(record["evidence"]).split()), LINE_LIMIT, "…")
    side = f"。付随する事実 {len(record['side_facts'])}件" if record["side_facts"] else ""
    return f"{rf['id']}：{record['id']} を記録した。反例は{VERDICT_LABELS[record['counterexample_holds']]}（根拠：{evidence}）{side}"


def cmd_run_fact_check(args: argparse.Namespace) -> int:
    """指摘の事実確認（仕分けの前）。対象は、仕分けの前の致命的・重要の指摘（--include-minor で軽微も、--finding で1件）。"""
    feature_id = args.feature_id
    if load_entity("feature", feature_id) is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if args.finding:
        rf = load_entity("review_finding", args.finding)
        if rf is None or rf.get("feature_id") != feature_id or rf.get("review_point") not in FACT_CHECK_POINTS:
            print(f"エラー: {args.finding} は、{feature_id} の計画の敵対検証・テストコードの敵対レビューの指摘ではありません", file=sys.stderr)
            return 1
        if not is_fact_checkable(rf):
            print(f"エラー: {args.finding} は確かめられなかった範囲（unverified）の指摘で、確かめる反例がありません", file=sys.stderr)
            return 1
        targets = [rf]
    else:
        targets = fact_check_targets(feature_id, include_minor=args.include_minor)
    if not targets:
        print(f"Feature {feature_id}：事実確認が要る指摘はありません（仕分けの前の、致命的・重要の指摘が無い"
              f"{'。軽微も含めて見た' if args.include_minor else '。軽微も確かめるときは --include-minor'}）")
        return 0
    print(f"Feature {feature_id}：指摘 {len(targets)} 件の事実を確かめます（{', '.join(rf['id'] for rf in targets)}）")
    done, failed = [], []
    for rf in targets:
        line = _check_one(rf)
        if line is None:
            failed.append(rf["id"])
        else:
            done.append(line)
    print("")
    print("事実確認の結果（指摘ごと。判定は材料で、仕分けは人が決める）：")
    for line in done:
        print(f"  - {line}")
    if failed:
        print(f"エラー: {len(failed)} 件は記録できませんでした（{', '.join(failed)}）。もう一度同じコマンドを実行すると、記録の無い指摘だけを確かめます。"
              "続けて失敗するときは、報告（runs/reports/fact-check-<RVF>.invalid.yaml）と実行記録を確かめ、"
              "人の判断で、事実確認なしで仕分けてください（triage-adversary --without-fact-check <理由>）", file=sys.stderr)
        return 1
    print("次は、記録の根拠（引用の場所）を読み直して、triage-adversary で仕分けてください（`ledger.py next` に1件1行で出ます）。")
    return 0
