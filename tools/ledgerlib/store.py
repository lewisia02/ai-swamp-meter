"""台帳（ledger/）・報告・Schema・規則の読み書き。"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import pickle
import re
import sys
import time
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from ledgerlib.paths import ENTITY_DIRS, LEDGER_DIR, RULES_FILE, SCHEMA_DIR, SCHEMA_FILES


class LedgerStateError(RuntimeError):
    """ledger_rules.yamlの状態遷移表に無い遷移をledger.py自身が行おうとしたときに送出する。
    状態変更の入口（_set_task_status・_set_feature_status）でだけ判定するため、
    ここが送出する場合はユーザー入力の誤りではなくledger.py自身の実装の誤りを意味する。"""


# 生成（ボード・進み具合の画面）の間だけ有効な、読んだ YAML の控え。キーはパスで、save_yaml で書いたら控えを捨てる
# （生成の途中で「新たに着手できるようになった」の記録を書くため。書くのはまれ）。更新時刻を確かめないのは、読むたびの stat が
# 解析と同じほど時間を使ったため。生成は同じ台帳を機能ごとに何度も読む（延べで台帳のファイル数の数十倍）ため、解析にほとんどの時間を使っていた
_read_cache: dict[str, Any] | None = None
# 控えの中では、libyaml があればそれで解析する（数倍速い）。無い環境では、ふだんと同じ解析に戻す
_FAST_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@contextlib.contextmanager
def reading_once():
    """この中では、同じファイルを2回目からは解析せず、控えの複製を返す。抜けると控えを捨てる（生成の外のコマンドが
    古い値を読まないため）。入れ子にしたときは、外側の控えを使い続ける。"""
    global _read_cache
    if _read_cache is not None:
        yield
        return
    _read_cache = {}
    try:
        yield
    finally:
        _read_cache = None


def load_yaml(path: Path) -> Any:
    if _read_cache is None:
        with path.open(encoding="utf-8") as f:
            return yaml.safe_load(f)
    key = str(path)
    if key not in _read_cache:
        with path.open(encoding="utf-8") as f:
            # 控えは pickle の形で持つ。読むたびに、そこから複製を作る（呼び出し側が書き換えても控えが変わらないように）。
            # YAML から読んだ値（辞書・リスト・文字列・数・日付）だけなので、copy.deepcopy と同じ複製を、数倍速く作れる
            _read_cache[key] = pickle.dumps(yaml.load(f, Loader=_FAST_LOADER), protocol=pickle.HIGHEST_PROTOCOL)
    return pickle.loads(_read_cache[key])


def load_report_yaml(path: Path, label: str) -> tuple[Any, bool]:
    """エージェントが書いた報告のYAMLを読む。読めないときはトレースバックではなく、位置と直し方を表示する。
    戻り値は (内容, 読めたか)。引用符なしの値に「: 」を含む報告が、トレースバックで止まることが繰り返されたため。"""
    try:
        return load_yaml(path), True
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"{mark.line + 1}行目・{mark.column + 1}列目" if mark is not None else "位置不明"
        problem = getattr(e, "problem", None) or str(e)
        print(f"エラー: {label}をYAMLとして読めません（{path}、{where}：{problem}）", file=sys.stderr)
        if mark is not None:
            lines = path.read_text(encoding="utf-8").splitlines()
            if 0 <= mark.line < len(lines):
                print(f"  {mark.line + 1}: {lines[mark.line]}", file=sys.stderr)
        print("  多くは、引用符なしの値に「: 」「 #」が含まれるか、値が「{」「[」「*」「&」で始まることが原因です。"
              "その値をダブルクォートで囲む（中の「\"」は「\\\"」にする）か、「|」のブロック表記にして、もう一度実行してください。",
              file=sys.stderr)
        return None, False


_REPLACE_RETRIES = 10        # 置き換えの、やり直しの回数（間隔は0.1秒ずつ延ばす。合計で約5秒）

# このプロセスが台帳（ledger/）に書いたか。コマンドの後にボードを作り直すかの判定に使う（失敗で終わったコマンドも、
# Task を failed にするなど台帳を書き換えていることがあるため、終了コードだけでは決められない）
_ledger_written = False


def ledger_written() -> bool:
    return _ledger_written


def save_yaml(path: Path, data: Any) -> None:
    """一時ファイルに書き終えてから置き換える。書き込みの途中で止まっても、元のファイルは前の内容のまま残る
    （直接書くと、空や途中までのYAMLが残り、一覧の読み込みが0バイトのファイルを黙って飛ばしてエンティティが消える）。
    一時ファイルの名前は `.yaml` で終わらせない（一覧の読み込みが拾わないため）。名前は固定にし、
    プロセスごと止められて残ったもの（`<名前>.yaml.tmp`。未コミットの変更として見える）は、次の書き込みが上書きする。
    元のファイルは無事なので、消してよい。改行は、元と同じくテキストのモードに任せる。"""
    global _ledger_written
    if _read_cache is not None:
        _read_cache.clear()      # 同じファイルを別の書き方のパスで読んでいても、古い値を残さない
    if path.resolve().is_relative_to(LEDGER_DIR.resolve()):
        _ledger_written = True
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            yaml.dump(data, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
            f.flush()
            os.fsync(f.fileno())
        # Windowsでは、置き換え先を別のプロセス（エディタ・ウイルス対策等）が開いていると、一時的に失敗する
        for attempt in range(_REPLACE_RETRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_RETRIES - 1:
                    raise
                time.sleep(0.1 * (attempt + 1))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_schema(name: str) -> dict:
    with (SCHEMA_DIR / SCHEMA_FILES[name]).open(encoding="utf-8") as f:
        return json.load(f)


def validate_against_schema(instance: Any, schema_name: str, label: str) -> list[str]:
    schema = load_schema(schema_name)
    validator = Draft202012Validator(schema)
    errors = []
    for err in validator.iter_errors(instance):
        loc = "/".join(str(p) for p in err.absolute_path) or "(root)"
        errors.append(f"{label}: {loc}: {err.message}")
    return errors


def load_rules() -> dict:
    return load_yaml(RULES_FILE)


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def entity_path(kind: str, entity_id: str) -> Path:
    return ENTITY_DIRS[kind] / f"{entity_id}.yaml"


def load_entity(kind: str, entity_id: str) -> dict | None:
    path = entity_path(kind, entity_id)
    if not path.exists():
        return None
    return load_yaml(path)


def _all_entities(kind: str) -> list[dict]:
    if _read_cache is None:
        return [load_yaml(p) for p in ENTITY_DIRS[kind].glob("*.yaml") if p.stat().st_size > 0]
    # 控えの中では、ファイルの一覧も控える（一覧と空ファイルの確認の stat が、解析と同じほど時間を使ったため）。
    # save_yaml で書くと控え全体を捨てるので、生成の途中で増えたファイルも次に読むときには入る
    key = f"\0entities:{kind}"
    if key not in _read_cache:
        _read_cache[key] = [p for p in ENTITY_DIRS[kind].glob("*.yaml") if p.stat().st_size > 0]
    return [load_yaml(p) for p in _read_cache[key]]


def _numbered_files(kind: str, prefix: str) -> list[tuple[int, Path]]:
    """`<prefix>-<数字>.yaml` のファイルと、その番号（小さい順）。名前が合わないファイルは含めない：
    `.bak.yaml` 等の控えと、`prefix` の後ろにさらに区切りが続く別のIDのファイル（Task `DEV-XXX` の実行記録を探すとき、
    Task `DEV-XXX-NN` の実行記録 `EXEC-DEV-XXX-NN-01` は、`EXEC-DEV-XXX-` の後が数字だけではないので含めない）。"""
    pattern = re.compile(rf"^{re.escape(prefix)}-([0-9]+)$")
    found = []
    for path in ENTITY_DIRS[kind].glob(f"{prefix}-*.yaml"):
        m = pattern.match(path.stem)
        if m:
            found.append((int(m.group(1)), path))
    return sorted(found)


def _next_number(kind: str, prefix: str) -> int:
    """次の番号。件数ではなく最大番号＋1（欠番があっても、既存のファイルと衝突しない）。"""
    found = _numbered_files(kind, prefix)
    return found[-1][0] + 1 if found else 1


def _entity_ledger_kind(entity_id: str) -> str:
    """計画の要素のIDから、台帳の置き場所の種類（functional_units・tasks・test_cases）を決める。"""
    return ("functional_units" if entity_id.startswith("FU-") else "tasks" if entity_id.startswith(("DEV-", "TST-"))
            else "test_cases")


def _entity_ledger_path(entity_id: str) -> str:
    return f"ledger/{_entity_ledger_kind(entity_id)}/{entity_id}.yaml"
