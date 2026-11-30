# ledger.py の carry-over（stale化したEvidenceの引き継ぎ）・resolve-finding（Findingの解消）・
# import-planの制御文字の拒否 の回帰テスト。
#
# - carry-over：stale出力のIDを明示して引き継ぐ。同じclaimは1件にまとめ、validな後継があるもの・
#   対象ファイルに未コミットの変更があるものは拒否し、拒否があれば何も作らない（過去のFeatureの古いstaleまで
#   複製した手書きスクリプトの誤りを、コマンドで起こさないため）。
# - resolve-finding：openのFindingだけを、根拠つきでresolvedにする（台帳のYAMLを直接書き換えない）。
# - 制御文字：計画のパス等に混入したバックスペース等を、取り込みの前に拒否する。
#
# REPO_ROOT は ledger.py 内で `__file__` から固定されるため、tools/一式を一時ディレクトリへ複写し、
# 独立したLedger・gitリポジトリで検証する（実データを汚さない）。
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, encoding="utf-8", errors="replace",
    ).stdout.strip()


def ledger(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "tools" / "ledger.py"), *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace",
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    ledger(tmp_path, "init")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "x.py").write_text("v = 1\n", encoding="utf-8")
    (tmp_path / "src" / "y.py").write_text("v = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "first")
    return tmp_path


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _evidence(evd_id: str, claim: str, validity: str, refs: list[str] | None = None) -> dict:
    data = {
        "evidence_id": evd_id,
        "claim": claim,
        "subject_revision": "abc1234",
        "method": "manual_review",
        "source": "メインセッション：code-review",
        "result": "passed",
        "artifact_refs": refs if refs is not None else ["src/x.py"],
        "validity": validity,
        "related_checklist_id": claim,
    }
    if validity == "stale":
        data["stale_reason"] = "abc1234..HEADで対象ファイルが変更された: src/x.py"
    return data


def _put(repo: Path, data: dict) -> None:
    _write_yaml(repo / "ledger" / "evidence" / f"{data['evidence_id']}.yaml", data)


def _evidence_files(repo: Path) -> list[str]:
    return sorted(p.name for p in (repo / "ledger" / "evidence").glob("EVD-*.yaml"))


def _load(repo: Path, evd_id: str) -> dict:
    return yaml.safe_load((repo / "ledger" / "evidence" / f"{evd_id}.yaml").read_text(encoding="utf-8"))


# ---------- carry-over ----------


def test_carry_over_creates_valid_evidence_at_head(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "git logで既知の修正だけと確認")
    assert r.returncode == 0, r.stderr
    new = _load(repo, "EVD-002")
    assert new["validity"] == "valid"
    assert new["claim"] == "DEV-100-01-C01"
    assert new["subject_revision"] == _git(repo, "rev-parse", "--short", "HEAD")
    assert new["carried_over_from"] == "EVD-001"
    assert new["carried_over_note"] == "git logで既知の修正だけと確認"
    # 旧Evidenceはstaleのまま残る（監査記録）
    assert _load(repo, "EVD-001")["validity"] == "stale"


def test_carry_over_dry_run_creates_nothing(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "確認", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "dry-run" in r.stdout
    assert _evidence_files(repo) == ["EVD-001.yaml"]


def test_carry_over_merges_same_claim_into_one(repo: Path):
    # 同じclaimのstaleが2件（再検証を繰り返した場合）。新しいvalidは1件だけにする
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    _put(repo, _evidence("EVD-002", "DEV-100-01-C01", "stale"))
    r = ledger(repo, "carry-over", "EVD-001,EVD-002", "--checked", "確認")
    assert r.returncode == 0, r.stderr
    assert _evidence_files(repo) == ["EVD-001.yaml", "EVD-002.yaml", "EVD-003.yaml"]
    assert _load(repo, "EVD-003")["carried_over_from"] == "EVD-002"


def test_carry_over_rejects_valid_evidence_and_creates_nothing(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    _put(repo, _evidence("EVD-002", "DEV-100-01-C02", "valid"))
    r = ledger(repo, "carry-over", "EVD-001", "EVD-002", "--checked", "確認")
    assert r.returncode == 1
    assert "EVD-002" in r.stderr and "validity=valid" in r.stderr
    assert _evidence_files(repo) == ["EVD-001.yaml", "EVD-002.yaml"]   # 何も作らない（EVD-001も引き継がない）


def test_carry_over_rejects_when_valid_successor_exists(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    _put(repo, _evidence("EVD-002", "DEV-100-01-C01", "valid"))   # 同じclaimのvalid（引き継ぎ済み）
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "確認")
    assert r.returncode == 1
    assert "引き継ぎ済み" in r.stderr
    assert _evidence_files(repo) == ["EVD-001.yaml", "EVD-002.yaml"]


def test_carry_over_rejects_unknown_id(repo: Path):
    r = ledger(repo, "carry-over", "EVD-999", "--checked", "確認")
    assert r.returncode == 1
    assert "存在しません" in r.stderr


def test_carry_over_rejects_stale_without_change_detection_reason(repo: Path):
    data = _evidence("EVD-001", "DEV-100-01-C01", "stale")
    data["stale_reason"] = "手で書いた理由"
    _put(repo, data)
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "確認")
    assert r.returncode == 1
    assert "変更検知" in r.stderr


def test_carry_over_rejects_uncommitted_change_in_artifact(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    (repo / "src" / "x.py").write_text("v = 2\n", encoding="utf-8")   # 未コミット
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "確認")
    assert r.returncode == 1
    assert "未コミット" in r.stderr
    assert _evidence_files(repo) == ["EVD-001.yaml"]


def test_carry_over_rejects_when_git_cannot_tell_whether_the_artifact_is_clean(repo: Path):
    # git status が失敗する対象（壊れたパス指定）。出力が空なのを「未コミットの変更は無い」と読んで引き継がない（QC-24）
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale", refs=[":(badmagic)src/x.py"]))
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "確認")
    assert r.returncode == 1
    assert "確かめられません" in r.stderr
    assert _evidence_files(repo) == ["EVD-001.yaml"]


def test_carry_over_ignores_uncommitted_change_in_unrelated_file(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale", refs=["src/x.py"]))
    (repo / "src" / "y.py").write_text("v = 2\n", encoding="utf-8")   # 対象外のファイル
    r = ledger(repo, "carry-over", "EVD-001", "--checked", "確認")
    assert r.returncode == 0, r.stderr


def test_carry_over_requires_checked(repo: Path):
    _put(repo, _evidence("EVD-001", "DEV-100-01-C01", "stale"))
    r = ledger(repo, "carry-over", "EVD-001")
    assert r.returncode != 0
    assert "--checked" in r.stderr
    r2 = ledger(repo, "carry-over", "EVD-001", "--checked", "  ")
    assert r2.returncode == 1


# ---------- resolve-finding ----------


def _finding(rvf_id: str, status: str) -> dict:
    return {
        "type": "code_quality", "severity": "low", "description": "テスト用", "id": rvf_id,
        "feature_id": "FUNC-100", "status": status,
    }


def test_resolve_finding_sets_status_and_resolution(repo: Path):
    _write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _finding("RVF-001", "open"))
    r = ledger(repo, "resolve-finding", "RVF-001", "--resolution", "TBD-XXXとして登録し、持ち越した")
    assert r.returncode == 0, r.stderr
    d = yaml.safe_load((repo / "ledger" / "review_findings" / "RVF-001.yaml").read_text(encoding="utf-8"))
    assert d["status"] == "resolved"
    assert d["resolution"] == "TBD-XXXとして登録し、持ち越した"
    assert d["description"] == "テスト用"   # 他の項目は変えない


@pytest.mark.parametrize("status", ["resolved", "accepted"])
def test_resolve_finding_rejects_non_open(repo: Path, status: str):
    _write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _finding("RVF-001", status))
    r = ledger(repo, "resolve-finding", "RVF-001", "--resolution", "根拠を書いた十分な長さの文章")
    assert r.returncode == 1
    assert f"status={status}" in r.stderr


