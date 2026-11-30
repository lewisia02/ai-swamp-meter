"""trace・stale・carry-over・resolve-finding（台帳の追跡と、Evidence・指摘の状態の更新）。"""
from __future__ import annotations

import argparse
import subprocess
import sys

from ledgerlib.domain.decisions_link import _decision_ref_ids, _fu_decision_refs
from ledgerlib.domain.evidence import (
    _describe_missing_evidence, _mark_stale, _next_evidence_num, _required_items_without_valid_evidence,
)
from ledgerlib.domain.patterns import finding_has_pattern_choice, pattern_args, pattern_choice_problems, record_pattern_choice
from ledgerlib.gitops import _current_head, _git_path_list
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, _numbered_files, entity_path, load_entity, load_yaml, save_yaml, validate_against_schema
from ledgerlib.vocab import _BLOCKING_SEVERITIES, TEST_CASE_ID_RE


def cmd_trace(args: argparse.Namespace) -> int:
    """REQ→AC→FUNC→FU→Task・Test Case→Evidenceの対応を出力し、孤立・未対応を検出する。
    引数のidに応じて、どの階層からでも辿れるようにする（REQ-*・FU-*・UT-*/IT-*/ST-*等）。
    共通部分（MOD-*等）のFunctional Unitはsource_requirementsを持たないため、DEC-*からも辿れる。"""
    target = args.id
    functional_units = _all_entities("functional_unit")
    tasks = _all_entities("task")
    test_cases = _all_entities("test_case")
    evidences = _all_entities("evidence")

    fus_for_target = [
        fu for fu in functional_units
        if target == fu.get("id")
        or target in (fu.get("source_requirements") or [])
        or target in (fu.get("acceptance_criteria") or [])
        or target in _fu_decision_refs(fu) | _decision_ref_ids(_fu_decision_refs(fu))
    ]
    if not fus_for_target and TEST_CASE_ID_RE.match(target or ""):
        tc = next((t for t in test_cases if t.get("id") == target), None)
        if tc:
            fus_for_target = [fu for fu in functional_units if fu.get("id") == tc.get("functional_unit_id")]

    if not fus_for_target:
        print(f"{target} に対応するFunctional Unitが見つかりません（孤立、またはID誤り）")
        return 1

    any_gap = False
    for fu in fus_for_target:
        fu_id = fu["id"]
        print(f"FU: {fu_id}（{fu.get('name', '')}）  source_requirements={fu.get('source_requirements')}"
              + (f"  source_decisions={fu.get('source_decisions')}" if fu.get("source_decisions") else ""))
        related_tasks = [t for t in tasks if fu_id in (t.get("functional_units") or [])]
        related_tcs = [tc for tc in test_cases if tc.get("functional_unit_id") == fu_id]

        if not related_tasks:
            print("  [gap] 対応するTaskが無い（孤立FU）")
            any_gap = True
        for t in related_tasks:
            print(f"  Task: {t['id']}（status={t.get('status')}）")
            for item in t.get("checklist", []):
                verified_by = item.get("verified_by") or []
                evd = [e for e in evidences if e.get("related_checklist_id") == item["id"]]
                evd_ids = [e["evidence_id"] for e in evd]
                flag = "" if (verified_by and evd_ids) else "  [gap] Evidence未対応"
                if flag:
                    any_gap = True
                print(f"    Checklist {item['id']}: verified_by={verified_by} evidence={evd_ids}{flag}")

        if not related_tcs:
            print("  [note] 対応するTest Caseが無い（Coverage Matrix未作成、またはtest-planner未実施）")
        for tc in related_tcs:
            print(f"  Test Case: {tc['id']}（viewpoint={tc.get('viewpoint')}, applicability={tc.get('applicability')}, "
                  f"execution_result={tc.get('execution_result', 'not_run')}）")

    if any_gap:
        print("\n未対応の項目があります（上記 [gap] 参照）")
        return 1
    print("\nすべて対応が確認できました")
    return 0


