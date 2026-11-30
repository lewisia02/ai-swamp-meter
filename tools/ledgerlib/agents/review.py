"""Featureのレビュー（run-review：feature-reviewer のヘッドレス実行とレビューパックの組み立て）と、報告の取り込み（import-review）。"""
from __future__ import annotations

import argparse
import collections
import datetime
import re
import sys
from pathlib import Path

from ledgerlib.agents.common import _DIFF_EXCLUDE_PREFIX, _REVIEW_DIFF_EXCLUDES, _render_quality_findings, _render_review_test_cases, _review_base_revision, _review_component_dirs, _run_readonly_analysis
from ledgerlib.checks.adapters import _run_check
from ledgerlib.checks.environment import _environment_gate
from ledgerlib.domain.decisions_link import _awaiting_decisions, _decision_gaps, _describe_gap, _render_decision_rows
from ledgerlib.domain.evidence import _describe_missing_evidence, _required_items_without_valid_evidence
from ledgerlib.domain.feature import _is_integration, _print_rework_hint, _set_feature_status, _test_docs
from ledgerlib.domain.gates import _open_blocking_quality_findings
from ledgerlib.domain.review import (
    FEATURE_REVIEW_POINT, _bump_round, _check_review_round, _record_imported_report, _report_already_imported,
)
from ledgerlib.gitops import _git_text
from ledgerlib.paths import CONNECTION_MAP_FILE, REPO_ROOT, REVIEW_PACK_DIR
from ledgerlib.reporting.report import INTEGRATION_OPEN_ITEMS, _integration_result_sections
from ledgerlib.scope import _load_project_scope, _matches_any, load_test_runner
from ledgerlib.store import _all_entities, _next_number, entity_path, load_entity, load_report_yaml, now_iso, save_yaml, validate_against_schema
from ledgerlib.vocab import _BLOCKING_SEVERITIES


# 設計との食い違いを指摘する Finding の type（review_report の type の語彙の一部）。import-review が、設計側も読む注意を出す
_DESIGN_FINDING_TYPES = {"spec_conformance", "design_quality"}

_REVIEW_DOC_DIRS = ["docs/03_Requirements", "docs/04_Design", "docs/05_Development"]


_REVIEW_PROMPT = """{feature_id}（{title}）の完了レビューをお願いします。全Taskが完了し、Human Gateの前です。

## 入力（これだけを読む）
- レビューパック：{pack}/ （まず 00_manifest.md を読む。ledger.py が決定的に生成した入力で、差分の起点・範囲・実行結果はそこに書いてある）
- Feature・FU・Task・Test Case・Evidence・Review Finding：ledger/ の該当ファイル（ledger/features/{feature_id}.yaml、ledger/functional_units/、ledger/tasks/、ledger/test_cases/、ledger/evidence/、ledger/review_findings/）
- {spec_label}：{unit_spec}{spec_note}
- 要件定義・設計・開発ルール：docs/README.md に置き場所の定義がある。そこから辿る。
- 現物のコード：差分の対象ファイルは、必要に応じて読んでよい。

## 出力
.claude/agents/feature-reviewer.md の「出力」の形式のYAMLを、応答の最後に yaml コードブロック1つで返す。
- **確認できなかった項目（読めなかった・実行できなかった・突合できなかった範囲）は、notes ではなく type: unverified の Finding にする。** 何を・なぜ確認できなかったか、確認する手段を書く。
- 事実（何が起きているか）と suggested_fix（対策案）を分けて書く。
- 文字列値に「: 」（コロン＋空白）を含める場合は二重引用符で囲み、複数行の文字列は `>-` のブロック形式にする。
"""


