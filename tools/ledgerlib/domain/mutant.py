"""変異の待ち行列（mutant）の台帳の意味：採番、状態の遷移、上限の設定。

計画の敵対検証の指摘のうち passing_mutant（テストを通る誤った実装）を、実装の後に、誤った実装の編集案として隔離した
作業ツリーに当ててテストを流し、事実で閉じる。編集案を書くのは読み取り専用の書き手で、台帳を書くのは ledger.py だけ。
"""
from __future__ import annotations

import posixpath

from ledgerlib.gitops import _git_path_list
from ledgerlib.scope import _load_project_scope, _matches_any, load_test_runner
from ledgerlib.store import _all_entities, _numbered_files, entity_path, load_entity, load_rules, now_iso, save_yaml
from ledgerlib.vocab import MUTANT_RERUNNABLE_STATUSES, MUTANT_RESULT_STATUSES

# 計画の敵対検証の指摘を、実装の後に変異の実行で閉じる仕分け（triage-adversary --action）
QUEUE_MUTATION = "queue_mutation"
# 書き手の scope_check のうち、編集が変える振る舞いが反例の条件と一致するという申告（.claude/agents/mutant-writer.md と同じ語）。
# この申告の変異が killed のときだけ、指摘を自動で解消する
SCOPE_MATCH = "一致"
# 書き手にやり直させる状態（変異が壊れていた・当てられなかった）。ほかの状態の変異がある指摘には、書き手を動かさない
_MUTANT_RETRY_STATUSES = ("broken", "apply_failed")

# ledger_rules.yaml の mutation が無いとき（古いコピー）の値。ルールの値と同じにする（tests/test_mutant_ledger.py）
_MUTATION_DEFAULTS = {
    "max_writer_attempts": 2,       # 1つの指摘に対する書き手の実行（壊れた変異のやり直しを含む）
    "writer_max_budget_usd": 1.0,   # 書き手の1回の実行の費用の上限
    "test_timeout_seconds": 600,    # 変異1件のテストの実行の時間の上限
}


def _mutation_rules() -> dict:
    return {**_MUTATION_DEFAULTS, **((load_rules() or {}).get("mutation") or {})}


def _next_mutant_id() -> str:
    found = _numbered_files("mutant", "MUT")
    return f"MUT-{(max(n for n, _ in found) + 1) if found else 1:03d}"


def _queued_for_mutation(rf: dict) -> bool:
    """待ち行列に入れた（変異の実行で閉じる）指摘か。未解決のものと、変異が捕まえて解消したもの（コードが変わった後のやり直しで、
    結果が変われば開き直す）。計画の承認は、この指摘を止めない（Human Gate が変異の状態で止める）。"""
    return rf.get("status") in ("open", "resolved") and (rf.get("triage") or {}).get("action") == QUEUE_MUTATION


def _mutation_component_problem(rf: dict) -> str | None:
    """指摘に関係する Dev Task のコンポーネントが、変異の実行に対応しているか（project_scope.yaml の test_runner.components.<c>.mutation）。
    指摘の対象（targets）に Dev Task が無ければ、Feature の Dev Task 全部で判定する。対応していなければ、その理由を返す。"""
    dev_tasks = [t for t in _all_entities("task") if t.get("feature_id") == rf.get("feature_id") and t["id"].startswith("DEV-")]
    named = [t for t in dev_tasks if t["id"] in (rf.get("targets") or [])]
    runner = load_test_runner()
    components = runner.get("components") or {}
    names = sorted({t.get("component") or runner.get("default_component") or "" for t in (named or dev_tasks)})
    if not names:
        return "関係する Dev Task がありません（変異を当てる製品コードのコンポーネントを決められない）"
    missing = [n for n in names if not (components.get(n) or {}).get("mutation")]
    if missing:
        return (f"コンポーネント {', '.join(missing)} は変異の実行に対応していません（project_scope.yaml の test_runner.components.<名前>.mutation）。"
                "今までどおり、テスト設計を直すか、未決事項に登録して --accept-major で受け入れてください")
    return None


def _feature_mutants(feature_id: str) -> list[dict]:
    return [m for m in _all_entities("mutant") if m.get("feature_id") == feature_id]


def _latest_mutant(finding_id: str, mutants: list[dict]) -> dict | None:
    """指摘の変異のうち、最後の試行のもの（1つの指摘に有効な変異は1つ。前の試行は履歴）。"""
    mine = [m for m in mutants if m.get("finding_id") == finding_id]
    return max(mine, key=lambda m: int(m.get("attempt") or 0)) if mine else None


def _result_is_stale(mutant: dict, code_paths: list[str]) -> bool:
    """変異の結果の後に、製品コード・テストコードが変わったか（コミットの差分で見る）。差分を読めなければ、古いとみなす。"""
    base = (mutant.get("result") or {}).get("base_revision")
    if not base:
        return True
    changed, _ = _git_path_list("diff", "--name-only", base, "HEAD")
    if changed is None:
        return True
    return any(_matches_any(p, code_paths) for p in changed)


