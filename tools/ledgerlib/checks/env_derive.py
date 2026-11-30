"""環境の確認の導出。

「何を使うか」の正本は project_scope.yaml の test_runner.components（commands・test_env・shared_test_setup・requires）。
ここから、確認の項目を段ごとに組み立てる。判定はしない（項目の実行と判定は、セッション開始の Hook の check_items の1か所）。

段：
- presence（存在）：commands の各道具（起動の道具の後ろの、実際の道具）が起動できる・スクリプトのファイルがある・
  shared_test_setup の path がある。commands の無いコンポーネントは「未定義」（理由を env_checks_waiver に書けば除く）
- operation（動作）：test_collection を流す（lint・型検査は、存在で代える）。no_tests_exit_code（テストが0件のときの終了コード）も合格
- services（依存サービス）：test_env の出どころと requires.env の名前が、OS環境変数か cwd/.env で解決できる。requires.services（tcp）、
  requires.checks（終了コード0なら合格の汎用の項目）
- result（結果の取り方）：unit_test・integration_test のコマンドに {junit} がある（静的な確認）

手書きの environment_checks と、cwd と道具が同じ項目は、導出しない（手書きを優先）。

作業場所（cwd）がまだ無いコンポーネント：init-scope はプロジェクトのはじめに仮の src/<名前> を書き、作業場所はコーディング工程の
開発ルールで作られる。作業場所で動かす項目（道具の存在・スクリプト・共通の準備・テストの収集）は、道具ごとに出さず
「作業場所：まだありません」の1件にまとめる。セッション開始（skip_missing_workdir）は、そのコンポーネントを確かめない
（呼び出し側が、確かめていないことを注記で示す）。依存サービス・結果の取り方は、作業場所が無くても確かめる。
"""
from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from ledgerlib.scope import _load_env_file, _test_env

ENV_STAGES = ("presence", "operation", "services", "result")
ENV_STAGE_LABELS = {"presence": "存在", "operation": "動作", "services": "依存サービス", "result": "結果の取り方"}

# 変換器（test_references・symbol_index）は、ワークスペース直下で実行される（tools/adapter_conventions.md）
_ROOT_CWD_COMMANDS = ("test_references", "symbol_index")
# JUnit XML を出させるコマンド（{junit} を ledger.py が一時ファイルに置き換える）
_JUNIT_COMMANDS = ("unit_test", "integration_test")
# スクリプトのファイルとみなす拡張子（道具の名前がパスのとき）
_SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts")
_PYTHONS = ("python", "python3", "py")

Failure = tuple[str, str, str]   # (名前, 状況, 直し方)。Hook の check_items と同じ形


def _is_script(name: str) -> bool:
    return "/" in name or "\\" in name or name.lower().endswith(_SCRIPT_SUFFIXES)


def tool_of(argv: Iterable[object]) -> tuple[list[str], str] | None:
    """コマンドの、(道具を起動する引数の並び, 実際の道具の名前)。道具がスクリプトなら、名前はそのパス。
    起動の道具（npx・python -m・node・uv run）の後ろの引数を、実際の道具とする。取り出せない（python -c など）ときは None。"""
    args = [str(a) for a in argv]
    if not args:
        return None
    head = Path(args[0]).name.lower()
    head = head[:-4] if head.endswith((".exe", ".cmd")) else head
    if head in _PYTHONS:
        if len(args) >= 3 and args[1] == "-m":
            return args[:3], args[2]
        if len(args) >= 2 and not args[1].startswith("-"):
            return args[:2], args[1]
        return None
    if head == "npx":
        rest = [a for a in args[1:] if a != "--"]
        tool = next((a for a in rest if not a.startswith("-")), None)
        return (["npx", tool], tool) if tool else None
    if head == "node":
        return (args[:2], args[1]) if len(args) >= 2 and not args[1].startswith("-") else None
    if head == "uv" and len(args) >= 3 and args[1] == "run":
        return args[:3], args[2]
    return args[:1], args[0]


def _norm(cwd: str) -> str:
    return Path(cwd or ".").as_posix().rstrip("/") or "."


def _tool_key(cwd: str, argv: Iterable[object]) -> tuple[str, str] | None:
    """重複を比べる鍵（cwd, 実際の道具）。"""
    found = tool_of(argv)
    return (_norm(cwd), found[1].lower()) if found else None


