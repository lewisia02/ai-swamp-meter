"""手書きの版上げの検査（check-doc-versions。読み取りだけ）。コミットの前に流す。

書いてよい種別の文書（project_scope.yaml の propagation で、台帳・生成される文書・過去の記録に当たらない .md）のうち、
HEAD から変わった文書（未追跡を含む）について、次を確かめる。
- Front Matter の version・last_updated と、変更履歴の最新の行（版・日付・承認者）が一致する。同じ版の行が重複しない。
- HEAD で status が approved だった文書は、本文を変えたら版が上がっている（整数部は変えない）。
  版を上げずに本文を変えると、承認済みの文書が、承認の記録と違う中身のまま残る。
決定の波及（propagate-apply）を通した編集は、当てる前後で同じ検査を受けている。ここは、それを通さない手書きの編集の側。
"""
from __future__ import annotations

import argparse
import subprocess
import sys

from ledgerlib.domain.propagate import (
    PropagationError, body_without_meta, document_state, duplicate_versions, kind_of, propagation_config, read_bytes, searchable_files,
    version_step_problems,
)
from ledgerlib.paths import REPO_ROOT
from ledgerlib.vocab import PROPAGATION_WRITABLE

APPROVED = "approved"


def _git_bytes(*args: str) -> bytes:
    r = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True)
    if r.returncode != 0:
        raise PropagationError(f"git {' '.join(args)} が失敗しました：{r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def changed_paths() -> set[str]:
    """HEAD から変わったファイル（追加・変更・未追跡。削除は含めない）。-z で読む（日本語の名前が引用符で包まれるため）。"""
    out = _git_bytes("diff", "-z", "--name-only", "--diff-filter=d", "HEAD") + b"\0" + _git_bytes("ls-files", "-z", "--others", "--exclude-standard")
    return {p.decode("utf-8") for p in out.split(b"\0") if p}


def head_text(rel: str) -> str | None:
    """HEAD にあるときの中身。HEAD に無い（新規）なら None。あるのに読めないときは止まる（「無い」として通さない）。"""
    if not _git_bytes("ls-tree", "-z", "HEAD", "--", rel):
        return None
    try:
        return _git_bytes("show", f"HEAD:{rel}").decode("utf-8")
    except UnicodeDecodeError:
        raise PropagationError(f"{rel}：HEAD の中身が UTF-8 で読めません") from None


def file_problems(rel: str, now: str, before: str | None) -> list[str]:
    """1文書の問題。before は HEAD の中身（新規・HEAD と同じなら None）。Front Matter が無い文書は版の検査の対象外。"""
    state = document_state(now)
    if state is None:
        return []
    problems = [f"{rel}：{p}" for p in state.problems]
    # 同じ版の行の重複は、HEAD より増えたものだけ（過去の履歴は書き換えられない）。HEAD に無い文書は全部
    known = duplicate_versions(before) if before is not None else {}
    for key, count in sorted(duplicate_versions(now).items()):
        if count > known.get(key, 1):
            problems.append(f"{rel}：変更履歴に、同じ版 {'.'.join(map(str, key))} の行が {count} 行あります。変更ごとに版を上げてください")
    old =document_state(before) if before is not None else None
    if old is not None and old.status == APPROVED and body_without_meta(now) != body_without_meta(before):
        problems += [f"{p}（承認済みの文書の本文を変えています）" for p in version_step_problems(rel, old, state)]
    return problems


def writable_documents() -> list[str]:
    conf = propagation_config()
    candidates, _ = searchable_files(conf["searchable_paths"])
    return [r for r in candidates if r.endswith(".md") and kind_of(r, conf) == PROPAGATION_WRITABLE]


def check(everything: bool = False) -> tuple[list[str], int]:
    """（問題の一覧, 見た文書の数）。既定は HEAD から変わった文書だけ。everything なら書いてよい文書の全部（今ある食い違いも出る）。"""
    changed = changed_paths()
    targets = [r for r in writable_documents() if everything or r in changed]
    problems: list[str] = []
    for rel in targets:
        raw = read_bytes(rel)
        try:
            now = None if raw is None else raw.decode("utf-8")
        except UnicodeDecodeError:
            now = None
        if now is None:
            problems.append(f"{rel}：読めません（UTF-8 のファイルとして開けない）")
            continue
        problems += file_problems(rel, now, head_text(rel) if rel in changed else now)     # 変わっていない文書は、過去の履歴の重複を出さない
    return problems, len(targets)


def cmd_check_doc_versions(args: argparse.Namespace) -> int:
    try:
        problems, count = check(args.all)
    except PropagationError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    if problems:
        print(f"版の検査：{len(problems)}件の問題があります（見た文書 {count}件）。コミットの前に直してください：", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"版の検査：問題はありません（見た文書 {count}件）" if count else "版の検査：HEAD から変わった、版の検査の対象の文書はありません")
    return 0
