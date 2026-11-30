"""実装後の品質チェック（run-quality-check：implementation-quality-reviewer のヘッドレス実行と、重複の検出）と、報告の取り込み（import-quality）。"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from ledgerlib.agents.common import _REVIEW_DIFF_EXCLUDES, _chunk_note, _invalid_report_path, _plan_chunks, _render_review_test_cases, _review_base_revision, _review_component_dirs, _run_in_chunks
from ledgerlib.checks.adapters import DEFAULT_CHECK_TIMEOUT_SEC, CheckTimeout
from ledgerlib.domain.feature import _feature_scope, _test_docs
from ledgerlib.domain.gates import _open_blocking_quality_findings
from ledgerlib.domain.review import (
    QUALITY_REVIEW_POINT, _bump_round, _check_review_round, _record_imported_report, _report_already_imported,
)
from ledgerlib.gitops import _current_head, _git_checked, _git_paths_checked, _run_tree
from ledgerlib.paths import PROJECT_SCOPE_FILE, QUALITY_PACK_DIR, REPO_ROOT
from ledgerlib.scope import _resolve_executable
from ledgerlib.store import _all_entities, _next_number, entity_path, load_entity, load_report_yaml, load_rules, load_yaml, save_yaml, validate_against_schema
from ledgerlib.text import _cell, _digest


def _get_path(obj: Any, dotted: str) -> Any:
    for part in str(dotted).split("."):
        if not isinstance(obj, dict) or part not in obj:
            raise ValueError(f"道具の出力に「{dotted}」がありません（project_scope.yamlのmappingを確かめてください）")
        obj = obj[part]
    return obj


def _to_repo_path(path: str) -> str:
    p = str(path).replace("\\", "/")
    root = REPO_ROOT.as_posix().rstrip("/") + "/"
    if p.lower().startswith(root.lower()):
        p = p[len(root):]
    return p[2:] if p.startswith("./") else p


def _map_duplicates(raw: Any, mapping: dict) -> list[dict]:
    """道具の出力を、対応表に従って重複の組（a・bの2つの場所）の一覧に読み替える。"""
    items = _get_path(raw, mapping["items"])
    if not isinstance(items, list):
        raise ValueError(f"道具の出力の「{mapping['items']}」が一覧ではありません")
    first, second = mapping["pair"]
    pairs = []
    for item in items:
        spans = []
        for side in (first, second):
            s = _get_path(item, side)
            spans.append({"file": _to_repo_path(_get_path(s, mapping["file"])),
                          "start": int(_get_path(s, mapping["start"])), "end": int(_get_path(s, mapping["end"]))})
        pairs.append({"a": spans[0], "b": spans[1]})
    return pairs


def _filter_duplicates(pairs: list[dict], changed_files: set[str]) -> list[dict]:
    """そのFeatureで変えたファイルが関わる組だけを残す（全体の重複は、そのFeatureの責任ではないため）。"""
    return [p for p in pairs if p["a"]["file"] in changed_files or p["b"]["file"] in changed_files]


def _run_duplication_check(outdir: Path) -> tuple[list[dict] | None, str]:
    """案件の設定の重複の検出を実行し、共通の形の組の一覧を返す。設定が無ければ (None, 理由)。"""
    scope = load_yaml(PROJECT_SCOPE_FILE) if PROJECT_SCOPE_FILE.exists() else {}
    config = ((scope or {}).get("quality_checks") or {}).get("duplication_check")
    if not config:
        return None, "project_scope.yaml に quality_checks.duplication_check が無いため、字面の重複の検出は行っていない"
    # 前回の結果を読まないよう、出力先を空にしてから実行する（道具が結果を出さずに終わると、前回の結果を今回のものとして読んでいた）
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    cwd = REPO_ROOT / str(config.get("cwd", "."))
    result_file = Path(str(config["result_file"]).replace("{outdir}", str(outdir)))
    if not result_file.is_absolute():
        result_file = cwd / result_file
    # 出力先の外に結果を書く設定では、そのファイルは消さず、実行で書き直されたかを更新時刻で見る
    before = result_file.stat().st_mtime_ns if result_file.exists() else None
    command = [str(a).replace("{outdir}", str(outdir)) for a in config["command"]]
    command[0] = _resolve_executable(cwd, command[0])
    # 時間の上限は、検査のコマンドと同じ（checks.timeout_sec）。上限で、起動した子のプロセスまで止める
    # （node 等を起動する道具は、直接の子だけを止めても動き続ける）。時間切れは、検査の時間切れと同じく、状態を変えずに止める
    timeout = int((load_rules().get("checks") or {}).get("timeout_sec") or DEFAULT_CHECK_TIMEOUT_SEC)
    try:
        proc = _run_tree(command, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CheckTimeout(f"重複の検出（{' '.join(command)}、実行場所 {cwd}）が、上限の{timeout}秒までに終わりませんでした") from None
    if not result_file.exists() or (before is not None and result_file.stat().st_mtime_ns == before):
        return None, f"重複の検出の結果ファイルができませんでした（終了コード{proc.returncode}）: {(proc.stderr or proc.stdout)[-500:]}"
    try:
        pairs = _map_duplicates(json.loads(result_file.read_text(encoding="utf-8")), config["mapping"])
    except (ValueError, TypeError, KeyError) as exc:      # JSONの壊れ（JSONDecodeErrorはValueError）・対応表と出力の食い違い
        return None, f"重複の検出の結果を読めませんでした（終了コード{proc.returncode}）: {type(exc).__name__}: {exc}"
    errors = validate_against_schema({"pairs": pairs}, "duplication_result", "duplication")
    if errors:
        return None, "重複の検出の結果を共通の形に読み替えられませんでした: " + "; ".join(errors[:3])
    return pairs, f"重複の検出：全体で{len(pairs)}組"


# IDの印：台帳のID（UT-XXX）に加え、関数名で使われる形（UT_XXX・ut_XXX）も同じIDとして探す（数字が続くものは別のID）
_TEST_ID_MARK = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,3})[-_]([0-9]+)(?![0-9])")


_PAIR_SKIP_DIRS = {"node_modules", "__pycache__", ".venv", ".git"}


_PAIR_MAX_SHOWN = 5


def _test_code_files() -> list[Path] | None:
    """テストコードのファイル（project_scope.yamlのtest_code_pathsの下）。設定が無ければNone。"""
    scope = (load_yaml(PROJECT_SCOPE_FILE) if PROJECT_SCOPE_FILE.exists() else {}) or {}
    patterns = scope.get("test_code_paths") or []
    if not patterns:
        return None
    files: set[Path] = set()
    for pattern in patterns:
        root = REPO_ROOT / str(pattern).split("*")[0].rstrip("/")
        if root.is_dir():
            files |= {p for p in root.rglob("*") if p.is_file() and not _PAIR_SKIP_DIRS & set(p.parts) and p.stat().st_size < 1_000_000}
    return sorted(files)


def _render_case_code_pairs(feature_id: str) -> str:
    """Test Caseごとの「条件・期待結果」と、そのIDが出てくるテストコードのファイル・行の対の一覧。
    テストコードの置き場所の中から、Test CaseのIDの印を文字列で探す（言語によらない）。印が無いTest Caseは
    「テストが見つからない」と出す。印があることは、そのテストが条件・期待結果を確かめている証拠ではない（レビュアーが照合する）。"""
    _, _, _, tcs = _feature_scope(feature_id)
    applicable = [tc for tc in tcs if tc.get("applicability") == "applicable"]
    ids = {tc["id"] for tc in applicable}
    files = _test_code_files()
    hits: dict[str, list[str]] = {tc_id: [] for tc_id in ids}
    for path in files or []:
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, start=1):
            for prefix, digits in _TEST_ID_MARK.findall(line):
                mark = f"{prefix.upper()}-{digits}"
                if mark in ids and f"{rel}:{number}" not in hits[mark]:
                    hits[mark].append(f"{rel}:{number}")
    out = [f"# Test Caseとテストコードの対（{feature_id}）", "",
           "ledger.pyが、テストコードの置き場所（project_scope.yamlのtest_code_paths）の中から、Test CaseのIDの文字列を探して作った。"
           "IDが出てくることは、そのテストが条件・期待結果を確かめている証拠ではない。1件ずつ、条件・期待結果とテストコードを照合すること。", ""]
    if files is None:
        out += ["テストコードの置き場所（test_code_paths）が設定されていないため、対を作れなかった。", ""]
    out += ["| ID | FU | 観点 | 条件 | 期待結果 | IDが出てくるテストの所在 |", "|---|---|---|---|---|---|"]
    for tc in applicable:
        found = hits[tc["id"]]
        where = "、".join(found[:_PAIR_MAX_SHOWN]) + (f"、ほか{len(found) - _PAIR_MAX_SHOWN}件" if len(found) > _PAIR_MAX_SHOWN else "") \
            if found else "**テストが見つからない**"
        out.append(f"| {tc['id']} | {tc.get('functional_unit_id')} | {tc.get('viewpoint')} | {_cell(tc.get('condition'))} "
                   f"| {_cell(tc.get('expected_result'))} | {where} |")
    skipped = len(tcs) - len(applicable)
    if skipped:
        out += ["", f"（適用しないTest Case {skipped}件は、単体のテストコードが無いため載せていない）"]
    return "\n".join(out) + "\n"


def _build_quality_pack(feature_id: str, feature: dict, base: str, base_how: str) -> Path:
    pack = QUALITY_PACK_DIR / feature_id
    pack.mkdir(parents=True, exist_ok=True)
    for old_file in pack.iterdir():
        if old_file.is_file():
            old_file.unlink()
    dirs = _review_component_dirs()
    # 読めなければ止める（空として扱うと、変えたファイルが無いことになり、重複の指摘がすべて落ちる）
    diff_code = _git_checked("diff", f"{base}..HEAD", "--", *dirs, *_REVIEW_DIFF_EXCLUDES)
    (pack / "diff-code.patch").write_text(diff_code, encoding="utf-8")
    changed = set(_git_paths_checked("diff", "--name-only", f"{base}..HEAD", "--", *dirs, *_REVIEW_DIFF_EXCLUDES))
    (pack / "changed-files.txt").write_text("\n".join(sorted(changed)) + "\n", encoding="utf-8")
    (pack / "test-cases.md").write_text(_render_review_test_cases(feature_id), encoding="utf-8")
    (pack / "case-code-pairs.md").write_text(_render_case_code_pairs(feature_id), encoding="utf-8")

    pairs, dup_note = _run_duplication_check(pack / "_duplication")
    kept = _filter_duplicates(pairs, changed) if pairs is not None else []
    save_yaml(pack / "duplication.yaml", {
        "note": dup_note if pairs is None else f"{dup_note}。このFeatureで変えたファイルが関わる組は{len(kept)}組",
        "pairs": kept,
    })
    unit_spec = (feature.get("unit_spec") or {}).get("path", "（未生成）")
    manifest = [
        f"# 品質チェックのパック　{feature_id}　{feature.get('title', '')}", "",
        "ledger.py run-quality-check が決定的に生成した。入力の選択にメインセッションの判断は入っていない。", "",
        f"- 差分の起点：{base}（{base_how}）", "",
        "| ファイル | 内容 |", "|---|---|",
        "| diff-code.patch | 起点からHEADまでの、このFeatureのコード・テストの差分 |",
        "| changed-files.txt | このFeatureで変えたファイルの一覧 |",
        "| test-cases.md | Test Caseの一覧（承認した確認内容・期待結果は台帳の各Test Caseにある） |",
        "| case-code-pairs.md | Test Caseごとの条件・期待結果と、そのIDが出てくるテストコードのファイル・行の対（テストが見つからないものも出る） |",
        "| duplication.yaml | 字面の重複の組のうち、このFeatureで変えたファイルが関わるもの（無ければ、その理由） |", "",
        f"{_test_docs(feature_id)['spec']}：{unit_spec}", "",
    ]
    (pack / "00_manifest.md").write_text("\n".join(manifest), encoding="utf-8")
    return pack


def _quality_prompt(feature_id: str, feature: dict, pack: Path, chunk: dict | None = None) -> str:
    scope: list[str] = []
    if chunk is not None and chunk["total"] > 1:
        scope = [
            *_chunk_note(chunk),
            "このまとまりのTask: " + (", ".join(t["id"] for t in chunk["tasks"]) or "（無し）"),
            "このまとまりのTest Case: " + (", ".join(tc["id"] for tc in chunk["test_cases"]) or "（無し）"),
            "case-code-pairs.md は、このまとまりのTest Caseの行だけを、条件・期待結果とテストコードで1件ずつ照合してください。",
            "字面の重複の一覧（duplication.yaml）は、このまとまりで読んで、このまとまりの範囲の重複を見てください。"
            if chunk["index"] == 1 else "字面の重複の一覧は、最初のまとまりで見るため、このまとまりでは読まないでください。",
            "",
        ]
    return "\n".join([
        "あなたはimplementation-quality-reviewerです。定義（.claude/agents/implementation-quality-reviewer.md）の手順に従い、",
        "実装の終わった次のFeatureの、テストの意味的な品質と、重複・類似処理（同じ処理が複数の場所に無いこと）を見てください。",
        "",
        f"## 対象Feature: {feature_id}（{feature.get('title', '')}）",
        f"- 入力のパック：{pack.relative_to(REPO_ROOT).as_posix()}/（00_manifest.md から読む）",
        "",
        *scope,
        "## 出力",
        "報告を、この応答の最後にYAMLのコードブロック（```yaml ... ```）として含めてください。",
        f"feature_id には {feature_id} を書いてください。",
        "あなたにはWriteツールが無いため、呼び出し元がこの応答からYAMLを取り出し、Schemaで検査して保存します。",
    ])


def cmd_run_quality_check(args: argparse.Namespace) -> int:
    """implementation-quality-reviewerをheadless実行する（実装後の品質チェック、段7a）。報告は保存するだけで、取り込みはしない。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if feature.get("status") not in ("executing", "human_review"):
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。全Taskの実装の後（executing）に実行します", file=sys.stderr)
        return 1
    if not getattr(args, "pack_only", False) and not _check_review_round(feature, feature_id, QUALITY_REVIEW_POINT, args):
        return 1
    not_completed = [t["id"] for t in _all_entities("task")
                     if t.get("feature_id") == feature_id and t.get("status") not in ("completed", "cancelled")]
    if not_completed:
        print(f"エラー: 未完了のTaskがあります: {', '.join(not_completed)}", file=sys.stderr)
        return 1
    status = _git_checked("status", "--porcelain", "--untracked-files=no")
    if status.strip():
        print("エラー: 作業ツリーに未コミットの変更があります。パックはコミット済みの内容から作るため、先にコミットしてください。", file=sys.stderr)
        return 1
    base, base_how = _review_base_revision(feature, getattr(args, "base", None))
    if base is None:
        print(f"エラー: {base_how}", file=sys.stderr)
        return 1
    pack = _build_quality_pack(feature_id, feature, base, base_how)
    print(f"品質チェックのパックを作りました: {pack}（差分の起点 {base}：{base_how}）")
    print("  " + (load_yaml(pack / "duplication.yaml") or {}).get("note", ""))
    if getattr(args, "pack_only", False):
        return 0
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"quality-{feature_id}.yaml"
    for old in (report_path, _invalid_report_path(report_path)):
        if old.exists():
            old.unlink()
    _, _, feature_tasks, feature_tcs = _feature_scope(feature_id)
    chunks = _plan_chunks(feature, feature_tasks, feature_tcs)
    head = _current_head() or ""

    def chunk_key(c: dict) -> str:
        """このまとまりの報告が、何に対するものか：HEAD（パックの中身は、HEADと差分の起点で決まる）・差分の起点・分け方・範囲。"""
        body = {"point": QUALITY_REVIEW_POINT, "head": head, "base": base, "layout": [c["index"], c["total"], c["fus"]],
                "test_cases": sorted(tc["id"] for tc in c["test_cases"]), "tasks": sorted(t["id"] for t in c["tasks"])}
        return _digest(body)

    return _run_in_chunks(
        "implementation-quality-reviewer", feature_id, chunks, lambda c: _quality_prompt(feature_id, feature, pack, c),
        report_path, reports_dir, "findings",
        f"次は、指摘を1件ずつ事実を確かめ、重大度を確定してから `ledger.py import-quality {report_path.relative_to(REPO_ROOT).as_posix()}` で取り込んでください。",
        "quality_report", chunk_key)