def _version_argv(prefix: list[str], tool: str) -> list[str]:
    """道具の版を表示させるコマンド。npx は、手元に無い道具をダウンロードして通る（--no が無いとき）・npm 自身の版を返して通る
    （-- が無いとき）ため、`npx --no -- <道具> --version` にする（npm 10 で実測して確かめた）。"""
    if prefix[0] == "npx":
        return ["npx", "--no", "--", tool, "--version"]
    return [*prefix, "--version"]


def _resolves(name: str, cwd: Path) -> bool:
    """名前が、OS環境変数か cwd/.env で値を持つか（scope._test_env と同じ探す順。値は読むだけで、外へ出さない）。"""
    return bool(os.environ.get(name) or _load_env_file(cwd).get(name))


def _components(scope: dict) -> dict[str, dict]:
    components = ((scope or {}).get("test_runner") or {}).get("components") or {}
    return {k: v for k, v in components.items() if isinstance(v, dict)}


def _cwd(comp: dict) -> str:
    """コンポーネントの作業場所（書かれていなければワークスペース直下）。"""
    return str(comp.get("cwd") or ".")


# --skip-missing-workdir を --brief なしで使ったとき（check-env・check-adapters で共有）。全体の表示で黙って飛ばすと、全段の合格と読める
SKIP_NEEDS_BRIEF = "--skip-missing-workdir は --brief と一緒に使います（セッション開始の Hook 用。全体の確認では、作業場所が無いことも知らせます）"


def missing_workdirs(scope: dict, root: Path) -> list[str]:
    """作業場所（cwd）がまだ無いコンポーネントの名前（定義の順）。"""
    return [name for name, comp in _components(scope).items() if not (root / _cwd(comp)).is_dir()]


