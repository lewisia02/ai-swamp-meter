"""cost（コスト実績）：headless 実行の記録と、Claude Code の会話記録から、Feature ごとのトークン数・費用を集計する。"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path
from typing import Any

from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _claude_project_dir, _session_id_of
from ledgerlib.store import _all_entities, entity_path, load_yaml

# ---------- cost（コスト実績） ----------
#
# 計測できる範囲は3つ。
#   (A) headless実行（Worker・テスター等）：実行記録のusage・model_usage・total_cost_usd
#   (B) メインセッション、(C) サブエージェント：Claude Codeの会話記録（<設定ディレクトリ>/projects/<パス>/）
# 会話記録にはUSD換算が無く、この仕組みは価格表を持たないため、(B)(C)はトークン数のみ。
# (B)(C)はFeatureの着手〜承認の期間で切る近似で、同じ期間の別Featureの作業を含みうる。
# 会話記録は同じ応答が複数行に書かれるため、応答ID（message.id）で重複を除く。

_TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
_TOKEN_LABELS = ("入力", "出力", "キャッシュ読取", "キャッシュ作成")
_MODEL_USAGE_KEYS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
_UNKNOWN_MODEL = "(記録なし)"


def _parse_ts(value: Any) -> datetime.datetime | None:
    try:
        ts = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.astimezone()
    return ts


def _empty_tokens() -> dict[str, int]:
    return {**{k: 0 for k in _TOKEN_KEYS}, "count": 0}


def _scan_transcript(path: Path, since: datetime.datetime, until: datetime.datetime) -> dict[str, dict[str, int]]:
    """会話記録（JSONL）を読み、期間内の応答をモデル別のトークン数に集計する。応答IDで重複を除く。"""
    by_id: dict[str, tuple[str, dict[str, int]]] = {}
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            usage, model, message_id = message.get("usage"), message.get("model"), message.get("id")
            if not (isinstance(usage, dict) and model and message_id) or model == "<synthetic>":
                continue
            ts = _parse_ts(record.get("timestamp"))
            if ts is None or ts < since or ts > until:
                continue
            _, tokens = by_id.setdefault(message_id, (model, {k: 0 for k in _TOKEN_KEYS}))
            for k in _TOKEN_KEYS:
                tokens[k] = max(tokens[k], int(usage.get(k) or 0))
    result: dict[str, dict[str, int]] = {}
    for model, tokens in by_id.values():
        acc = result.setdefault(model, _empty_tokens())
        for k in _TOKEN_KEYS:
            acc[k] += tokens[k]
        acc["count"] += 1
    return result


def _merge_tokens(into: dict[str, dict[str, int]], other: dict[str, dict[str, int]]) -> None:
    for model, tokens in other.items():
        acc = into.setdefault(model, _empty_tokens())
        for k in (*_TOKEN_KEYS, "count"):
            acc[k] += tokens.get(k, 0)


def _feature_cost_window(feature: dict, since: str | None, until: str | None) -> tuple[datetime.datetime, datetime.datetime]:
    start = _parse_ts(since) if since else _parse_ts((feature.get("selection") or {}).get("selected_at"))
    if start is None:
        raise ValueError("期間の開始を決められません。--since で指定してください（Featureにselection.selected_atがありません）")
    end = _parse_ts(until) if until else _parse_ts((feature.get("human_gate") or {}).get("decided_at"))
    return start, end or datetime.datetime.now(datetime.timezone.utc)


def _fmt_int(n: int) -> str:
    return f"{n:,}"


def _token_rows(label: str, tokens_by_model: dict[str, dict[str, int]], count_label: str) -> list[str]:
    rows = []
    for model in sorted(tokens_by_model):
        t = tokens_by_model[model]
        rows.append(
            f"| {label} | {model} | {_fmt_int(t['count'])}{count_label} | "
            + " | ".join(_fmt_int(t[k]) for k in _TOKEN_KEYS) + " | - |"
        )
    return rows


def _execution_usd(execution: dict) -> float:
    """1回のTask実行の金額（USD）。モデルごとの記録（model_usage）があればその合計、無ければ total_cost_usd（_render_cost の A と同じ取り方）。"""
    model_usage = execution.get("model_usage") or {}
    if model_usage:
        return sum(float(mu.get("costUSD") or 0) for mu in model_usage.values())
    return float(execution.get("total_cost_usd") or 0)


def _rework_counts(feature: dict, tasks: list[dict], executions: list[dict]) -> dict[str, int]:
    """やり直しの量（金額に表れない手戻り）：再計画の回数、Task実行の回数とうち失敗・打切り、複数回実行したTaskの数。
    `executions` は、このFeatureのTaskの実行記録。"""
    task_ids = {t["id"] for t in tasks}
    return {
        "replans": len(feature.get("replan_history") or []),
        "runs": len(executions),
        "runs_not_ok": sum(1 for e in executions if e.get("status") != "succeeded"),
        "retried": sum(1 for tid in task_ids if sum(1 for e in executions if e.get("task_id") == tid) > 1),
    }


def _render_cost(feature_id: str, since: str | None = None, until: str | None = None) -> str:
    feature_path = entity_path("feature", feature_id)
    if not feature_path.exists():
        raise ValueError(f"Feature {feature_id} が見つかりません")
    feature = load_yaml(feature_path)
    start, end = _feature_cost_window(feature, since, until)
    tasks = [t for t in _all_entities("task") if t.get("feature_id") == feature_id]
    task_ids = {t["id"] for t in tasks}
    executions = [e for e in _all_entities("execution") if e.get("task_id") in task_ids]
    project_dir = _claude_project_dir()

    exec_sessions: set[str] = set()
    for e in _all_entities("execution"):
        sid = _session_id_of(e)
        if sid:
            exec_sessions.add(sid)
    reports_dir = REPO_ROOT / "runs" / "reports"
    for p in [*reports_dir.glob("test-analysis-*-exec.yaml"), *reports_dir.glob("plan-*-exec*.yaml")]:   # plan-* は run-plan（差し戻しの -retry1 を含む）
        sid = (load_yaml(p) or {}).get("session_id")
        if sid:
            exec_sessions.add(sid)

    lines = [f"# コスト実績　{feature_id}", "",
             f"集計期間：{start.isoformat(timespec='seconds')} 〜 {end.isoformat(timespec='seconds')}"
             "（Featureの着手〜Human Gate承認。承認前は現在まで）", ""]
    header = ["| 区分 | モデル | 回数 | " + " | ".join(_TOKEN_LABELS) + " | 金額(USD) |",
              "|---|---|---|" + "---|" * (len(_TOKEN_LABELS) + 1)]

    # (A) headless実行
    lines += ["## A. Task実行（Worker・テスター。実行記録より。自動）", ""]
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for e in executions:
        kind = str(e.get("task_id", "?"))[:3]
        model_usage = e.get("model_usage") or {}
        if model_usage:
            per_model = {
                m: {
                    **{k: int(mu.get(mk) or 0) for k, mk in zip(_TOKEN_KEYS, _MODEL_USAGE_KEYS)},
                    "usd": _execution_usd({"model_usage": {m: mu}}),
                }
                for m, mu in model_usage.items()
            }
        else:
            usage = e.get("usage") or {}
            models = _UNKNOWN_MODEL
            sid, transcript = _session_id_of(e), None
            if project_dir and sid and (project_dir / f"{sid}.jsonl").exists():
                found = _scan_transcript(project_dir / f"{sid}.jsonl",
                                         datetime.datetime.min.replace(tzinfo=datetime.timezone.utc),
                                         datetime.datetime.max.replace(tzinfo=datetime.timezone.utc))
                transcript = sorted(found)
            if transcript:
                models = "、".join(transcript) + "（会話記録より）"
            per_model = {models: {**{k: int(usage.get(k) or 0) for k in _TOKEN_KEYS}, "usd": _execution_usd(e)}}
        for model, t in per_model.items():
            g = groups.setdefault((kind, model), {**{k: 0 for k in _TOKEN_KEYS}, "usd": 0.0, "runs": 0, "not_ok": 0})
            for k in _TOKEN_KEYS:
                g[k] += t[k]
            g["usd"] += t["usd"]
            g["runs"] += 1
            g["not_ok"] += 0 if e.get("status") == "succeeded" else 1
    if groups:
        lines += header
        total_usd = 0.0
        for (kind, model), g in sorted(groups.items()):
            total_usd += g["usd"]
            note = f"（うち失敗・打切り{g['not_ok']}）" if g["not_ok"] else ""
            lines.append(
                f"| {kind}実行 | {model} | {g['runs']}回{note} | "
                + " | ".join(_fmt_int(g[k]) for k in _TOKEN_KEYS) + f" | {g['usd']:.2f} |"
            )
        lines.append(f"| 合計 | | | | | | | {total_usd:.2f} |")
    else:
        lines.append("Task実行の記録がありません。")
    lines.append("")

    # (B)(C) 会話記録
    lines += ["## B. メインセッション、C. サブエージェント（会話記録より。自動。トークンのみ）", ""]
    if project_dir is None:
        lines += ["会話記録のフォルダが見つからないため、計測できません"
                  "（別の端末で作業した、または会話記録が削除された可能性があります）。", ""]
    else:
        main_tokens: dict[str, dict[str, int]] = {}
        sub_tokens: dict[str, dict[str, dict[str, int]]] = {}
        for transcript in sorted(project_dir.glob("*.jsonl")):
            if transcript.stem not in exec_sessions:
                _merge_tokens(main_tokens, _scan_transcript(transcript, start, end))
            for sub in sorted((project_dir / transcript.stem / "subagents").glob("agent-*.jsonl")):
                agent_type = "(不明)"
                meta_path = sub.with_suffix(".meta.json")
                if meta_path.exists():
                    try:
                        agent_type = json.loads(meta_path.read_text(encoding="utf-8")).get("agentType") or agent_type
                    except ValueError:
                        pass
                _merge_tokens(sub_tokens.setdefault(agent_type, {}), _scan_transcript(sub, start, end))
        lines += header
        rows = _token_rows("メインセッション", main_tokens, "応答")
        for agent_type in sorted(sub_tokens):
            rows += _token_rows(f"サブエージェント：{agent_type}", sub_tokens[agent_type], "応答")
        lines += rows if rows else ["| （期間内の記録なし） | | | | | | | |"]
        lines.append("")

    # やり直しの指標
    rc = _rework_counts(feature, tasks, executions)
    lines += ["## やり直しの指標（Ledgerより。自動。金額に表れない手戻りの量）", "",
              f"- 再計画（replan）：{rc['replans']}回",
              f"- Task実行：{rc['runs']}回（うち失敗・打切り{rc['runs_not_ok']}回）、複数回実行したTask {rc['retried']}件 / 全{len(tasks)}件", ""]

    lines += ["## 計測方法と限界", "",
              "- A：`claude -p` の出力（usage・modelUsage・total_cost_usd）を実行記録に保存したもの。`model_usage` を保存する前の記録は、"
              "モデルを会話記録から補うか「(記録なし)」とする。",
              "- B・C：会話記録から集計。応答IDで重複を除いている。金額は換算しない（会話記録にUSDが無く、価格表を持たないため）。",
              "- B・Cは期間で切る近似。同じ期間の別Featureの作業、Feature承認後の作業（承認前の報告では現在まで）を含みうる。",
              "- キャッシュ読取は、長い会話で毎ターン再読み込みされる分を含み、入力より桁が大きくなりやすい。"
              "サブエージェント完了通知に出るトークン数はキャッシュ読取を含まない別の数え方で、この表とは一致しない。",
              "- 別の端末・別のユーザーで作業した分の会話記録は、その端末にあり、ここには含まれない"
              "（Aの「(記録なし)」やB・Cの少なさに表れる）。",
              "- この表に無いもの：人の作業時間、Claude Code外の費用。", ""]
    return "\n".join(lines)


def cmd_cost(args: argparse.Namespace) -> int:
    try:
        content = _render_cost(args.feature_id, args.since, args.until)
    except ValueError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"cost-{args.feature_id}.md"
    out_path.write_text(content, encoding="utf-8")
    print(content)
    print(f"生成しました: {out_path}")
    return 0