def _render_review_tasks(feature_id: str) -> str:
    tasks = sorted((t for t in _all_entities("task") if t.get("feature_id") == feature_id), key=lambda t: t["id"])
    evidences = _all_entities("evidence")
    executions = _all_entities("execution")
    lines = [f"# Task・実行記録・Evidence（{feature_id}）", "",
             "Evidenceは、validなものを個別に、staleなものは件数だけ示す（staleは旧版の監査記録）。", ""]
    for t in tasks:
        lines += [f"## {t['id']}　{t.get('title', '')}", "",
                  f"- 状態：{t.get('status')}　／　component：{t.get('component', '-')}　／　test_mode：{t.get('test_mode', '-')}",
                  f"- allowed_scope：{', '.join(t.get('allowed_scope') or []) or '-'}",
                  f"- protected_paths：{', '.join(t.get('protected_paths') or []) or '-'}"]
        ex = sorted((e for e in executions if e.get("task_id") == t["id"]), key=lambda e: e.get("attempt", 0))
        for e in ex:
            lines.append(f"- 実行{e.get('attempt')}：{e.get('status')}（base {e.get('base_revision')}、{e.get('started_at')}）")
        lines += ["", "| Checklist | 必須 | verified_by | Evidence（valid） | stale |", "|---|---|---|---|---|"]
        for c in t.get("checklist") or []:
            evs = [e for e in evidences if e.get("related_checklist_id") == c["id"]]
            valid = [e for e in evs if e.get("validity") == "valid"]
            stale = [e for e in evs if e.get("validity") != "valid"]
            v = "；".join(
                f"{e['evidence_id']}（{e.get('method')}／{e.get('source', '-')}／{e.get('result')}／{e.get('subject_revision')}）"
                for e in valid
            ) or "**無し**"
            lines.append(f"| {c['id']} | {'○' if c.get('required') else '-'} | {', '.join(c.get('verified_by') or []) or '-'} | {v} | {len(stale)}件 |")
        lines.append("")
    return "\n".join(lines)


def _render_review_gate_results(skip: bool, failures: list[str] | None = None) -> str:
    """各componentのlint・型・テストを、現在のHEADでツールが実行した結果。不合格はfailuresに足す
    （開発ルールの違反は重大度によらず、Featureレビューの前に機械で止めるため）。"""
    lines = ["# 完了チェックの実行結果（ledger.pyがHEADで実行）", ""]
    if skip:
        lines += ["**未実行**（--skip-checks が指定された）。lint・型・テストの結果は確認できていない。"]
        return "\n".join(lines) + "\n"
    rc, head = _git_text("rev-parse", "--short", "HEAD")
    lines += [f"実行時点のHEAD：{head.strip()}", ""]
    runner = load_test_runner()
    for name, comp in (runner.get("components") or {}).items():
        cwd = REPO_ROOT / comp.get("cwd", ".")
        lines += [f"## component: {name}（{comp.get('cwd', '.')}）", ""]
        if not cwd.is_dir():
            lines += [f"実行ディレクトリが存在しない：{cwd}", ""]
            continue
        for check in ("lint", "type_check", "unit_test"):
            if check not in (comp.get("commands") or {}):
                continue
            passed, desc, statuses = _run_check(cwd, comp, check)
            result = "合格" if passed else ("実行できなかった" if passed is None else "**不合格**")
            lines.append(f"- {check}：{result}　{desc.splitlines()[0]}")
            if passed is False and failures is not None:
                failures.append(f"{name}の{check}：{desc.splitlines()[0]}")
            if statuses:
                counts = collections.Counter(statuses.values())
                lines.append("  - テストごとの結果：" + "、".join(f"{k} {v}件" for k, v in sorted(counts.items())))
            if passed is not True and len(desc.splitlines()) > 1:
                lines.append(f"  - {desc.splitlines()[-1].strip()}")
        lines.append("")
    return "\n".join(lines)


def _render_review_integrity(feature_id: str) -> str:
    """機械で判定できる整合の検査結果。レビュアーの判断に先立つ事実として渡す。"""
    lines = ["# 整合の検査結果（ledger.pyが機械的に判定）", ""]
    missing = _required_items_without_valid_evidence(feature_id)
    if missing:
        lines.append(f"- validなEvidenceが無い必須Checklist項目：**{len(missing)}件** — {_describe_missing_evidence(missing)}")
    else:
        lines.append("- validなEvidenceが無い必須Checklist項目：0件")
    lines += ["", "## Featureに関係する決定と、計画への対応", ""] + _render_decision_rows(feature_id)
    return "\n".join(lines) + "\n"


