"""デザインとの一致を確かめる結合テスト（IT）の形が、計画の取り込みに通る。

`integration-test-analysis` Skill は、見た目の正本を決めた決定があるとき、画面ごとに
`integration_kind: real`・`viewpoint: 正常系`・確かめ方 `browser_agent` か `user_check`・`requires_decisions` に
その決定、という形のITを作るよう指示している。指示どおりの形が `import-plan` に拒否されると、計画が取り込めない。
素材の取り込みの計画の形は、`test_asset_intake_plan.py`。
"""
import copy

import pytest

from test_decision_gates import REGISTER_PATH
from test_integration_plan import PLAN, import_plan, load, repo  # noqa: F401  （repo は fixture）

DESIGN_DECISION = ("| DEC-001 | 画面の見た目は docs/00_ProjectInfo/04_Common/画面デザイン/ に合わせる（配色・書体・余白・部品の形） "
                   "| 先に作ったデザインを使う | 2026-10-01 | STK-001 | ユーザー決定 | 済 | SCR-001 |\n")
TABLE_RULE = "|---|---|---|---|---|---|---|---|\n"


def _add_design_decision(root) -> None:
    path = root / REGISTER_PATH
    text = path.read_text(encoding="utf-8")
    assert TABLE_RULE in text
    path.write_text(text.replace(TABLE_RULE, TABLE_RULE + DESIGN_DECISION, 1), encoding="utf-8", newline="\n")


def _plan_with_design_match_it(method: str, decision: str = "DEC-001") -> dict:
    plan = copy.deepcopy(PLAN)
    it = copy.deepcopy(plan["test_cases"][0])
    it.update({"id": "IT-903", "viewpoint": "正常系", "integration_kind": "real", "verification_method": method,
               "condition": "一覧の画面を実際のブラウザで開き、画面デザイン/一覧.html と、配色・書体・余白・部品の形を見比べる",
               "expected_result": "決定が決めた範囲で、デザインと一致する",
               "requires_elements": ["API-001"], "requires_decisions": [decision]})
    plan["test_cases"].append(it)
    return plan


# ---- 先に「反応する」ことを確かめる ----


def test_design_match_it_with_an_unknown_kind_is_rejected(repo):  # noqa: F811
    _add_design_decision(repo)
    plan = _plan_with_design_match_it("user_check")
    plan["test_cases"][-1]["integration_kind"] = "visual"   # 語彙に無い種類
    r = import_plan(repo, plan)
    assert r.returncode == 1
    assert "IT-903" in r.stderr


def test_design_match_it_with_an_unknown_decision_is_rejected(repo):  # noqa: F811
    _add_design_decision(repo)
    r = import_plan(repo, _plan_with_design_match_it("user_check", decision="DEC-999"))
    assert r.returncode == 1
    assert "DEC-999" in r.stderr


# ---- Skill が指示する形は、取り込める ----


@pytest.mark.parametrize("method", ["user_check", "browser_agent"])
def test_design_match_it_is_imported(repo, method):  # noqa: F811
    _add_design_decision(repo)
    r = import_plan(repo, _plan_with_design_match_it(method))
    assert r.returncode == 0, r.stderr
    tc = load(repo, "test_cases", "IT-903")
    assert (tc["integration_kind"], tc["viewpoint"], tc["verification_method"]) == ("real", "正常系", method)
    assert tc["requires_decisions"] == ["DEC-001"]
