"""連携の地図（ledger/connection_map.yaml）の取り込みと、機能間のつなぎ目（seam）の網羅の検査。"""
import copy
from pathlib import Path

import yaml

from test_graph_integration_tab import it_data
from test_integration_readiness import PLAN, approve, import_plan, ledger, repo  # noqa: F401

MAP = {
    "links": [
        {"id": "LNK-001", "kind": "data_flow", "from": ["API-001"], "to": ["SCR-001"],
         "description": "API-001が書いた状態をSCR-001が読む"},
        {"id": "LNK-002", "kind": "screen_api", "from": ["SCR-001"], "to": ["API-001"],
         "description": "SCR-001がAPI-001を呼ぶ",
         "exclusion": {"reason_type": "unit_tested", "reason": "画面の単体テストで呼び出しの形を確認済み"}},
    ],
}


def import_map(root: Path, data: dict, *extra: str):
    path = root / "map.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return ledger(root, "import-map", str(path), *extra)


def plan_with_refs(refs_901, refs_902=("LNK-001",)) -> dict:
    plan = copy.deepcopy(PLAN)
    for tc in plan["test_cases"]:
        if tc["id"] == "IT-901" and refs_901 is not None:
            tc["connection_refs"] = list(refs_901)
        if tc["id"] == "IT-902" and refs_902 is not None:
            tc["connection_refs"] = list(refs_902)
    return plan


# ---- 地図の取り込みで拒否するもの（先に「反応する」ことを確かめる） ----


def _mutated(fn):
    m = copy.deepcopy(MAP)
    fn(m)
    return m


def test_map_rejects_unknown_element(repo):
    r = import_map(repo, _mutated(lambda m: m["links"][0]["from"].__setitem__(0, "API-999")), "--by", "STK-001")
    assert r.returncode == 1 and "API-999" in r.stderr


def test_map_rejects_duplicate_id(repo):
    r = import_map(repo, _mutated(lambda m: m["links"][1].__setitem__("id", "LNK-001")), "--by", "STK-001")
    assert r.returncode == 1 and "LNK-001" in r.stderr


def test_map_rejects_unknown_kind_and_reason_type(repo):
    r = import_map(repo, _mutated(lambda m: m["links"][0].__setitem__("kind", "データの流れ")), "--by", "STK-001")
    assert r.returncode == 1 and "データの流れ" in r.stderr
    r = import_map(repo, _mutated(lambda m: m["links"][1]["exclusion"].__setitem__("reason_type", "担保済み")), "--by", "STK-001")
    assert r.returncode == 1 and "担保済み" in r.stderr