# コードの差分の分け方（種類 → パックのファイル名・呼び名・読み方）。製品コードとテストは、project_scope.yaml の
# product_code_paths・test_code_paths で分ける（テストが差分の大半を占め、1つのパッチでは製品コードまで読み切れないため）。
_REVIEW_DIFF_KINDS = {
    "product": ("diff-product.patch", "製品コード",
                "は全部読む。** 大きければ、{index} の「始まる行」を Read の offset に使い、ファイルごとに分けて読む。"),
    "tests": ("diff-tests.patch", "テスト",
              "は、必要な所（テストを実装に合わせて直していないか、など）だけを読む。** テストコードが Test Case の確認内容・"
              "期待結果どおりかは、実装後の品質チェックが見た（quality-findings.md）。品質チェックが見た範囲を読んでいないことは、"
              "unverified にしない。"),
    "other": ("diff-other.patch", "そのほか（設定・スクリプトなど）",
              "も読む。** 設定のほか、製品コードの場所（product_code_paths）の指定に漏れたコードが入ることがある。"
              "コードがあれば、製品コードと同じに扱い、指定の漏れを指摘にする。"),
}
_REVIEW_DIFF_INDEX = "diff-index.md"
_REVIEW_INTEGRATION = "integration.md"
_DIFF_FILE_HEADER = re.compile(r"^diff --git a/(.+?) b/(.+)$")


def _split_review_diff(diff_text: str, product_patterns: list[str], test_patterns: list[str]) -> dict[str, list[tuple[str, str]]]:
    """git diff の出力を、ファイルごとに製品コード・テスト・そのほかへ分ける（種類 → [(パス, そのファイルの差分)]）。
    テストの場所を先に見る（2つは重ならない前提。重なればテストとして扱う）。"""
    parts: dict[str, list[tuple[str, str]]] = {kind: [] for kind in _REVIEW_DIFF_KINDS}
    for chunk in re.split(r"(?m)^(?=diff --git )", diff_text):
        if not chunk.strip():
            continue
        first = chunk.split("\n", 1)[0]
        header = _DIFF_FILE_HEADER.match(first.rstrip("\r"))
        path = header.group(2) if header else first
        if _matches_any(path, test_patterns):
            kind = "tests"
        elif _matches_any(path, product_patterns):
            kind = "product"
        else:
            kind = "other"
        parts[kind].append((path, chunk))
    return parts


def _render_review_diff_index(parts: dict[str, list[tuple[str, str]]]) -> str:
    """差分の目次：ファイルごとに、どのパッチの何行目から始まるかと、行数・増えた行・減った行。"""
    lines = ["# 差分の目次（ledger.pyが生成）", "",
             "ファイルごとに、どのパッチの何行目から始まるか。Read の offset に「始まる行」、limit に「行数」を指定すれば、"
             "そのファイルの差分だけを読める。", ""]
    for kind, (file_name, label, _how) in _REVIEW_DIFF_KINDS.items():
        rows = parts[kind]
        total = sum(chunk.count("\n") for _, chunk in rows)
        lines += [f"## {label}：{file_name}（{len(rows)}ファイル・{total}行）", ""]
        if not rows:
            lines += ["（無し）", ""]
            continue
        lines += ["| ファイル | 始まる行 | 行数 | 増えた行 | 減った行 |", "|---|---|---|---|---|"]
        start = 1
        for path, chunk in rows:
            body = chunk.split("\n")
            added = sum(1 for line in body if line.startswith("+") and not line.startswith("+++"))
            removed = sum(1 for line in body if line.startswith("-") and not line.startswith("---"))
            lines.append(f"| {path} | {start} | {chunk.count(chr(10))} | {added} | {removed} |")
            start += chunk.count("\n")
        lines.append("")
    return "\n".join(lines)


