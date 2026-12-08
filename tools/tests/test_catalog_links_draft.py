"""ledger.py catalog-links --draft（設計書の表の、依存を書く列から、線の一覧の下書きを作る）の回帰テスト。

表が無いことを「線が無い」と読まない（先に、止まることを確かめる）。向き・範囲・「全 X」・設計要素でない ID・
機能一覧での絞り込み・同じ線のまとめを、それぞれ出る入力と出ない入力で確かめる。
"""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

MOD_TABLE = """# 詳細設計書

### 2.1 補助の MOD

| MOD | 名前 | 使う設計要素 |
|---|---|---|
| MOD-001 | 土台 | MOD-002、FMT-001、REQ-001、TBD-001 |
| MOD-002 | 入口 | — |
| 備考 | MOD-009 | MOD-008 |

本文の MOD-001 は MOD-007 を使う（表の外は読まない）。
"""

API_TABLE = """# 画面・外部I_F一覧

## 呼び出し口

| ID | 呼び出し口 | 呼ぶ画面 |
|---|---|---|
| API-001 | 読む | SCR-001 |
| API-002 | 送る | SCR-001・SCR-002 |
"""


@pytest.fixture()
def repo(tmp_path):
    from conftest import copy_tools, write_empty_decision_register

    (tmp_path / "tools").mkdir()
    copy_tools(tmp_path / "tools")
    write_empty_decision_register(tmp_path)
    return tmp_path


def write_doc(root: Path, name: str, text: str) -> None:
    path = root / "docs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def draft(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "catalog-links", "--draft", *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def links_of(root: Path) -> list[dict]:
    return yaml.safe_load((root / "runs" / "plans" / "feature-links.draft.yaml").read_text(encoding="utf-8"))["links"]


def pairs(links: list[dict]) -> list[tuple[str, str]]:
    return [(lk["from"], lk["to"]) for lk in links]


def test_no_dependency_columns_is_an_error_not_an_empty_draft(repo):
    write_doc(repo, "a.md", "| ID | 名前 |\n|---|---|\n| MOD-001 | x |\n")
    r = draft(repo)
    assert r.returncode == 1 and "確かめていません" in r.stderr
    assert not (repo / "runs" / "plans" / "feature-links.draft.yaml").exists()


def test_columns_give_links_in_the_right_direction(repo):
    write_doc(repo, "04/詳細設計書.md", MOD_TABLE)
    write_doc(repo, "03/画面・外部I_F一覧.md", API_TABLE)
    r = draft(repo)
    assert r.returncode == 0, r.stderr
    links = links_of(repo)
    # 使う設計要素：行→欄。呼ぶ画面：欄→行。REQ・TBD は設計要素でない。表の外・先頭が ID でない行は読まない
    assert pairs(links) == [("MOD-001", "FMT-001"), ("MOD-001", "MOD-002"),
                            ("SCR-001", "API-001"), ("SCR-001", "API-002"), ("SCR-002", "API-002")]
    assert [lk["id"] for lk in links] == ["DEP-001", "DEP-002", "DEP-003", "DEP-004", "DEP-005"]
    first = links[0]
    assert first["kind"] == "calls" and first["strength"] == "required" and first["confidence"] == "medium"
    assert first["sources"] == [{"type": "table", "doc": "docs/04/詳細設計書.md", "where": "2.1 補助の MOD の MOD-001 の行（使う設計要素）"}]
    assert "読んだ表（2）" in r.stdout


def test_ranges_are_expanded_and_marked_broad(repo):
    write_doc(repo, "d.md", "## 表\n\n| ID | 呼ぶ画面 |\n|---|---|\n| API-001 | SCR-001〜003、SCR-005 |\n")
    assert draft(repo).returncode == 0
    links = links_of(repo)
    assert pairs(links) == [("SCR-001", "API-001"), ("SCR-002", "API-001"), ("SCR-003", "API-001"), ("SCR-005", "API-001")]
    assert [lk["sources"][0].get("broad", False) for lk in links] == [True, True, True, False]
    assert "広い書き方から拾った線" in links[0]["raise_by"] and "広い書き方" not in links[3]["raise_by"]


def test_a_range_too_wide_is_reported_unread(repo):
    write_doc(repo, "d.md", "| ID | 呼ぶ画面 |\n|---|---|\n| API-001 | SCR-001〜999 |\n")
    r = draft(repo)
    assert r.returncode == 0 and links_of(repo) == []
    assert "読めなかった書き方（1件" in r.stdout and "SCR-001〜999" in r.stdout


def write_catalog_draft(root: Path, elements: list[str]) -> None:
    path = root / "runs" / "plans" / "feature-catalog.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"design_elements": [{"id": e, "title": e, "scope": "in_scope"} for e in elements],
                                    "features": []}), encoding="utf-8")


def test_all_of_a_kind_needs_the_catalog(repo):
    write_doc(repo, "d.md", "| MOD | 使う設計要素 |\n|---|---|\n| MOD-001 | 全 API |\n")
    r = draft(repo)
    assert r.returncode == 0 and links_of(repo) == [] and "全 API" in r.stdout
    write_catalog_draft(repo, ["MOD-001", "API-001", "API-002", "SCR-001"])
    r = draft(repo)
    assert r.returncode == 0, r.stderr
    links = links_of(repo)
    assert pairs(links) == [("MOD-001", "API-001"), ("MOD-001", "API-002")]
    assert all(lk["sources"][0]["broad"] for lk in links)


