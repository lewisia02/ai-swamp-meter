/* =========================================================================
   成果物の候補（標準）— プロジェクト定義書フォーム（project-definition-form.html）の 1.10・1.11 が読む
   -------------------------------------------------------------------------
   仕組みの標準の候補。install.py --update で入れ直すと置き換わるので、案件・会社で足す・外す候補は、
   ワークスペース直下の 成果物の候補.js に書く（書き方は同書の冒頭）。

   項目：
     id        DOC-F<工程番号>-<3桁>。標準は 001〜099（101〜199 は会社・案件のファイル、201〜 はフォームの「その他の成果物」）
     phase     工程（フォームの PHASES の1つ目の値）
     kind      '標準'（工程を選べば既定で作る）か '条件付き'（targets の開発対象のどれかを選んだときだけ作れる）
     name      文書の名前（ファイル名になる。正本パスは <工程のフォルダ>[/<subdir>]/<name>.md）
     targets   条件付きの条件（1.3 の開発対象の値）。標準は書かない
     role      主な内容
     subdir    工程のフォルダの下の置き場所（標準の候補だけ）
     ledger    Task Ledger（ledger/）が正本で、ledger.py が作る文書（標準の候補だけ）。ファイル名・ID は
               tools/ledgerlib/domain/feature.py の _test_docs が同じものを持つ（変えるときは両方を直す。
               ID は tools/tests/test_definition_form_contract.py、正本パスは test_definition_form_output.py が突き合わせる）
     perFeature Feature ごとの別ファイル（<name>_<FUNC>.md）。ledger の文書だけ
   ========================================================================= */
window.DOC_CATALOG = [
  { id: 'DOC-F1-001', phase: 'req', kind: '標準', name: '要件定義書', role: '要件定義全体のサマリー、業務概要、スコープ、主要決定事項、関連文書への入口' },
  { id: 'DOC-F1-002', phase: 'req', kind: '標準', name: '業務・ユースケース定義', role: '業務フロー、業務用語、業務ルール、アクター、ユースケース' },
  { id: 'DOC-F1-003', phase: 'req', kind: '標準', name: 'システム機能一覧', role: 'サブシステム、機能、種別、対応ユースケース、優先度' },
  { id: 'DOC-F1-004', phase: 'req', kind: '条件付き', name: '画面・外部I_F一覧', targets: ['web', 'api', 'batch', 'worker', 'etl', 'ext', 'mobile', 'cli', 'lib', 'aiml'], role: '画面、API、Batch、ファイル、外部連携、CLI、Library、AI/MLの呼び出し口等の一覧と対応機能' },
  { id: 'DOC-F1-005', phase: 'req', kind: '標準', name: '非機能・セキュリティ要件', role: '性能、可用性、運用、保守性、認証、認可、データ保護等' },

  { id: 'DOC-F2-001', phase: 'bd', kind: '標準', name: '基本設計書', role: 'システム構成、アーキテクチャ、共通方式、主要設計方針' },
  { id: 'DOC-F2-002', phase: 'bd', kind: '条件付き', name: '画面設計', targets: ['web', 'mobile'], role: '画面構成、表示項目、操作、遷移、共通UI仕様' },
  { id: 'DOC-F2-003', phase: 'bd', kind: '条件付き', name: 'API・外部連携設計', targets: ['api', 'ext'], role: 'API、外部I/F、入出力、認証、連携方式' },
  { id: 'DOC-F2-004', phase: 'bd', kind: '条件付き', name: 'Batch・データ処理設計', targets: ['batch', 'worker', 'etl'], role: 'Batch、Worker、ETL等の処理概要、起動条件、入出力' },
  { id: 'DOC-F2-005', phase: 'bd', kind: '条件付き', name: 'データ設計', targets: ['db', 'etl', 'ext', 'worker'], role: '論理データモデル、テーブル、主要項目、データ保持方針（該当する場合はファイル・メッセージ形式（FMT-*）も含む）' },
  { id: 'DOC-F2-006', phase: 'bd', kind: '条件付き', name: 'インフラ・非機能設計', targets: ['infra'], role: '実行基盤、ネットワーク、監視、ログ、バックアップ、非機能への対応' },
  { id: 'DOC-F2-007', phase: 'bd', kind: '条件付き', name: 'AI・ML設計', targets: ['aiml'], role: 'モデル、入出力、評価方法、ガードレール、フォールバック、監視' },

  { id: 'DOC-F3-001', phase: 'dd', kind: '標準', name: '詳細設計書', role: 'モジュール構成、責務、共通実装方針、詳細設計全体の入口' },
  { id: 'DOC-F3-002', phase: 'dd', kind: '条件付き', name: '処理詳細設計', targets: ['web', 'api', 'batch', 'worker', 'etl', 'aiml', 'cli', 'lib', 'mobile'], role: '主要処理のロジック、シーケンス、入力チェック、例外処理' },
  { id: 'DOC-F3-003', phase: 'dd', kind: '条件付き', name: 'DB詳細設計', targets: ['db'], role: 'カラム、型、制約、Index、SQL、マイグレーション方針' },

  { id: 'DOC-F4-001', phase: 'code', kind: '標準', name: '開発ルール', subdir: '01_Standards', role: 'コーディング規約、ディレクトリ構成、Git運用、レビュー、AI利用ルール、完了条件' },
  { id: 'DOC-F4-002', phase: 'code', kind: '標準', name: '環境構築・実行手順', subdir: '02_Setup', role: '開発環境、依存関係、設定、ビルド、起動、マイグレーション手順' },

  { id: 'DOC-F5-001', phase: 'ut', kind: '標準', name: '単体テスト仕様書', ledger: true, perFeature: true, role: '方針、対象、観点、テストケース、テストデータ、関連設計' },
  { id: 'DOC-F5-002', phase: 'ut', kind: '標準', name: '単体テスト結果', ledger: true, perFeature: true, role: '実施結果、カバレッジ、検出不具合、残課題、合否判定' },

  { id: 'DOC-F6-001', phase: 'it', kind: '標準', name: '結合テスト仕様書', ledger: true, role: '方針、対象（連携の地図）、環境、ケース、期待結果（業務シナリオは総合テストを実施しない場合のみ）' },
  { id: 'DOC-F6-002', phase: 'it', kind: '標準', name: '結合テスト結果', ledger: true, role: '実施結果、検出不具合、残課題、合否判定' },

  { id: 'DOC-F7-001', phase: 'st', kind: '標準', name: '総合テスト仕様書', role: 'E2E・業務シナリオ、機能・非機能の確認、要件適合確認' },
  { id: 'DOC-F7-002', phase: 'st', kind: '標準', name: '総合テスト結果', role: '実施結果、要件適合状況、検出不具合、残課題、最終判定' },

  { id: 'DOC-F8-001', phase: 'rel', kind: '標準', name: 'リリース計画・手順', role: '移行、デプロイ、確認、切戻し、体制、タイムライン' },
  { id: 'DOC-F9-001', phase: 'ops', kind: '標準', name: '運用設計・手順', role: '監視、障害対応、バックアップ、定常作業、問い合わせ対応' },
];
