# 字面の重複の検出（_run_duplication_check）が、今回の実行の結果だけを読むことの回帰テスト。
#
# 背景：前回の出力先を消さず、結果ファイルの有無だけを見ていたため、道具が結果を出さずに終わると、前回の結果を
# 今回のものとして読んでいた。結果のJSONが壊れている・対応表と合わないときは、例外で止まっていた。
# どちらも「重複の検出ができなかった」（None と理由）として返し、品質チェックのパックに書く。
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledgerlib.agents import quality  # noqa: E402

MAPPING = {"items": "duplicates", "pair": ["firstFile", "secondFile"], "file": "name", "start": "start", "end": "end"}
ONE_PAIR = {"duplicates": [{"firstFile": {"name": "a.py", "start": 1, "end": 9},
                            "secondFile": {"name": "b.py", "start": 3, "end": 11}}]}


def use_tool(tmp_path: Path, monkeypatch, write: str | None, result_file: str = "{outdir}/report.json") -> None:
    """偽の道具：write が None なら何も書かずに終わる。それ以外は、その文字列を結果ファイル（引数）に書く。"""
    script = ("import sys, pathlib\n"
              "text = sys.argv[2]\n"
              "if text != '-':\n"
              "    pathlib.Path(sys.argv[1]).write_text(text, encoding='utf-8')\n")
    scope = tmp_path / "project_scope.yaml"
    scope.write_text(yaml.safe_dump({"quality_checks": {"duplication_check": {
        "cwd": str(tmp_path), "command": [sys.executable, "-c", script, result_file, "-" if write is None else write],
        "result_file": result_file, "mapping": MAPPING}}}), encoding="utf-8")
    monkeypatch.setattr(quality, "PROJECT_SCOPE_FILE", scope)


def test_a_result_left_by_the_previous_run_is_not_read(tmp_path, monkeypatch):
    outdir = tmp_path / "pack" / "_duplication"
    outdir.mkdir(parents=True)
    (outdir / "report.json").write_text(json.dumps(ONE_PAIR), encoding="utf-8")   # 前回の結果
    use_tool(tmp_path, monkeypatch, write=None)

    pairs, note = quality._run_duplication_check(outdir)

    assert pairs is None and "結果ファイルができませんでした" in note


def test_a_result_file_outside_the_output_directory_that_was_not_rewritten_is_not_read(tmp_path, monkeypatch):
    outside = tmp_path / "elsewhere" / "report.json"
    outside.parent.mkdir()
    outside.write_text(json.dumps(ONE_PAIR), encoding="utf-8")
    use_tool(tmp_path, monkeypatch, write=None, result_file=str(outside))

    pairs, note = quality._run_duplication_check(tmp_path / "pack" / "_duplication")

    assert pairs is None and "結果ファイルができませんでした" in note
    assert outside.exists()   # 出力先の外のファイルは消さない


def test_a_broken_result_is_reported_instead_of_stopping(tmp_path, monkeypatch):
    use_tool(tmp_path, monkeypatch, write="{ not json")

    pairs, note = quality._run_duplication_check(tmp_path / "pack" / "_duplication")

    assert pairs is None and "結果を読めませんでした" in note and "JSONDecodeError" in note


def test_a_result_that_does_not_match_the_mapping_is_reported_instead_of_stopping(tmp_path, monkeypatch):
    use_tool(tmp_path, monkeypatch, write=json.dumps({"clones": []}))

    pairs, note = quality._run_duplication_check(tmp_path / "pack" / "_duplication")

    assert pairs is None and "結果を読めませんでした" in note and "duplicates" in note


def test_a_fresh_result_is_read(tmp_path, monkeypatch):
    # 止める側だけでなく、今回の結果は読むこと（出力先の外の結果ファイルを書き直す設定でも）
    outside = tmp_path / "elsewhere" / "report.json"
    outside.parent.mkdir()
    outside.write_text(json.dumps({"duplicates": []}), encoding="utf-8")
    use_tool(tmp_path, monkeypatch, write=json.dumps(ONE_PAIR), result_file=str(outside))

    pairs, note = quality._run_duplication_check(tmp_path / "pack" / "_duplication")

    assert pairs == [{"a": {"file": "a.py", "start": 1, "end": 9}, "b": {"file": "b.py", "start": 3, "end": 11}}], note