def _mutation_gate_problems(feature_id: str, accepted_survivors: set[str]) -> tuple[list[str], dict[str, dict]]:
    """Human Gate の前提のうち、変異の待ち行列に関するもの。返す値は（問題, 受け入れの対象になりうる生き残り）。
    待ち行列の指摘は、変異が killed で指摘が解消済み、または人が裁定した（等価・受け入れ）ときだけ閉じる。結果が古ければ閉じない。
    accepted_survivors は、この承認で受け入れる生き残り（--accept-survivor）。"""
    scope = _load_project_scope() or {}
    code_paths = [*(scope.get("product_code_paths") or []), *(scope.get("test_code_paths") or [])]
    mutants = _feature_mutants(feature_id)
    problems: list[str] = []
    survivors: dict[str, dict] = {}
    queued = sorted((rf for rf in _all_entities("review_finding")
                     if rf.get("feature_id") == feature_id and _queued_for_mutation(rf)), key=lambda rf: rf["id"])
    for rf in queued:
        rid, m = rf["id"], _latest_mutant(rf["id"], mutants)
        if m is None:
            problems.append(f"{rid}：変異がまだありません（run-mutants で作り、apply-mutants で流す）")
            continue
        mid, status = m["id"], m.get("status")
        stale = status not in ("queued", "not_applicable") and _result_is_stale(m, code_paths)
        closed = (status == "killed" and rf.get("status") == "resolved") or (m.get("resolution") and rf.get("status") == "resolved")
        if stale and (closed or status in ("survived", "equivalent_suspected")):
            problems.append(f"{rid}：{mid} の結果が古い（{m['result'].get('base_revision')} の後に製品コード・テストコードが変わった、"
                            "または差分を読めない）。apply-mutants をやり直す")
        elif closed:
            continue
        elif status in ("survived", "equivalent_suspected"):
            survivors[mid] = m
            if mid in accepted_survivors:
                continue
            equivalent = (f"書き手は等価と考えた（{m.get('equivalent_reason')}）。編集を読み、等価なら resolve-mutant {mid} --equivalent "
                          "--reason <理由> --by <STK-*>（ユーザーだけ）。等価でなければ、" if status == "equivalent_suspected" else "")
            problems.append(f"{rid}：{mid} がテストを通り抜けた（{status}）。{equivalent}テストを足して apply-mutants をやり直すか、"
                            f"今回直せないなら未決事項（TBD-*）に登録してから --accept-survivor {mid} --accept-survivor-ref <TBD-ID> で受け入れる")
        elif status == "killed":
            problems.append(f"{rid}：{mid} は killed だが、scope_check が「{SCOPE_MATCH}」でない（{m.get('scope_check')}）。編集を読み、"
                            "反例どおりなら resolve-finding で指摘を解消し、反例より広ければ run-mutants で作り直す"
                            "（書き手の上限に達していれば、指摘を読み直して仕分けをやり直す）")
        elif status == "queued":
            problems.append(f"{rid}：{mid} はまだ流していません（apply-mutants）")
        elif status in _MUTANT_RETRY_STATUSES:
            problems.append(f"{rid}：{mid} は {status}（変異が壊れていた・当てられなかった）。run-mutants で作り直す"
                            "（書き手の上限に達していれば、指摘を読み直して仕分けをやり直す）")
        elif status == "not_applicable":
            problems.append(f"{rid}：書き手が変異を作れないと返した（{m.get('not_applicable_reason')}）。理由を読んで、"
                            "仕分けをやり直す（fix_plan・design_gap・reject）")
        elif status == "baseline_failed":
            problems.append(f"{rid}：{mid} は、変異を当てる前のテストが通らなかった（baseline_failed）。環境を直して apply-mutants")
    return problems, survivors


def _record_ruling(mutant: dict, kind: str, by: str, finding_status: str, ref: str | None = None, reason: str | None = None) -> None:
    """人の裁定（等価・生き残りの受け入れ）を変異に記録し、指摘を閉じる。コードが変わった後のやり直しで、裁定は外れる（apply-mutants）。"""
    ruling = {"kind": kind, "by": by, "at": now_iso()}
    ruling.update({k: v for k, v in (("ref", ref), ("reason", reason)) if v})
    mutant["resolution"] = ruling
    save_yaml(entity_path("mutant", mutant["id"]), mutant)
    rf = load_entity("review_finding", mutant["finding_id"]) or {}
    rf["status"] = finding_status
    rf["resolved_by_mutant"] = mutant["id"]
    if kind == "accepted_survivor":
        rf.update(accepted_by=by, accepted_at=ruling["at"], accepted_ref=ref)
    else:
        rf["resolution"] = f"変異 {mutant['id']} は等価と裁定（{by}）：{reason}"
    save_yaml(entity_path("review_finding", rf["id"]), rf)


def _accept_survivor(mutant: dict, by: str, ref: str) -> None:
    _record_ruling(mutant, "accepted_survivor", by, "accepted", ref=ref)