def _render_review_integration(feature_id: str) -> str:
    """結合テスト計画のレビューの入力：ledger.py report の「結合テスト結果」と同じ中身（レビュアーは ledger.py を実行できない）。"""
    lines = [f"# 結合テスト結果と締めの前提（{feature_id}。ledger.py report の「結合テスト結果」と同じ中身）", "",
             f"- 連携の地図：{CONNECTION_MAP_FILE.relative_to(REPO_ROOT).as_posix()}（除外した組と、その理由はここ）",
             f"- テストが無いつなぎ目・取り込んでいない、Featureから引き継いだ観点は、機械で数えて「{INTEGRATION_OPEN_ITEMS}」に出る"
             "（無ければ「（無し）」）。連携の網羅は、この結果を引用して確かめる", ""]
    return "\n".join(lines + _integration_result_sections(feature_id)) + "\n"


def _build_review_pack(feature_id: str, feature: dict, base: str, base_how: str, skip_checks: bool,
                       gate_failures: list[str] | None = None) -> Path | None:
    """レビューパックを作る。コードの差分を git から取れなければ None（空の差分として渡さない）。"""
    pack = REVIEW_PACK_DIR / feature_id
    pack.mkdir(parents=True, exist_ok=True)
    # ディレクトリ自体は消さず、中のファイルだけを置き換える（Windowsでは、他のプロセスの作業ディレクトリに
    # なっているディレクトリを削除できず、作り直しが失敗するため）。前回の版が残らないよう、ファイルは先に消す。
    for old_file in pack.iterdir():
        if old_file.is_file():
            old_file.unlink()
    dirs = _review_component_dirs()
    code_spec = [*dirs, *_REVIEW_DIFF_EXCLUDES]
    docs_spec = [d for d in _REVIEW_DOC_DIRS if (REPO_ROOT / d).exists()]

    rc, diff_code = _git_text("diff", f"{base}..HEAD", "--", *code_spec)
    if rc != 0:
        print(f"エラー: コードの差分を git から取れませんでした（{base}..HEAD）：{diff_code.strip()[:300]}", file=sys.stderr)
        return None
    scope = _load_project_scope() or {}
    parts = _split_review_diff(diff_code, [str(p) for p in scope.get("product_code_paths") or []],
                               [str(p) for p in scope.get("test_code_paths") or []])
    for kind, (file_name, _label, _how) in _REVIEW_DIFF_KINDS.items():
        # 改行を変えずに書く（目次の「始まる行」と、Readの行番号を一致させるため）
        (pack / file_name).write_text("".join(chunk for _, chunk in parts[kind]), encoding="utf-8", newline="")
    (pack / _REVIEW_DIFF_INDEX).write_text(_render_review_diff_index(parts), encoding="utf-8")
    integration = _is_integration(feature_id)
    if integration:
        (pack / _REVIEW_INTEGRATION).write_text(_render_review_integration(feature_id), encoding="utf-8")
    # 読めなければ止める（空の差分・履歴をレビュー役に渡すと、「文書の変更は無い」と読まれる）。コードの差分と同じ扱い
    rc, diff_docs = _git_text("diff", f"{base}..HEAD", "--", *docs_spec) if docs_spec else (0, "")
    if rc != 0:
        print(f"エラー: 文書の差分を git から取れませんでした（{base}..HEAD）", file=sys.stderr)
        return None
    (pack / "diff-docs.patch").write_text(diff_docs, encoding="utf-8")
    rc, log = _git_text("log", "--format=%h %ad %s", "--date=iso-strict", "--name-status", f"{base}..HEAD", "--", *dirs)
    if rc != 0:
        print(f"エラー: 変更の履歴を git から取れませんでした（{base}..HEAD）", file=sys.stderr)
        return None
    (pack / "git-log.txt").write_text(log, encoding="utf-8")
    (pack / "tasks.md").write_text(_render_review_tasks(feature_id), encoding="utf-8")
    (pack / "test-cases.md").write_text(_render_review_test_cases(feature_id), encoding="utf-8")
    (pack / "gate-results.md").write_text(_render_review_gate_results(skip_checks, gate_failures), encoding="utf-8")
    (pack / "integrity.md").write_text(_render_review_integrity(feature_id), encoding="utf-8")
    (pack / "quality-findings.md").write_text(_render_quality_findings(feature_id), encoding="utf-8")

    rc, head = _git_text("rev-parse", "--short", "HEAD")
    unit_spec = (feature.get("unit_spec") or {}).get("path", "（未生成）")
    manifest = [
        f"# レビューパック　{feature_id}　{feature.get('title', '')}", "",
        "ledger.py run-review が決定的に生成した。入力の選択にメインセッションの判断は入っていない。", "",
        "## 入力の決め方", "",
        f"- 差分の起点：{base}（{base_how}）",
        f"- 対象のHEAD：{head.strip()}　／　生成：{now_iso()}",
        f"- コードの差分の範囲：{', '.join(dirs)}（project_scope.yamlのtest_runnerの各componentの作業ディレクトリ）。"
        f"除外：{', '.join(x.removeprefix(_DIFF_EXCLUDE_PREFIX) for x in _REVIEW_DIFF_EXCLUDES)}",
        "- コードの差分の分け方：project_scope.yamlのproduct_code_pathsに当たるファイルを製品コード、test_code_pathsをテスト、"
        "どちらでもないものをそのほかにした（"
        + "・".join(f"{_REVIEW_DIFF_KINDS[k][1]} {len(parts[k])}ファイル" for k in _REVIEW_DIFF_KINDS) + "）",
        f"- 設計文書の差分の範囲：{', '.join(docs_spec) or '-'}",
        f"- 完了チェックの実行：{'未実行（--skip-checks）' if skip_checks else 'HEADで実行済み'}", "",
        "## ファイル", "",
        "| ファイル | 内容 |", "|---|---|",
        f"| {_REVIEW_DIFF_INDEX} | 差分の目次（ファイルごとに、どのパッチの何行目から始まるか・行数） |",
        *(f"| {file_name} | 起点からHEADまでの、{label}の差分（gitコマンドをレビュアーが使えないため、ここに用意した） |"
          for file_name, label, _how in _REVIEW_DIFF_KINDS.values()),
        "| diff-docs.patch | 同じ期間の、要件定義・設計・開発ルールの差分 |",
        "| git-log.txt | 同じ期間のコミットの一覧（日時・ファイルの変更）。テストの変更と実装の前後関係はここで確かめる |",
        "| tasks.md | Taskごとの実行記録、Checklist、Evidence |",
        "| test-cases.md | Test Caseの適用区分と失敗確認（red）の記録 |",
        "| gate-results.md | lint・型・テストをHEADで実行した結果 |",
        "| integrity.md | 機械で判定できる整合の検査結果 |",
        "| quality-findings.md | 実装後の品質チェック（Featureレビューの前）の指摘と、その扱い |",
        *([f"| {_REVIEW_INTEGRATION} | 結合テスト結果（実施結果・検出不具合・残課題・合否判定）と、連携の地図の置き場所 |"]
          if integration else []),
        "",
        f"{_test_docs(feature_id)['spec']}：{unit_spec}", "",
        "## 読み方", "",
        *(f"- **{label}の差分（{file_name}）" + how.format(index=_REVIEW_DIFF_INDEX)
          for file_name, label, how in _REVIEW_DIFF_KINDS.values()),
        *([f"- 連携の網羅・失敗の扱い・感度確認は、{_REVIEW_INTEGRATION} の機械の結果を引用して確かめる。"
            "本物にすると決めた相手をモックにしていないかは、テストのファイルを Grep して確かめる。"] if integration else []),
        "",
        "## この入力で確認できないこと", "",
        "- レビュアーは読み取り専用で、gitとテストを実行できない。上のファイルに無い事実（例：ファイルの過去の版の全文、"
        "実行していないテストの結果）は確認できない。確認できなかった項目は type: unverified の Finding にする。", "",
    ]
    (pack / "00_manifest.md").write_text("\n".join(manifest), encoding="utf-8")
    return pack