def test_map_requires_by_unless_dry_run(repo):
    r = import_map(repo, MAP, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert not (repo / "ledger" / "connection_map.yaml").exists()
    assert import_map(repo, MAP).returncode == 1
    r = import_map(repo, MAP, "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    saved = yaml.safe_load((repo / "ledger" / "connection_map.yaml").read_text(encoding="utf-8"))
    assert saved["approved_by"] == "STK-001" and saved["map_version"] == 1


# ---- 依存の線の一覧（機能一覧の根拠）からの組の候補（catalog-links --map-candidates） ----
# FUNC-102 の画面 SCR-001 が、FUNC-101 の API-001 を呼ぶ線を、作り物で代える（replaceable）。結合テストで本物をつなぐ候補になる


def write_links(root: Path, **over) -> None:
    lk = {"id": "DEP-001", "from": "SCR-001", "to": "API-001", "kind": "calls", "strength": "replaceable",
          "map_kind": "screen_api", "sources": [{"type": "table", "doc": "d.md", "where": "w"}],
          "confidence": "medium", "raise_by": "本文で確かめる", **over}
    path = root / "runs" / "plans" / "feature-links.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"links": [lk]}, allow_unicode=True), encoding="utf-8")


def test_a_candidate_missing_from_the_map_is_shown_by_dry_run(repo):
    # 必ず反応する入力：線の一覧があり、地図の案に同じ種類の組が無い（MAP の screen_api の組を消す）
    write_links(repo)
    without = {"links": [MAP["links"][0]]}
    r = import_map(repo, without, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "地図にありません：screen_api SCR-001 → API-001（DEP-001" in r.stdout
    # 除外した組でも、地図にあれば示さない
    r = import_map(repo, MAP, "--dry-run")
    assert r.returncode == 0 and "地図にありません" not in r.stdout, r.stdout


def test_map_candidates_writes_a_map_that_import_map_accepts(repo):
    write_links(repo)
    r = ledger(repo, "catalog-links", "--map-candidates")
    assert r.returncode == 0, r.stderr
    out = repo / "runs" / "plans" / "connection-map-candidates.yaml"
    body = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert [(c["id"], c["kind"], c["from"], c["to"]) for c in body["links"]] == [("LNK-001", "screen_api", ["SCR-001"], ["API-001"])]
    # 案内した次の手順（候補を地図の案に写す）を流す：候補だけの地図が検査に通り、候補の不足も消える
    r = ledger(repo, "import-map", str(out), "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "地図にありません" not in r.stdout


def test_map_candidates_skips_pairs_already_in_the_map_and_names_undecided_links(repo):
    write_links(repo)
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    r = ledger(repo, "catalog-links", "--map-candidates")
    assert r.returncode == 0, r.stderr
    assert yaml.safe_load((repo / "runs" / "plans" / "connection-map-candidates.yaml").read_text(encoding="utf-8")) == {"links": []}
    lk = yaml.safe_load((repo / "runs" / "plans" / "feature-links.yaml").read_text(encoding="utf-8"))["links"][0]
    lk.pop("map_kind")
    (repo / "runs" / "plans" / "feature-links.yaml").write_text(yaml.safe_dump({"links": [lk]}, allow_unicode=True), encoding="utf-8")
    r = ledger(repo, "catalog-links", "--map-candidates")
    assert r.returncode == 0 and "地図の種類を決められない線（1件" in r.stdout and "DEP-001" in r.stdout


def test_a_broken_link_list_is_said_not_silently_skipped(repo):
    write_links(repo, confidence="high")   # 表だけで high：検査に通らない
    r = import_map(repo, MAP, "--dry-run")
    assert r.returncode == 0 and "地図の組の候補を確かめていません" in r.stdout


# ---- 地図の改訂：消える組は --remove に過不足なく挙げたときだけ（BACKLOG の IN-17） ----
# 地図は全体で差し替わるので、改訂案に変える組だけを書くと、ほかの組が黙って消え、「テストが無いつなぎ目」の判定から外れる。


def _saved_ids(root: Path) -> list[str]:
    saved = yaml.safe_load((root / "ledger" / "connection_map.yaml").read_text(encoding="utf-8"))
    return [link["id"] for link in saved["links"]]


ONLY_LNK_002 = {"links": [MAP["links"][1]]}          # LNK-001 を渡し忘れた改訂案


def test_a_revision_that_drops_a_link_is_refused_even_in_dry_run(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    for extra in (("--dry-run",), ("--by", "STK-001")):
        r = import_map(repo, ONLY_LNK_002, *extra)
        assert r.returncode == 1, r.stdout
        assert "消えるが --remove に無い：LNK-001" in r.stderr
    assert _saved_ids(repo) == ["LNK-001", "LNK-002"]


def test_listing_exactly_the_dropped_links_removes_them(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    r = import_map(repo, ONLY_LNK_002, "--remove", "LNK-001", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert "消える：LNK-001" in r.stdout
    assert _saved_ids(repo) == ["LNK-002"]


def test_remove_must_not_list_links_that_stay(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    r = import_map(repo, ONLY_LNK_002, "--remove", "LNK-001,LNK-002", "--by", "STK-001")
    assert r.returncode == 1 and "消えない" in r.stderr and "LNK-002" in r.stderr
    r = import_map(repo, MAP, "--remove", "LNK-009", "--by", "STK-001")    # 元から無い組
    assert r.returncode == 1 and "LNK-009" in r.stderr
    assert _saved_ids(repo) == ["LNK-001", "LNK-002"]


def test_the_dry_run_shows_what_changes_against_the_imported_map(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    assert "差：無し" in import_map(repo, MAP, "--dry-run").stdout
    revised = copy.deepcopy(MAP)
    revised["links"][0]["description"] = "API-001が書いた状態を、SCR-001が一覧で読む"
    revised["links"].append({"id": "LNK-003", "kind": "data_flow", "from": ["SCR-001"], "to": ["API-001"],
                             "description": "SCR-001の入力をAPI-001が保存する"})
    r = import_map(repo, revised, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "変わる：LNK-001" in r.stdout and "足す：LNK-003" in r.stdout
    assert "LNK-002" not in r.stdout.split("との差：", 1)[1]                 # 変わらない組は差に出さない


def test_tests_still_pointing_at_a_removed_link_are_shown(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    r = import_plan(repo, plan_with_refs(("LNK-001",)))
    assert r.returncode == 0, r.stderr
    r = import_map(repo, ONLY_LNK_002, "--remove", "LNK-001", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert "IT-901 が、消える組 LNK-001" in r.stdout and "IT-902 が、消える組 LNK-001" in r.stdout


# ---- 結合テスト計画との照合 ----


def test_seam_needs_connection_refs_when_map_exists(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    r = import_plan(repo, plan_with_refs(None))
    assert r.returncode == 1 and "IT-901" in r.stderr and "connection_refs" in r.stderr
    r = import_plan(repo, plan_with_refs(["LNK-999"]))
    assert r.returncode == 1 and "LNK-999" in r.stderr


def test_without_map_connection_refs_are_not_required(repo):
    # 地図が無い案件（地図を作る前の段階）では、つなぎ目の組を必須にしない
    assert import_plan(repo, PLAN).returncode == 0


def test_uncovered_link_warns_on_import_and_blocks_approval(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    # どのITもLNK-001を確かめない（LNK-002は除外済みなので数えない）
    plan = plan_with_refs(["LNK-002"], ["LNK-002"])
    r = import_plan(repo, plan)
    assert r.returncode == 0, r.stderr
    assert "LNK-001" in r.stdout and "LNK-002" not in r.stdout.split("テストが無いつなぎ目")[1]
    assert ledger(repo, "unit-spec", "INT-001").returncode == 0
    r = ledger(repo, "plan-gate", "INT-001", "--approve", "--by", "STK-001")
    assert r.returncode == 1 and "LNK-001" in r.stderr
    # LNK-001を確かめるITを足すと、承認できる
    assert import_plan(repo, plan_with_refs(["LNK-001"], ["LNK-002"])).returncode == 0
    approve(repo)


def test_spec_lists_links_with_their_tests_and_exclusions(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    assert import_plan(repo, plan_with_refs(["LNK-001"], ["LNK-001"])).returncode == 0
    assert ledger(repo, "unit-spec", "INT-001").returncode == 0
    text = (repo / "docs" / "06_Testing" / "02_Integration" / "結合テスト仕様書.md").read_text(encoding="utf-8")
    l1 = next(ln for ln in text.splitlines() if ln.startswith("| LNK-001 "))
    assert "IT-901" in l1 and "IT-902" in l1
    l2 = next(ln for ln in text.splitlines() if ln.startswith("| LNK-002 "))
    assert "除外" in l2 and "単体テストで確認済み" in l2


def test_gaps_are_shown_on_it_board_and_graph(repo):
    assert import_map(repo, MAP, "--by", "STK-001").returncode == 0
    assert import_plan(repo, plan_with_refs(["LNK-002"], ["LNK-002"])).returncode == 0
    out = ledger(repo, "it-board").stdout
    assert "## テストが無いつなぎ目（1）" in out and "LNK-001" in out
    assert [g["id"] for g in it_data(repo)["gaps"]] == ["LNK-001"]