def cmd_stale(args: argparse.Namespace) -> int:
    """Evidenceの対象ファイルが、subject_revision以降に変更されていないか確認する（ledger_rules.yaml evidence_lifecycle）。
    `--feature` を付けたときだけ、そのFeatureのEvidenceのvalidityをstaleへ変更する。付けなければ一覧するだけ
    （「見るだけ」のつもりの実行で、全FeatureのEvidenceを書き換えた事故が3回あった。文書の注意では止まらなかった）。
    gitが失敗したEvidenceは「変更なし」とせず、判定できないものとして書き換えずに数え、終了コードを1にする。"""
    feature_id = getattr(args, "feature", None)
    if feature_id and load_entity("feature", feature_id) is None:
        print(f"エラー: Feature {feature_id} はLedgerにありません。何も書き換えていません。", file=sys.stderr)
        return 1
    feature_of_item = {item["id"]: task.get("feature_id")
                       for task in _all_entities("task") for item in task.get("checklist") or []}
    changed_count = 0
    checked_count = 0
    unknown: list[str] = []
    for _, path in _numbered_files("evidence", "EVD"):
        evidence = load_yaml(path)
        if not evidence or evidence.get("validity") != "valid":
            continue
        if feature_id and feature_of_item.get(evidence.get("related_checklist_id")) != feature_id:
            continue
        subject_revision = evidence.get("subject_revision")
        artifact_refs = [r for r in (evidence.get("artifact_refs") or []) if r]
        if not subject_revision or not artifact_refs:
            continue
        checked_count += 1
        if str(subject_revision).strip() == "HEAD":     # 記録の時にHEADが取れなかった。HEAD..HEADは常に「変更なし」になる
            unknown.append(evidence["evidence_id"])
            print(f"{evidence['evidence_id']}: 判定できません（subject_revisionが記録されていません：HEAD）")
            continue
        diff_range = f"{subject_revision}..HEAD"
        changed_files, error = _git_path_list("diff", "--name-only", diff_range, "--", *artifact_refs)
        if changed_files is None:
            unknown.append(evidence["evidence_id"])
            print(f"{evidence['evidence_id']}: 判定できません（git diff {diff_range} が失敗: {error}）")
            continue
        if changed_files:
            reason = f"{diff_range}で対象ファイルが変更された: {', '.join(changed_files)}"
            changed_count += 1
            if feature_id:
                _mark_stale(evidence, reason)
                print(f"{evidence['evidence_id']}: stale化しました（{reason}）")
            else:
                print(f"{evidence['evidence_id']}: staleの対象です（{reason}）")

    if feature_id:
        print(f"\n確認: {checked_count}件、stale化: {changed_count}件")
    else:
        print(f"\n確認: {checked_count}件、staleの対象: {changed_count}件（書き換えていません。"
              "書き換えるときは `ledger.py stale --feature <Feature ID>` で、そのFeatureの分だけ）")
    if unknown:
        print(f"判定できません: {len(unknown)}件（{', '.join(unknown)}）。subject_revisionが記録されているか（HEADでないか）、このリポジトリにあるかを確かめてください")

    # staleにしたEvidenceの後継を作り忘れると、必須項目にvalidなEvidenceが無いまま残る。
    # 進行中のFeatureについて、ここで一覧にして見落とさないようにする。
    for feature in sorted(_all_entities("feature"), key=lambda f: f.get("feature_id", "")):
        if feature.get("status") not in ("executing", "human_review"):
            continue
        if feature_id and feature.get("feature_id") != feature_id:
            continue
        missing = _required_items_without_valid_evidence(feature["feature_id"])
        if missing:
            print(f"\n{feature['feature_id']}: validなEvidenceが無い必須Checklist項目が{len(missing)}件あります"
                  "（引き継ぎ・再検証が必要）：")
            print(f"  {_describe_missing_evidence(missing)}")
    return 1 if unknown else 0