def test_resolve_finding_requires_real_resolution(repo: Path):
    _write_yaml(repo / "ledger" / "review_findings" / "RVF-001.yaml", _finding("RVF-001", "open"))
    r = ledger(repo, "resolve-finding", "RVF-001", "--resolution", "済")
    assert r.returncode == 1
    d = yaml.safe_load((repo / "ledger" / "review_findings" / "RVF-001.yaml").read_text(encoding="utf-8"))
    assert d["status"] == "open"


def test_resolve_finding_rejects_missing_finding(repo: Path):
    r = ledger(repo, "resolve-finding", "RVF-404", "--resolution", "根拠を書いた十分な長さの文章")
    assert r.returncode == 1
    assert "存在しません" in r.stderr


# ---------- import-plan の制御文字 ----------


def _plan_with(repo: Path, condition: str) -> Path:
    plan = {
        "feature_id": "FUNC-100",
        "test_cases": [{
            "id": "UT-001", "functional_unit_id": "FU-100-01", "viewpoint": "正常系",
            "applicability": "applicable", "risk_level": "low", "generation_reason": "テスト用",
            "test_level": "unit", "condition": condition, "expected_result": "何も起きない",
        }],
    }
    path = repo / "plan.yaml"
    path.write_text(yaml.safe_dump(plan, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def test_import_plan_rejects_control_character(repo: Path):
    # パスのバックスラッシュのエスケープ解釈ミスで混入するバックスペース（U+0008）
    plan = _plan_with(repo, "保存先は C:" + chr(8) + "ackups")
    r = ledger(repo, "import-plan", str(plan))
    assert r.returncode == 1
    assert "U+0008" in r.stderr
    assert "plan.test_cases[0].condition" in r.stderr
    assert not (repo / "ledger" / "test_cases" / "UT-001.yaml").exists()


def test_import_plan_allows_newline_and_tab_in_text(repo: Path):
    plan = _plan_with(repo, "1行目\n2行目\t（タブ）")
    r = ledger(repo, "import-plan", str(plan))
    assert "制御文字" not in r.stderr   # 他の検証で止まる場合があっても、制御文字では止まらない
