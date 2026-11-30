"""生成の間だけ、読んだ YAML を使い回す（store.reading_once）ことのテスト。

使い回しが効くこと（控えの中では、外から書き換えても前の値を返す）を先に確かめ、それから、控えが生成の外へ
漏れないこと・生成の途中で save_yaml で書いたファイルは読み直すこと・呼び出し側の書き換えが控えに残らないことを確かめる。
"""
import datetime
from pathlib import Path

from conftest import load_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_read_cache")


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def test_inside_the_cache_a_file_is_parsed_once(tmp_path):
    p = tmp_path / "a.yaml"
    write(p, "status: ready\n")
    with ledger.reading_once():
        assert ledger.load_yaml(p) == {"status": "ready"}
        write(p, "status: closed\n")                     # 外から書き換えても
        assert ledger.load_yaml(p) == {"status": "ready"}  # 控えの値を返す


def test_the_cache_does_not_leak_out_of_the_block(tmp_path):
    p = tmp_path / "a.yaml"
    write(p, "status: ready\n")
    with ledger.reading_once():
        ledger.load_yaml(p)
    write(p, "status: closed\n")
    assert ledger.load_yaml(p) == {"status": "closed"}
    with ledger.reading_once():                          # 次の生成も、前の生成の控えを使わない
        assert ledger.load_yaml(p) == {"status": "closed"}


def test_a_file_written_by_save_yaml_inside_the_block_is_read_again(tmp_path, monkeypatch):
    p = tmp_path / "snapshot.yaml"
    write(p, "ready: [IT-001]\n")
    monkeypatch.chdir(tmp_path)
    with ledger.reading_once():
        assert ledger.load_yaml(Path("snapshot.yaml")) == {"ready": ["IT-001"]}   # 相対パスで読み
        ledger.save_yaml(p, {"ready": ["IT-002"]})                                  # 絶対パスで書いても
        assert ledger.load_yaml(Path("snapshot.yaml")) == {"ready": ["IT-002"]}


def test_the_list_of_entities_is_cached_until_save_yaml(tmp_path, monkeypatch):
    # 控えの中では、種類ごとのファイルの一覧も控える。save_yaml で書くと控えを捨てるので、書いたファイルは次に読むときに入る
    monkeypatch.setitem(ledger._all_entities.__globals__["ENTITY_DIRS"], "task", tmp_path)
    write(tmp_path / "A.yaml", "id: A\n")
    with ledger.reading_once():
        assert [e["id"] for e in ledger._all_entities("task")] == ["A"]
        write(tmp_path / "B.yaml", "id: B\n")                            # 外から足したファイルは、控えの間は見えない
        assert [e["id"] for e in ledger._all_entities("task")] == ["A"]
        ledger.save_yaml(tmp_path / "C.yaml", {"id": "C"})
        assert sorted(e["id"] for e in ledger._all_entities("task")) == ["A", "B", "C"]
    write(tmp_path / "D.yaml", "id: D\n")
    assert sorted(e["id"] for e in ledger._all_entities("task")) == ["A", "B", "C", "D"]   # 控えの外では毎回一覧を取る


def test_changes_by_the_caller_do_not_reach_the_cache(tmp_path):
    p = tmp_path / "a.yaml"
    write(p, "status: ready\nitems:\n- id: X\n")
    with ledger.reading_once():
        first = ledger.load_yaml(p)
        first["status"] = "closed"
        first["items"][0]["id"] = "Y"
        assert ledger.load_yaml(p) == {"status": "ready", "items": [{"id": "X"}]}


def test_an_inner_block_keeps_the_outer_cache(tmp_path):
    p = tmp_path / "a.yaml"
    write(p, "status: ready\n")
    with ledger.reading_once():
        with ledger.reading_once():
            ledger.load_yaml(p)
        write(p, "status: closed\n")
        assert ledger.load_yaml(p) == {"status": "ready"}   # 内側を抜けても、外側の控えは残る
    assert ledger.load_yaml(p) == {"status": "closed"}


def test_values_are_the_same_inside_and_outside_the_cache(tmp_path):
    """控えの中では別の解析器（libyaml）を使うことがある。台帳に出る値の型が同じであること。"""
    p = tmp_path / "a.yaml"
    write(p, "id: DEV-001-01\nn: 3\nr: 1.5\nv: '1.0'\nok: true\nnone: null\nd: 2026-10-01\n"
             "t: '2026-10-01T09:00:00+09:00'\nmulti: |\n  1行目: 値\n  2行目\nlist:\n- a\n- {k: v}\n日本語: 値\n")
    outside = ledger.load_yaml(p)
    with ledger.reading_once():
        inside = ledger.load_yaml(p)
    assert inside == outside
    assert {k: type(v) for k, v in inside.items()} == {k: type(v) for k, v in outside.items()}
    assert outside["d"] == datetime.date(2026, 10, 1)
