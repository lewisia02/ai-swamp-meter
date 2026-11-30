"""機能一覧と結合テストのページ（docs/overview.html）の「結合テスト」タブ：IT 1件を1行にした一覧。
行の値・上の枠の件数・札で絞り込む行は、ページに埋め込んだデータ（data-it）で確かめる（描く側の JS は判定しない）。"""
import copy
import json
import re
from pathlib import Path

import yaml

from test_integration_readiness import CATALOG, PLAN, approve, import_plan, ledger, put_feature, repo, tc  # noqa: F401


def it_data(root: Path) -> dict:
    r = ledger(root, "board")
    assert r.returncode == 0, r.stderr
    page = (root / "docs" / "overview.html").read_text(encoding="utf-8")
    m = re.search(r'<script type="application/json" id="data-it">(.*?)</script>', page, re.S)
    assert m, "data-it がありません"
    return json.loads(m.group(1))


def row(data: dict, tid: str) -> dict:
    found = [r for r in data["rows"] if r["id"] == tid]
    assert found, f"{tid}の行がありません"
    return found[0]


def ready_state(root: Path) -> None:
    """INT-001を承認し、FUNC-101・102を閉じる（FUNC-101はSCR-001に足す作業が残る）。"""
    assert import_plan(root, PLAN).returncode == 0
    approve(root)
    put_feature(root, "FUNC-101", status="closed", design_elements=["API-001"])
    put_feature(root, "FUNC-102", status="closed", design_elements=["SCR-001"])


def test_without_integration_plan_shows_a_hint_and_progress_tab_opens(repo):
    page_json = it_data(repo)
    assert page_json["rows"] == []
    page = (repo / "docs" / "overview.html").read_text(encoding="utf-8")
    assert "結合テスト計画がまだありません" in page
    # いつも進み具合のタブを開く（判断1）。依存図のタブは無い
    assert 'get("tab") === "it" ? "it" : "progress"' in page and 'data-t="dep"' not in page


def test_rows_show_conditions_and_next_action(repo):
    ready_state(repo)
    # 環境が未用意：IT-901 は環境だけを待つ。待っている環境は ID で持つ（表示の文字列から取り出さない）
    r901 = row(it_data(repo), "IT-901")
    assert r901["state"] == "wait" and r901["env_waits"] == ["ENV-DB"] and r901["ok"]["env"] is False
    assert r901["ok"]["runnable"] is False and r901["missing"] == ["環境・決定", "テストコード"]
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    d = it_data(repo)
    r901 = row(d, "IT-901")
    assert r901["state"] == "ready" and r901["next"]["text"] == "テストを書く"
    assert r901["next"]["cmd"] == "python tools/ledger.py run TST-INT-001-01"
    assert r901["missing"] == ["テストコード"] and r901["ok"]["runnable"] is False
    # IT-902 は FUNC-101 の後から足す作業を待つ。待っている機能と要素を持つ
    r902 = row(d, "IT-902")
    assert r902["state"] == "wait" and r902["waiting_features"] == {"FUNC-101": ["SCR-001（後から足す作業）"]}
    assert "後から足す作業" in r902["next"]["text"]
    assert row(d, "IT-903")["decision_waits"] == ["TBD-001"]
    # つなぎ目の IT は、両方の機能で絞り込める
    assert row(d, "IT-902")["features"] == ["FUNC-101", "FUNC-102"] and row(d, "IT-901")["features"] == ["FUNC-101"]


