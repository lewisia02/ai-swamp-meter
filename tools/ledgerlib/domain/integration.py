"""結合テストの前提の判定（Test Case ごとの待ち・着手できるか・再実行が要るか、結合テスト計画の締めの条件）。"""
from __future__ import annotations

import subprocess

from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.connection_map import _map_gaps
from ledgerlib.domain.decisions_link import _decisions_module
from ledgerlib.domain.feature import _feature_of_test_case, _is_integration, _is_manual, _is_unit_test_case_id, _tasks_verifying
from ledgerlib.domain.plan_import import _unimported_feature_its
from ledgerlib.paths import PROJECT_SCOPE_FILE, REPO_ROOT
from ledgerlib.store import _all_entities, load_yaml, now_iso, save_yaml
from ledgerlib.vocab import _COMMON_ELEMENT_PREFIXES, _FAILURE_REVIEW_CLASSES


_IT_APPROVED_STATES = ("executing", "rework", "human_review", "closed")


def _decision_states() -> dict[str, str]:
    """未決事項・意思決定管理表のID→状態。DEC-*は存在すれば「決定」、TBD-*は状態列の値。管理表が無ければ空。"""
    decisions_mod = _decisions_module()
    path = REPO_ROOT / decisions_mod.LEDGER
    if not path.exists():
        return {}
    lines = decisions_mod.load(path)
    states: dict[str, str] = {}
    for prefix in ("DEC", "TBD"):
        try:
            table = decisions_mod.find_table(lines, prefix)
        except SystemExit:
            continue
        i_id = decisions_mod.col(table, "ID")
        i_state = table.header.index("状態") if "状態" in table.header else None
        for _, cells in table.rows():
            states[cells[i_id]] = "決定" if prefix == "DEC" else (cells[i_state] if i_state is not None else "")
    return states


def _integration_context() -> dict:
    features = {f["feature_id"]: f for f in _all_entities("feature")}
    fu_feature = {fu["id"]: fu.get("feature_id") for fu in _all_entities("functional_unit")}
    tcs = [tc for tc in _all_entities("test_case")
           if _is_integration(fu_feature.get(tc.get("functional_unit_id")))
           and tc.get("test_level") in ("integration", "system") and tc.get("applicability") == "applicable"]
    scope = load_yaml(PROJECT_SCOPE_FILE) if PROJECT_SCOPE_FILE.exists() else {}
    return {"catalog": _load_catalog() or {}, "features": features, "fu_feature": fu_feature,
            "envs": {e["id"]: e for e in _all_entities("environment")}, "decisions": _decision_states(),
            "test_cases": sorted(tcs, key=lambda t: t["id"]),
            "product_paths": list((scope or {}).get("product_code_paths") or [])}


def _element_wait_owners(element: str, ctx: dict) -> list[tuple[str, bool]]:
    """この設計要素を作る・後から足すFeatureのうち、まだ閉じて要素を記録していないもの（Feature ID, 後から足す作業か）。"""
    owners = []
    for entry in ctx["catalog"].get("features", []):
        extends = element in (entry.get("extends") or [])
        if element not in (entry.get("implements") or []) and not extends:
            continue
        ent = ctx["features"].get(entry["feature_id"]) or {}
        if ent.get("status") != "closed" or element not in (ent.get("design_elements") or []):
            owners.append((entry["feature_id"], extends))
    return owners


def _waiting_features(tc: dict, ctx: dict) -> list[str]:
    """このTest Caseが完了を待っているFeature（使う設計要素を作る・後から足すFeatureのうち、閉じていないもの）。"""
    return sorted({fid for el in tc.get("requires_elements") or [] for fid, _ in _element_wait_owners(el, ctx)})


def _it_code_written(tc: dict) -> bool:
    """テストコードを書いたか。準備状態が実装済み、または実行結果がある（実行できたなら書かれている）。"""
    return tc.get("preparation_status") == "implemented" or tc.get("execution_result") in ("passed", "failed")


# 結合テストを実行できる（許可）ための条件。キーは _it_missing が返す値、値は画面（結合テストのタブ）に出す名前
IT_RUN_CONDITIONS = {"elements": "機能", "env": "環境・決定", "spec": "テストリスト", "code": "テストコード"}