def cmd_carry_over(args: argparse.Namespace) -> int:
    """stale化したEvidenceを、現在のHEADに対する新しいEvidenceとして引き継ぐ（coding-authoring「stale化への対応」手順3）。
    手順1（そのファイルを変更したコミットが既知の修正だけであることの確認）と手順2（HEADでのlint・型検査・テスト）は
    先に人（メインセッション）が行う。引き継ぐEvidenceは、`stale`の出力に出たIDを明示して渡す
    （絞り込みを手書きのスクリプトにしない。過去のFeatureの古いstaleまで複製する誤りを防ぐため）。"""
    ids: list[str] = []
    for raw in args.evidence_ids:
        for x in raw.split(","):
            x = x.strip().upper()
            if x and x not in ids:
                ids.append(x)
    if not ids:
        print("エラー: 引き継ぐEvidenceのIDを指定してください", file=sys.stderr)
        return 1
    if not (args.checked or "").strip():
        print("エラー: --checked に、そのファイルを変更したコミットが既知の修正だけであることを確かめた内容を書いてください",
              file=sys.stderr)
        return 1

    head = _current_head()
    if not head:
        print("エラー: gitのHEADを取得できません", file=sys.stderr)
        return 1

    all_evidence = _all_entities("evidence")
    valid_claims = {e.get("claim") for e in all_evidence if e.get("validity") == "valid"}
    problems: list[str] = []
    sources: dict[str, dict] = {}   # claim -> 引き継ぎ元（同じclaimは番号が最大のもの1件）
    skipped: list[str] = []
    for evd_id in ids:
        e = load_entity("evidence", evd_id)
        if e is None:
            problems.append(f"{evd_id}: Ledgerに存在しません")
            continue
        if e.get("validity") != "stale":
            problems.append(f"{evd_id}: validity={e.get('validity')}です（staleのEvidenceだけ引き継げます）")
            continue
        if "..HEAD" not in (e.get("stale_reason") or ""):
            problems.append(f"{evd_id}: stale_reasonが`ledger.py stale`による変更検知の形ではありません")
            continue
        claim = e.get("claim")
        if claim in valid_claims:
            problems.append(f"{evd_id}: 同じclaim（{claim}）のvalidなEvidenceが既にあります（引き継ぎ済み）")
            continue
        refs = [r for r in (e.get("artifact_refs") or []) if r]
        if refs:
            status = subprocess.run(
                ["git", "status", "--porcelain", "--", *refs],
                cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
            )
            if status.returncode != 0:     # 読めなければ、変更が無いとは言えない。引き継がない
                problems.append(f"{evd_id}: 対象ファイルに未コミットの変更が無いかを確かめられません"
                                f"（git status が失敗：{status.stderr.strip()[:300]}）")
                continue
            dirty = status.stdout.rstrip()      # 先頭は残す（" M <パス>" の先頭の空白を消すと、下の ln[3:] が1文字ずれる）
            if dirty:
                problems.append(f"{evd_id}: 対象ファイルに未コミットの変更があります（HEADで確かめたことにならないため、"
                                f"コミットしてから引き継いでください）: {', '.join(ln[3:] for ln in dirty.splitlines())}")
                continue
        prev = sources.get(claim)
        if prev is None or int(evd_id.split("-")[1]) > int(prev["evidence_id"].split("-")[1]):
            if prev is not None:
                skipped.append(prev["evidence_id"])
            sources[claim] = e
        else:
            skipped.append(evd_id)
    if problems:
        print("引き継げないEvidenceがあります。何も作成しません：", file=sys.stderr)
        for msg in problems:
            print(f"  - {msg}", file=sys.stderr)
        return 1

    print(f"引き継ぎ対象：{len(ids)}件を指定、新しいEvidenceは{len(sources)}件（同じclaimは1件にまとめる）。HEAD={head}")
    for old_id in skipped:
        print(f"  {old_id}: 同じclaimに、より新しいstaleのEvidenceがあるため、新規は作りません")
    next_num = _next_evidence_num()
    for claim, e in sorted(sources.items()):
        evd_id = f"EVD-{next_num:03d}"
        next_num += 1
        new = {
            "evidence_id": evd_id,
            "claim": claim,
            "subject_revision": head,
            "method": e.get("method"),
            "source": e.get("source"),
            "result": e.get("result"),
            "artifact_refs": e.get("artifact_refs") or [],
            "validity": "valid",
            "related_checklist_id": e.get("related_checklist_id", claim),
            "carried_over_from": e["evidence_id"],
            "carried_over_note": args.checked.strip(),
        }
        new = {k: v for k, v in new.items() if v is not None}
        errs = validate_against_schema(new, "evidence", f"evidence {evd_id}")
        if errs:
            print("エラー: 引き継ぎ後のEvidenceがSchemaに合いません：", file=sys.stderr)
            for er in errs:
                print(f"  - {er}", file=sys.stderr)
            return 1
        if args.dry_run:
            print(f"  （dry-run）{e['evidence_id']} → {evd_id}（{claim}）")
        else:
            save_yaml(entity_path("evidence", evd_id), new)
            print(f"  {e['evidence_id']} → {evd_id}（{claim}）")
    if args.dry_run:
        print("dry-runのため、何も作成していません。")
    else:
        print("\n`python tools/ledger.py stale` を再実行し、stale化が0件になることを確かめてください。")
    return 0


def cmd_resolve_finding(args: argparse.Namespace) -> int:
    """Review Findingを、根拠を付けてresolvedにする（修正・設計への反映・TBDへの持ち越し等で解消したとき）。
    人が確認できなかった項目を受け入れる判断（accepted）は、human-gate --accept-unverifiedで行い、ここでは扱わない。"""
    finding = load_entity("review_finding", args.finding_id.strip().upper())
    if finding is None:
        print(f"エラー: Review Finding {args.finding_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if finding.get("status") != "open":
        print(f"エラー: {finding['id']} はstatus={finding.get('status')}です（openのFindingだけ解消できます）", file=sys.stderr)
        return 1
    resolution = (args.resolution or "").strip()
    if len(resolution) < 10:
        print("エラー: --resolution に、解消の根拠（何で・どう解消したか。引き継ぎ先のID等）を書いてください", file=sys.stderr)
        return 1
    required = finding.get("severity") in _BLOCKING_SEVERITIES and not finding_has_pattern_choice(finding)
    problems = pattern_choice_problems(args, required, finding["id"], finding.get("feature_id") or "", "finding", resolution)
    if problems:
        for problem in problems:
            print(f"エラー: {problem}", file=sys.stderr)
        return 1
    finding["status"] = "resolved"
    finding["resolution"] = resolution
    if pattern_args(args)[1]:
        finding["no_pattern"] = pattern_args(args)[1]
    save_yaml(entity_path("review_finding", finding["id"]), finding)
    print(f"Review Finding {finding['id']} を解消済み（resolved）にしました")
    record_pattern_choice(args, finding["id"], finding.get("feature_id") or "", "finding", resolution)
    return 0
