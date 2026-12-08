"""catalog-links：機能一覧を作る根拠の、依存の線の一覧を扱うコマンド（runs/plans/ にだけ書く。台帳は書かない）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.catalog_links import (
    DEPENDENCY_COLUMNS, apply_check, check_items, draft_links, links_problems, map_candidates, render_check_pack,
)
from ledgerlib.domain.connection_map import _load_map
from ledgerlib.paths import FEATURE_LINKS_FILE, PLANS_DIR, REPO_ROOT
from ledgerlib.store import load_report_yaml, save_yaml, validate_against_schema

DOCS_DIR = REPO_ROOT / "docs"
DRAFT_FILE = PLANS_DIR / "feature-links.draft.yaml"
CATALOG_DRAFT_FILE = PLANS_DIR / "feature-catalog.yaml"   # 機能一覧の案の置き場所（coding-authoring catalog.md）
MAP_CANDIDATES_FILE = PLANS_DIR / "connection-map-candidates.yaml"
UNREAD_SHOWN = 10


LINKS_FILE = FEATURE_LINKS_FILE
CHECK_DIR = PLANS_DIR / "feature-links-check"   # investigator に読ませる依頼（線の一覧そのものは Hook で読ませない）


def _find_catalog(path: Path | None) -> tuple[dict | None, str]:
    """機能一覧と、その出どころ。指定 → 機能一覧の案 → 取り込んだ機能一覧 の順に探す。読めなければ止める。"""
    if path is not None or CATALOG_DRAFT_FILE.exists():
        target = path or CATALOG_DRAFT_FILE
        data, ok = load_report_yaml(target, "機能一覧")
        if not ok:
            raise SystemExit(1)
        return data, str(target)
    catalog = _load_catalog()
    return (catalog, "ledger/catalog.yaml") if catalog is not None else (None, "")


def _load_links(path: Path) -> dict | None:
    if not path.exists():
        print(f"エラー: 依存の線の一覧が見つかりません: {path}", file=sys.stderr)
        return None
    data, ok = load_report_yaml(path, "依存の線の一覧")
    return data if ok else None


def cmd_catalog_links(args: argparse.Namespace) -> int:
    if args.check_pack:
        return _check_pack(args)
    if args.apply_check:
        return _apply_check(args)
    if args.map_candidates:
        return _map_candidates(args)
    return _draft(args)


def _map_candidates(args: argparse.Namespace) -> int:
    """連携の地図（integration-test-authoring の A1）の組の候補を書く。機能一覧は、取り込んだもの（ledger/catalog.yaml）を先に使う
    （地図を作るのは機能一覧の承認の後）。既にある組は、--map の地図の案、無ければ取り込んだ地図から除く。"""
    if args.catalog:
        catalog, origin = _find_catalog(Path(args.catalog))
    else:
        catalog, origin = _load_catalog(), "ledger/catalog.yaml"
        if catalog is None:
            catalog, origin = _find_catalog(None)
    if catalog is None:
        print("エラー: 機能一覧（ledger/catalog.yaml か runs/plans/feature-catalog.yaml）がありません", file=sys.stderr)
        return 1
    data = _load_links(Path(args.links) if args.links else LINKS_FILE)
    if data is None:
        return 1
    errors, _ = links_problems(data, catalog)
    if errors:
        print(f"エラー: 線の一覧が検査に通りません（機能一覧：{origin}）。先に直す:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    if args.map:
        cmap, ok = load_report_yaml(Path(args.map), "連携の地図の案")
        if not ok:
            return 1
        map_origin = args.map
    else:
        cmap, map_origin = _load_map(), "ledger/connection_map.yaml"
    cmap_links = (cmap or {}).get("links") or []
    candidates, undecided = map_candidates(catalog, data, cmap_links)
    out = Path(args.out) if args.out else MAP_CANDIDATES_FILE
    body = {"links": candidates}
    problems = validate_against_schema(body, "connection_map", "links")
    if problems:   # 候補の作り方の不具合。壊れた候補を書かない
        print("エラー: 作った候補が連携の地図の形に通りません（catalog-links の不具合）:", file=sys.stderr)
        for e in problems:
            print(f"  - {e}", file=sys.stderr)
        return 1
    save_yaml(out, body)
    print(f"連携の地図の組の候補を書きました: {out}（{len(candidates)}件。機能一覧：{origin}、"
          f"既にある組：{map_origin if cmap is not None else '無し'}）")
    if undecided:
        print(f"地図の種類を決められない線（{len(undecided)}件。線の一覧に map_kind を書いてから、流し直す）:")
        for u in undecided:
            print(f"  - {u}")
    print("次は、候補を地図の案に写し、description を「何を確かめるつなぎ目か」に書き直す。確かめない組は exclusion に"
          "理由を書く（integration-test-authoring の A1）")
    return 0


def _checked_inputs(args: argparse.Namespace) -> tuple[dict, dict] | None:
    """依頼・答えの当て込みの前提：機能一覧と線の一覧があり、線の一覧が検査に通ること。"""
    catalog, origin = _find_catalog(Path(args.catalog) if args.catalog else None)
    if catalog is None:
        print("エラー: 機能一覧（runs/plans/feature-catalog.yaml か ledger/catalog.yaml）がありません", file=sys.stderr)
        return None
    data = _load_links(Path(args.links) if args.links else LINKS_FILE)
    if data is None:
        return None
    errors, _ = links_problems(data, catalog)
    if errors:
        print(f"エラー: 線の一覧が検査に通りません（機能一覧：{origin}）。先に直す:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return None
    return catalog, data


def _check_pack(args: argparse.Namespace) -> int:
    inputs = _checked_inputs(args)
    if inputs is None:
        return 1
    items = check_items(inputs[1], inputs[0])
    if not items:
        print("確かめる項目がありません（自信が medium・low の境目と線が無い）")
        return 0
    CHECK_DIR.mkdir(parents=True, exist_ok=True)
    pack = CHECK_DIR / "pack.md"
    pack.write_text(render_check_pack(items) + "\n", encoding="utf-8")
    rel = pack.relative_to(REPO_ROOT).as_posix()
    print(f"確かめの依頼を書きました: {rel}（{len(items)}項目）")
    print(f"次は、investigator を起動し、依頼文には「{rel} を読み、そこに書かれた形の YAML だけを返す」とだけ書く"
          "（理由・見立てを足さない）。返った YAML を runs/plans/feature-links-check/answer.yaml に、手を加えずに保存し、"
          "`python tools/ledger.py catalog-links --apply-check runs/plans/feature-links-check/answer.yaml` を流す")
    return 0


def _read_answer(path: Path) -> dict | None:
    """investigator の答えを読む。答えは返ったまま保存する決まりで、エージェントは YAML を ```yaml の囲みに入れて返すことがあるため
    （実際に動かして確かめた）、前後の囲みの行だけを外して読む（中身には手を加えない）。"""
    if not path.exists():
        print(f"エラー: 確かめの答えが見つかりません: {path}", file=sys.stderr)
        return None
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    try:
        data = yaml.safe_load("\n".join(lines))
    except yaml.YAMLError as exc:
        print(f"エラー: 確かめの答えを YAML として読めません: {path}（{exc}）", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print(f"エラー: 確かめの答えの形が違います（answers の一覧を持つ YAML ではない）: {path}", file=sys.stderr)
        return None
    return data


def _apply_check(args: argparse.Namespace) -> int:
    inputs = _checked_inputs(args)
    if inputs is None:
        return 1
    catalog, data = inputs
    answer = _read_answer(Path(args.apply_check))
    if answer is None:
        return 1
    errors, report = apply_check(data, answer or {}, check_items(data, catalog))
    if errors:
        print("エラー: 答えを当てられません:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    links_path = Path(args.links) if args.links else LINKS_FILE
    save_yaml(links_path, data)
    print(f"確かめの結果を線の一覧に書きました: {links_path}（{len(answer['answers'])}項目）")
    for line in report or ["すべて成り立つ（自信は変えていません）"]:
        print(f"  - {line}")
    remaining, _ = links_problems(data, catalog)
    if remaining:
        print("自信を下げたため、次を足してください（足すまで import-catalog --links は通りません）:")
        for e in remaining:
            print(f"  - {e}")
    return 0


def _draft(args: argparse.Namespace) -> int:
    catalog, origin = _find_catalog(Path(args.catalog) if args.catalog else None)
    elements = {e["id"] for e in catalog.get("design_elements") or []} if catalog is not None else None
    docs = [(p, p.relative_to(REPO_ROOT).as_posix()) for p in sorted(DOCS_DIR.rglob("*.md"))] if DOCS_DIR.is_dir() else []
    draft, tables, unread = draft_links(docs, elements)
    if not tables:
        print(f"エラー: docs/ の文書に、依存を書く列（{'・'.join(DEPENDENCY_COLUMNS)}）を持つ表がありません。"
              "線を確かめていません（線が無い、という意味ではありません）。列の名前は設計工程の Skill の決まり"
              "（requirements-authoring の画面・外部I_F一覧、detailed-design-authoring の対応表）を確かめてください", file=sys.stderr)
        return 1
    errors, _ = links_problems(draft)
    if errors:   # 下書きの作り方の不具合。壊れた下書きを書かない
        print("エラー: 作った下書きが線の一覧の検査に通りません（catalog-links の不具合）:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else DRAFT_FILE
    save_yaml(out, draft)
    links = draft["links"]
    broad = sum(all(s.get("broad") for s in lk["sources"]) for lk in links)
    print(f"線の一覧の下書きを書きました: {out}（{len(links)}本。うち広い書き方だけから拾った線 {broad}本）")
    print("設計要素の絞り込み：" + (f"{origin} の design_elements にある要素だけ" if elements is not None
                                   else "機能一覧が無いため、絞っていません（「全 X」の書き方は読めません）"))
    print(f"読んだ表（{len(tables)}）：")
    for t in tables:
        print(f"  - {t}")
    if unread:
        print(f"読めなかった書き方（{len(unread)}件。線にしていません。本文で確かめて、手で足す）：")
        for u in unread[:UNREAD_SHOWN]:
            print(f"  - {u}")
        if len(unread) > UNREAD_SHOWN:
            print(f"  ほか{len(unread) - UNREAD_SHOWN}件")
    print("次は、下書きを runs/plans/feature-links.yaml に写し、本文で確かめて種類・強さ・自信を直す"
          "（coding-authoring catalog.md の②）。")
    return 0
