# 承認系の停止（計画の承認・人の最終承認・重要な指摘の受け入れ・設計の不足）で、AI が推奨を出さずに示すもの
# （`ledger.py brief`・`next` の判断の材料の1行・tools/ledger_rules.yaml の decision_support）のテスト。
#
# (1) 判断軸の表（YAML）は、各軸に出典があり（コピー単位の中の実在するファイルと節）、評価の語（推奨・望ましい等）が混ざらない。
# (2) brief は4種類（--kind）を出し、どれも、規則2行・確認してほしいこと・判断軸・軸が割れる点・選択肢を持つ。
#     「確認してほしいこと」は、既存の検査（human-gate・待ち・指摘）の結果を並べたもので、ここに判定は持たない。
# (3) 表が無いときは、判断軸を省かずに止まる。読み取りだけ（台帳を変えない）。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。
import sys
from pathlib import Path

import pytest
import yaml

from test_brief import (  # noqa: F401  repo は fixture
    REGISTER, ledger, ledger_bytes, make, read_yaml, repo, sections, seed, write_yaml,
)
from conftest import decision_register_path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
from ledgerlib.vocab import STOP_REASONS  # noqa: E402

RULES = ROOT / "tools" / "ledger_rules.yaml"
SUPPORT = yaml.safe_load(RULES.read_text(encoding="utf-8"))["decision_support"]
KINDS = ["plan_approval", "final_approval", "accept_major", "design_gap"]
# 判断軸の表に使わない語（評価・推奨の語。事実だけを書く）
BANNED = ["おすすめ", "お勧め", "推奨", "べき", "望ましい", "よい", "良い", "悪い", "安全", "危険", "妥当", "適切", "無難", "賢明"]


def brief_text(root: Path, *args: str) -> str:
    result = ledger(root, "brief", "FUNC-100", *args)
    assert result.returncode == 0, result.stderr
    return result.stdout


def finding(root: Path, rid: str, *, type="spec_conformance", severity="major", status="open") -> None:
    write_yaml(root / "ledger" / "review_findings" / f"{rid}.yaml", {
        "id": rid, "feature_id": "FUNC-100", "type": type, "severity": severity, "status": status,
        "description": f"{rid}の指摘：設計と食い違う"})


# ---------- (1) 判断軸の表 ----------


def test_the_table_has_the_four_kinds_and_two_rules():
    assert list(SUPPORT["kinds"]) == KINDS
    assert len(SUPPORT["rules"]) == 2 and all("推奨" in r for r in SUPPORT["rules"])


@pytest.mark.parametrize("kind", KINDS)
def test_every_axis_has_a_source_that_exists_in_the_copy_unit(kind):
    entry = SUPPORT["kinds"][kind]
    assert entry["label"] and entry["axes"] and entry["split"]
    for a in entry["axes"]:
        assert a["axis"].strip() and a["how"].strip(), a
        path, _, section = a["source"].partition(" ")
        assert (ROOT / path).is_file(), f"{kind}: 出典のファイルが無い {a['source']}"
        assert section.strip() and section in (ROOT / path).read_text(encoding="utf-8"), f"{kind}: 出典の節が無い {a['source']}"
    assert len({a["axis"] for a in entry["axes"]}) == len(entry["axes"])


@pytest.mark.parametrize("kind", KINDS)
def test_no_evaluative_words_in_the_axes(kind):
    entry = SUPPORT["kinds"][kind]
    texts = [entry["split"], *(str(a.get(k) or "") for a in entry["axes"] for k in ("axis", "how", "intent"))]
    found = [(w, t) for t in texts for w in BANNED if w in t]
    assert not found, found


def test_the_ban_list_catches_a_recommendation():
    """検査が反応することを先に確かめる（何も起きないのが正常な検査）。"""
    assert [w for w in BANNED if w in "この案をおすすめする。承認するのが望ましい"] == ["おすすめ", "望ましい"]


def test_brief_stops_point_at_real_stop_reasons_and_only_the_approvals():
    stops = {k: v["brief_stops"] for k, v in SUPPORT["kinds"].items()}
    assert stops == {"plan_approval": ["plan_approval"], "final_approval": ["final_approval", "it_closing"],
                     "accept_major": [], "design_gap": []}
    assert all(s in STOP_REASONS for v in stops.values() for s in v)


# ---------- (2) brief の4種類 ----------


