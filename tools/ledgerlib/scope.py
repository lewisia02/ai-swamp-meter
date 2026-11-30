"""案件の構成の土台：project_scope.yaml・テストの実行の設定、検査コマンドの実行の土台、Claude Code の会話記録の場所。"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import yaml

from ledgerlib.paths import POLICY_FILE, PROJECT_SCOPE_FILE, REPO_ROOT
from ledgerlib.store import load_yaml
from ledgerlib.vocab import _ADAPTER_SKIP_DIRS


def _claude_project_dir() -> Path | None:
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "projects"
    project_dir = base / re.sub(r"[^A-Za-z0-9]", "-", str(REPO_ROOT))
    return project_dir if project_dir.is_dir() else None


def _session_id_of(execution: dict) -> str | None:
    match = re.search(r"session_id=([0-9a-fA-F-]+)", str(execution.get("transcript_ref") or ""))
    return match.group(1) if match else None


def _matches_any(path: str, patterns: list[str]) -> bool:
    import fnmatch
    return any(fnmatch.fnmatch(path, pat) or path == pat for pat in patterns)


def _venv_bin(cwd: Path, name: str) -> str:
    """cwd配下に.venvがあれば、その中の実行ファイルの絶対パスを返す。無ければbareの名前のまま返す
    （PATH上のものを使う。無ければ後続のsubprocess.runがFileNotFoundErrorを出す）。"""
    for sub in ("Scripts", "bin"):  # Windows / POSIX
        candidate = cwd / ".venv" / sub / (f"{name}.exe" if sub == "Scripts" else name)
        if candidate.exists():
            return str(candidate)
    return name


def _env_file(cwd: Path) -> Path:
    """コンポーネントの環境のファイル（cwd/.env。git の外に置く値の出どころ）。"""
    return cwd / ".env"


def _load_env_file(cwd: Path) -> dict[str, str]:
    """cwd/.env を簡易パースする（python-dotenv非依存。KEY=VALUE形式のみ対応）。"""
    env_path = _env_file(cwd)
    result: dict[str, str] = {}
    if not env_path.exists():
        return result
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        result[key.strip()] = value.strip()
    return result


def load_test_runner() -> dict:
    """案件側の設定（project_scope.yaml の test_runner）を読む。
    どのコマンドをどのディレクトリで実行するかは案件ごとに違うため、ledger.pyには持たない。"""
    if not PROJECT_SCOPE_FILE.exists():
        return {}
    data = load_yaml(PROJECT_SCOPE_FILE) or {}
    return data.get("test_runner") or {}


def load_headless_env_extra() -> list[str]:
    """案件ごとに、claude -p の子へ渡す環境変数の名前を足す（project_scope.yaml の headless_env_extra。書式は
    ledger_rules.yaml の headless_execution.env_allowlist と同じ）。無ければ空。基本の一覧は案件に依らないため ledger_rules.yaml に持つ。"""
    if not PROJECT_SCOPE_FILE.exists():
        return []
    data = load_yaml(PROJECT_SCOPE_FILE) or {}
    return list(data.get("headless_env_extra") or [])


def load_non_writing_commands() -> set[str] | None:
    """ledger.py のサブコマンドのうち、台帳・docs を書き換えないもの（policy.yaml の ledger_command_classes.non_writing。Hook と同じ一覧）。
    ファイルが無い・読めない・形が違うときは None（呼ぶ側が、拒む側・何もしない側のどちらに倒すかを決める）。"""
    try:
        names = load_yaml(POLICY_FILE)["ledger_command_classes"]["non_writing"]
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return None
    return set(names) if isinstance(names, list) else None


def _resolve_component(task: dict) -> tuple[str | None, dict | None, str | None]:
    """Taskの`component`（無ければ既定）に対応する設定を返す。3つ目はエラーメッセージ。"""
    runner = load_test_runner()
    components = runner.get("components") or {}
    name = task.get("component") or runner.get("default_component")
    if not name:
        return None, None, "project_scope.yaml の test_runner に default_component が無く、Taskにも component がありません"
    if name not in components:
        return name, None, f"project_scope.yaml の test_runner.components に「{name}」がありません（定義済み: {', '.join(components) or '無し'}）"
    return name, components[name], None


def _resolve_executable(cwd: Path, name: str) -> str:
    """cwd配下の.venvにあればそれを、無ければPATH上の実行ファイル（Windowsの.cmd等を含む）を使う。"""
    venv = _venv_bin(cwd, name)
    if venv != name:
        return venv
    return shutil.which(name) or name


def _test_env(cwd: Path, component: dict) -> dict[str, str] | None:
    """test_env（渡す変数名 -> 値の出どころの変数名）を、OS環境変数、次に cwd/.env の順で解決する。"""
    mapping = component.get("test_env") or {}
    if not mapping:
        return None
    dotenv = _load_env_file(cwd)
    env = dict(os.environ)
    for key, source in mapping.items():
        value = os.environ.get(source) or dotenv.get(source)
        if value:
            env[key] = value
    return env


def _junit_cases(path: Path) -> list[tuple[str, str, str, str]] | None:
    """JUnit XMLのテストごとに（ノード classname::name, PASSED/FAILED/ERROR/SKIPPED, 失敗の message, 失敗の本文）。
    読めない（無い・壊れている）ときは None（呼ぶ側が「テストが無い」と取り違えないため）。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, FileNotFoundError):
        return None
    cases = []
    for tc in root.iter("testcase"):
        name, cls = tc.get("name", ""), tc.get("classname", "")
        node = f"{cls}::{name}" if cls else name
        bad = tc.find("failure") if tc.find("failure") is not None else tc.find("error")
        if bad is not None:
            status = "FAILED" if bad.tag == "failure" else "ERROR"
        else:
            status = "SKIPPED" if tc.find("skipped") is not None else "PASSED"
        cases.append((node, status, (bad.get("message") or "") if bad is not None else "", (bad.text or "") if bad is not None else ""))
    return cases