def _faithful(mutant: dict) -> bool:
    """書き手が、編集の変える振る舞いが反例の条件と一致すると申告した（scope_check が「一致」）。"""
    return str(mutant.get("scope_check") or "").strip() == SCOPE_MATCH


def _too_wide(mutant: dict, rf: dict) -> bool:
    """反例より広く壊した変異の killed で、人がまだ指摘を解消していない（案A：指摘を確かめていないので、作り直す）。"""
    return mutant.get("status") == "killed" and not _faithful(mutant) and rf.get("status") != "resolved"


def _writer_needed(rf: dict, mutants: list[dict]) -> tuple[bool, int, dict | None]:
    """この指摘に書き手を動かすか。返す値は（動かすか, 次の試行の番号, やり直しのときの前の変異）。
    変異が無ければ動かす。最後の変異が壊れていた・当てられなかった、または反例より広かったなら、上限（max_writer_attempts）までやり直す。"""
    last = _latest_mutant(rf["id"], mutants)
    if last is None:
        return True, 1, None
    attempt = int(last.get("attempt") or 0) + 1
    redo = last.get("status") in _MUTANT_RETRY_STATUSES or _too_wide(last, rf)
    if not redo or attempt > int(_mutation_rules()["max_writer_attempts"]):
        return False, attempt, last
    return True, attempt, last


# テストが落ちた理由が、誤りを見分けたのでなく、変異が壊れている（構文・取り込み・収集の失敗）ことを示す文字（pytest の JUnit で実測）。
# 落ちたテストが全てこれなら broken（killed に数えない）
_BROKEN_MARKERS = ("collection failure", "SyntaxError", "IndentationError", "ImportError", "ModuleNotFoundError")


def _edit_target_problem(file: str, product_paths: list[str], test_paths: list[str]) -> str | None:
    """編集の対象のファイルが、変異を当ててよい場所か（製品コードの範囲の中で、テストコードでない）。当てられない理由を返す。
    パスは .. を畳んでから比べる（"app/../tests/x" でテストコードを書き換えさせない）。"""
    path = posixpath.normpath(file.replace("\\", "/"))
    if path.startswith("../") or path == ".." or posixpath.isabs(path):
        return f"作業ツリーの外を指している（{file}）"
    if _matches_any(path, test_paths):
        return f"テストコードを書き換える編集（{path}）"
    if not _matches_any(path, product_paths):
        return f"製品コードの範囲（product_code_paths）の外（{path}）"
    return None


def _apply_edits_to_texts(texts: dict[str, str], edits: list[dict]) -> str | None:
    """編集を、ファイルの中身（相対パス → 文字列）に当てる。当てられなければ理由を返し、texts を変えない。
    ファイルの改行が CRLF で、編集が LF なら、変換して当てる（書き手は改行を LF で書く）。"""
    work = dict(texts)
    for i, e in enumerate(edits, 1):
        path = posixpath.normpath(e["file"].replace("\\", "/"))
        if path not in work:
            return f"編集{i}：ファイルが無い（{path}）"
        old, new = e["old_string"], e["new_string"]
        if "\r\n" in work[path] and "\r\n" not in old:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if old == new:
            return f"編集{i}：old_string と new_string が同じ（{path}）"
        count = work[path].count(old)
        if count != 1:
            return f"編集{i}：old_string が{count}回現れる（ちょうど1回でなければならない。{path}）"
        work[path] = work[path].replace(old, new)
    texts.update(work)
    return None


def _classify_run(failures: list[dict | None] | None, timed_out: bool, equivalent: bool) -> tuple[str | None, str]:
    """変異を当てたテストの結果を、変異の状態にする。返す値は（状態, 補足）。状態が None なら、結果を記録できない（実行の失敗）。
    failures は落ちたテスト（JUnit XML を読めなければ None を含む）。"""
    if timed_out:
        return "killed", "時間の上限までにテストが終わらなかった（誤りが、テストが終わらない形で表に出た）"
    if failures is None or None in failures:
        return None, "テストの結果（JUnit XML）を読めなかった"
    if not failures:
        return ("equivalent_suspected", "全て通った。書き手が等価の理由を付けている（人が裁定する）") if equivalent else ("survived", "全て通った")
    broken = [f for f in failures if any(mark in f["message"] + f["detail"] for mark in _BROKEN_MARKERS)]
    if len(broken) == len(failures):
        return "broken", "落ちたのは全て、構文・取り込み・収集の失敗（変異が壊れている。killed に数えない）"
    return "killed", f"{len(failures)}件のテストが落ちた" + (f"（うち{len(broken)}件は構文・取り込みの失敗）" if broken else "")


def _can_change_mutant_status(old: str, new: str) -> bool:
    """実行の結果として、old から new へ変えてよいか。取り込みの時点で決まる状態（queued・not_applicable）へは変えない。"""
    return old in MUTANT_RERUNNABLE_STATUSES and new in MUTANT_RESULT_STATUSES