def test_every_kind_shows_the_rules_before_the_first_section_and_the_axes_and_the_split(repo: Path):
    seed(repo, status="planning")
    plan = brief_text(repo)
    seed(repo, status="human_review")
    others = {k: brief_text(repo, "--kind", k) for k in KINDS[1:]}
    for kind, text in {"plan_approval": plan, **others}.items():
        head = text.split("\n## ")[0]
        assert all(f"> {r}" in head for r in SUPPORT["rules"]), kind
        assert "判断軸" in text and "軸が割れる点" in text
        for a in SUPPORT["kinds"][kind]["axes"]:
            assert a["axis"] in text and a["source"] in text, (kind, a["axis"])
        assert " ".join(SUPPORT["kinds"][kind]["split"].split()) in text
        assert "AI が足す軸は" in text            # 追加の軸の置き場所（「追加」と明示）
        assert not [w for w in BANNED if w in text.split("## 1.")[1] and w != "推奨"], kind


def test_the_plan_approval_file_name_is_unchanged_and_the_others_have_the_kind(repo: Path):
    brief_text(repo)
    assert (repo / "runs" / "reports" / "brief-FUNC-100.md").is_file()
    seed(repo, status="human_review")
    brief_text(repo)
    brief_text(repo, "--kind", "accept_major")
    assert (repo / "runs" / "reports" / "brief-FUNC-100-final_approval.md").is_file()
    assert (repo / "runs" / "reports" / "brief-FUNC-100-accept_major.md").is_file()


def test_the_final_approval_premises_are_the_human_gate_refusal_reasons(repo: Path):
    seed(repo, status="human_review")
    refused = ledger(repo, "human-gate", "FUNC-100", "--approve", "--by", "STK-004")
    assert refused.returncode == 1 and "未完了のTask" in refused.stderr

    text = brief_text(repo)

    assert "未完了のTask: DEV-100-01, TST-100-01" in text and "未完了のTask: DEV-100-01, TST-100-01" in refused.stderr
    assert list(sections(text)) == ["何の承認か", "承認の前提", "判断軸", "軸が割れる点", "選択肢と記録のコマンド"]


def test_the_final_approval_lists_findings_and_puts_unverified_into_the_approve_command(repo: Path):
    seed(repo, status="human_review")
    finding(repo, "RVF-001")
    finding(repo, "RVF-002", type="unverified", severity="minor")
    finding(repo, "RVF-003", status="resolved")

    text = brief_text(repo)

    assert "未解決の致命的・重要の指摘：1件" in text and "RVF-001（spec_conformance・major・open）" in text
    assert "RVF-003" not in text                                          # 解消済みは出さない
    assert "確認できなかった範囲（unverified。open）：1件" in text
    approve = next(line for line in text.splitlines() if "**承認する**" in line)
    assert "human-gate FUNC-100 --approve --by" in approve and "--accept-unverified RVF-002" in approve
    assert any("human-gate FUNC-100 --reject" in line and "rework" in line for line in text.splitlines())
    assert "人が明言した場合に限" in text


def test_accept_major_lists_only_the_unresolved_blocking_findings(repo: Path):
    seed(repo, status="executing")
    finding(repo, "RVF-001")
    finding(repo, "RVF-002", severity="critical", type="design_quality")
    finding(repo, "RVF-003", status="accepted")
    finding(repo, "RVF-004", severity="minor")

    text = brief_text(repo, "--kind", "accept_major")

    assert "未解決の致命的・重要の指摘：2件" in text
    assert "RVF-001（spec_conformance・major・open）" in text and "RVF-002（design_quality・critical・open）" in text
    assert "RVF-003" not in text and "RVF-004" not in text
    command = next(line for line in text.splitlines() if "**受け入れる**" in line)
    assert "--accept-major RVF-001,RVF-002 --accept-major-ref <TBD-XXX>" in command


def test_accept_major_says_so_when_there_is_nothing_to_accept(repo: Path):
    seed(repo, status="executing")

    text = brief_text(repo, "--kind", "accept_major")

    assert "未解決の致命的・重要の指摘：0件" in text and "受け入れる対象は無い" in text