def test_gate_counts_and_chips_follow_the_rows(repo):
    ready_state(repo)
    d = it_data(repo)
    gates = {g["key"]: g for g in d["gates"]}
    for key, g in gates.items():
        base = [r for r in d["rows"] if not (key in ("code", "sensitivity") and r["manual"])]
        assert (g["n"], g["total"]) == (sum(r["ok"][key] for r in base), len(base)), key
    # 札で絞り込む行は、その理由で通っていない行と過不足なく一致する（札の名前は「理由 件数」）
    def chips(key):
        return {c["label"].rsplit(" ", 1)[0]: set(c["ids"]) for c in gates[key]["chips"]}
    assert chips("env") == {"ENV-DB": {r["id"] for r in d["rows"] if "ENV-DB" in r["env_waits"]},
                            "ENV-OIDC": {r["id"] for r in d["rows"] if "ENV-OIDC" in r["env_waits"]},
                            "TBD-001": {r["id"] for r in d["rows"] if "TBD-001" in r["decision_waits"]}}
    assert chips("elements") == {"FUNC-101": {r["id"] for r in d["rows"] if "FUNC-101" in r["waiting_features"]}}
    assert chips("runnable") == {"実行できない": {r["id"] for r in d["rows"] if not r["ok"]["runnable"]}}
    assert all(len(c["ids"]) == int(c["label"].rsplit(" ", 1)[1]) for g in d["gates"] for c in g["chips"])


def test_browser_automation_row_asks_to_write_the_test_not_to_check_by_hand(repo):
    # 結合テストのタブも、台帳と同じ判定（browser_automation はテストコードで確かめる）で次の一手を出す
    plan = copy.deepcopy(PLAN)
    plan["test_cases"][0]["verification_method"] = "browser_automation"
    assert import_plan(repo, plan).returncode == 0
    approve(repo)
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001"])
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    r = row(it_data(repo), "IT-901")
    assert r["manual"] is False and r["method"] == "画面の自動" and r["next"]["text"] == "テストを書く"


def test_new_mark_compares_with_previous_board(repo):
    ready_state(repo)
    d = it_data(repo)                    # 環境が未用意で、着手できるものは無い
    assert d["new_count"] == 0 and not any(r["new"] for r in d["rows"])
    assert ledger(repo, "env-ready", "ENV-DB", "--by", "STK-001").returncode == 0
    d = it_data(repo)
    assert row(d, "IT-901")["new"] is True and [n["id"] for n in d["new"]] == ["IT-901"]
    d = it_data(repo)                    # 次の生成では、前回の記録に含まれるため新しくない
    assert d["new_count"] == 0


def test_overview_cells_follow_the_rows(repo):
    # 見取り図の機能 × 種類の表：マスの ID と状態ごとの件数は、行（rows）から数えたものと過不足なく一致する。
    # 機能をまたぐ1件は、使う機能のすべての行に出る（行の合計は延べ）
    ready_state(repo)
    d = it_data(repo)
    ov = d["overview"]
    assert ov["total"] == len(d["rows"]) and sum(ov["states"].values()) == len(d["rows"])
    seen = 0
    for orow in ov["rows"]:
        for cat, cell in orow["cells"].items():
            mine = [r for r in d["rows"] if orow["id"] in r["features"] and r["category"] == cat]
            assert set(cell["ids"]) == {r["id"] for r in mine}, (orow["id"], cat)
            assert cell["counts"] == {s: sum(r["state"] == s for r in mine) for s in cell["counts"]}
            seen += len(cell["ids"])
    assert seen == sum(len(r["features"]) for r in d["rows"])
    assert [r["id"] for r in ov["rows"]] == ["FUNC-101", "FUNC-102"]       # 機能一覧の推奨の順
    # IT-902（SCR-001。FUNC-102 が作り、FUNC-101 が後から足す）は、両方の行のつなぎ目に出る
    assert all("IT-902" in r["cells"]["つなぎ目"]["ids"] for r in ov["rows"])
    assert ov["multi"] == sum(1 for r in d["rows"] if len(r["features"]) > 1)
    assert row(d, "ST-901")["category"] == "業務シナリオ" and row(d, "IT-903")["category"] == "本物と組む"


def test_overview_closing_counts_are_the_closing_items(repo):
    # 締めまでの残りは、締めの前提（_integration_closing_items）の種類ごとの件数
    from conftest import load_ledger
    ready_state(repo)
    d = it_data(repo)
    mod = load_ledger(repo / "tools" / "ledger.py", "ledger_overview_closing")
    items = mod._integration_closing_items("INT-001")
    assert {c["label"]: c["n"] for c in d["overview"]["closing"]} == \
        {label: sum(1 for k, _ in items if k == kind) for kind, label in mod.CLOSING_KINDS.items()}
    assert d["overview"]["closing"][0]["n"] == len(d["rows"])             # まだ合格が無いので、全件が「合格していない」


