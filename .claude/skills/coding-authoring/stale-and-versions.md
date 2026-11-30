# coding-authoring：stale化への対応と、手順の版・既存のコード

#### stale化への対応（段7）

**`ledger.py stale`はTaskごとに都度実行・対応するのではなく、段7（Human Gateの直前）で1回まとめて行う。** `stale`は、`--feature <FUNC-ID>`を付けたときだけ、そのFeatureのEvidenceを書き換える（付けなければ、全Featureの対象を一覧するだけで書き換えない。閉じたFeatureの対象も出るので、0件にはならない）。gitで判定できないEvidenceがあると「判定できません」と出して終了コード1になる（書き換えない。`subject_revision`がこのリポジトリにあるかを確かめる）。 メインセッションがprotected_pathsのファイルを直接修正する場面（code-reviewの指摘対応、test-implementation Skillのdesign_gap是正等）では、変更範囲検査（コミット済み履歴のみを見る）のNGを避けるため修正を未コミットのまま`validate`する必要があり、Evidenceの`subject_revision`はその時点のHEAD（修正未反映の古いコミット）に固定される。この後で修正をコミットすると、内容は既に検証済みでも`stale`は必ず「変更された」と検知する（1つのFeatureの中で何度も起きる）。この性質上、Taskの完了直後に`stale`を実行しても無意味な差し戻しを繰り返すだけなので、段7まで待って以下の手順でまとめて対応する。

1. stale化した各Evidenceについて、`git log <subject_revision>..HEAD -- <artifact_refs>`で、そのファイルを変更したコミットが**既知の修正（このFeatureの作業で行ったと分かっているもの）だけ**であることを確認する。見覚えのないコミットが混ざっていたら、そちらを先に調査する（本当の意味でのstale＝未把握の変更の可能性）。
2. 現在のHEADに対して、対象コンポーネントの`lint`・`type_check`・`unit_test`が通ることを再確認する。
3. **`python tools/ledger.py carry-over <EVD-ID,EVD-ID,...> --checked "<手順1で確かめた内容>"`で引き継ぐ。** IDは、`ledger.py stale --feature <FUNC-ID>`の出力に出たものを、手順1で1件ずつ確かめて明示する（対象の絞り込みを手書きのスクリプトにしない。過去のFeatureの古いstale Evidenceまで複製してしまう）。コマンドは、同じ`claim`・`method`・`source`・`result`・`artifact_refs`を引き継いだ新しいEvidence（次のEVD-*番号、`subject_revision`は現在のHEAD、`validity: valid`、引き継ぎ元と`--checked`の内容つき）を作り、旧Evidenceは`validity: stale`のまま監査記録として残す（Evidence Schemaの記述どおり）。同じclaimのstaleが複数あれば1件にまとめる。**staleでないID・同じclaimのvalidな後継が既にあるID・対象ファイルに未コミットの変更があるIDが1件でもあれば、何も作らず拒否する。** 先に`--dry-run`で、新しいEvidenceの件数が、`stale`の出力から数えた期待と合うかを確かめる。**ゲート（`verified_by: [gate]`）のEvidenceも同じく引き継ぎ、`code-review`等を実行し直さない。** 手順1で既知の修正だけと確かめた時点で、レビューした内容は変わっていないため、やり直しても新しい指摘は出ない（stale化は`subject_revision`の固定による見かけ上のもの）。手順1で既知でない変更が見つかった場合だけ、その変更部分を対象にゲートをやり直す。**`reopen-test-task`で開き直したTaskのゲートのEvidenceは、開き直した時点でstaleになり（理由が変更検知の形でないため）、`carry-over`では引き継げない。** レビューをやり直す（`task-run.md` の「完了済みのTest Taskの…開き直して直す」）。
4. `ledger.py stale --feature <FUNC-ID>`を再実行し、0件になることを確認してから段7a（実装後の品質チェック）へ進む。段7aの指摘を直して製品コード・テストを変えたときは、段8（レビュー）の前に、もう一度この手順でstaleを0件にする。

#### 手順の版が変わったとき・既存のコードがあるとき

- Featureを閉じると、そのときの手順の版（`tools/ledger_rules.yaml` の `process.current_version`）がLedgerに記録される。
- 仕組みを入れ直して版が上がったら、`python tools/ledger.py handover` の「旧い手順の版で完了したFeature」を確認し、Featureごとの扱いをユーザーに決めてもらう。
  - **受け入れる**：旧い手順のまま完了として扱う。`python tools/ledger.py legacy <FUNC> --accept --by <STK-*> --reason <理由>`。コストは無いが、新しい手順が作る記録（単体テスト仕様書・結果、失敗確認等）は無いまま残る
  - **後付けで検証する**：`python tools/ledger.py legacy <FUNC> --retrofit --by <STK-*> --reason <理由>` でFeatureを計画中に戻し、段2（独立分析）から通常どおり進める（Functional Unitは既にあるため段1は要らない。既存の実装が要件どおりかを独立に確かめるため、段2は省かない）。test-plannerは、既存の実装に対するTest Taskを `test_mode: retrofit` で作る（対になるDev Taskは作らない）。`validate`は、実装前の失敗確認の代わりに、既存の実装に対して通ることを確認し、Test Caseに「後付け」と記録する。仕様書・チェックリスト・提出物には「後付け（失敗確認なし）」と表示される
  - 判断の材料として、2つの違いをユーザーに示す：後付けは記録がそろう代わりに、テストが実装に合わせて書かれ実装の誤りを固定するおそれがある（確認内容・期待結果を実装ではなく要件・設計から書き、人が承認することで一部を補う）
- **既存のコードの上に新しい機能を足す場合**は、既存部分は後付け（`retrofit`）、新しい部分はテスト先行（`test_first`）のTest Taskにする。1つのFeatureに両方が混ざってよい。
- 判断は、ユーザーが明言した場合に限り記録する（AIの判断で`legacy`を実行しない）。
