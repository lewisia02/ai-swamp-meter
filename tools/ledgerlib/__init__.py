"""ledger.py（Task Ledgerを扱う薄いCLI）の中身を、変更の理由ごとに分けたモジュール。

入口は `tools/ledger.py`（起動の準備と `cli.main` の呼び出しだけ）。関数を足すときは、次の層と置き場所の決まりに従う。

層（数の小さい層から大きい層を import しない。同じ層では一方向の参照だけを認め、循環を禁じる。
tests/test_layering.py の LAYERS が検査する。この表と LAYERS は一致させる）：
  0   paths（パスの定数）・vocab（固定の語彙・IDの形・判定に使う集合）・text（Markdownの表のセルなど、文字列の整形）
  1   store（台帳・YAML・Schemaの読み書き、時刻）・gitops（gitの呼び出し、プロセスの生存確認・子まで含めた停止）・
      scope（project_scope.yaml、変更範囲の照合、テストの実行の設定）
  2   domain（台帳の意味。各パッケージの __init__.py を参照）
  2.5 reporting/render（集めたデータから HTML を組み立てるだけ）
  3   checks・agents・integration・reporting（各パッケージの __init__.py を参照）
  4   cli（引数の組み立てとコマンドの振り分け、実行後の自動の作り直し）

置き場所の決まり：
- サブコマンドの本体（cmd_*）は、扱う対象のパッケージに置く。cli は登録して呼ぶだけにする。
- 複数の上の層のパッケージが使う判定は、下の層（domain 以下）に置く。同じ層3のパッケージどうしで使い回すと、往復の依存になりやすい。
- git は gitops、project_scope.yaml は scope、台帳のファイルは store を通して読み書きする。
- import はモジュールの読み込みの時だけ行う（関数の中で import しない。tests/test_layering.py）。
"""