def test_overview_is_not_made_without_a_plan(repo):
    assert "overview" not in it_data(repo)


def test_overview_while_the_plan_is_under_revision_shows_all_waiting(repo):
    # 計画を取り込んで承認を待つ間（改訂の間も同じ）は、計画全体に1つの承認なので、全件が前提待ち。理由は上の枠の札で分かる
    assert import_plan(repo, PLAN).returncode == 0
    d = it_data(repo)
    assert d["overview"]["states"]["wait"] == d["overview"]["total"] == len(d["rows"])
    spec = next(g for g in d["gates"] if g["key"] == "spec")
    assert spec["chips"][0]["label"] == f"未承認 {len(d['rows'])}"


def test_unlock_ranking_counts_only_what_unlocks_by_itself():
    # 次の一手（it-board・結合テストのタブが共有する集計）：それだけで着手できるようになる件数と、関係する件数
    from conftest import load_ledger
    mod = load_ledger(Path(__file__).resolve().parents[2] / "tools" / "ledger.py", "ledger_unlock")
    ranked = mod._it_unlock_ranking([["A"], ["A", "B"], ["B"], ["B"], ["C", "D"]])
    assert ranked == [("B", 2, 3), ("A", 1, 2), ("C", 0, 1), ("D", 0, 1)]


def test_unlock_box_filters_rows_waiting_on_it(repo):
    ready_state(repo)
    d = it_data(repo)
    # ENV-DB だけを待つのは IT-901 だけ（IT-902 は ENV-OIDC と機能も、IT-903 は決定も待つ）
    db = next(u for u in d["unlock"] if u["label"].startswith("ENV-DB"))
    assert db["only"] == 1 and set(db["ids"]) == {r["id"] for r in d["rows"] if "ENV-DB" in r["env_waits"]}
    assert all(u["only"] > 0 for u in d["unlock"])


def test_labels_cover_the_schema_vocabulary():
    # 確かめ方・結合テストの種類の表示名は、Schema の語彙と過不足なく一致する（どちらかに足したら、もう一方も足す）
    from conftest import load_ledger
    root = Path(__file__).resolve().parents[2]
    mod = load_ledger(root / "tools" / "ledger.py", "ledger_labels")
    props = json.loads((root / "tools" / "schemas" / "test_case.schema.json").read_text(encoding="utf-8"))["properties"]
    assert set(mod.VERIFICATION_METHOD_LABELS) == set(props["verification_method"]["enum"])
    assert set(mod.INTEGRATION_KIND_LABELS) == set(props["integration_kind"]["enum"])


def test_common_component_filter_excludes_builder(repo):
    # MOD-001（共通部品）をFUNC-102が作る。MOD-001とAPI-001を前提にするITは、部品と使う側（API-001を作るFUNC-101）で
    # 絞り込めて、部品を作ったFUNC-102では絞り込まれない
    c = copy.deepcopy(CATALOG)
    c["design_elements"].append({"id": "MOD-001", "title": "認証", "scope": "in_scope"})
    c["features"][1]["implements"].append("MOD-001")
    path = repo / "catalog2.yaml"
    path.write_text(yaml.safe_dump(c, allow_unicode=True), encoding="utf-8")
    assert ledger(repo, "import-catalog", str(path), "--by", "STK-001").returncode == 0
    plan = copy.deepcopy(PLAN)
    plan["test_cases"].append(tc("IT-904", "integration", "seam", ["MOD-001", "API-001"], ["ENV-DB"]))
    plan["test_tasks"][0]["checklist"][0]["verified_by"].append("IT-904")
    assert import_plan(repo, plan).returncode == 0
    d = it_data(repo)
    r = row(d, "IT-904")
    assert r["components"] == ["MOD-001"] and r["features"] == ["FUNC-101"]
    assert next(f for f in d["filters"] if f["id"] == "MOD-001")["label"] == "MOD-001 認証（FUNC-102が作る）"