def cmd_import_quality(args: argparse.Namespace) -> int:
    """品質チェックの報告を検査し、指摘を台帳（review_findings）に登録する。Featureの状態は変えない。"""
    report_path = Path(args.report)
    if not report_path.exists():
        print(f"エラー: 報告が見つかりません: {report_path}", file=sys.stderr)
        return 1
    report, ok = load_report_yaml(report_path, "品質チェックの報告")
    if not ok:
        return 1
    errors = validate_against_schema(report, "quality_report", "quality_report")
    if errors:
        print("品質チェックの報告のSchema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    feature_id = report["feature_id"]
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if _report_already_imported(feature, report):
        return 0
    if feature.get("status") not in ("executing", "human_review"):
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。executing・human_reviewに限り登録できます", file=sys.stderr)
        return 1
    next_num = _next_number("review_finding", "RVF")
    registered = []
    for f in report.get("findings", []):
        rvf_id = f"RVF-{next_num:03d}"
        next_num += 1
        finding = {"type": f["kind"], "severity": f["severity"], "description": f["summary"]}
        finding.update({k: v for k, v in f.items() if k not in ("kind", "severity", "summary")})
        finding.update({"id": rvf_id, "feature_id": feature_id, "status": "open", "review_point": QUALITY_REVIEW_POINT})
        save_yaml(entity_path("review_finding", rvf_id), finding)
        registered.append(rvf_id)
        print(f"  Review Finding {rvf_id} を登録しました（{f['kind']}, {f['severity']}）")
    _bump_round(feature, QUALITY_REVIEW_POINT)
    _record_imported_report(feature, report, "import-quality", registered)
    save_yaml(entity_path("feature", feature_id), feature)
    print(f"Feature {feature_id}：品質チェックの指摘 {len(report.get('findings', []))}件を登録しました（status={feature['status']}のまま）")
    blocking = _open_blocking_quality_findings(feature_id)
    if blocking:
        print(f"未解決の致命的・重要：{', '.join(blocking)}。解消するまで run-review は止まります")
    return 0
