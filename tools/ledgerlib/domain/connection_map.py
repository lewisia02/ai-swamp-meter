"""連携の地図（機能間のつながりの組 LNK-*）の読み取りと検査、テストが無いつなぎ目の検出。"""
from __future__ import annotations

from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.feature import _is_integration
from ledgerlib.paths import CONNECTION_MAP_FILE
from ledgerlib.store import _all_entities, load_yaml, validate_against_schema


def _load_map() -> dict | None:
    return load_yaml(CONNECTION_MAP_FILE) if CONNECTION_MAP_FILE.exists() else None


def _map_problems(cmap: dict) -> list[str]:
    errors = validate_against_schema(cmap, "connection_map", "connection_map")
    if errors:
        return errors
    catalog = _load_catalog()
    known = {e["id"] for e in catalog.get("design_elements", [])} if catalog else None
    seen: set[str] = set()
    for link in cmap.get("links", []):
        if link["id"] in seen:
            errors.append(f"{link['id']}: 組のIDが重複しています")
        seen.add(link["id"])
        if known is not None:
            unknown = [e for e in link["from"] + link["to"] if e not in known]
            if unknown:
                errors.append(f"{link['id']}: 機能一覧に無い設計要素を両端にしています: {', '.join(unknown)}")
    return errors


def _map_gaps() -> list[dict]:
    """除外の理由が無く、確かめる結合テスト計画のIT（seam・applicable）が1件も無い組。地図が無ければ空。"""
    cmap = _load_map()
    if not cmap:
        return []
    fu_feature = {fu["id"]: fu.get("feature_id") for fu in _all_entities("functional_unit")}
    covered: set[str] = set()
    for tc in _all_entities("test_case"):
        if (_is_integration(fu_feature.get(tc.get("functional_unit_id"))) and tc.get("applicability") == "applicable"
                and tc.get("integration_kind") == "seam"):
            covered |= set(tc.get("connection_refs") or [])
    return [link for link in cmap.get("links", []) if not link.get("exclusion") and link["id"] not in covered]
