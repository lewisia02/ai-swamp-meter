# coding-authoring：決定の確認と計画への対応

#### 決定の確認と計画への対応（段4・段8・段10）

Featureに関係する決定（未決事項・意思決定管理表のDEC-*のうち、関連項目にFeatureの設計要素かFeature IDを含み、取り消し線で撤回されていないもの）を、`ledger.py`が機械的に抽出し、単体テスト仕様書2.1・レビューパック・提出物に一覧で載せる。メインセッションが「関係する決定」を選ばない。

- **確認待ちの決定**（承認区分が担当判断で、最終判断者の承認が「要（…事後にユーザーへ報告）」のもの）があると、`plan-gate`・`human-gate`の`--approve`は通らない。**本文をユーザーに示し、確認すると明言された決定だけを `--confirm-decision DEC-XXX,DEC-YYY` で指定する。** 指定した決定は、管理表の承認列が「承認済み（日付・`--by`。事後確認：…）」に書き換わる。直す必要があると言われたら、管理表の決定と設計書を直してから計画を直す。
- **計画に対応が無い決定（`[gap]`）**：Featureの着手以降に決まった決定は、それを実装するFunctional Unitの`source_decisions`と、それを確かめるTest Caseの`decision_refs`の**両方**から参照されていなければならない（`not_applicable`のTest Caseが`applicability_reason`に書いたDEC-*も参照に数える）。無ければ`plan-gate`・`run-review`・`human-gate`が止まる。着手より前の決定は、計画の入力の設計書に反映済みとして検査しない。
  - **本文が(1)(2)…の項目に分かれた決定は、項目ごとに`DEC-XXX(1)`・`DEC-XXX(2)`の形で参照する。** 項目を付けない`DEC-XXX`は、項目に分かれた決定の対応に数えない（一部の項目だけが計画に伝わり、残りが落ちることを防ぐため）。どの単位が求められているかは、単体テスト仕様書2.1の行（項目ごとに1行）で確かめる。
  - 直し方は、dev-planner・test-plannerに`[gap]`の決定（本文）を渡して計画を直させ、`import-plan`する。**対応が要らない決定（項目）に限り**、ユーザーが明言した場合に `--exempt-decision DEC-XXX(n) --exempt-reason <理由>` で免除する（決定のIDだけを書くと、すべての項目を免除する）。免除はFeatureに記録され、以降の検査の対象から外れる。**他のFeatureの決定をまとめて免除するときは、理由を決定ごとに、そのFeatureの担当要素（API・画面・保護テスト）と突き合わせて書き分ける**（`plan-gate`は、理由が空でないことしか見ない）。
- **決定を管理表に登録・承認したら（`decisions.py approve` の後、または管理表に決定を書いた後）、まず既存の文書への反映を行う。** 手元で1か所ずつ書き換えない。
  1. `python tools/ledger.py propagate-run DEC-XXX [--steps <反映の進め方のファイル>] [--also <ID>]`：直す文書の洗い出し（`propagate-pack`）→書き手（`decision-propagator`。読み取り専用）→文書に当てられるかの検査、までを行い、修正案を `runs/propagation/DEC-XXX/answer.yaml` に置く（文書も台帳も書かない）。`--steps` には、ユーザーが承認した「どの文書をどう直すか」を書く。決定が既存の記述の言い回し（「対象外」など）を変えるときは `--word` で、決定の本文に無い要素も洗い出すときは `--also` で検索語を足す。
  2. `python tools/ledger.py propagate-apply DEC-XXX --check` で確かめてから、`propagate-apply DEC-XXX` で文書に当てる。書いてよい種別の文書だけが書かれ、1つでも検査に落ちたら何も書かれない。`status` は変わらず、版が上がり、変更履歴の新しい行の承認者は `（承認待ち）` になる。
  3. 当てた差分を `stakeholder-reviewer`（開発担当の立場）に読ませ、指摘を仕分ける。**ユーザーには1ページで示す**：決定、変更した文書と版、`derivable: false` の編集（書き手が決定から導けないと言ったもの）、直さなかった文書、人への問い（決定の本文に無い設計の判断はここに返る。書き手が埋めたものとして扱わない）、レビューの指摘。承認が得られなければ、当てた変更を戻す。
  4. 承認の後に、変更履歴の `（承認待ち）` を、承認者（ユーザーが明言した者）へ Edit で書き換えてコミットする。**`status` を変えるのも承認者を書くのも人の承認の後で、AIの判断では行わない。**
  - 台帳側（Feature・Functional Unit・Test Case）は `propagate-*` では書かない。次の `gaps` と、計画の取り直し（`import-plan`）で扱う。生成される文書（単体テスト仕様書など）と過去の事実の記録（振り返り・結果）も書かれない。
  - 管理表の決定・未決事項の行を手で書くとき（`propagate-apply` を通さないとき）は、行に書く台帳の ID（`FUNC-*`・`UT-*` など）が実在するかを、書く前に `ledger.py show` で確かめる（`propagate-apply` は、修正案に新しく入れた ID が、編集前のリポジトリに無ければ拒否するが、手で書く経路にはその検査が無い）。
- **反映の後（または、文書の反映が要らないとき）、すぐに `python tools/ledger.py gaps --decision DEC-XXX` を実行する**（読み取りだけ）。その決定で計画に対応が無くなる Feature と、無い側・足す先の Functional Unit が出る。出た Feature は、上の直し方で計画を直す（`plan-gate`・`run-review`・`human-gate` が `[gap]` で止まる前に気づくため）。`--decision` を付けなければ、閉じていない全 Feature の `[gap]` が出る。
- **`import-plan` は、取り込みの前に、取り込む計画に `[gap]` があれば断る**（台帳は変えない。`gaps`・`plan-gate` と同じ判定。計画を持たない最初の取り込みは対象外）。取り込む前に見るだけなら `import-plan <計画> --check`（何も書かない）。**計画に加える要素が無い決定**は、`--acknowledge-gap DEC-XXX[,…]`（決定のID単位）で「免除の予定」と明示すれば取り込める。**明示は免除ではない**：Featureに `acknowledged_gaps` として残るだけで、`plan-gate --approve` は、ユーザーが明言して `--exempt-decision` で免除するまで止まる。`ledger.py next` の先頭にも、閉じていない Feature の `[gap]` が出る。
- `--confirm-decision`・`--exempt-decision`は`--approve`と一緒にのみ使える。
