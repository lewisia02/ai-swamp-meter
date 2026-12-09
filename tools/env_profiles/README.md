# 言語プロファイル

`ledger.py init-scope` が、プロジェクト定義書.md の 1.7「### コンポーネント」の表の言語から、`project_scope.yaml` の
`test_runner.components.<名前>.commands` の雛形を作るときに使う、言語ごとの標準の検証コマンド。

- **補助であり、前提ではない。** プロファイルの無い言語でも、`commands`（と、導けない前提の `requires`）を `project_scope.yaml` に
  手で書けば、`ledger.py check-env`・`run` の前の確認・`validate` はすべて動く。確認は `project_scope.yaml` だけを読む。
- **置くのは、仕組みのリポジトリの見本の作業場所（`examples/env_profiles/<言語>/`）で実測し、実測のテスト
  （`examples/env_profiles/tests/test_profile_samples.py`）に合格したものだけ。** 案件の側にプロファイルは置かない（読み込みの経路を1つにする）。
  TypeScript は、この実測のテストができる前に案件で実測したもので、見本の作業場所を持たない（`vitest`・`eslint` の取得と設定が要るため）。
- 1ファイル1言語。`language` は、定義書 1.7 の「言語」の列の表記（フォームの選択肢）と同じにする。大文字・小文字は区別しない。
- 持つのは `commands` と、任意の `no_tests_exit_code`（`test_collection` が「テストが0件」で返す終了コード。pytest は5。
  `check-env` の動作の段が、テストを書く前でも合格に数える）だけ。言語の版（案件の決定。定義書 1.8）・作業場所（`cwd`。開発ルールのディレクトリ構成）・
  変換器（`test_references`・`symbol_index`。`tools/adapter_conventions.md`）は持たない。

## 新しい言語を足す手順

案件で使う言語にプロファイルが無いときは、案件が、仕組みのリポジトリで**先に作る**か、**案件で手で書く**かを選ぶ。
先に作るときは、案件の機能一覧の前までに、仕組みのリポジトリで次を行い、案件は `install.py --update` で入れ直す。

1. 見本の作業場所を `examples/env_profiles/<言語>/` に作る：`sample.yaml`（書く項目は `examples/env_profiles/python/sample.yaml` の説明）、
   製品コード1つ、テスト（通るものと、わざと落ちるもの。テストの名前に、実測のテストが探す Test Case の ID を入れる。ID は実測のテストの冒頭の説明）。
2. ここに `<言語>.yaml` を置き（`language` と `commands`。案件固有のパス・名前を含めない）、実測のテストに合格するまで直す：
   `python -m pytest -q -p no:cacheprovider examples/env_profiles/tests`
   - `unit_test`・`integration_test` は、`{junit}` に JUnit XML を出させる（`tools/project_scope.template.yaml` の説明）。
   - 壊れたテストのファイルが、JUnit XML でどのノード名・状態で出るかは、実測して `sample.yaml` の `broken_nodes` に書く。
     1ファイルの収集エラーで全体が止まるランナーは、止めないオプションを付ける（実測のテストが落ちる）。
   - テストを実行せずに一覧だけ出す標準のコマンドが無い言語は、`test_collection` を置かない。そのときは `check-env` の動作の段が
     何も確かめないので（実行の不備は、最初の Test Task まで出ない）、そのことをプロファイルのコメントに書く。
   - 合格させた機械の道具の版を、コミットメッセージに書く。言語の起動の道具（`sample.yaml` の `launcher`）が無い機械では、実測のテストは skip になる。
3. プロジェクト定義書フォーム（`tools/project-definition-form.html`）の `PROFILE_LANGUAGES` に同じ表記を足す（選択肢の `LANGUAGES` に
   無ければ、そこにも足す）。足し忘れると `tools/tests/test_definition_form_contract.py` が落ちる。
4. 言語に依存する検査の変換器は、別の手順（`tools/adapter_conventions.md`、`ledger.py adapter-test`）。新しい言語を足す
   本当の費用は、こちらにある。変換器は案件側に置くもので、仕組みのリポジトリが作るのは見本（`examples/code_checks/`）と正解データ。
5. 案件で使った後に、見本と違う振る舞い（案件の構成で動かない、結果の名前の形が違う、など）が分かったら、案件の `仕組みへの改善案.md` で返してもらい、
   見本の作業場所にその場面を足してから、プロファイルを直す。

**案件で手で書くとき**（一度しか使わない言語など）は、プロファイルを作らず、案件の `project_scope.yaml` に `commands` を手で書き、
`python tools/ledger.py check-env` の全段合格と、最初の Feature の Test Task・Dev Task で `validate` がテストの結果を読めることを確かめる。
ほかの案件でも使いそうなら、実測できた `commands` を改善案で返してもらい、上の手順でプロファイルにする。