def cmd_run_review(args: argparse.Namespace) -> int:
    """feature-reviewerを、ツールが作ったレビューパックと固定の依頼文でヘッドレス実行する。
    報告はrunsに保存するだけで、取り込み（import-review）はしない（事実を確かめてから取り込むため）。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if feature.get("status") not in ("executing", "human_review"):
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。"
              "executing（レビューの登録前）またはhuman_review（追加のレビュー）に限り実行できます", file=sys.stderr)
        _print_rework_hint(feature, feature_id, error=True)
        return 1
    if not getattr(args, "pack_only", False) and not _check_review_round(feature, feature_id, FEATURE_REVIEW_POINT, args):
        return 1
    not_completed = [t["id"] for t in _all_entities("task")
                     if t.get("feature_id") == feature_id and t.get("status") not in ("completed", "cancelled")]
    if not_completed:
        print(f"エラー: 未完了のTaskがあります: {', '.join(not_completed)}", file=sys.stderr)
        return 1
    # 実装後の品質チェック（段7a）の致命的・重要が未解決なら、直してからレビューする
    open_quality = _open_blocking_quality_findings(feature_id)
    if open_quality:
        print("エラー: 実装後の品質チェックの、未解決の致命的・重要な指摘があります。直して resolve-finding で"
              f"解消してから実行してください: {', '.join(open_quality)}", file=sys.stderr)
        return 1
    # 完了チェックを再実行するため、検査の環境が動くことを先に確かめる（起動できない検査を「不合格」と表示しないため）
    if not _environment_gate("run-review"):
        return 1
    # 計画に伝わっていない決定があると、レビュアーは決定と実装の食い違いを見つけても、
    # それが計画・テストの漏れから来たことを確かめられない。先に計画を直す。
    gaps = _decision_gaps(feature_id)
    if gaps:
        print("エラー: 計画に対応が無い決定があります（[gap]）。FUのsource_decisionsとTest Caseのdecision_refsに足して"
              "計画を取り込み直し、plan-gateで承認してから実行してください（対応が要らない決定は、plan-gateでユーザーが免除する）:",
              file=sys.stderr)
        for key, d, missing in gaps:
            print(_describe_gap(key, d, missing, indent="  "), file=sys.stderr)
        return 1
    awaiting = _awaiting_decisions(feature)
    if awaiting:
        print("注意: ユーザーが確認していない決定があります。レビューはこの決定を正として行い、承認（human-gate）の際に"
              f"ユーザーが確認します: {', '.join(d['id'] for d in awaiting)}")
    rc, status = _git_text("status", "--porcelain", "--untracked-files=no")
    if rc != 0:
        print("エラー: 作業ツリーの状態を git から読めません（git status が失敗しました）。"
              "未コミットの変更が無いと確かめられないため、レビューパックを作りません", file=sys.stderr)
        return 1
    if status.strip():
        print("エラー: 作業ツリーに未コミットの変更があります。レビューパックはコミット済みの内容から作るため、"
              "先にコミットしてください。", file=sys.stderr)
        print(status, file=sys.stderr)
        return 1

    base, base_how = _review_base_revision(feature, getattr(args, "base", None))
    if base is None:
        print(f"エラー: {base_how}", file=sys.stderr)
        return 1
    gate_failures: list[str] = []
    pack = _build_review_pack(feature_id, feature, base, base_how, bool(getattr(args, "skip_checks", False)), gate_failures)
    if pack is None:
        return 1
    print(f"レビューパックを作りました: {pack}（差分の起点 {base}：{base_how}）")
    if gate_failures:
        # 開発ルールの違反（lint・型・テストの不合格）は、重大度によらず、レビューの前に直す
        print("エラー: HEADで完了チェックが不合格です。直してコミットしてから実行してください:", file=sys.stderr)
        for f in gate_failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    if getattr(args, "pack_only", False):
        return 0

    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"review-{feature_id}.yaml"
    if report_path.exists():
        backup = reports_dir / f"review-{feature_id}-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}.yaml"
        report_path.rename(backup)
        print(f"既存の報告を退避しました: {backup}")

    prompt = _REVIEW_PROMPT.format(
        feature_id=feature_id, title=feature.get("title", ""), pack=pack.relative_to(REPO_ROOT).as_posix(),
        unit_spec=(feature.get("unit_spec") or {}).get("path", "（未生成）"),
        spec_label=_test_docs(feature_id)["spec"],
        spec_note=("\n- 結合テスト計画のレビューです。.claude/agents/feature-reviewer.md の「結合テスト計画（INT-*）のとき」の観点で確かめる"
                   "（結合テストの結果・感度確認・失敗の分類・残課題は、レビューパックの integration.md にある）"
                   if _is_integration(feature_id) else ""),
    )
    # 報告は、実行の時点でSchemaで検査する（合わない報告は、取り込みの前に分かる）
    return _run_readonly_analysis(
        "feature-reviewer", feature_id, prompt, report_path, reports_dir / f"review-{feature_id}-exec.yaml",
        "overall_judgment",
        "報告は鵜呑みにせず、指摘の事実を確かめてから取り込んでください："
        f"python tools/ledger.py import-review {report_path.relative_to(REPO_ROOT).as_posix()}",
        schema_name="review_report", extra_record={"review_pack_base": base})


def cmd_import_review(args: argparse.Namespace) -> int:
    """Reviewerの報告を検証し、RVF-*（Review Finding）を登録してFeature状態を更新する。"""
    report_path = Path(args.report_file)
    if not report_path.exists():
        print(f"エラー: レビュー報告が見つかりません: {report_path}", file=sys.stderr)
        return 1

    report, ok = load_report_yaml(report_path, "レビュー報告")
    if not ok:
        return 1
    errors = validate_against_schema(report, "review_report", "review_report")
    if errors:
        print("レビュー報告のSchema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    feature_id = report["feature_id"]
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    # 追補と通常の取り込みを区別しない（通常で取り込んだ報告を、追補でもう一度取り込まない）
    if _report_already_imported(feature, report):
        return 0
    supplement = bool(getattr(args, "supplement", False))
    if supplement:
        # 追補：人の承認待ち（human_review）に見つかった追加のFindingだけを登録する。Featureの状態と総合判定は変えない
        # （確認できなかった項目をunverifiedのFindingとして残す等）。差し戻しに当たるcritical/highは追補にできない。
        if feature.get("status") != "human_review":
            print(f"エラー: --supplementは、Featureがhuman_reviewのときに限り使えます"
                  f"（{feature_id}はstatus={feature.get('status')}）", file=sys.stderr)
            return 1
        if any(f["severity"] in _BLOCKING_SEVERITIES for f in report.get("findings", [])):
            print("エラー: 追補にcritical/majorのFindingは含められません。差し戻す場合は、通常のimport-reviewで"
                  "レビューをやり直してください", file=sys.stderr)
            return 1
    elif feature.get("status") not in ("executing", "human_review"):
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。"
              "Taskの実行中（executing）、または承認待ち（human_review。追加のレビュー）に限りレビューを登録できます", file=sys.stderr)
        _print_rework_hint(feature, feature_id, error=True)
        return 1

    # --- レビュー対象のTaskがすべて完了していることを確認する（未完了のTaskはレビュー対象にしない） ---
    not_completed = []
    for task_id in report["reviewed_tasks"]:
        task = load_entity("task", task_id)
        if task is None or task.get("status") != "completed":
            not_completed.append(task_id)
    if not_completed:
        print(f"エラー: 次のTaskが完了していないため、レビューを登録できません: {', '.join(not_completed)}", file=sys.stderr)
        return 1

    # --- 必須Checklist項目にvalidなEvidenceが残っていること（stale化した分の引き継ぎ漏れ等を、承認の前に止める） ---
    missing_evidence = _required_items_without_valid_evidence(feature_id)
    if missing_evidence and report.get("overall_judgment") == "approved" and not supplement:
        print(f"エラー: validなEvidenceが無い必須Checklist項目が{len(missing_evidence)}件あります。"
              "ここで直してから、レビューを登録してください（stale化した分は引き継ぎ、"
              "Evidenceが無い分は再検証するか、技術的理由を明記して計画を直す）:", file=sys.stderr)
        print(f"  {_describe_missing_evidence(missing_evidence)}", file=sys.stderr)
        return 1

    # --- overall_judgmentがFindingのseverityと矛盾していないか機械的に確認する（自己申告を鵜呑みにしない） ---
    findings = report.get("findings", [])
    has_blocking = any(f["severity"] in _BLOCKING_SEVERITIES for f in findings)
    judgment = report["overall_judgment"]
    if has_blocking and judgment == "approved":
        if all(f["type"] == "unverified" for f in findings if f["severity"] in _BLOCKING_SEVERITIES):
            print(
                "エラー: type=unverifiedのFindingにcritical/majorが付いています。unverifiedの重さはminorまでとする規則"
                "（feature-reviewer.md）に反しています。レビュアーの出力を直して（レビューを再実行して）ください。"
                "報告を人が書き換えて取り込まないでください。",
                file=sys.stderr,
            )
            return 1
        print(
            "エラー: critical/majorのFindingがあるのにoverall_judgment=approvedです。"
            "reviewerの自己申告と実際のFindingが矛盾しています。rework_requiredに修正してください。",
            file=sys.stderr,
        )
        return 1
    if not has_blocking and judgment == "rework_required":
        print(
            "警告: critical/majorのFindingが無いのにoverall_judgment=rework_requiredです"
            "（minorのFindingを理由に差し戻す判断自体はReviewerの裁量として許容し、処理は続行します）",
        )

    next_num = _next_number("review_finding", "RVF")
    registered = []
    for f in findings:
        rvf_id = f"RVF-{next_num:03d}"
        next_num += 1
        finding = dict(f)
        finding["id"] = rvf_id
        finding["feature_id"] = feature_id
        finding["status"] = "open"
        save_yaml(entity_path("review_finding", rvf_id), finding)
        registered.append(rvf_id)
        print(f"  Review Finding {rvf_id} を登録しました（{f['type']}, {f['severity']}）")

    notes = [n for n in (report.get("notes") or []) if str(n).strip()]
    if supplement:
        last_review = feature.get("last_review") or {}
        last_review["findings"] = list(last_review.get("findings") or []) + registered
        if notes:
            last_review["notes"] = list(last_review.get("notes") or []) + notes
        feature["last_review"] = last_review
        _record_imported_report(feature, report, "import-review --supplement", registered)
        save_yaml(entity_path("feature", feature_id), feature)
        print(f"Feature {feature_id} に追補のFinding {len(registered)}件を登録しました（status={feature['status']}のまま）")
        return 0

    _set_feature_status(feature, "human_review" if judgment == "approved" else "rework")
    _bump_round(feature, FEATURE_REVIEW_POINT)
    # 追加のレビュー（human_reviewでの再レビュー）では、前回までのFindingと注記を残して足す
    previous = feature.get("last_review") or {}
    feature["last_review"] = {
        "reviewed_tasks": report["reviewed_tasks"],
        "findings": list(previous.get("findings") or []) + registered,
        "overall_judgment": judgment,
    }
    all_notes = list(previous.get("notes") or []) + notes
    if all_notes:
        feature["last_review"]["notes"] = all_notes
    if notes:
        print(f"  注記 {len(notes)}件を保存しました（提出物に出ます）。確認できなかった項目は、注記ではなく"
              "type=unverifiedのFindingにしてください（承認の際に人が受け入れるかを判断するため）")
    _record_imported_report(feature, report, "import-review", registered)
    save_yaml(entity_path("feature", feature_id), feature)
    unverified = [r for r, f in zip(registered, findings) if f["type"] == "unverified"]
    if unverified:
        print(f"  確認できなかった項目（unverified）{len(unverified)}件: {', '.join(unverified)}。"
              "human-gate --approveの際に --accept-unverified で受け入れる必要があります")
    design_findings = [r for r, f in zip(registered, findings) if f["type"] in _DESIGN_FINDING_TYPES]
    if design_findings:
        print(f"  設計との食い違いの指摘（spec_conformance・design_quality）{len(design_findings)}件: {', '.join(design_findings)}。"
              "解消・受け入れの前に、コード側だけでなく設計側も読んで確かめる：要素のIDで設計書を検索し、要素固有の節と共通の規則の"
              "記述をすべて読む。記述どうしが食い違うときは、コードの設計違反でなく、設計書の不整合として扱う")
    print(f"Feature {feature_id} の状態を更新しました（status={feature['status']}）")
    _print_rework_hint(feature, feature_id)
    return 0
