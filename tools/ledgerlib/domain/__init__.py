"""台帳の意味（層2）：Task・Featureの状態と遷移、Evidence、承認の前提、計画の取り込み、trace・stale、決定・連携の地図との対応など、
台帳の中身から判定し、台帳を更新すること。許される次の一手と止める理由の判定（next_move）もここ。それを扱うサブコマンド（init・import-plan・trace・stale・carry-over・resolve-finding）もここに置く。
上の層（checks・agents・integration・reporting）が共通に使う判定は、ここに置く。"""
