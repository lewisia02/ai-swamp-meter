# 台帳のYAMLの書き込み（save_yaml）が、途中で止まっても元のファイルを壊さないことの回帰テスト。
#
# 直接書き込むと、書き込みの途中で止まったときに空・途中までのYAMLが残る。一覧の読み込み（_all_entities）は
# 0バイトのファイルを黙って飛ばすので、エンティティが一覧から消える。一時ファイルに書き終えてから置き換える。
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledgerlib import store  # noqa: E402


def test_dump_failure_keeps_previous_content(tmp_path, monkeypatch):
    path = tmp_path / "TASK-1.yaml"
    store.save_yaml(path, {"id": "TASK-1", "status": "ready"})
    before = path.read_bytes()

    def failing_dump(data, f, **kwargs):
        f.write("id: TASK-1\n")          # 途中まで書いてから失敗する
        raise yaml.representer.RepresenterError("cannot represent")
    monkeypatch.setattr(store.yaml, "dump", failing_dump)

    with pytest.raises(yaml.YAMLError):
        store.save_yaml(path, {"id": "TASK-1", "status": "running"})

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]      # 一時ファイルを残さない


def test_interrupt_keeps_previous_content(tmp_path, monkeypatch):
    # Ctrl+C（KeyboardInterrupt）は Exception ではない。それでも元のファイルと一時ファイルの後始末は同じ
    path = tmp_path / "TASK-1.yaml"
    store.save_yaml(path, {"id": "TASK-1", "status": "ready"})
    before = path.read_bytes()

    def interrupted_dump(data, f, **kwargs):
        f.write("id: TASK-1\n")
        raise KeyboardInterrupt
    monkeypatch.setattr(store.yaml, "dump", interrupted_dump)

    with pytest.raises(KeyboardInterrupt):
        store.save_yaml(path, {"id": "TASK-1", "status": "running"})

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_temporary_file_is_not_listed_as_entity(tmp_path):
    # 一時ファイルの名前は .yaml で終わらない（一覧の読み込みの glob("*.yaml") が拾わない）
    path = tmp_path / "TASK-1.yaml"
    tmp = path.with_name(path.name + ".tmp")
    assert not tmp.match("*.yaml")


def test_replace_retries_while_target_is_busy(tmp_path, monkeypatch):
    # Windowsでは、置き換え先を別のプロセスが開いていると os.replace が PermissionError になる。少し待ってやり直す
    path = tmp_path / "TASK-1.yaml"
    store.save_yaml(path, {"id": "TASK-1", "status": "ready"})

    real_replace = store.os.replace
    calls = []

    def busy_then_ok(src, dst):
        calls.append(dst)
        if len(calls) < 3:
            raise PermissionError("busy")
        real_replace(src, dst)
    monkeypatch.setattr(store.os, "replace", busy_then_ok)
    monkeypatch.setattr(store.time, "sleep", lambda s: None)

    store.save_yaml(path, {"id": "TASK-1", "status": "running"})

    assert len(calls) == 3
    assert store.load_yaml(path)["status"] == "running"
    assert list(tmp_path.iterdir()) == [path]


def test_replace_gives_up_and_keeps_previous_content(tmp_path, monkeypatch):
    path = tmp_path / "TASK-1.yaml"
    store.save_yaml(path, {"id": "TASK-1", "status": "ready"})
    before = path.read_bytes()

    def always_busy(src, dst):
        raise PermissionError("busy")
    monkeypatch.setattr(store.os, "replace", always_busy)
    monkeypatch.setattr(store.time, "sleep", lambda s: None)

    with pytest.raises(PermissionError):
        store.save_yaml(path, {"id": "TASK-1", "status": "running"})

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_written_bytes_are_unchanged_from_direct_write(tmp_path):
    # 書き方を変えても、書かれる中身（改行を含む）は、テキストのモードで直接書いたときと同じ
    data = {"id": "TASK-1", "title": "日本語の題名", "items": [{"a": 1}, {"b": "x: y"}]}
    path = tmp_path / "TASK-1.yaml"
    store.save_yaml(path, data)

    expected = tmp_path / "expected.yaml"
    with expected.open("w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    assert path.read_bytes() == expected.read_bytes()