def test_the_catalog_drops_ids_that_are_not_its_elements(repo):
    write_doc(repo, "d.md", "| MOD | 使う設計要素 |\n|---|---|\n| MOD-001 | MOD-002、XYZ-001 |\n")
    write_catalog_draft(repo, ["MOD-001", "MOD-002"])
    assert draft(repo).returncode == 0
    assert pairs(links_of(repo)) == [("MOD-001", "MOD-002")]


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "catalog-links", *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def test_check_pack_then_apply_check_lowers_a_disputed_link(repo):
    write_catalog_draft(repo, ["MOD-001", "API-001"])
    catalog = yaml.safe_load((repo / "runs" / "plans" / "feature-catalog.yaml").read_text(encoding="utf-8"))
    catalog["features"] = [{"feature_id": "FUNC-001", "title": "f", "scope": "in_scope", "implements": ["MOD-001"], "uses": []},
                           {"feature_id": "FUNC-002", "title": "g", "scope": "in_scope", "implements": ["API-001"], "uses": ["MOD-001"]}]
    (repo / "runs" / "plans" / "feature-catalog.yaml").write_text(yaml.safe_dump(catalog), encoding="utf-8")
    links = {"links": [{"id": "DEP-001", "from": "API-001", "to": "MOD-001", "kind": "calls", "strength": "required",
                        "sources": [{"type": "table", "doc": "d.md", "where": "w"}], "confidence": "medium",
                        "raise_by": "目印の理由ZQX"}]}
    links_path = repo / "runs" / "plans" / "feature-links.yaml"
    links_path.write_text(yaml.safe_dump(links, allow_unicode=True), encoding="utf-8")

    r = run(repo, "--check-pack")
    assert r.returncode == 0, r.stderr
    pack = (repo / "runs" / "plans" / "feature-links-check" / "pack.md").read_text(encoding="utf-8")
    assert "DEP-001" in pack and "目印の理由ZQX" not in pack
    assert "--apply-check runs/plans/feature-links-check/answer.yaml" in r.stdout       # 案内した次の手順を、そのまま流す

    answer = repo / "runs" / "plans" / "feature-links-check" / "answer.yaml"
    # investigator は、YAML を ```yaml の囲みに入れて返した（2026-12-08 に実際に動かした結果）。返ったまま保存する
    body = yaml.safe_dump({"answers": [{"id": "DEP-001", "verdict": "does_not_hold", "evidence": ["docs/x.md"]}]})
    answer.write_text(f"```yaml\n{body}```\n", encoding="utf-8")
    r = run(repo, "--apply-check", "runs/plans/feature-links-check/answer.yaml")
    assert r.returncode == 0, r.stderr
    after = yaml.safe_load(links_path.read_text(encoding="utf-8"))["links"][0]
    assert after["confidence"] == "low" and after["independent_check"]["before"] == "medium"
    assert "medium → low" in r.stdout
    # 当てた後の一覧は、そのまま次の確かめにも通る（low の線は再び依頼に入る）
    assert run(repo, "--check-pack").returncode == 0


@pytest.mark.parametrize("text, expected", [
    ("説明の文\n```yaml\nanswers: []\n```\n", "YAML として読めません"),   # 囲みの外に文がある：外さない
    ("- just a list\n", "形が違います"),
])
def test_an_answer_that_is_not_bare_or_fenced_yaml_is_an_error(repo, text, expected):
    write_catalog_draft(repo, ["MOD-001"])
    (repo / "runs" / "plans" / "feature-links.yaml").write_text("links: []\n", encoding="utf-8")
    path = repo / "answer.yaml"
    path.write_text(text, encoding="utf-8")
    r = run(repo, "--apply-check", str(path))
    assert r.returncode == 1 and expected in r.stderr, r.stderr


def test_check_pack_without_links_is_an_error(repo):
    write_catalog_draft(repo, ["MOD-001"])
    r = run(repo, "--check-pack")
    assert r.returncode == 1 and "見つかりません" in r.stderr


def test_the_same_link_from_two_tables_is_one_link_with_two_sources(repo):
    write_doc(repo, "a.md", "## A\n\n| MOD | 使う設計要素 |\n|---|---|\n| SCR-001 | API-001 |\n")
    write_doc(repo, "b.md", "## B\n\n| ID | 呼ぶ画面 |\n|---|---|\n| API-001 | SCR-001 |\n")
    assert draft(repo).returncode == 0
    links = links_of(repo)
    assert pairs(links) == [("SCR-001", "API-001")]
    assert [s["doc"] for s in links[0]["sources"]] == ["docs/a.md", "docs/b.md"]
    # 2つの列が別の地図の種類を言うので、地図の種類は確かめて決める（付けない）
    assert "map_kind" not in links[0]


def test_each_column_gives_its_map_kind(repo):
    write_doc(repo, "04/詳細設計書.md", MOD_TABLE)
    write_doc(repo, "03/画面・外部I_F一覧.md", API_TABLE)
    assert draft(repo).returncode == 0
    assert {(lk["from"], lk["to"]): lk["map_kind"] for lk in links_of(repo)} == {
        ("MOD-001", "FMT-001"): "shared_component", ("MOD-001", "MOD-002"): "shared_component",
        ("SCR-001", "API-001"): "screen_api", ("SCR-001", "API-002"): "screen_api", ("SCR-002", "API-002"): "screen_api"}
