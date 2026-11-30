"""言語別アダプタ（テストの参照・シンボルの索引）の実行と検査、完了チェック（lint・型・テスト）の実行。"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from ledgerlib.checks.env_derive import SKIP_NEEDS_BRIEF, missing_workdirs
from ledgerlib.domain.evidence import _find_test_case_matches
from ledgerlib.domain.feature import _blind_worker, _is_retrofit, _task_scope_paths
from ledgerlib.domain.gates import _awaiting_test_case_ids, _awaiting_test_files
from ledgerlib.gitops import _commit_exists, _git_text, _run_tree
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _junit_cases, _load_project_scope, _matches_any, _product_files, _resolve_component, _resolve_executable, _scope_components, _test_env, _walk_files
from ledgerlib.store import load_rules, load_yaml, validate_against_schema
from ledgerlib.vocab import _JUNIT_PLACEHOLDER, _TEST_CHECKS, _TEST_RESULT_CHECKS


ADAPTER_KINDS = ("test_references", "symbol_index")


_ADAPTER_SCHEMAS = {"test_references": "test_references_result", "symbol_index": "symbol_index_result"}

# symbol_index の署名の先頭に付く、非同期の関数の印（規約：tools/adapter_conventions.md の symbol_index）
_ASYNC_MARK = "async "


def _adapter_waiver(component: dict) -> str:
    return str(component.get("code_checks_waiver") or "").strip()


def _adapter_status(component: dict) -> dict[str, str]:
    """変換器の種類ごとの状態：set（コマンドがある）／waived（用意しない理由が書かれている）／missing。"""
    commands = component.get("commands") or {}
    waived = bool(_adapter_waiver(component))
    return {k: "set" if commands.get(k) else "waived" if waived else "missing" for k in ADAPTER_KINDS}


def _run_adapter(name: str, component: dict, kind: str, files: list[str], root: Path | None = None) -> tuple[dict | None, str | None]:
    """変換器を、ワークスペース直下（rootを指定すれば、そこ）で、ファイルのパスを引数に付けて実行し、共通の形のJSONを返す。
    失敗は、理由を返す（失敗を「問題なし」にしない）。"""
    proc, error = _run_adapter_raw(name, component, kind, files, root)
    if error:
        return None, error
    if proc.returncode != 0:
        return None, f"{name}: {kind}が失敗しました（終了コード{proc.returncode}）: {(proc.stderr or proc.stdout)[-500:].strip()}"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        return None, f"{name}: {kind}の出力がJSONではありません: {e}"
    errors = validate_against_schema(data, _ADAPTER_SCHEMAS[kind], kind)
    if errors:
        return None, f"{name}: {kind}の出力が共通の形ではありません: " + "; ".join(errors[:3])
    return data, None


def _run_adapter_raw(name: str, component: dict, kind: str, files: list[str], root: Path | None = None):
    command = (component.get("commands") or {}).get(kind)
    if not command:
        return None, f"{name}: {kind}が未設定です"
    argv = [str(a) for a in command]
    argv[0] = _resolve_executable(REPO_ROOT / str(component.get("cwd", ".")), argv[0])   # .venvは、コンポーネントの作業場所のものを使う
    if root is not None:
        # 別の場所（過去のcommitの内容を取り出した場所）を、ワークスペース直下として読ませる。変換器の道具そのもの（scripts/…）は、今の作業ツリーのものを使う
        argv = argv[:1] + [str(REPO_ROOT / a) if (REPO_ROOT / a).is_file() else a for a in argv[1:]]
    # 標準出力はUTF-8で読む。Windowsのパイプは、Pythonの既定がcp932になり、日本語が化けるため、変換器がPythonのときの助けとして渡す
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if root is not None:
        # 取り出した場所には依存（node_modules等）が無いので、依存の入っているコンポーネントの作業場所を渡す（tools/adapter_conventions.md）
        env["LEDGER_TOOLCHAIN_ROOT"] = str(REPO_ROOT / str(component.get("cwd", ".")))
    try:
        # 上限で、起動した子のプロセスまで止める（subprocess.run は、孫が出力を開いたままだと、上限を過ぎても戻らない）
        return _run_tree(argv + files, cwd=root or REPO_ROOT, env=env, timeout=300), None
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{name}: {kind}を実行できませんでした: {e}"


def _base_public_names(name: str, component: dict, paths: list[str], base_revision: str) -> tuple[set[tuple[str, str]] | None, str | None]:
    """基準のcommitの時点で、paths（ワークスペース直下からの相対パス）にあった公開の名前（symbol_index）を、(パス, 名前)の集合で返す。
    その時点に無いファイルは、集合に何も足さない（新しいファイル）。読めないとき（commitが無い・変換器が未設定・実行の失敗）は、
    集合でなく理由を返す（呼び出し側が、「無い」として扱わないため）。"""
    if not _commit_exists(base_revision):
        return None, f"基準のcommit {base_revision} がこのリポジトリにありません"
    with tempfile.TemporaryDirectory(prefix="base_public_names_") as tmp:
        root = Path(tmp)
        present = []
        for path in paths:
            rc, text = _git_text("show", f"{base_revision}:{path}")
            if rc != 0:
                continue
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="")
            present.append(path)
        if not present:
            return set(), None
        data, error = _run_adapter(name, component, "symbol_index", present, root)
        if error:
            return None, error
        return {(s["path"], s["name"]) for s in data["symbols"]}, None


_DEFAULT_SYMBOL_KINDS = "function,component,class"


def _build_symbols(scope: dict, kinds: set[str], only: list[str] | None) -> tuple[str | None, str | None]:
    """公開要素の一覧（Markdown）を作る。返す値は(一覧, エラー)。変換器が失敗したら、一覧は作らない。"""
    notes, rows = [], []
    for name, component in _scope_components(scope).items():
        status = _adapter_status(component)["symbol_index"]
        if status == "waived":
            notes.append(f"- {name}：載っていません（symbol_indexは用意しない。理由：{_adapter_waiver(component)}）")
            continue
        if status == "missing":
            notes.append(f"- {name}：載っていません（symbol_indexが未設定）")
            continue
        files = _product_files(scope, component, only)
        if not files:
            continue
        data, error = _run_adapter(name, component, "symbol_index", files)
        if error:
            return None, error
        for s in sorted(data["symbols"], key=lambda s: (s["path"], s["name"])):
            if kinds and s["kind"] not in kinds:
                continue
            sig = s.get("signature") or ""
            mark = ""
            if sig.startswith(_ASYNC_MARK):   # 非同期の印（規約：tools/adapter_conventions.md）は、名前の前に出す
                mark, sig = _ASYNC_MARK, sig[len(_ASYNC_MARK):]
            shown = mark + (f"{s['name']}{sig}" if sig.startswith("(") else (f"{s['name']} {sig}" if sig else s["name"]))
            summary = f"  # {s['summary']}" if s.get("summary") else ""
            rows.append(f"{s['path']}: {shown}{summary}")
    head = ["公開されている要素の一覧（既存の部品。使えるものは作り直さない）"]
    if notes:
        head += ["一覧に載っていないコンポーネント（確かめられていない範囲）："] + notes
    return "\n".join(head) + "\n\n" + ("\n".join(rows) if rows else "（該当する要素はありません）"), None


def cmd_symbols(args: argparse.Namespace) -> int:
    """公開要素の一覧を、案件の変換器（symbol_index）で作る。計画（dev-planner・plan-adversary）の依頼文に渡して、既存の部品の作り直しを防ぐ。"""
    scope = _load_project_scope()
    if scope is None or not _scope_components(scope):
        print("エラー: project_scope.yaml の test_runner.components がありません（コンポーネントごとに symbol_index を設定します）", file=sys.stderr)
        return 1
    kinds = set() if args.kinds == "all" else {k.strip() for k in args.kinds.split(",") if k.strip()}
    text, error = _build_symbols(scope, kinds, [p.replace("\\", "/") for p in args.path or []] or None)
    if error:
        print(f"エラー: {error}", file=sys.stderr)
        return 1
    out_path = REPO_ROOT / "runs" / "reports" / "symbols.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"（{len(text)}文字。依頼文に入れるには大きいときは、--path で対象のディレクトリに絞る。保存先：{out_path.relative_to(REPO_ROOT).as_posix()}）", file=sys.stderr)
    return 0


def _symbols_for_prompt() -> tuple[str, str | None]:
    """依頼文に入れる、公開要素の一覧と、作れなかった理由。変換器が1つも設定されていなければ、空の一覧で理由も無い。"""
    scope = _load_project_scope()
    if scope is None or not any(_adapter_status(c)["symbol_index"] == "set" for c in _scope_components(scope).values()):
        return "", None
    text, error = _build_symbols(scope, {k for k in _DEFAULT_SYMBOL_KINDS.split(",")}, None)
    return text or "", error


def _symbols_text_for_prompt() -> str:
    """計画の敵対検証の依頼文に入れる、公開要素の一覧。変換器が1つも設定されていなければ空。失敗したときは、警告して空（一覧なしで続ける）。"""
    text, error = _symbols_for_prompt()
    if error:
        print(f"警告: 公開要素の一覧を作れませんでした（一覧なしで続けます）: {error}", file=sys.stderr)
        return ""
    return text or ""


def _extension_summary(component: dict, limit: int = 4) -> str:
    cwd = REPO_ROOT / str(component.get("cwd", "."))
    if not cwd.is_dir():
        return "（作業場所がありません）"
    counts: dict[str, int] = {}
    for path in _walk_files(cwd):
        counts[path.suffix or "（拡張子なし）"] = counts.get(path.suffix or "（拡張子なし）", 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:limit]
    return "、".join(f"{ext} {n}" for ext, n in top) or "（ファイルなし）"


def _adapter_problems(skip_missing_workdir: bool = False) -> list[str]:
    """設定済み・用意しない理由つきのどちらでもない、変換器の一覧（コンポーネントごと）。project_scope.yamlが無い・コンポーネントが無いときは空。
    skip_missing_workdir：作業場所がまだ無いコンポーネントを確かめない（セッション開始。基準は check-env と同じ missing_workdirs）。"""
    problems = []
    scope = _load_project_scope()
    skipped = set(missing_workdirs(scope or {}, REPO_ROOT)) if skip_missing_workdir else set()
    for name, component in _scope_components(scope).items():
        if name in skipped:
            continue
        missing = [k for k, v in _adapter_status(component).items() if v == "missing"]
        if missing:
            problems.append(f"{name}：{'・'.join(missing)}が未設定（作業場所のファイル：{_extension_summary(component, 3)}）")
    return problems


def cmd_check_adapters(args: argparse.Namespace) -> int:
    """プロジェクトのはじめに、言語に対応する変換器（test_references・symbol_index）が、コンポーネントごとに用意されているかを確かめる（読むだけ）。
    用意しない場合は、コンポーネントに code_checks_waiver（理由）を書く。"""
    scope = _load_project_scope()
    if scope is None:
        print("エラー: project_scope.yaml がありません。先に tools/project_scope.template.yaml から作ってください", file=sys.stderr)
        return 1
    components = _scope_components(scope)
    if not components:
        print("コンポーネントが定義されていません（project_scope.yaml の test_runner.components）。"
              "言語ごとの変換器を確かめるには、先にコンポーネント（backend・frontend等）を定義してください")
        return 1
    if args.skip_missing_workdir and not args.brief:    # 全体の表示で黙って飛ばさない
        print(f"エラー: {SKIP_NEEDS_BRIEF}", file=sys.stderr)
        return 1
    problems = _adapter_problems(args.skip_missing_workdir)
    if args.brief:
        for p in problems:
            print(p)
        return 1 if problems else 0
    labels = {"set": "設定済み", "missing": "未設定"}
    for name, component in components.items():
        status = _adapter_status(component)
        shown = "　".join(f"{k}：{labels.get(v) or '用意しない（' + _adapter_waiver(component) + '）'}" for k, v in status.items())
        print(f"{name}　{shown}　［作業場所のファイル：{_extension_summary(component)}］")
    if problems:
        print("\n言語に対応する変換器が足りません。次のどちらかを行ってください：")
        print("  1. 変換器を用意して、project_scope.yaml の test_runner.components.<コンポーネント>.commands に test_references・symbol_index を設定する")
        print("     （規約と適合テスト：tools/adapter_conventions.md、ledger.py adapter-test）")
        print("  2. 用意しない場合は、コンポーネントに code_checks_waiver: \"<理由>\" を書く（契約の照合・公開関数の一覧を飛ばして、レビュアーが代わりに見る）")
        return 1
    print("\nすべてのコンポーネントで、変換器が設定済み、または用意しない理由が書かれています")
    return 0


def _adapter_start_gate() -> tuple[str, list[str]]:
    """Featureの着手の前の確認。返す値は(ok・warn・block, メッセージ)。project_scope.yamlが無い・コンポーネントが無いときは確かめない。"""
    problems = _adapter_problems()
    if not problems:
        return "ok", []
    rules = load_rules()
    required_from = (rules.get("adapter_check") or {}).get("required_from_process_version")
    current = int((rules.get("process") or {}).get("current_version", 0))
    messages = ["言語に対応する変換器が、次のコンポーネントで用意されていません："] + [f"  - {p}" for p in problems] + [
        "  用意するか、用意しない理由（code_checks_waiver）を書いてください（確認：ledger.py check-adapters）"]
    return ("block" if required_from and current >= int(required_from) else "warn"), messages


def _adapter_path_errors(data: dict, kind: str) -> list[str]:
    """出力のパスが、ワークスペース直下からの相対パス（/区切り）か。"""
    paths = ([s["path"] for s in data["symbols"]] if kind == "symbol_index"
             else [f["file"] for f in data["files"]] + [i["path"] for f in data["files"] for i in f["imports"]])
    return sorted({f"相対パス（ワークスペース直下から、/区切り）でありません: {p}" for p in paths
                   if p.startswith("/") or "\\" in p or re.match(r"^[A-Za-z]:", p)})


def cmd_adapter_test(args: argparse.Namespace) -> int:
    """変換器が規約を満たすかを、案件の正解データ（入力と期待する出力）で確かめる。言語を持たない。
    正解データは、ディレクトリの *.yaml（inputs：ファイルのパスの一覧、expected：共通の形の期待する出力）。"""
    scope = _load_project_scope()
    component = _scope_components(scope).get(args.component) if scope else None
    if component is None:
        print(f"エラー: project_scope.yaml の test_runner.components に「{args.component}」がありません", file=sys.stderr)
        return 1
    if not (component.get("commands") or {}).get(args.kind):
        print(f"エラー: {args.component} の {args.kind} が未設定です（project_scope.yaml）", file=sys.stderr)
        return 1
    fixtures_dir = Path(args.fixtures)
    fixtures = sorted(fixtures_dir.glob("*.yaml")) if fixtures_dir.is_dir() else []
    if not fixtures:
        print(f"エラー: 正解データ（*.yaml）が見つかりません: {fixtures_dir}", file=sys.stderr)
        return 1
    failed = 0
    for fx in fixtures:
        spec = load_yaml(fx) or {}
        inputs, expected = list(spec.get("inputs") or []), spec.get("expected") or {}
        data, error = _run_adapter(args.component, component, args.kind, inputs)
        problems: list[str] = [error] if error else []
        if data is not None:
            problems += _adapter_path_errors(data, args.kind)
            if args.kind == "symbol_index":
                got, want = {(s["path"], s["name"], s["kind"]) for s in data["symbols"]}, {(s["path"], s["name"], s["kind"]) for s in expected.get("symbols") or []}
            else:
                got = {(f["file"], i["path"], i.get("name")) for f in data["files"] for i in f["imports"]} | {(f["file"], "marker", m) for f in data["files"] for m in f["markers"]}
                want = ({(f["file"], i["path"], i.get("name")) for f in expected.get("files") or [] for i in f.get("imports") or []}
                        | {(f["file"], "marker", m) for f in expected.get("files") or [] for m in f.get("markers") or []})
                # 任意の項目（uses・reloads）は、正解データが書いたものだけを比べる（書いていない既存の正解データは、そのまま合格する）
                declared_uses = {(f["file"], i["path"], i.get("name")) for f in expected.get("files") or [] for i in f.get("imports") or [] if "uses" in i}
                declared_reloads = {f["file"] for f in expected.get("files") or [] if "reloads" in f}
                want |= {(f["file"], "use", i["path"], i.get("name"), u) for f in expected.get("files") or [] for i in f.get("imports") or []
                         if (f["file"], i["path"], i.get("name")) in declared_uses for u in i.get("uses") or []}
                want |= {(f["file"], "reload", p) for f in expected.get("files") or [] if f["file"] in declared_reloads for p in f.get("reloads") or []}
                got |= {(f["file"], "use", i["path"], i.get("name"), u) for f in data["files"] for i in f["imports"]
                        if (f["file"], i["path"], i.get("name")) in declared_uses for u in i.get("uses") or []}
                got |= {(f["file"], "reload", p) for f in data["files"] if f["file"] in declared_reloads for p in f.get("reloads") or []}
            problems += [f"漏れ（期待したのに出ない）: {x}" for x in sorted(want - got, key=str)] + [f"余分（期待に無い）: {x}" for x in sorted(got - want, key=str)]
        # 読めないファイルを、黙って飛ばさない（飛ばすと「問題なし」と区別できない）
        if inputs and not error:
            first = Path(inputs[0])
            probe = f"{(first.parent / (first.stem + '__no_such_file__' + first.suffix)).as_posix()}"
            proc, run_error = _run_adapter_raw(args.component, component, args.kind, [probe])
            if run_error:
                problems.append(run_error)
            elif proc.returncode == 0:
                problems.append("読めないファイルを黙って飛ばしています（規約：標準エラーに書いて、終了コード非0で終わる）")
        print(f"{'不合格' if problems else '合格'}：{fx.name}")
        for p in problems:
            print(f"    - {p}")
        failed += bool(problems)
    print(f"\n{'不合格' if failed else '合格'}：{len(fixtures) - failed}/{len(fixtures)}件")
    return 1 if failed else 0


def _filter_scope_suffixes(paths: list[str], cwd: Path, suffixes: list[str] | None) -> list[str]:
    """担当範囲のうち、チェックが扱うファイルだけを残す（lint・型検査のコマンドに、設定ファイル等の
    ソースでないファイルを渡すと、そのツールが失敗するため）。suffixesが未設定なら絞らない。ディレクトリは残す。"""
    if not suffixes:
        return paths
    return [p for p in paths if (cwd / p).is_dir() or any(p.endswith(sfx) for sfx in suffixes)]


def _excuse_awaiting_failures(task: dict, passed: bool | None, desc: str, statuses: dict[str, str],
                              cwd_rel: str = "") -> tuple[bool | None, str]:
    """Dev Taskのテスト実行が失敗したとき、失敗がすべて「他の未完了Dev Taskが担当するもの」なら合格とする。担当の見分け方は2つ：
    (1) テスト名のTest Case ID、(2) テストファイル（他の未完了Dev Taskと対のTest Taskのallowed_scope。名前にIDが無い既存のテストを
    先行のTest Taskが更新したものも拾う）。cwd_relは、テストの結果のパス（コンポーネントの実行場所からの相対）を、ワークスペース直下からの
    パスにするための、コンポーネントの実行場所。それ以外の失敗（完了済みの実装の退行、どの担当にも当たらないテスト、収集エラー、
    自分と対のTest Taskのファイル）が1件でもあれば不合格のまま。"""
    if passed is None:
        return passed, desc
    failing = [n for n, st in statuses.items() if st in {"FAILED", "ERROR"}]
    if not failing:
        return passed, desc
    awaiting = _awaiting_test_case_ids(task)
    awaited_files, own_files = _awaiting_test_files(task)
    base = cwd_rel.replace("\\", "/").strip("/")
    base = "" if base == "." else base

    def awaited_by_file(node: str) -> bool:
        if "::" not in node:                   # ファイル単位の失敗（収集の失敗）は、構文・取り込みの誤りを隠さないため除外しない
            return False
        rel = node.split("::", 1)[0].replace("\\", "/").removeprefix("./")
        full = f"{base}/{rel}" if base else rel
        return _matches_any(full, awaited_files) and not _matches_any(full, own_files)

    unexcused = [n for n in failing if not (any(_find_test_case_matches(tc, {n}) for tc in awaiting) or awaited_by_file(n))]
    if unexcused:
        return passed, desc + f"\n    担当外Taskの期待された失敗ではないもの: {len(unexcused)}件（例: {unexcused[0]}）"
    return True, desc + f"\n    失敗{len(failing)}件はすべて、他の未完了Dev Taskが担当するテスト（Test Case・テストファイル。期待された失敗）のため除外"


class CheckTimeout(RuntimeError):
    """検査のコマンド（completion_checks等）が、時間の上限までに終わらなかった。
    Workerの実装の誤りとは限らない（テストがimportの途中で固まる等の環境の問題がある）ため、Taskの状態・記録を変えずに止める。"""


class CheckUnavailable(RuntimeError):
    """completion_checks の検査を実行できなかった（コマンドが無い・project_scope.yaml の定義が無い・足りない）。
    合否が分からないものを不合格（failed・試行を1回使う）にせず、時間切れと同じく、Taskの状態・記録を変えずに止める。"""


DEFAULT_CHECK_TIMEOUT_SEC = 1800


def _check_timeout(component: dict, check: str) -> int:
    """検査のコマンドの時間の上限（秒）。project_scope.yaml のコンポーネントの check_timeouts が優先、
    無ければ ledger_rules.yaml の checks.timeout_sec、無ければ既定値。"""
    per_check = (component.get("check_timeouts") or {}).get(check)
    if per_check:
        return int(per_check)
    return int((load_rules().get("checks") or {}).get("timeout_sec") or DEFAULT_CHECK_TIMEOUT_SEC)


def _run_check(cwd: Path, component: dict, check: str, extra_args: list[str] | None = None) -> tuple[bool | None, str, dict[str, str]]:
    """1つのcheckを実行する。戻り値：(exit=0か／実行できなければNone, 説明, テストごとの結果)。
    extra_argsはコマンドの末尾に足す（lint・type_checkをTaskの担当範囲に絞るとき）。"""
    passed, desc, statuses, _output = _run_check_full(cwd, component, check, extra_args)
    return passed, desc, statuses


def _run_check_full(cwd: Path, component: dict, check: str, extra_args: list[str] | None = None, *,
                    resolve_from: Path | None = None, timeout: int | None = None,
                    failures: list[dict] | None = None) -> tuple[bool | None, str, dict[str, str], str]:
    """_run_checkと同じ。4つ目の戻り値は、コマンドの出力（標準出力・標準エラー。失敗の仕分けの確認が使う）。
    resolve_from：実行ファイル（.venv）と test_env（.env）を探す場所。省くと cwd（隔離した作業ツリーで動かすとき、主の作業ツリーを渡す）。
    timeout：時間の上限（秒）。省くと検査の既定。
    failures：渡すと、JUnit XML の落ちたテストを {test, message, detail} で足す。JUnit XML を読めなければ None を1つ足す。"""
    spec = (component.get("commands") or {}).get(check)
    if not spec:
        return None, f"{check}: project_scope.yaml の commands に定義がありません（実行できない）", {}, ""
    cmd = [str(a) for a in spec]
    if extra_args:
        # 絞り込み：全体を指す「.」を、担当範囲のパスに置き換える
        cmd = [a for a in cmd if a != "."] + list(extra_args)
    junit_path = None
    if check in _TEST_RESULT_CHECKS:
        if not any(_JUNIT_PLACEHOLDER in a for a in cmd):
            return None, f"{check}: コマンドに {_JUNIT_PLACEHOLDER}（JUnit XMLの出力先）がありません（テストごとの結果を読めない）", {}, ""
        fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="ledger-junit-")
        os.close(fd)
        os.unlink(tmp)  # 出力が無かったことを区別できるよう、空ファイルを残さない
        junit_path = Path(tmp)
        cmd = [a.replace(_JUNIT_PLACEHOLDER, str(junit_path)) for a in cmd]
    base = resolve_from or cwd
    cmd[0] = _resolve_executable(base, cmd[0])
    env = _test_env(base, component) if check in _TEST_CHECKS else None
    timeout = timeout or _check_timeout(component, check)
    # 途中経過：何を、いつから、どこまで待つか（長い検査が、止まっているのか遅いのかを外から見分けるため）。
    # 標準出力は機械が読むコマンドがあるため、標準エラーに出す
    print(f"      実行中：{check}（{datetime.datetime.now().strftime('%H:%M:%S')} 開始、上限 {timeout}秒）",
          file=sys.stderr, flush=True)
    try:
        # 上限で、起動した子のプロセスまで止める。subprocess.run は、直接の子を止めた後、孫（テストが起動した
        # サーバー等）が出力を開いたままだと、上限を過ぎても戻らない（Windowsで確かめた）
        result = _run_tree(cmd, cwd=cwd, env=env, timeout=timeout)
    except FileNotFoundError:
        return None, f"{check}: コマンド未導入（{' '.join(cmd)}）", {}, ""
    except subprocess.TimeoutExpired:
        if junit_path is not None and junit_path.exists():
            junit_path.unlink()
        raise CheckTimeout(f"{check}（{' '.join(cmd)}、実行場所 {cwd}）が、上限の{timeout}秒までに終わりませんでした") from None
    statuses: dict[str, str] = {}
    note = ""
    if junit_path is not None:
        if junit_path.exists():
            cases = _junit_cases(junit_path)
            statuses = {node: status for node, status, _, _ in cases or []}
            if failures is not None:
                failures.extend([{"test": node, "message": message, "detail": detail}
                                 for node, status, message, detail in cases if status in ("FAILED", "ERROR")]
                                if cases is not None else [None])
            junit_path.unlink()
        else:
            note = "（JUnit XMLが出力されなかった）"
            if failures is not None:
                failures.append(None)
    desc = f"{check}（{' '.join(cmd)}）: exit={result.returncode}{note}"
    # 失敗したテストの名前と、出力の末尾を残す（最後の1行だけでは、どのテストが落ちたか追えず、同じテストを単独で再実行していた）。
    # 最後の行は、今までどおり標準出力の最後の行（レビューパックが、最後の行を不合格の理由として使う）
    failed = sorted(n for n, st in statuses.items() if st in {"FAILED", "ERROR"})
    if failed:
        shown = failed[:_FAILED_TESTS_SHOWN]
        desc += (f"\n    失敗したテスト（{len(failed)}件）：" + "、".join(shown)
                 + (f" ほか{len(failed) - len(shown)}件" if len(failed) > len(shown) else ""))
    if result.returncode != 0 and result.stdout.strip():
        desc += "".join("\n    " + line for line in result.stdout.strip().splitlines()[-_OUTPUT_TAIL_LINES:])
    return result.returncode == 0, desc, statuses, (result.stdout or "") + (getattr(result, "stderr", "") or "")


_FAILED_TESTS_SHOWN = 20    # 失敗したテストの名前を、検査の説明に出す件数の上限


_OUTPUT_TAIL_LINES = 15     # 不合格の検査の説明に出す、標準出力の末尾の行数


def _rerun_completion_checks(task: dict, cwd_override: str | None) -> tuple[bool, list[str], dict[str, str]]:
    """completion_checksを、案件側の設定（project_scope.yaml）のコマンドで再実行する。
    3つ目の戻り値は、テストごとの結果（JUnit XMLから読んだもの）で、_check_checklistがTest Case IDの照合に使う。"""
    checks = task.get("completion_checks") or []
    is_test_task = task["id"].startswith("TST-")
    if not checks and not is_test_task:
        return True, ["completion_checksが指定されていません（スキップ）"], {}

    comp_name, component, err = _resolve_component(task)
    if err:
        return False, [err], {}
    cwd = Path(cwd_override) if cwd_override else REPO_ROOT / component.get("cwd", ".")
    if not cwd.is_dir():
        return False, [f"実行ディレクトリが存在しません: {cwd}（component={comp_name}。実装がまだ無い可能性）"], {}

    detail = [f"component: {comp_name}（{cwd}）"]
    ok = True
    statuses: dict[str, str] = {}
    scoped_checks = set(component.get("task_scoped_checks") or [])
    # テストを見ないWorker（版3のFeatureのDev Task）の確認は、自分の担当範囲だけ。対のテストファイルは、別に静的検査する
    scope_part = "own" if _blind_worker(task) else "all"
    for check in checks:
        extra_args: list[str] = []
        if check in scoped_checks:
            extra_args = _filter_scope_suffixes(
                _task_scope_paths(task, cwd, check, part=scope_part), cwd, component.get("task_scoped_suffixes"))
        passed, desc, st = _run_check(cwd, component, check, extra_args)
        if passed is None:
            raise CheckUnavailable(desc)
        if not passed and check in _TEST_RESULT_CHECKS and not is_test_task and not _is_retrofit(task):
            passed, desc = _excuse_awaiting_failures(task, passed, desc, st, str(component.get("cwd") or ""))
        statuses.update(st)
        detail.append(desc)
        ok = ok and bool(passed)

    # Test Taskは、テストを実際に実行して結果を読む（テスト先行なら「失敗すること」、
    # 後付けなら「通ること」を_check_checklistがTest Caseごとに確認する。exit codeは合否に使わない）。
    if is_test_task and not any(c in _TEST_RESULT_CHECKS for c in checks):
        passed, desc, st = _run_check(cwd, component, "unit_test")
        statuses.update(st)
        if passed is None:
            raise CheckUnavailable(desc)
        detail.append(desc + "（Test Taskの結果確認のための実行。exit codeは合否に使わない）")
    return ok, detail, statuses
