"""loop（Feature 1つの段5〜6 を、cycle を繰り返して回すコマンド）の、次に cycle を当てる Task と止まる理由（層2。読むだけ）。

各 Task の状態は cycle の判定（domain/cycle.py の gather_state・decide）で決め、回せるかの定義を別に持たない。メインの番のうち
「済んだ作業のゲート待ち」の2種類（SET_ASIDE）は脇に置いて、ほかの Task を回し続け、回せる Task が無くなってから1回で返す
（6d の D2）。それ以外の止まりは、その Task に cycle を当てて、cycle の止まる理由のまま止まる（待ちを開く止まりは cycle が開く）。
loop 自身の途中の状態は持たない（同じ loop を打ち直すと、台帳と git から続きを判断する）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from ledgerlib.domain.cycle import CycleStep, decide, gather_state
from ledgerlib.domain.feature import _is_unit_test_first_task
from ledgerlib.domain.gates import _is_test_code_review_gate
from ledgerlib.domain.loop_limits import totals_of
from ledgerlib.domain.review import TEST_CODE_REVIEW_POINT
from ledgerlib.store import _all_entities, load_entity, reading_once
from ledgerlib.vocab import CYCLE_STOP_REASONS

# 脇に置く止まり（済んだ作業のゲート待ち・テスト側の直し待ち）。メインの番だが、ほかの Task は回せる
SET_ASIDE = ("gate_pending", "test_side_pending")
# 回せないが、loop を止める理由にもならない止まり（ほかの Task の完了で解ける）
WAITING = ("blocked_by_dependency",)


@dataclass(frozen=True)
class LoopPick:
    task_id: str = ""                  # 次に cycle を当てる Task（止まるときは、止まる理由の Task。無ければ空）
    stop: str = ""                     # 止まる理由（CYCLE_STOP_REASONS）。cycle を当てるときは空
    detail: str = ""
    set_aside: tuple[str, ...] = ()    # 脇に置いた Task（ゲート待ち・テスト側の直し待ち）

    def __post_init__(self) -> None:
        assert not self.stop or self.stop in CYCLE_STOP_REASONS, self.stop


def feature_task_ids(feature_id: str) -> list[str]:
    """Feature の Task を、回す順（Test Task → Dev Task、それぞれ ID の昇順）に。中止した Task は除く。"""
    tasks = [t for t in _all_entities("task") if t.get("feature_id") == feature_id and t.get("status") != "cancelled"]
    return [t["id"] for t in sorted(tasks, key=lambda t: (not t["id"].startswith("TST-"), t["id"]))]


def _id_number(entity_id: object) -> int:
    """`<種類>-<番号>` の番号（読めなければ -1。最後に選ばれない側に倒す）。"""
    m = re.search(r"-([0-9]+)$", str(entity_id or ""))
    return int(m.group(1)) if m else -1


def retriable_after_review(task_id: str) -> bool:
    """段5a（テストコードの敵対レビュー）の不合格の後の打ち直しとして、loop が回し直してよい Test Task か（6d 順7b の B4）。
    テスト先行の単体の Test Task が failed で、段5a のゲートの最後の Evidence が failed で、その Task の未解決の段5a の指摘が
    1件以上あり、すべて fix_test_code（テストコードを直す）に仕分け済みのとき。仕分けの無い指摘・別の仕分けがあれば、メインの番のまま。"""
    task = load_entity("task", task_id)
    if not task or task.get("status") != "failed" or not _is_unit_test_first_task(task):
        return False
    gates = {i["id"] for i in task.get("checklist") or [] if _is_test_code_review_gate(task, i)}
    # 最後の Evidence は、ID の番号の順で選ぶ（文字列の順だと、桁の増えた番号（1000）が、前の番号（999）より前になる）
    results = sorted((_id_number(e.get("evidence_id")), e.get("result")) for e in _all_entities("evidence")
                     if e.get("related_checklist_id") in gates and e.get("validity", "valid") == "valid")
    if not results or results[-1][1] != "failed":
        return False
    open_findings = [f for f in _all_entities("review_finding") if f.get("task_id") == task_id
                     and f.get("review_point") == TEST_CODE_REVIEW_POINT and f.get("status") == "open"]
    return bool(open_findings) and all((f.get("triage") or {}).get("action") == "fix_test_code" for f in open_findings)


def task_steps(task_ids: list[str]) -> list[tuple[str, CycleStep]]:
    """各 Task に cycle の判定を当てた結果（--override は付けない。--retry は、段5a の不合格の後の打ち直しの Task だけ：
    retriable_after_review）。台帳は1回だけ読む（Task ごとに読み直すと、Evidence・実行記録の全件を Task の数だけ読む）。"""
    with reading_once():
        return [(tid, decide(gather_state(tid), retry=retriable_after_review(tid))) for tid in task_ids]


def pick(steps: list[tuple[str, CycleStep]]) -> LoopPick:
    """次に cycle を当てる Task か、止まる理由。マージ（依存元より先に依存先を主ブランチへ入れる）→ 実行 → それ以外の止まり →
    脇に置いた Task のまとめ → 段5〜6 の終わり、の順。"""
    set_aside = tuple(tid for tid, s in steps if s.stop in SET_ASIDE)
    for wanted in (("merge",), ("reset_branch", "sync_branch", "run", "test_code_review")):
        found = next((tid for tid, s in steps if s.action in wanted), None)
        if found:
            return LoopPick(task_id=found, set_aside=set_aside)
    other = next(((tid, s) for tid, s in steps if s.stop and s.stop not in SET_ASIDE + WAITING), None)
    if other:
        return LoopPick(task_id=other[0], stop=other[1].stop, detail=other[1].detail, set_aside=set_aside)
    if set_aside:
        return LoopPick(stop="main_turn_batch", detail=f"ゲート待ち・テスト側の直し待ち：{', '.join(set_aside)}", set_aside=set_aside)
    waiting = [tid for tid, s in steps if s.stop in WAITING]
    if waiting:      # 依存先が回せず、脇にも置かれていない（依存先が Feature の外など）。台帳を確かめる
        return LoopPick(stop="precondition", detail=f"依存の Task が回せないまま残っています：{', '.join(waiting)}")
    if not steps:
        return LoopPick(stop="precondition", detail="Feature に回す Task がありません")
    return LoopPick(stop="not_owned_stage")


# ---- ループ全体の上限（人が開始時に指定する終了時刻と費用。6d の 3.3・D3） ----

def parse_until(text: str, now: datetime) -> tuple[datetime | None, str | None]:
    """--until の時刻。HH:MM は今日のその時刻、時差の無い日時はこの端末の時刻とみなす。(時刻, None) か (None, 理由)。"""
    try:
        if re.fullmatch(r"\d{1,2}:\d{2}", text):
            hour, minute = map(int, text.split(":"))
            value = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        else:
            value = datetime.fromisoformat(text)
            if value.tzinfo is None:
                value = value.replace(tzinfo=now.tzinfo)
    except ValueError:
        return None, f"--until {text} を時刻として読めません（HH:MM か YYYY-MM-DDTHH:MM）"
    if value <= now:
        return None, f"--until {value:%Y-%m-%d %H:%M} は、もう過ぎています"
    return value, None


def _started_at(execution: dict, tz) -> datetime | None:
    try:
        value = datetime.fromisoformat(str(execution.get("started_at")))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=tz)


def cost_since(feature_id: str, started: datetime, tasks: list[dict], executions: list[dict]) -> float:
    """開始の後に始まった、この Feature の Task の実行記録の費用の合計（loop_limits.totals_of。数えるのは run の分だけ）。
    開始時刻を読めない実行記録は、開始の後に数える（止める側に倒す）。"""
    since = [e for e in executions if (at := _started_at(e, started.tzinfo)) is None or at >= started]
    return totals_of(feature_id, tasks, since).cost_usd


def budget_problem(feature_id: str, started: datetime, until: datetime, max_cost: float, now: datetime,
                   tasks: list[dict], executions: list[dict], extra_cost: float = 0.0) -> str | None:
    """ループ全体の上限に達したか（終了時刻、cost_since の費用に extra_cost を足したもの）。extra_cost は、実行記録に残らない
    費用（loop の中で cycle が起動した段5a のレビュー。6d 順7b の D13）。"""
    if now >= until:
        return f"終了時刻 {until:%Y-%m-%d %H:%M} を過ぎました"
    cost = round(cost_since(feature_id, started, tasks, executions) + extra_cost, 6)
    if cost >= max_cost:
        return f"開始からの費用 {cost} ドルが、上限 {max_cost} ドルに達しました"
    return None
