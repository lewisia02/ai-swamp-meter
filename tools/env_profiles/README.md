# 言語プロファイル

`ledger.py init-scope` が、プロジェクト定義書.md の 1.7「### コンポーネント」の表の言語から、`project_scope.yaml` の
`test_runner.components.<名前>.commands` の雛形を作るときに使う、言語ごとの標準の検証コマンド。

- **補助であり、前提ではない。** プロファイルの無い言語でも、`commands`（と、導けない前提の `requires`）を `project_scope.yaml` に
  手で書けば、`ledger.py check-env`・`run` の前の確認・`validate` はすべて動く。確認は `project_scope.yaml` だけを読む。
- **置くのは、実測の済んだものだけ。** 案件の側にプロファイルは置かない（読み込みの経路を1つにする）。
- 1ファイル1言語。`language` は、定義書 1.7 の「言語」の列の表記（フォームの選択肢）と同じにする。大文字・小文字は区別しない。
- 持つのは `commands` と、任意の `no_tests_exit_code`（`test_collection` が「テストが0件」で返す終了コード。pytest は5。
  `check-env` の動作の段が、テストを書く前でも合格に数える）だけ。言語の版（案件の決定。定義書 1.8）・作業場所（`cwd`。開発ルールのディレクトリ構成）・
  変換器（`test_references`・`symbol_index`。`tools/adapter_conventions.md`）は持たない。

## 新しい言語を足す手順

1. 案件の `project_scope.yaml` に、その言語のコンポーネントの `commands` を手で書く（`unit_test`・`integration_test` は
   `{junit}` に JUnit XML を出させる。`tools/project_scope.template.yaml` の説明）。
2. その案件で実測する：`python tools/ledger.py check-env` が全段で合格する。最初の Feature の Test Task・Dev Task で、
   `validate` がテストの結果を読める。
3. 実測できた `commands` を、ここに `<言語>.yaml` として写す（`language` と `commands` だけ。案件固有のパス・名前を含めない）。
4. プロジェクト定義書フォーム（`tools/project-definition-form.html`）の `PROFILE_LANGUAGES` に同じ表記を足す（選択肢の `LANGUAGES` に
   無ければ、そこにも足す）。足し忘れると `tools/tests/test_definition_form_contract.py` が落ちる。
5. 言語に依存する検査の変換器は、別の手順（`tools/adapter_conventions.md`、`ledger.py adapter-test`）。新しい言語を足す
   本当の費用は、こちらにある。