def _it_missing(item: dict) -> list[str]:
    """このIT（_integration_items の1件）を実行するために、まだそろっていない条件（IT_RUN_CONDITIONS のキー）。
    空なら実行できる。依存（機能）・環境と決定・テストリスト（結合テスト計画の承認）・テストコード（手で確かめるものは不要）。
    結果があるもの（合格・失敗・再実行）も、条件がそろっていれば実行できる（流し直せる）。"""
    p, tc = item["parts"], item["tc"]
    missing = {"elements": bool(p["elements"]), "env": bool(p["env"] or p["decisions"]), "spec": bool(p["spec"]),
               "code": not (_is_manual(tc) or _it_code_written(tc))}
    return [k for k in IT_RUN_CONDITIONS if missing[k]]


def _test_case_wait_ids(tc: dict, ctx: dict) -> dict:
    """このTest Caseが待っているものの ID を、段階ごとに返す（表示の文字列から取り出さずに数えるため）。
    spec：結合テスト計画が未承認か、elements：（設計要素, 待っているFeature, 後から足す作業か）、env：環境のID、decisions：決定のID。"""
    plan = ctx["features"].get(ctx["fu_feature"].get(tc.get("functional_unit_id"))) or {}
    return {
        "spec": plan.get("status") not in _IT_APPROVED_STATES,
        "elements": [(el, fid, extends) for el in tc.get("requires_elements") or [] for fid, extends in _element_wait_owners(el, ctx)],
        "env": [e for e in tc.get("requires_env") or [] if (ctx["envs"].get(e) or {}).get("status") != "ready"],
        "decisions": [ref for ref in tc.get("requires_decisions") or []
                      if (state := ctx["decisions"].get(ref)) is None or state.startswith("Open")],
    }


def _test_case_wait_parts(tc: dict, ctx: dict) -> dict[str, list[str]]:
    """このTest Caseが待っているものを、段階（承認・設計要素・環境・決定）ごとに、表示の文字列で返す。"""
    ids = _test_case_wait_ids(tc, ctx)
    return {
        "spec": ["テストケースが未承認（結合テスト計画のplan-gate）"] if ids["spec"] else [],
        "elements": [f"{el}（{fid}{'の後から足す作業' if extends else ''}が未完了）" for el, fid, extends in ids["elements"]],
        "env": [f"{e}（{(ctx['envs'].get(e) or {}).get('title', '定義なし')}。未用意）" for e in ids["env"]],
        "decisions": [f"{ref}（未決）" for ref in ids["decisions"]],
    }


def _test_case_waits(tc: dict, ctx: dict) -> list[str]:
    """このTest Caseが待っているもの（空なら前提が揃っている）。"""
    return [w for ws in _test_case_wait_parts(tc, ctx).values() for w in ws]