def _load_project_scope() -> dict | None:
    if not PROJECT_SCOPE_FILE.exists():
        return None
    return load_yaml(PROJECT_SCOPE_FILE) or {}


def _scope_components(scope: dict | None) -> dict:
    return ((scope or {}).get("test_runner") or {}).get("components") or {}


def _walk_files(base: Path) -> list[Path]:
    """baseの下のファイル。依存・生成物のディレクトリは入らない（名前が「.」で始まる隠しディレクトリ＝仮想環境・キャッシュ・版管理は、
    名前の違い（.venv.old等）にかかわらずすべて飛ばす）。"""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _ADAPTER_SKIP_DIRS and not d.startswith("."))
        found += [Path(dirpath) / f for f in sorted(filenames)]
    return found


def _product_files(scope: dict, component: dict, only: list[str] | None = None) -> list[str]:
    """製品コード（project_scope.yamlのproduct_code_paths）のうち、コンポーネントの作業場所の下にあるファイル（ワークスペース直下からの相対パス）。"""
    import fnmatch
    cwd = (component.get("cwd") or ".").replace("\\", "/").strip("/")
    prefix = "" if cwd in ("", ".") else cwd + "/"
    patterns = [str(p).replace("\\", "/") for p in scope.get("product_code_paths") or []]
    found = []
    for path in _walk_files(REPO_ROOT / (cwd if prefix else ".")):
        rel = path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        if not any(fnmatch.fnmatch(rel, pat) for pat in patterns):
            continue
        if only and not any(rel == o or rel.startswith(o.rstrip("/") + "/") for o in only):
            continue
        found.append(rel)
    return sorted(found)


def _component_test_files(scope: dict, component: dict) -> list[str]:
    """テストコード（project_scope.yamlのtest_code_paths）のうち、コンポーネントの作業場所の下にあるファイル（ワークスペース直下からの相対パス）。"""
    import fnmatch
    cwd = (component.get("cwd") or ".").replace("\\", "/").strip("/")
    patterns = [str(p).replace("\\", "/") for p in scope.get("test_code_paths") or []]
    found = []
    for path in _walk_files(REPO_ROOT / (cwd if cwd not in ("", ".") else ".")):
        rel = path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        if any(fnmatch.fnmatch(rel, pat) for pat in patterns):
            found.append(rel)
    return sorted(found)
