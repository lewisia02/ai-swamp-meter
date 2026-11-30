"""独立分析役のヘッドレス実行（run-test-analysis：test-decomposition-auditor、run-integration-analysis：integration-analyst）。"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.agents.common import _run_readonly_analysis
from ledgerlib.domain.feature import _test_analysis_path
from ledgerlib.paths import CONNECTION_MAP_FILE, REPO_ROOT
from ledgerlib.store import load_entity


def cmd_run_test_analysis(args: argparse.Namespace) -> int:
    """test-decomposition-auditorをヘッドレス実行する（独立分析）。
    Dev Task向けのcmd_runと異なり、単一のTask Ledgerエンティティに紐づかない
    （Featureの要件定義・AC・Use Caseだけを対象に、Dev Plannerの成果物を見ずに分析するため）。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません（先に `ledger.py run-plan {feature_id} --role dev` を実行）", file=sys.stderr)
        return 1

    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = _test_analysis_path(feature_id)
    if report_path.exists():
        report_path.unlink()

    prompt = "\n".join([
        "あなたはtest-decomposition-auditorです。independent-test-analysis SkillのStage 1（独立分析）を行ってください。",
        "",
        f"## 対象Feature: {feature_id}（{feature.get('title', '')}）",
        "要件定義書（docs/03_Requirements/）の該当行、対応するUse Case・Acceptance Criteriaを、",
        "Read/Grep/Globで自分で探して読んでください。Dev Plannerの成果物（ledger/functional_units/・ledger/tasks/）・",
        "実装コード（src/）は読まないでください（読もうとしてもHookが拒否します）。",
        "",
        "## 出力",
        "Stage 1の出力（candidate_behaviors）を、この応答の最後にYAMLのコードブロック（```yaml ... ```）として",
        "含めてください。あなたにはWriteツールが無いため、ファイルへの書き出しはできません"
        "（読み取り専用が独立性の担保であり、意図した制約です）。呼び出し元がこの応答からYAMLを取り出して保存します。",
    ])

    return _run_readonly_analysis(
        "test-decomposition-auditor", feature_id, prompt, report_path,
        reports_dir / f"test-analysis-{feature_id}-exec.yaml", "candidate_behaviors",
        f"次は `python tools/ledger.py run-plan {feature_id} --role test` で、テスト計画を作ります（Stage 2 の照合・Stage 3）。")


def cmd_run_integration_analysis(args: argparse.Namespace) -> int:
    """integration-analystをheadless実行する（結合テストの上から下への独立分析。integration-test-analysisのStage 1）。
    Featureから引き継いだ観点（IT-*）・実装コードは、Hookが読み取りを拒否する。"""
    if not CONNECTION_MAP_FILE.exists():
        print("エラー: 連携の地図がありません。先に `ledger.py import-map` で承認済みの地図を取り込んでください", file=sys.stderr)
        return 1
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / "integration-analysis.yaml"
    if report_path.exists():
        report_path.unlink()
    prompt = "\n".join([
        "あなたはintegration-analystです。integration-test-analysis SkillのStage 1（上から下への分析）を行ってください。",
        "",
        "## 入力（これだけを読む）",
        "- 要件定義の成果物（docs/README.md に置き場所の定義がある）のユースケース・業務フロー・Acceptance Criteria",
        "- 承認済みの連携の地図：ledger/connection_map.yaml",
        "- 機能一覧：ledger/catalog.yaml",
        "Featureの計画から結合テストへ送られた観点（IT-*）を持つ場所と実装コードは読まないでください（読もうとしてもHookが拒否します）。",
        "",
        "## 出力",
        "Stage 1の出力（connection_checks・scenarios・map_observations）を、この応答の最後にYAMLのコードブロック（```yaml ... ```）として",
        "含めてください。あなたにはWriteツールが無いため、呼び出し元がこの応答からYAMLを取り出して保存します。",
    ])
    return _run_readonly_analysis(
        "integration-analyst", "INT", prompt, report_path, reports_dir / "integration-analysis-exec.yaml",
        "connection_checks",
        "次は、この出力と、Featureから引き継いだ観点の一覧（ledger.py it-board）をintegration-plannerサブエージェント"
        "（Agent tool）へ渡し、Stage 2・3（照合と計画）を行ってください（integration-test-authoring）。")
