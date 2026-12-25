"""3 大真实 .eprj3 案例端到端验收测试（Case 1 基线 / Case 2 ECO 正反例 / Case 3 AutoFix 归零）。"""

from __future__ import annotations

import shutil
from pathlib import Path

from eda_guard.agent.workflow import run_autofix_workflow
from eda_guard.eco.diff_engine import compare_projects
from eda_guard.eprj3.model import build_project_model
from eda_guard.eprj3.parser import load_project
from eda_guard.gates import run_all_gates
from eda_guard.llm import LLMConfig
from eda_guard.report.html_report import write_html_report
from eda_guard.schemas import GateStatus, Severity


CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_case1_555_typec_clean_baseline_and_html_export(tmp_path: Path) -> None:
    proj = load_project(CASES_DIR / "case1_555_typec_breather")
    report, model = run_all_gates(proj)
    assert report.overall_status == GateStatus.CONDITIONAL
    assert report.release_verdict == "NOT_AUTHORIZED_FOR_FABRICATION"
    assert all(g.status == GateStatus.PASS for g in report.gates[:4])
    assert report.gates[5].status == GateStatus.NOT_RUN
    assert len(report.bundle_sha256) == 64

    html_out = write_html_report(tmp_path / "case1.html", report, model)
    html_text = html_out.read_text(encoding="utf-8")
    assert "case1_555_typec_breather" in html_text
    assert "BOARD OUTLINE 1600" in html_text
    assert "#嘉立创EDA AI生态热身赛" in html_text


def test_case2_esp32_eco_safe_passes_without_false_positive() -> None:
    old_m = build_project_model(load_project(CASES_DIR / "case2_esp32_eco_old"))
    safe_m = build_project_model(load_project(CASES_DIR / "case2_esp32_eco_new_safe"))
    eco = compare_projects(old_m, safe_m)

    assert eco.status == GateStatus.PASS
    assert eco.stats["blocker"] == 0
    assert eco.stats["high"] == 0
    rule_ids = {c.rule_id for c in eco.changes}
    assert "ECO-VALUE-CHANGED" in rule_ids
    assert "ECO-TP-ADDED" in rule_ids


def test_case2_esp32_eco_risky_blocks_all_three_hazards() -> None:
    old_proj = load_project(CASES_DIR / "case2_esp32_eco_old")
    risky_proj = load_project(CASES_DIR / "case2_esp32_eco_new_risky")
    report, _ = run_all_gates(risky_proj, baseline_project=old_proj)

    assert report.overall_status == GateStatus.FAIL
    assert report.release_verdict == "BLOCKED"
    assert report.eco_report is not None
    assert report.eco_report.status == GateStatus.FAIL

    eco_rules = {c.rule_id for c in report.eco_report.changes if c.severity == Severity.BLOCKER}
    assert "ECO-DECAP-REMOVED" in eco_rules
    assert "ECO-PWR-OPEN" in eco_rules
    assert "ECO-PIN-DRIFT" in eco_rules


def test_case3_stm32_fault_injection_and_autofix_to_zero(tmp_path: Path) -> None:
    work_dir = tmp_path / "case3_work"
    shutil.copytree(CASES_DIR / "case3_stm32_fault_injection", work_dir)

    # 先测 dry-run：不落盘，文件哈希不变
    dry_res = run_autofix_workflow(work_dir, dry_run=True, llm_config=LLMConfig(provider="deterministic"))
    assert dry_res.before_report.overall_status == GateStatus.FAIL
    assert len(dry_res.before_report.all_findings) >= 5
    before_rules = {f.rule_id for f in dry_res.before_report.all_findings}
    assert {"L1-REF-001", "L2-PIN-NEARMISS", "L3-NET-MISMATCH", "L4-OUTLINE-OOB", "L4-PWR-WIDTH"} <= before_rules
    assert dry_res.patch_result is not None and dry_res.patch_result.modified_files == []

    # 正式执行 autofix 闭环：建快照 → 无损补丁 → 磁盘重载复验归零
    res = run_autofix_workflow(work_dir, dry_run=False, llm_config=LLMConfig(provider="deterministic"))
    assert res.rolled_back is False
    assert res.patch_result is not None
    assert Path(res.patch_result.snapshot_dir).is_dir()
    assert len(res.patch_result.applied_ops) >= 5
    assert len(res.after_report.all_findings) == 0
    assert all(g.status == GateStatus.PASS for g in res.after_report.gates[:4])
    assert res.after_report.overall_status == GateStatus.CONDITIONAL
    assert len(res.evidence_bundle_sha256) == 64
    assert len(res.audit_trail) == 7