def derive(scope: dict, root: Path, stages: Iterable[str], *, report_undefined: bool = True,
           skip_missing_workdir: bool = False) -> tuple[list[dict], list[Failure]]:
    """(Hook の check_items に渡す項目, 実行せずに分かった不合格)。
    report_undefined：commands の無いコンポーネントを「未定義」と報告するか。run の前の確認では報告しない
    （未定義は、セッション開始と check-env が報告する。止める理由にはしない）。
    skip_missing_workdir：作業場所がまだ無いコンポーネントを確かめない（セッション開始）。"""
    wanted = set(stages)
    no_workdir = set(missing_workdirs(scope, root))
    workdir_stage = next((s for s in ("presence", "operation") if s in wanted), None)   # 「作業場所：まだありません」を出す段
    handwritten = {k for item in (scope or {}).get("environment_checks") or []
                   if isinstance(item, dict) and isinstance(item.get("run"), list)
                   for k in [_tool_key(str(item.get("cwd") or "."), item["run"])] if k}
    items: list[dict] = []
    failures: list[Failure] = []
    seen: set[tuple[str, str]] = set()
    for name, comp in _components(scope).items():
        cwd = _cwd(comp)
        commands = comp.get("commands") or {}
        where = f"project_scope.yaml の test_runner.components.{name}"
        has_workdir = name not in no_workdir
        if not has_workdir:
            if skip_missing_workdir:
                continue
            if workdir_stage:
                failures.append((f"{name}：作業場所", f"まだありません（{_norm(cwd)}）",
                                 f"作業場所を作る（コーディング工程の開発ルールのディレクトリ構成で決める。init-scope が書いた cwd は仮）。"
                                 f"場所が違うときは {where}.cwd を直す。道具の確認は、作業場所ができてから行う"))
        if "presence" in wanted:
            if report_undefined and not commands and not str(comp.get("env_checks_waiver") or "").strip():
                failures.append((f"{name}：使う道具", "未定義（commands がありません）",
                                 f"{where}.commands に検証のコマンドを書く。用意しない場合は env_checks_waiver に理由を書く"))
            for kind, argv in commands.items() if has_workdir else ():
                if not isinstance(argv, list):
                    continue
                run_cwd = "." if kind in _ROOT_CWD_COMMANDS else cwd
                found = tool_of(argv)
                if not found:
                    continue
                prefix, tool = found
                if _is_script(tool):
                    if not (root / run_cwd / tool).is_file():
                        failures.append((f"{name}：{tool}（存在）", f"{kind} のスクリプトがありません（{run_cwd} からの相対）",
                                         f"{where}.commands.{kind} のパスを確かめる"))
                    prefix, tool = prefix[:1], prefix[0]        # スクリプトを動かす起動の道具（node・python）の存在を確かめる
                # 道具は、コンポーネントの作業場所で確かめる（変換器も、実行はワークスペース直下だが、実行ファイルは作業場所の .venv から引く。
                # adapters._run_adapter_raw）
                key = (_norm(cwd), tool.lower())
                if key in handwritten or key in seen:
                    continue
                seen.add(key)
                items.append({"name": f"{name}：{tool}（存在）", "cwd": cwd, "run": _version_argv(prefix, tool),
                              "fix": f"{tool} を入れる（環境構築・実行手順）。使うコマンドは {where}.commands"})
            for entry in (comp.get("shared_test_setup") or []) if has_workdir else ():
                path = entry.get("path") if isinstance(entry, dict) else None
                if not isinstance(path, str) or not path.strip():
                    failures.append((f"{name}：テストの共通の準備", "宣言の形が違います（path がありません）",
                                     f"{where}.shared_test_setup の各項目に path を書く"))
                elif not (root / cwd / path).is_file():
                    failures.append((f"{name}：テストの共通の準備（{path}）", "ファイルがありません",
                                     f"共通の準備を作るか、{where}.shared_test_setup の宣言を直す"))
        requires = comp.get("requires") or {}
        if "operation" in wanted and has_workdir and isinstance(commands.get("test_collection"), list):
            item = {"name": f"{name}：テストの収集（動作）", "cwd": cwd, "run": [str(a) for a in commands["test_collection"]],
                    "timeout": 120, "fix": f"収集の失敗を直す（{where}.commands.test_collection を手で流して確かめる）"}
            # test_env を値に解決して渡す（解決は scope._test_env の1か所。解決できない名前は、services の段が報告する）
            full = _test_env(root / cwd, comp) or {}
            env = {str(k): full[str(k)] for k in comp.get("test_env") or {} if str(k) in full}
            if env:
                item["env"] = env
            # テストがまだ無いときの終了コード（言語プロファイルから init-scope が写す。pytest は5）。収集が動いたことは確かめられたので合格に数える
            no_tests = comp.get("no_tests_exit_code")
            if no_tests is not None:
                if isinstance(no_tests, int) and not isinstance(no_tests, bool) and no_tests != 0:
                    item["ok_exit_codes"] = [no_tests]
                else:
                    failures.append((f"{name}：テストの収集（動作）", "no_tests_exit_code は0以外の整数にしてください",
                                     f"{where}.no_tests_exit_code を直す（pytest は5。言語プロファイル tools/env_profiles を参照）"))
            items.append(item)
        if "services" in wanted:
            names = [(str(source), "test_env") for source in (comp.get("test_env") or {}).values()]
            names += [(str(n), "requires.env") for n in requires.get("env") or []]
            for env_name, origin in names:
                if not _resolves(env_name, root / cwd):
                    failures.append((f"{name}：環境変数 {env_name}", f"OS環境変数にも {cwd}/.env にもありません（{origin}）",
                                     f"{cwd}/.env か OS環境変数に {env_name} を設定する（値は秘密。リポジトリに書かない）"))
            for i, svc in enumerate(requires.get("services") or []):
                if isinstance(svc, dict) and isinstance(svc.get("tcp"), dict):
                    items.append({"name": str(svc.get("name") or f"{name}：サービス{i + 1}"), "tcp": svc["tcp"], "fix": str(svc.get("fix") or "")})
            for check in requires.get("checks") or []:
                if isinstance(check, dict):
                    items.append({**check, "cwd": str(check.get("cwd") or cwd)})
        if "result" in wanted:
            for kind in _JUNIT_COMMANDS:
                argv = commands.get(kind)
                if isinstance(argv, list) and not any("{junit}" in str(a) for a in argv):
                    failures.append((f"{name}：{kind} の結果（結果の取り方）", "コマンドに {junit} がありません（テストごとの結果を読めません）",
                                     f"{where}.commands.{kind} に、JUnit XML の出力先として {{junit}} を書く"))
    return items, failures