def test_design_gap_lists_the_open_waits_and_marks_the_related_ones(repo: Path):
    decision_register_path(repo).write_text(REGISTER, encoding="utf-8", newline="\n")
    seed(repo, status="executing")
    for wid, target, answer in (("WAIT-001", "DEC-001", None), ("WAIT-002", "TBD-009", None), ("WAIT-003", "DEC-001", "decisions:DEC-001")):
        write_yaml(repo / "ledger" / "waits" / f"{wid}.yaml", {
            "id": wid, "kind": "design_gap", "stop_reason": None, "stage": None, "target": {"kind": "decision", "id": target},
            "opened_at": "2026-10-02T00:00:00+09:00", "answers": [], "answer_ref": answer, "answered_at": None,
            "support": "none", "chosen_move": None, "role": None, "note": f"{wid}の不足"})

    text = brief_text(repo, "--kind", "design_gap")

    assert "開いている設計の不足の待ち：2件" in text
    assert "WAIT-001　対象 DEC-001（この Feature に関係）：WAIT-001の不足" in text
    assert "WAIT-002　対象 TBD-009（この Feature との関係は、管理表の関連項目で確かめる）" in text
    assert "WAIT-003" not in text                                         # 答えが結び付いた待ちは出さない


def test_design_gap_says_so_when_no_wait_is_open(repo: Path):
    seed(repo, status="executing")

    text = brief_text(repo, "--kind", "design_gap")

    assert "開いている設計の不足の待ちは無い" in text and "wait-open" in text


def test_the_plan_approval_shows_the_decisions_acknowledged_at_import_only_for_this_plan_version(repo: Path):
    path = repo / "ledger" / "features" / "FUNC-100.yaml"
    data = read_yaml(path)
    data["acknowledged_gaps"] = [{"plan_version": 1, "decisions": ["DEC-007", "DEC-008"], "at": "x"},
                                 {"plan_version": 0, "decisions": ["DEC-009"], "at": "x"}]
    write_yaml(path, data)

    text = make(repo)

    assert "「免除の予定」と明示された決定" in text and "DEC-007, DEC-008" in text and "DEC-009" not in text
    assert "明示は免除ではない" in text and "--exempt-decision" in text


def test_nothing_is_said_about_acknowledged_decisions_when_there_are_none(repo: Path):
    assert "「免除の予定」と明示された決定" not in make(repo)      # 判断軸の表の語（免除の予定）とは別に、明示された決定の行が無い


# ---------- (3) 拒否・読み取りだけ ----------


@pytest.mark.parametrize("kind, status", [
    ("final_approval", "planning"), ("plan_approval", "human_review"), ("accept_major", "planning"),
    ("accept_major", "closed"), ("design_gap", "closed"), ("final_approval", "executing"),
])
def test_a_kind_is_refused_in_a_status_where_it_makes_no_sense(repo: Path, kind: str, status: str):
    seed(repo, status=status)

    result = ledger(repo, "brief", "FUNC-100", "--kind", kind)

    assert result.returncode == 1 and f"status={status}" in result.stderr
    assert not list((repo / "runs").rglob("brief-*")) if (repo / "runs").exists() else True


def test_an_unknown_kind_is_refused(repo: Path):
    assert ledger(repo, "brief", "FUNC-100", "--kind", "approve_everything").returncode == 2


def test_the_integration_plan_in_execution_gets_the_final_approval(repo: Path):
    write_yaml(repo / "ledger" / "features" / "INT-001.yaml", {
        "feature_id": "INT-001", "title": "結合", "status": "executing", "plan_version": 1, "source_requirements": ["REQ-001"],
        "functional_units": [], "design_elements": []})

    result = ledger(repo, "brief", "INT-001")

    assert result.returncode == 0, result.stderr
    assert (repo / "runs" / "reports" / "brief-INT-001-final_approval.md").is_file()


@pytest.mark.parametrize("kind", KINDS)
def test_brief_changes_nothing_in_the_ledger(repo: Path, kind: str):
    seed(repo, status="planning" if kind == "plan_approval" else "human_review")
    finding(repo, "RVF-001")
    before = ledger_bytes(repo)

    result = ledger(repo, "brief", "FUNC-100", "--kind", kind)

    assert result.returncode == 0, result.stderr
    assert ledger_bytes(repo) == before


@pytest.mark.parametrize("kind", KINDS)
def test_without_the_table_brief_stops_instead_of_dropping_the_axes(repo: Path, kind: str):
    seed(repo, status="planning" if kind == "plan_approval" else "human_review")
    rules = repo / "tools" / "ledger_rules.yaml"
    data = yaml.safe_load(rules.read_text(encoding="utf-8"))
    del data["decision_support"]["kinds"][kind]
    rules.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    result = ledger(repo, "brief", "FUNC-100", "--kind", kind)

    assert result.returncode == 1 and "判断軸を示せない" in result.stderr and kind in result.stderr
    assert not list((repo / "runs").rglob("brief-*")) if (repo / "runs").exists() else True