def _product_changed_since(revision: str, ctx: dict) -> tuple[bool | None, str]:
    """revision（コミット、または "HEAD"＝まだコミットしていない変更だけ）から、製品コード（project_scope.product_code_paths）に
    変更があるか。まだコミットしていない変更も含める。返す値は（変わった・変わっていない・判定できない＝None, gitのエラーの文）。
    製品コードの置き場所が決まっていなければ None（呼ぶ側が先に確かめる）。"""
    paths = ctx.get("product_paths") or []
    if not paths:
        return None, "project_scope.yaml に product_code_paths がありません"
    cache = ctx.setdefault("changed_cache", {})
    if revision not in cache:
        r = subprocess.run(["git", "diff", "--name-only", revision, "--", *[f":(glob){p}" for p in paths]],
                           cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
        cache[revision] = ((bool(r.stdout.strip()), "") if r.returncode == 0
                           else (None, f"git diff {revision} が失敗：{(r.stderr or '').strip()[:200]}"))
    return cache[revision]


def _rerun_reason(tc: dict, ctx: dict) -> str | None:
    """合格を記録した結合テストを、今のコードの合格と言えない理由（言えるなら None）。判定できないときも、合格とは扱わない
    （締めの前提になるため）。記録し直せば判定できるようになるものは「再実行して」、設定が要るものは設定を案内する。"""
    revision = str(tc.get("executed_revision") or "").strip()
    if not ctx.get("product_paths"):
        return ("project_scope.yaml に product_code_paths が無く、合格の後に製品コードが変わったかを判定できない。"
                "製品コードの置き場所を設定する")
    if not revision or revision == "HEAD":
        return "合格した時点のコミットが記録されていない（判定できない）。再実行して、今のコードで合格を記録する"
    changed, error = _product_changed_since(revision, ctx)
    if changed is None:
        return f"合格した時点（{revision[:8]}）からの変更を git で確かめられない（{error}）。再実行して、今のコードで合格を記録する"
    if changed:
        return f"合格した時点（{revision[:8]}）の後に製品コードが変わった。再実行して、今のコードで合格を記録する"
    return None


def _test_case_state(tc: dict, ctx: dict) -> str:
    """wait（前提待ち）・ready（着手できる）・fail（失敗）・pass（合格）・rerun（再実行が必要：合格の後に製品コードが変わった、
    または変わっていないと確かめられない。理由は _rerun_reason）。"""
    if _test_case_waits(tc, ctx):
        return "wait"
    result = tc.get("execution_result")
    if result == "failed":
        return "fail"
    if result == "passed":
        return "rerun" if _rerun_reason(tc, ctx) else "pass"
    return "ready"


# 結合テストの状態（_test_case_state の値）の表示名。it-board・進み具合の画面の結合テストのタブが使う
IT_STATE_LABELS = {"fail": "失敗", "ready": "着手できる", "rerun": "再実行が必要", "wait": "前提待ち", "pass": "合格"}
# 結果として見せるときの並び（合格 → 再実行が必要 → 失敗 → 未実行 → 前提待ち）と表示名（名前, 短い名前）。「着手できる」は「未実行」と出す。
# 結合テスト結果の文書・進み具合の画面の見取り図と地図の箱の帯が使う
IT_RESULT_LABELS = {"pass": ("合格", "合格"), "rerun": ("再実行が必要", "再実行"), "fail": ("失敗", "失敗"),
                    "ready": ("未実行", "未実行"), "wait": ("前提待ち", "前提待ち")}


def _it_unlock_ranking(wait_lists: list[list[str]]) -> list[tuple[str, int, int]]:
    """前提待ちの IT の、待っているもの（1件ずつのリスト）から、（待っているもの, それだけで着手できるようになる件数,
    関係する件数）を、それだけで着手できるようになる件数の多い順に返す。「次の一手」の並び。"""
    only: dict[str, int] = {}
    related: dict[str, int] = {}
    for waits in wait_lists:
        for w in waits:
            related[w] = related.get(w, 0) + 1
            if len(waits) == 1:
                only[w] = only.get(w, 0) + 1
    return sorted(((w, only.get(w, 0), n) for w, n in related.items()), key=lambda x: (-x[1], -x[2]))


def _ready_test_case_ids(ctx: dict | None = None) -> set[str]:
    ctx = ctx or _integration_context()
    return {tc["id"] for tc in ctx["test_cases"] if _test_case_state(tc, ctx) == "ready"}


def _integration_closing_problems(feature_id: str) -> list[str]:
    """結合テスト計画を締める（Human Gateで承認する）前提：すべての結合テスト・業務シナリオが合格し、その後に製品コードが
    変わっていない（今のコードで全件が通っている）。自動テストは感度確認（または免除の理由）がある。テストが無いつなぎ目が無い。"""
    return [text for _, text in _integration_closing_items(feature_id)]


# 締めの前提の種類（_integration_closing_items が返す種類。進み具合の画面が、種類ごとの件数にまとめる）
CLOSING_KINDS = {"not_passed": "合格していない・再実行が要る結合テスト", "no_sensitivity": "感度確認の記録が無い結合テスト",
                 "map_gap": "テストが無いつなぎ目", "unimported": "取り込んでいない、Featureから引き継いだ観点"}


def _integration_closing_items(feature_id: str) -> list[tuple[str, str]]:
    """締めの前提を満たしていない点を、（種類＝CLOSING_KINDS のキー, 文）で返す。"""
    ctx = _integration_context()
    items: list[tuple[str, str]] = []
    for tc in ctx["test_cases"]:
        if ctx["fu_feature"].get(tc.get("functional_unit_id")) != feature_id:
            continue
        state = _test_case_state(tc, ctx)
        if state == "rerun":
            items.append(("not_passed", f"{tc['id']}：{_rerun_reason(tc, ctx)}"))
        elif state != "pass":
            label = {"wait": "前提待ち", "ready": "未実行", "fail": "失敗"}[state]
            items.append(("not_passed", f"{tc['id']}：合格していない（{label}）"))
        elif not _is_manual(tc) and not tc.get("sensitivity"):
            items.append(("no_sensitivity", f"{tc['id']}：感度確認の記録が無い（`ledger.py record-sensitivity {tc['id']} --how ... | --exempt ...`）"))
    items += [("map_gap", f"テストが無いつなぎ目 {link['id']}（{link['description']}）") for link in _map_gaps()]
    items += [("unimported", f"Featureから引き継いだ観点 {tc['id']} が結合テスト計画に取り込まれていない") for tc in _unimported_feature_its()]
    return items


def _integration_test_case(tc_id: str) -> tuple[dict | None, dict]:
    """結合テスト計画の結合・業務シナリオのTest Caseを返す（それ以外はNone）。"""
    ctx = _integration_context()
    return next((tc for tc in ctx["test_cases"] if tc["id"] == tc_id), None), ctx


def _unconfirmed_failures(feature_id: str) -> list[str]:
    """確認（run-failure-review）が済んでいない、テストのずれ・契約の不足・設計の不足の失敗（Featureの承認を止める）。"""
    found = []
    for tc in _all_entities("test_case"):
        failure = tc.get("failure") or {}
        if (_is_unit_test_case_id(tc.get("id", "")) and failure.get("class") in _FAILURE_REVIEW_CLASSES
                and (failure.get("review") or {}).get("status") not in ("agreed", "decided_by_user")
                and _feature_of_test_case(tc) == feature_id):
            found.append(tc["id"])
    return sorted(found)


_IT_SNAPSHOT = REPO_ROOT / "runs" / "reports" / "it-ready-snapshot.yaml"


def _integration_items(catalog: dict) -> list[dict]:
    ctx = _integration_context()
    owners: dict[str, list[str]] = {}
    for f in catalog.get("features", []):
        for el in (f.get("implements") or []) + (f.get("extends") or []):
            owners.setdefault(el, []).append(f["feature_id"])
    tasks = [t for t in _all_entities("task") if _is_integration(t.get("feature_id"))]
    items = []
    for tc in ctx["test_cases"]:
        els = tc.get("requires_elements") or []
        items.append({
            "tc": tc, "state": _test_case_state(tc, ctx), "parts": _test_case_wait_parts(tc, ctx),
            "wait_ids": _test_case_wait_ids(tc, ctx), "waiting_features": _waiting_features(tc, ctx),
            "features": sorted({o for e in els if not e.startswith(_COMMON_ELEMENT_PREFIXES) for o in owners.get(e, [])}),
            "components": sorted(e for e in els if e.startswith(_COMMON_ELEMENT_PREFIXES)),
            "task": next(iter(_tasks_verifying(tc["id"], tasks, "TST-")), None),
        })
    return items


def _it_new_ids(items: list[dict], write: bool) -> set[str]:
    """前回の生成から新たに着手できるようになったIT。前回の記録が無ければ（初回）空。"""
    ready = sorted(i["tc"]["id"] for i in items if i["state"] == "ready")
    prev = load_yaml(_IT_SNAPSHOT) if _IT_SNAPSHOT.exists() else None
    new = set(ready) - set((prev or {}).get("ready") or []) if prev is not None else set()
    if write:
        _IT_SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        save_yaml(_IT_SNAPSHOT, {"generated_at": now_iso(), "ready": ready})
    return new
