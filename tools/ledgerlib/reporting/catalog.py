"""機能一覧の取り込みと、そこからの報告・操作（import-catalog・board・start・record-elements）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ledgerlib.checks.adapters import _adapter_start_gate
from ledgerlib.domain.catalog import _board_state, _catalog_deps, _catalog_entry, _catalog_problems, _feature_progress, _feature_state_label, _load_catalog, _open_decision_waits, _pending_extends, _uncovered_elements
from ledgerlib.domain.catalog_links import approved_links_copy, catalog_link_findings, decision_wait_findings, links_problems, links_summary
from ledgerlib.domain.decisions_link import _decision_states
from ledgerlib.domain.feature import _catalog_features, _current_process_version
from ledgerlib.domain.run_marker import _RUNNING_STATE_LABELS, _running_executions
from ledgerlib.gitops import _current_head
from ledgerlib.paths import CATALOG_FILE, CATALOG_LINKS_FILE, FEATURE_LINKS_FILE, REPO_ROOT
from ledgerlib.reporting.graph import _render_graph
from ledgerlib.store import entity_path, load_entity, load_report_yaml, now_iso, reading_once, save_yaml, validate_against_schema
from ledgerlib.text import _cell


def _render_board(catalog: dict, draft: bool = False) -> str:
    st = _board_state(catalog)
    entities, deps, owners = st["entities"], st["deps"], st["owners"]
    in_scope, deferred, closed, done, startable = st["in_scope"], st["deferred"], st["closed"], st["done"], st["startable"]

    def label(fid: str) -> str:
        ent = entities.get(fid)
        text = _feature_state_label(ent)
        if ent is not None and ent.get("status") == "closed":
            missing = _uncovered_elements(fid, ent, catalog)
            if missing and "design_elements" not in ent:
                text += "　※実装した設計要素の記録なし（計画にdesign_elementsが無い）"
            elif missing:
                text += f"　※未実装の担当要素：{', '.join(missing)}"
            pending = _pending_extends(fid, ent, catalog)
            if pending and not missing:
                text += "　※後から足す作業が残っている：" + ", ".join(
                    f"{el}（土台：{'／'.join(owners.get(el, ['-']))}{'✓' if all(closed(o) for o in owners.get(el, [])) else '⚠'}）"
                    for el in pending)
        return text

    done_count = sum(done(f["feature_id"]) for f in in_scope)
    head = "（案。未承認）" if draft else f"（版{catalog.get('catalog_version', '-')}、承認：{catalog.get('approved_by', '-')}）"
    lines = [
        f"# 機能一覧{head}",
        "",
        f"生成：{now_iso()}（{_current_head() or '-'}）。状態はTask Ledgerから毎回作る。",
        "",
        f"完了 {done_count}/{len(in_scope)}　／　次の推奨：{startable[0] if startable else '（着手できる未着手のFeatureは無し）'}",
        "",
        *([] if draft else _running_section()),
        "凡例：依存の✓＝依存先が完了、⚠＝未完了。▶＝未着手で、依存先がすべて完了（着手可）。"
        "Dev Task＝実装Taskの完了数、単体テスト＝成功したUT-*の数（いずれもLedgerで機械的に確認した値）。",
        "",
        "| 順 | 機能 | 状態 | Dev Task | 単体テスト | 依存 | 実装する設計要素 | 推奨の理由 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for f in in_scope:
        fid = f["feature_id"]
        ent = entities.get(fid)
        dev, ut = _feature_progress(fid, ent)
        dep_cell = ", ".join(f"{d}{'✓' if closed(d) else '⚠'}" for d in deps[fid]) or "—"
        mark = "▶ " if fid in startable else ""
        members = st["bundled"].get(fid)
        bundled_note = f"（束ねた機能：{', '.join(members)}）" if members else ""
        lines.append(
            f"| {f['order']} | {mark}{fid} {_cell(f['title'])}{bundled_note} | {label(fid)} | {dev} | {ut} "
            f"| {dep_cell} | {', '.join(f['implements']) or '—'}{'　＋足す：' + ', '.join(f['extends']) if f.get('extends') else ''} "
            f"| {_cell(f.get('order_reason'))} |"
        )
    if catalog.get("stages"):
        lines += ["", "## 節目", "", "| 節目 | 到達点 | 確かめ方 | Feature | 完了 |", "|---|---|---|---|---|"]
        for s in catalog["stages"]:
            members_of_stage = [f["feature_id"] for f in in_scope if f.get("stage") == s["id"]]
            lines.append(f"| {s['id']} {_cell(s['name'])} | {_cell(s['goal'])} | {_cell(s['check'])} "
                         f"| {', '.join(members_of_stage) or '—'} | {sum(done(m) for m in members_of_stage)}/{len(members_of_stage)} |")
    if st["bundled"]:
        lines += ["", "## 束ねた機能", "", "自分のFeatureを持たず、宿主のFeatureの計画・承認で一緒に閉じる。", ""]
        lines += [f"- {m}：{host}に束ねた（{'完了' if done(host) else '宿主が未完了'}）"
                  for host, ms in sorted(st["bundled"].items()) for m in ms]
    if deferred:
        lines += ["", "## 今回の実装対象外（Feature）", ""]
        lines += [f"- {f['feature_id']} {f['title']}：{f.get('deferred_reason', '')}" for f in deferred]

    lines += ["", "## 設計要素ごとの担当", "",
              "詳細設計書のトレーサビリティ表の対象が、どのFeatureで実装されるか。工程の終わりには、対象外を除く全件の担当Featureが完了していること。",
              "", "| 設計要素 | 名称 | 担当Feature | 状態 | 備考 |", "|---|---|---|---|---|"]
    for el in sorted(catalog["design_elements"], key=lambda e: e["id"]):
        if el["scope"] == "deferred":
            lines.append(f"| {el['id']} | {_cell(el['title'])} | — | 対象外 | {_cell(el.get('deferred_reason'))} |")
            continue
        o = owners.get(el["id"], [])
        if len(o) != 1:
            state = "担当未定"
        elif el["id"] in _uncovered_elements(o[0], entities.get(o[0]), catalog) and (entities.get(o[0]) or {}).get("status") == "closed":
            state = ("記録なし（担当Featureは完了。計画にdesign_elementsが無い）" if "design_elements" not in entities[o[0]]
                     else "未実装（担当Featureは範囲を絞って完了）")
        else:
            state = _feature_state_label(entities.get(o[0]))
        lines.append(f"| {el['id']} | {_cell(el['title'])} | {', '.join(o) or '—'} | {state} | {_cell(el.get('note'))} |")
    remaining = [el["id"] for el in catalog["design_elements"]
                 if el["scope"] == "in_scope"
                 and not all(closed(o) and el["id"] in ((entities.get(o) or {}).get("design_elements") or [])
                             for o in owners.get(el["id"], [None]))]
    lines += ["", f"担当Featureが完了していない設計要素：{len(remaining)}件"]
    lines.append("")
    return "\n".join(lines)


def _running_section() -> list[str]:
    """status が running の実行記録（実行中・途中で止まった run）。無ければ何も出さない。"""
    try:
        running = _running_executions()
    except OSError:          # gitが無い等
        return []
    if not running:
        return []
    lines = ["## running の実行（run）", "", "| 実行記録 | Task | 開始 | 状態 |", "|---|---|---|---|"]
    for r in running:
        e = r["execution"]
        state = _RUNNING_STATE_LABELS[r["state"]].format(task=e.get("task_id"))
        lines.append(f"| {e.get('execution_id')} | {e.get('task_id')} | {e.get('started_at', '-')} | {_cell(state)} |")
    return lines + [""]


def _write_board(content: str) -> Path:
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "feature-board.md"
    out_path.write_text(content, encoding="utf-8")
    return out_path


def _write_graph(content: str) -> Path:
    out_dir = REPO_ROOT / "docs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "overview.html"
    out_path.write_text(content, encoding="utf-8")
    return out_path


def _check_links(catalog: dict, path: Path) -> tuple[list[str], dict] | None:
    """依存の線の一覧を機能一覧に写して確かめ、要約と、確かめた線の一覧を返す。直すものがあれば表示して None（取り込まない）。"""
    if not path.exists():
        print(f"エラー: 依存の線の一覧が見つかりません: {path}", file=sys.stderr)
        return None
    data, ok = load_report_yaml(path, "依存の線の一覧")
    if not ok:
        return None
    errors, warnings = links_problems(data, catalog)
    if not errors:
        more_errors, more_warnings = catalog_link_findings(catalog, data)
        errors, warnings = more_errors, warnings + more_warnings
    blocked: list[str] = []
    if not errors and any(lk["kind"] == "decision_wait" for lk in data["links"]):
        # 決定待ちの先は、管理表で状態を読む（start が同じ管理表で止める）。管理表に無い先は、取り込む前に登録させる
        errors, blocked = decision_wait_findings(catalog, data, _decision_states())
    if errors:
        print("依存の線の一覧の検査エラー：取り込みを中止します（機能一覧か、線の一覧を直す）。", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return None
    for w in warnings:
        print(f"注意: {w}")
    summary = links_summary(catalog, data)
    if blocked:
        summary += ["", f"## 着手で止まる Feature（{len(blocked)}件。待つ未決事項が決まるまで、start が止める。--reason で越えられる）", ""]
        summary += [f"- {b}" for b in blocked]
    return summary, data


def _write_summary(lines: list[str]) -> Path:
    path = REPO_ROOT / "runs" / "reports" / "feature-catalog-summary.md"   # feature-board.md と同じ置き場所
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def cmd_import_catalog(args: argparse.Namespace) -> int:
    """機能一覧（案）を検証してledger/catalog.yamlへ取り込む。--dry-runは検証と一覧の表示だけを行う（承認前に人へ示す用）。
    取り込み（承認の記録）は、人が一覧の承認を明言した場合に限って行う。"""
    path = Path(args.catalog_file)
    if not path.exists():
        print(f"エラー: 機能一覧のファイルが見つかりません: {path}", file=sys.stderr)
        return 1
    catalog, ok = load_report_yaml(path, "機能一覧のファイル")
    if not ok:
        return 1
    errors, warnings = _catalog_problems(catalog)
    if errors:
        print("機能一覧の検証エラー：取り込みを中止します。", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    for w in warnings:
        print(f"注意: {w}")
    summary = links_data = None
    if args.links:
        checked = _check_links(catalog, Path(args.links))
        if checked is None:
            return 1
        summary, links_data = checked
    elif FEATURE_LINKS_FILE.exists():
        # 線の一覧を作った案件で --links を付け忘れると、直した案が線の検査を通らずに承認される（coding-authoring catalog.md の⑨）
        rel = FEATURE_LINKS_FILE.relative_to(REPO_ROOT).as_posix()
        if not args.dry_run:
            print(f"エラー: 依存の線の一覧（{rel}）があるのに、--links がありません。取り込みを中止します。"
                  f"`--links {rel}` を付けて、線の検査を通してから取り込む"
                  "（線の一覧を使わない案件なら、そのファイルを runs/plans/ の外へ移す）", file=sys.stderr)
            return 1
        print(f"注意: 依存の線の一覧（{rel}）がありますが、--links が無いため、線の検査と要約を出していません"
              f"（`--links {rel}` を付ける。承認の取り込みでは、付けないと止まる）")
    if args.dry_run:
        with reading_once():
            print(_render_board(catalog, draft=True))
        if summary is not None:
            print("\n".join(summary))
            print(f"要約を書きました: {_write_summary(summary)}")
        print("（--dry-run：検証のみ。Ledgerには取り込んでいません）")
        return 0
    if not args.by:
        print("エラー: 取り込み（承認の記録）には --by <STK-*> が必要です", file=sys.stderr)
        return 1

    old = _load_catalog()
    if old:
        # 着手済みのFeatureの担当が変わったら、計画のやり直しが要るかを人が判断する
        old_impl = {f["feature_id"]: set(f.get("implements") or []) for f in old.get("features", [])}
        for f in catalog["features"]:
            ent = load_entity("feature", f["feature_id"])
            if ent and ent.get("status") != "draft" and set(f["implements"]) != old_impl.get(f["feature_id"], set()):
                print(f"注意: {f['feature_id']}（status={ent.get('status')}）の実装する設計要素が変わりました。"
                      "計画のやり直し（import-plan --reason-ref）が要るか確認してください")
    catalog["catalog_version"] = int((old or {}).get("catalog_version", 0)) + 1
    catalog["approved_by"] = args.by
    catalog["approved_at"] = now_iso()
    catalog["subject_revision"] = _current_head() or "HEAD"
    save_yaml(CATALOG_FILE, catalog)
    print(f"機能一覧を取り込みました（版{catalog['catalog_version']}、承認：{args.by}）: {CATALOG_FILE}")
    if links_data is not None:
        # 線の一覧は承認の対象でない（根拠）。検査を通した線の両端・種類・強さを、承認した版の記録として写す（進み具合の画面が読む）
        src = Path(args.links).resolve()
        save_yaml(CATALOG_LINKS_FILE, {"catalog_version": catalog["catalog_version"],
                                       "source": (src.relative_to(REPO_ROOT) if src.is_relative_to(REPO_ROOT) else src).as_posix(),
                                       "links": approved_links_copy(links_data)})
        print(f"依存の線の一覧の写しを残しました: {CATALOG_LINKS_FILE}")
    elif CATALOG_LINKS_FILE.exists():
        CATALOG_LINKS_FILE.unlink()   # 前の版の写しを、今の一覧の線として残さない
        print(f"前の版の依存の線の一覧の写しを消しました（今回は --links なしで取り込んだ）: {CATALOG_LINKS_FILE}")
    with reading_once():
        board, graph = _render_board(catalog), _render_graph(catalog)
    print(f"一覧を生成しました: {_write_board(board)}")
    print(f"進み具合の画面を生成しました: {_write_graph(graph)}")
    return 0


def cmd_board(args: argparse.Namespace) -> int:
    catalog = _load_catalog()
    if catalog is None:
        print("エラー: 機能一覧がありません。先に `ledger.py import-catalog` で取り込んでください", file=sys.stderr)
        return 1
    errors, warnings = _catalog_problems(catalog)
    for p in errors + warnings:
        print(f"注意: {p}", file=sys.stderr)
    with reading_once():
        content = _render_board(catalog)
        graph = _render_graph(catalog)
    print(content)
    print(f"生成しました: {_write_board(content)}")
    print(f"進み具合の画面を生成しました: {_write_graph(graph)}")
    return 0


def _wait_label(target: str, state: str | None) -> str:
    return f"{target}（{'管理表に無い' if state is None else '状態：' + (state or '空')}）"


def cmd_start(args: argparse.Namespace) -> int:
    """機能一覧から着手するFeatureを記録する（draft→ready）。依存先が未完了のまま・機能一覧の決定待ちの線（必須）の先の
    未決事項が決まる前に着手するには、理由（--reason）が要る。
    着手の判断は、人が明言した場合に限って記録する。"""
    feature_id = args.feature_id
    catalog = _load_catalog()
    if catalog is None:
        print("エラー: 機能一覧がありません。先に `ledger.py import-catalog` で取り込んでください", file=sys.stderr)
        return 1
    entry = _catalog_entry(catalog, feature_id)
    if entry is None:
        print(f"エラー: {feature_id} は機能一覧にありません。一覧に加えて承認を取り直してください（import-catalog）", file=sys.stderr)
        return 1
    if entry["scope"] == "bundled":
        print(f"エラー: {feature_id} は {entry['bundled_into']} に束ねた機能です。自分のFeatureを持たないため、"
              f"{entry['bundled_into']} に着手してください（`ledger.py start {entry['bundled_into']} --by <STK-*>`）", file=sys.stderr)
        return 1
    if entry["scope"] != "in_scope":
        print(f"エラー: {feature_id} は今回の実装対象外です（{entry.get('deferred_reason', '')}）", file=sys.stderr)
        return 1
    feature = load_entity("feature", feature_id)
    if feature is not None and feature.get("status") != "draft":
        print(f"エラー: {feature_id} は既に着手しています（status={feature.get('status')}）", file=sys.stderr)
        return 1

    level, adapter_messages = _adapter_start_gate()
    if level == "block":
        print("エラー: " + adapter_messages[0], file=sys.stderr)
        for m in adapter_messages[1:]:
            print(m, file=sys.stderr)
        print("  手順の版が上がったため、変換器が揃うまで、Featureに着手できません（ledger.py check-adapters で確かめる）", file=sys.stderr)
        return 1

    deps = _catalog_deps(catalog)[feature_id]
    unmet = [d for d in deps if (load_entity("feature", d) or {}).get("status") != "closed"]
    waits = _open_decision_waits(catalog, feature_id)
    if unmet and not args.reason:
        print(f"エラー: {feature_id} の依存先が完了していません: {', '.join(unmet)}", file=sys.stderr)
        print("  単体テストはテストデータで回せるため、先に着手することはできます。"
              "その場合は、理由を --reason で記録してください", file=sys.stderr)
    if waits and not args.reason:
        print(f"エラー: {feature_id} が待つ未決事項・決定が、まだ決まっていません（機能一覧の決定待ちの線）: "
              f"{', '.join(_wait_label(t, s) for t, s in waits)}", file=sys.stderr)
        print("  決定・実物での確かめを済ませ、未決事項・意思決定管理表の状態を Closed にしてから着手してください。"
              "決まる前に、崩れたら直す前提で着手するときは、理由を --reason で記録してください", file=sys.stderr)
    if (unmet or waits) and not args.reason:
        return 1

    feature = {
        "feature_id": feature_id,
        "title": entry["title"],
        "status": "ready",
        "plan_version": 0,
        "process_version": _current_process_version(),   # 着手の時点の手順の版。このFeatureは、この版の手順で最後まで進める
        "source_requirements": entry.get("source_requirements", []),
        "functional_units": [],
        "scope": "in_scope",
        "selection": {
            "selected_by": args.by,
            "selected_at": now_iso(),
            "catalog_version": int(catalog.get("catalog_version", 1)),
        },
    }
    for key in ("acceptance_criteria", "priority"):
        if entry.get(key):
            feature[key] = entry[key]
    if unmet:
        feature["selection"]["unmet_dependencies"] = unmet
    if waits:
        feature["selection"]["unmet_decisions"] = [t for t, _ in waits]
    if unmet or waits:
        feature["selection"]["reason"] = args.reason
    errors = validate_against_schema(feature, "feature", f"feature {feature_id}")
    if errors:
        print("Schema検証エラー：記録を中止します。", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    save_yaml(entity_path("feature", feature_id), feature)

    entities = {f["feature_id"]: f for f in _catalog_features()}
    skipped = [f["feature_id"] for f in sorted(catalog["features"], key=lambda f: f.get("order") or 0)
               if f["scope"] == "in_scope" and f.get("order", 0) < entry["order"]
               and entities.get(f["feature_id"], {}).get("status", "draft") == "draft"]
    print(f"{feature_id} の着手を記録しました（status=ready）")
    if level == "warn":
        print("注意: " + adapter_messages[0])
        for m in adapter_messages[1:]:
            print(m)
        print("  手順の版が上がると、変換器が揃うまで着手できなくなります")
    if unmet:
        print(f"  依存先が未完了のまま着手：{', '.join(unmet)}（理由：{args.reason}）")
    if waits:
        print(f"  未決事項・決定が決まる前に着手：{', '.join(_wait_label(t, s) for t, s in waits)}（理由：{args.reason}）")
    if skipped:
        print(f"  注意: 推奨順でこれより前の未着手のFeatureがあります: {', '.join(skipped)}")
    print(f"  実装する設計要素：{', '.join(entry['implements']) or '—'}　／　利用する設計要素：{', '.join(entry['uses']) or '—'}")
    print(f"  次は段1：`python tools/ledger.py run-plan {feature_id} --role dev`（上の設計要素は依頼文に自動で入ります）")
    return 0


def cmd_record_elements(args: argparse.Namespace) -> int:
    """機能一覧を導入する前に計画・実装したFeatureについて、実装済みの設計要素を判断者・理由つきで記録する。
    状態は変えない（計画のやり直し・再承認を伴わない）。記録は、人が明言した場合に限って行う。"""
    feature_id = args.feature_id
    catalog = _load_catalog()
    if catalog is None:
        print("エラー: 機能一覧がありません。先に `ledger.py import-catalog` で取り込んでください", file=sys.stderr)
        return 1
    entry = _catalog_entry(catalog, feature_id)
    if entry is None:
        print(f"エラー: {feature_id} は機能一覧にありません", file=sys.stderr)
        return 1
    feature = load_entity("feature", feature_id)
    if feature is None or feature.get("status") in ("draft", "ready"):
        print(f"エラー: {feature_id} はまだ計画されていません。これから計画するFeatureは、"
              "計画（dev-plannerのdesign_elements）で記録してください", file=sys.stderr)
        return 1
    elements = sorted({e.strip() for e in args.elements.split(",") if e.strip()})
    foreign = sorted(set(elements) - set(entry.get("implements") or []) - set(entry.get("extends") or []))
    if foreign:
        print(f"エラー: 機能一覧で{feature_id}の担当ではない設計要素です: {', '.join(foreign)}", file=sys.stderr)
        return 1
    feature["design_elements"] = sorted(set(feature.get("design_elements") or []) | set(elements))
    feature.setdefault("element_records", []).append({
        "elements": elements,
        "recorded_by": args.by,
        "recorded_at": now_iso(),
        "reason": args.reason,
    })
    save_yaml(entity_path("feature", feature_id), feature)
    missing = _uncovered_elements(feature_id, feature, catalog)
    print(f"{feature_id}: 実装済みの設計要素を記録しました: {', '.join(elements)}")
    if missing:
        print(f"  担当のうち未実装（記録なし）：{', '.join(missing)}。計画に含めて実装するまでHuman Gateで承認できません")
    return 0
