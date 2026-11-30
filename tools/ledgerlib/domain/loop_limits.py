"""止め時（L1）：機能・結合テスト計画ごとの、Task の実行記録の累計の上限と、止める目印のファイル（層2。台帳を読むだけ）。

1回の実行ごとの上限（ledger_rules.yaml の headless_execution）は run が見る。ここは、同じ機能（または結合テスト計画）の Task の
実行記録を合わせた累計を、ledger_rules.yaml の loop_limits と比べる。判定は台帳の実行記録だけで行う。設定が無い・欠けたときは、
上限が無いのではなく「確かめられない」として止める側に倒す。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, load_rules
from ledgerlib.vocab import INTEGRATION_PREFIX

# 上限のキー → 表示名
LIMIT_KEYS = {"max_cost_usd": "費用の合計（ドル）", "max_runs": "実行の回数", "max_excluded_failures": "試行に数えない失敗の回数"}


@dataclass(frozen=True)
class Totals:
    cost_usd: float
    runs: int
    excluded_failures: int

    def value(self, key: str) -> float:
        return {"max_cost_usd": self.cost_usd, "max_runs": self.runs, "max_excluded_failures": self.excluded_failures}[key]


def totals_of(feature_id: str, tasks: list[dict], executions: list[dict]) -> Totals:
    """機能（または結合テスト計画）に属する Task の実行記録の累計。"""
    task_ids = {t["id"] for t in tasks if t.get("feature_id") == feature_id}
    mine = [e for e in executions if e.get("task_id") in task_ids]
    return Totals(cost_usd=round(sum(float(e.get("total_cost_usd") or 0) for e in mine), 2),
                  runs=len(mine),
                  excluded_failures=sum(1 for e in mine if e.get("excluded_from_attempts")))


def _section_name(feature_id: str) -> str:
    return "integration" if feature_id.startswith(INTEGRATION_PREFIX) else "feature"


def limit_problems(feature_id: str, totals: Totals, rules: dict) -> list[str]:
    """上限に達した項目（達した＝累計が上限以上）。設定が無い・欠けた・数でないときも、確かめられないとして返す。空なら進めてよい。"""
    section = _section_name(feature_id)
    limits = (rules.get("loop_limits") or {}).get(section)
    where = f"ledger_rules.yaml の loop_limits.{section}"
    if not isinstance(limits, dict):
        return [f"止め時の設定（{where}）がありません。上限を確かめられないので進めません"]
    problems = []
    for key, label in LIMIT_KEYS.items():
        limit = limits.get(key)
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
            problems.append(f"止め時の設定 {where}.{key} が正の数ではありません（{limit!r}）。上限を確かめられないので進めません")
        elif totals.value(key) >= limit:
            problems.append(f"{feature_id} の{label} {totals.value(key)} が、上限 {limit}（{where}.{key}）に達しました")
    return problems


def feature_limit_problems(feature_id: str) -> list[str]:
    """今の台帳で、機能（または結合テスト計画）の累計が上限に達していないかを見る。"""
    return limit_problems(feature_id, totals_of(feature_id, _all_entities("task"), _all_entities("execution")), load_rules())


def stop_file_path(rules: dict | None = None, root: Path = REPO_ROOT) -> Path | None:
    """止める目印のファイルの場所。設定が無ければ None（目印では止めない）。"""
    name = ((rules if rules is not None else load_rules()).get("loop_limits") or {}).get("stop_file")
    return root / name if isinstance(name, str) and name.strip() else None
