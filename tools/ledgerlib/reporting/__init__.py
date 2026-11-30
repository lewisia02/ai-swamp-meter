"""集計の報告（層3）：show・report・unit-spec・checklist・handover・cost・retro と、機能一覧（import-catalog・board・start・record-elements）、
進み具合の画面に描くものを集める処理、許される次の一手の表示（next）と、待ち（wait-open・wait-resolve）のコマンドと表示、
段の出入りのイベントの書き込み（stage_events。派生の記録で、判定に読み戻さない）。描画（HTMLを組み立てる部分）は render/ に分ける。
次の一手・止める理由の判定そのものは domain/next_move.py（画面と next が同じ関数を使う）、待ちの意味は domain/waits.py。"""
