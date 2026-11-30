# import-plan の、埋め忘れの値の拒否と、同じ中身の再取り込みの扱いの回帰テスト。
#
# (1) 値の全体が仮置きの語（placeholder・TBD・TODO）のもの、IDの形で末尾が仮置きの語のもの（DEC-placeholder）を拒否する。
#     文中の語（HTMLの placeholder 属性、TODOを扱う機能の説明）は正当な記述なので通す。
# (2) 同じ中身の計画をもう一度取り込んでも、版（plan_version）を上げず、何も変えない。版が上がると、敵対検証の対象の版が
#     古くなり、やり直しになっていた。実行中のFeatureでは、計画のやり直し（planningへ戻す）の扱いにも入っていた。
import copy

import yaml

from test_decision_gates import ledger, read_yaml, repo, write_yaml  # noqa: F401  repo は fixture

PLAN = {
    "feature_id": "FUNC-100", "feature_title": "テスト機能", "source_requirements": ["REQ-001"],
    "functional_units": [{"id": "FU-100-01", "feature_id": "FUNC-100", "name": "画面の操作", "objective": "一覧を表示する",
                          "source_requirements": ["REQ-001"]}],
    "dev_tasks": [], "test_tasks": [], "test_cases": [],
}


def import_plan(root, plan: dict):
    write_yaml(root / "plan.yaml", plan)
    return ledger(root, "import-plan", str(root / "plan.yaml"))


def with_objective(text: str) -> dict:
    plan = copy.deepcopy(PLAN)
    plan["functional_units"][0]["objective"] = text
    return plan


def feature(root) -> dict:
    return read_yaml(root / "ledger" / "features" / "FUNC-100.yaml")


# ---------- (1) 埋め忘れの値 ----------


def test_a_value_left_as_a_placeholder_is_rejected(repo):
    for text in ("placeholder", " TODO ", "（TBD）", "<placeholder>"):
        result = import_plan(repo, with_objective(text))
        assert result.returncode == 1, text
        assert "functional_units[0].objective: 値が仮置きのまま" in result.stderr, (text, result.stderr)
    assert not (repo / "ledger" / "features" / "FUNC-100.yaml").exists()


def test_an_id_left_as_a_placeholder_is_rejected(repo):
    plan = copy.deepcopy(PLAN)
    plan["functional_units"][0]["source_decisions"] = ["DEC-placeholder"]

    result = import_plan(repo, plan)

    assert result.returncode == 1
    assert "source_decisions" in result.stderr and "DEC-placeholder" in result.stderr


def test_words_in_a_sentence_are_not_mistaken_for_placeholders(repo):
    result = import_plan(repo, with_objective("入力欄の placeholder 属性に例を表示し、TODO の一覧を締切順に並べる"))

    assert result.returncode == 0, result.stderr


# ---------- (2) 同じ中身の再取り込み ----------


def test_importing_the_same_plan_again_changes_nothing(repo):
    assert import_plan(repo, PLAN).returncode == 0
    first = feature(repo)
    assert first["plan_version"] == 1 and len(first["plan_digest"]) == 64

    # 同じ中身（キーの順・書き方が違っても同じ）
    reordered = {k: PLAN[k] for k in reversed(list(PLAN))}
    result = import_plan(repo, reordered)

    assert result.returncode == 0, result.stderr
    assert "同じ中身の計画は取り込み済みです" in result.stdout
    assert feature(repo) == first


def test_a_changed_plan_raises_the_version(repo):
    assert import_plan(repo, PLAN).returncode == 0

    result = import_plan(repo, with_objective("一覧を締切順に表示する"))

    assert result.returncode == 0, result.stderr
    assert feature(repo)["plan_version"] == 2


def test_the_same_plan_does_not_send_an_executing_feature_back_to_planning(repo):
    assert import_plan(repo, PLAN).returncode == 0
    path = repo / "ledger" / "features" / "FUNC-100.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["status"] = "executing"
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    result = import_plan(repo, PLAN)

    assert result.returncode == 0, result.stderr
    assert "--reason-ref" not in result.stderr
    assert feature(repo)["status"] == "executing" and feature(repo)["plan_version"] == 1
