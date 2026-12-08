"""連携の地図の取り込み（import-map）。地図の読み方・検査は domain/connection_map にある。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.catalog_links import links_problems, map_candidates
from ledgerlib.domain.connection_map import _load_map, _map_gaps, _map_problems
from ledgerlib.gitops import _current_head
from ledgerlib.paths import CONNECTION_MAP_FILE, FEATURE_LINKS_FILE
from ledgerlib.store import _all_entities, load_report_yaml, now_iso, save_yaml


def _show_changes(old: dict | None, links: list[dict]) -> list[dict]:
    """取り込んである地図との差（消える・足す・変わる組）を示し、消える組を返す。地図は全体で差し替わるため、
    渡し忘れた組は消える。人が承認の前に、件数でなく、どの組が変わるかを見られるようにする。"""
    if old is None:
        return []
    before = {link["id"]: link for link in old.get("links", [])}
    after = {link["id"]: link for link in links}
    removed = [before[i] for i in before if i not in after]
    added = [after[i] for i in after if i not in before]
    changed = [after[i] for i in after if i in before and after[i] != before[i]]
    if not (removed or added or changed):
        print(f"取り込んである地図（版{old.get('map_version', '-')}）との差：無し")
        return []
    print(f"取り込んである地図（版{old.get('map_version', '-')}）との差：")
    for label, group in (("消える", removed), ("足す", added), ("変わる", changed)):
        for link in group:
            print(f"  {label}：{link['id']}（{link.get('description', '')}）")
    return removed


def _removal_problems(removed: list[dict], remove_arg: str | None) -> bool:
    """消える組が、--remove に明示した組と過不足なく一致しなければ、理由を出して True（取り込まない）。
    一致すれば、消える組を指したまま残る結合テストを示す（止めない。計画の直しと地図の直しの順を縛らないため）。"""
    requested = {x.strip() for x in (remove_arg or "").split(",") if x.strip()}
    removing = {link["id"] for link in removed}
    unlisted, not_removed = sorted(removing - requested), sorted(requested - removing)
    if unlisted or not_removed:
        print("エラー: 消える組と、--remove に挙げた組が一致しません。地図は全体で差し替わるため、渡し忘れた組も消えます。"
              "取り込みを中止します。", file=sys.stderr)
        if unlisted:
            print(f"  消えるが --remove に無い：{', '.join(unlisted)}（残すなら、地図の案にこの組も入れる。"
                  f"消すなら --remove {','.join(sorted(removing))}）", file=sys.stderr)
        if not_removed:
            print(f"  --remove にあるが、消えない（地図の案に残っている・元から無い）：{', '.join(not_removed)}", file=sys.stderr)
        return True
    if removing:
        refs = [(tc["id"], sorted(removing & set(tc.get("connection_refs") or [])))
                for tc in _all_entities("test_case") if removing & set(tc.get("connection_refs") or [])]
        for tc_id, ids in sorted(refs):
            print(f"注意: {tc_id} が、消える組 {', '.join(ids)} を connection_refs で指したまま残ります。結合テスト計画も直してください")
    return False


def _show_missing_candidates(links: list[dict]) -> None:
    """依存の線の一覧（機能一覧の根拠）が結合テストの候補にした線のうち、地図の案に無いものを示す（止めない。
    除外するなら、組を作って exclusion に理由を書く）。線の一覧か機能一覧が無い・読めないときは、そう言う。"""
    if not FEATURE_LINKS_FILE.exists():
        return
    catalog = _load_catalog()
    data, ok = load_report_yaml(FEATURE_LINKS_FILE, "依存の線の一覧")
    if catalog is None or not ok:
        print(f"注意: 依存の線の一覧（{FEATURE_LINKS_FILE.name}）から地図の組の候補を確かめられません"
              "（機能一覧が取り込まれていないか、線の一覧が読めない）")
        return
    errors, _ = links_problems(data, catalog)
    if errors:
        print(f"注意: 依存の線の一覧（{FEATURE_LINKS_FILE.name}）が検査に通らないため、地図の組の候補を確かめていません"
              "（`ledger.py catalog-links --map-candidates` で内容を見る）")
        return
    missing, undecided = map_candidates(catalog, data, links)
    for c in missing:
        print(f"注意: 依存の線の一覧が結合テストの候補にした線が、地図にありません：{c['kind']} {c['from'][0]} → {c['to'][0]}"
              f"（{c['description'].split('（')[0]}）。組にするか、組を作って exclusion に理由を書く")
    for u in undecided:
        print(f"注意: 地図の種類を決められない線：{u}")


def cmd_import_map(args: argparse.Namespace) -> int:
    """連携の地図（案）を検証してledger/connection_map.yamlへ取り込む。--dry-runは検証だけ（承認前に人へ示す用）。
    取り込み（承認の記録）は、人が地図の承認を明言した場合に限って行う。
    地図は全体で差し替わる。取り込んである地図との差を示し、消える組は --remove に過不足なく挙げたときだけ取り込む
    （渡し忘れた組が黙って消え、テストが無いつなぎ目の判定から外れるのを止める）。--dry-run も同じ判定で止まる。"""
    path = Path(args.map_file)
    if not path.exists():
        print(f"エラー: 連携の地図のファイルが見つかりません: {path}", file=sys.stderr)
        return 1
    cmap, ok = load_report_yaml(path, "連携の地図のファイル")
    if not ok:
        return 1
    cmap = cmap or {}
    errors = _map_problems(cmap)
    if errors:
        print("連携の地図の検証エラー：取り込みを中止します。", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    links = cmap.get("links", [])
    excluded = [link for link in links if link.get("exclusion")]
    print(f"組 {len(links)}件（うち除外 {len(excluded)}件）")
    _show_missing_candidates(links)
    old = _load_map()
    removed = _show_changes(old, links)
    if _removal_problems(removed, args.remove):
        return 1
    if args.dry_run:
        print("（--dry-run：検証のみ。Ledgerには取り込んでいません）")
        return 0
    if not args.by:
        print("エラー: 取り込み（承認の記録）には --by <STK-*> が必要です", file=sys.stderr)
        return 1
    cmap["map_version"] = int((old or {}).get("map_version", 0)) + 1
    cmap["approved_by"] = args.by
    cmap["approved_at"] = now_iso()
    cmap["subject_revision"] = _current_head() or "HEAD"
    save_yaml(CONNECTION_MAP_FILE, cmap)
    print(f"連携の地図を取り込みました（版{cmap['map_version']}、承認：{args.by}）: {CONNECTION_MAP_FILE}")
    gaps = _map_gaps()
    if gaps:
        print(f"テストが無いつなぎ目：{len(gaps)}件（`ledger.py it-board` で一覧）")
    return 0
