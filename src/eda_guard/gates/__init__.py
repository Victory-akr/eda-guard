"""6 层门禁统一编排器与 SHA-256 证据包签发引擎。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from eda_guard import __version__
from eda_guard.eco.diff_engine import run_l5_eco_gate
from eda_guard.eprj3.model import ProjectModel, build_project_model
from eda_guard.eprj3.parser import Eprj3Project
from eda_guard.gateway.bridge import GatewayClient, evaluate_gateway_gate
from eda_guard.gates.l1_structure import run_l1_structure_gate
from eda_guard.gates.l2_schematic_erc import run_l2_schematic_erc_gate
from eda_guard.gates.l3_cross_sync import run_l3_cross_sync_gate
from eda_guard.gates.l4_pcb_geometry import run_l4_pcb_geometry_gate
from eda_guard.schemas import GateResult, GateStatus, VerificationReport


RULE_CATALOG: list[dict[str, str]] = [
    {"rule_id": "L1-MANIFEST-001", "gate": "L1", "severity": "BLOCKER", "description": "Manifest 缺少必需字段（name/format/profile）"},
    {"rule_id": "L1-MANIFEST-002", "gate": "L1", "severity": "BLOCKER", "description": "Manifest 声明了原理图但目录无 .esch2"},
    {"rule_id": "L1-MANIFEST-003", "gate": "L1", "severity": "BLOCKER", "description": "Manifest 声明了 PCB 但目录无 .epcb2"},
    {"rule_id": "L1-PARSE-001", "gate": "L1", "severity": "BLOCKER", "description": "容器记录行违反 headerJSON||bodyJSON| 语法"},
    {"rule_id": "L1-DOCHEAD-001", "gate": "L1", "severity": "BLOCKER", "description": "容器缺少 DOCHEAD 文档块"},
    {"rule_id": "L1-DOCHEAD-002", "gate": "L1", "severity": "HIGH", "description": "容器末尾主文档类型不匹配"},
    {"rule_id": "L1-ID-001", "gate": "L1", "severity": "HIGH", "description": "同一文档块内出现重复记录 ID"},
    {"rule_id": "L1-REF-001", "gate": "L1", "severity": "BLOCKER", "description": "悬空引用（lineGroup / parentId / PAD_NET.componentId）"},
    {"rule_id": "L2-PIN-NEARMISS", "gate": "L2", "severity": "BLOCKER", "description": "AI 视觉靠近假连接（引脚微偏离导线端点未电气连通）"},
    {"rule_id": "L2-PIN-MIDSEG", "gate": "L2", "severity": "BLOCKER", "description": "引脚落在导线中段而非端点"},
    {"rule_id": "L2-PWR-SHORT", "gate": "L2", "severity": "BLOCKER", "description": "电源与地或不同供电轨短路冲突"},
    {"rule_id": "L2-PWR-FLOAT", "gate": "L2", "severity": "BLOCKER", "description": "电源/地引脚悬空未接网"},
    {"rule_id": "L2-NET-SINGLE", "gate": "L2", "severity": "HIGH", "description": "单端悬空网络（疑似拼错网标或漏连对端）"},
    {"rule_id": "L3-BOM-MISSING-PCB", "gate": "L3", "severity": "BLOCKER", "description": "原理图器件在 PCB 中缺失"},
    {"rule_id": "L3-BOM-GHOST-PCB", "gate": "L3", "severity": "HIGH", "description": "PCB 存在原理图未声明的幽灵器件"},
    {"rule_id": "L3-PAD-COUNT", "gate": "L3", "severity": "BLOCKER", "description": "器件原理图引脚数与 PCB 封装焊盘数不匹配"},
    {"rule_id": "L3-NET-MISMATCH", "gate": "L3", "severity": "BLOCKER", "description": "原理图网表与 PCB PAD_NET 逐脚对账不一致"},
    {"rule_id": "L3-VAL-MISMATCH", "gate": "L3", "severity": "MEDIUM", "description": "原理图与 PCB 器件参数值漂移"},
    {"rule_id": "L4-OUTLINE-MISSING", "gate": "L4", "severity": "BLOCKER", "description": "PCB 缺少 BOARD_OUTLINE 板框"},
    {"rule_id": "L4-OUTLINE-OOB", "gate": "L4", "severity": "BLOCKER", "description": "器件或焊盘超出 BOARD_OUTLINE 板框"},
    {"rule_id": "L4-PWR-WIDTH", "gate": "L4", "severity": "HIGH", "description": "电源/地走线宽度低于 15 mil 安全阈值"},
    {"rule_id": "L4-SIG-WIDTH", "gate": "L4", "severity": "HIGH", "description": "信号走线宽度低于 5 mil 制程下限"},
    {"rule_id": "L4-TRACK-ORPHAN", "gate": "L4", "severity": "HIGH", "description": "PCB 铜线两端均未连接同网焊盘/走线（悬空孤线）"},
    {"rule_id": "L4-DECAP-MISSING", "gate": "L4", "severity": "HIGH", "description": "IC 电源轨缺少跨接电源与地的去耦电容"},
    {"rule_id": "L4-DECAP-FAR", "gate": "L4", "severity": "MEDIUM", "description": "IC 去耦电容距离电源引脚超过 300 mil"},
    {"rule_id": "ECO-DECAP-REMOVED", "gate": "L5", "severity": "BLOCKER", "description": "改版高危：删除了电源去耦电容"},
    {"rule_id": "ECO-PWR-OPEN", "gate": "L5", "severity": "BLOCKER", "description": "改版高危：原电源/地引脚在新版中悬空断网"},
    {"rule_id": "ECO-PIN-DRIFT", "gate": "L5", "severity": "BLOCKER", "description": "改版高危：关键信号/引脚网络映射漂移或对调"},
    {"rule_id": "ECO-OUTLINE-CHANGED", "gate": "L5", "severity": "HIGH", "description": "改版风险：PCB 板框几何尺寸变更"},
    {"rule_id": "ECO-FOOTPRINT-CHANGED", "gate": "L5", "severity": "HIGH", "description": "改版风险：器件封装发生替换"},
    {"rule_id": "L6-GW-001", "gate": "L6", "severity": "HIGH", "description": "官方 Run API Gateway 运行时握手失败或伪成功拦截"},
    {"rule_id": "L6-DRC-001", "gate": "L6", "severity": "BLOCKER", "description": "客户端实时 DRC 调用失败或触发伪成功拦截"},
    {"rule_id": "L6-DRC-002", "gate": "L6", "severity": "BLOCKER", "description": "嘉立创 EDA 客户端实时 DRC 存在未清零错误"},
]


def run_all_gates(
    project: Eprj3Project,
    *,
    baseline_project: Eprj3Project | None = None,
    gateway_client: GatewayClient | None = None,
    model: ProjectModel | None = None,
) -> tuple[VerificationReport, ProjectModel]:
    """运行 L1–L6 全部核验门禁并签发带 SHA-256 证据包哈希的诚实裁决报告。"""
    proj_model = model or build_project_model(project)
    base_model = build_project_model(baseline_project) if baseline_project is not None else None

    g1 = run_l1_structure_gate(proj_model)
    g2 = run_l2_schematic_erc_gate(proj_model)
    g3 = run_l3_cross_sync_gate(proj_model)
    g4 = run_l4_pcb_geometry_gate(proj_model)
    g5, eco_report = run_l5_eco_gate(base_model, proj_model)
    g6 = evaluate_gateway_gate(gateway_client)

    gates: list[GateResult] = [g1, g2, g3, g4, g5, g6]

    # 汇总诚实裁决：
    # - 任意门禁为 FAIL / BLOCKED => overall = FAIL, release_verdict = BLOCKED
    # - 所有已运行离线门禁 PASS，但 L6 为 NOT_RUN => overall = CONDITIONAL, release_verdict = NOT_AUTHORIZED_FOR_FABRICATION
    # - L1-L4 + L6 全 PASS（且 L5 未 FAIL）=> overall = PASS, release_verdict = VERIFIED_WITH_CLIENT
    any_fail = any(g.status in (GateStatus.FAIL, GateStatus.BLOCKED) for g in gates)
    any_warn = any(g.status == GateStatus.WARN for g in gates)
    l6_passed = g6.status == GateStatus.PASS

    if any_fail:
        overall = GateStatus.FAIL
        release_verdict = "BLOCKED"
        failed_ids = [g.gate_id for g in gates if g.status in (GateStatus.FAIL, GateStatus.BLOCKED)]
        summary = f"门禁阻断（{', '.join(failed_ids)} 未通过）：共发现 {sum(len(g.findings) for g in gates)} 项问题，禁止进入下一阶段或投板。"
    elif not l6_passed:
        overall = GateStatus.CONDITIONAL
        release_verdict = "NOT_AUTHORIZED_FOR_FABRICATION"
        summary = (
            "离线结构、原理图 ERC、跨文档对账与基础几何门禁全部通过"
            + ("（存在低/中级提醒）" if any_warn else "")
            + "；但因 L6 官方客户端实时 DRC/覆铜未执行（NOT_RUN），总体裁决为 CONDITIONAL（离线通过不等于可投板授权）。"
        )
    else:
        overall = GateStatus.WARN if any_warn else GateStatus.PASS
        release_verdict = "VERIFIED_WITH_CLIENT"
        summary = "L1–L4 离线防幻觉门禁与 L6 官方客户端实时 DRC 全部通过，满足可复核发布条件。"

    all_limitations: list[str] = []
    for g in gates:
        for lim in g.limitations:
            if lim not in all_limitations:
                all_limitations.append(lim)

    project_stats: dict[str, Any] = {
        "source_kind": project.source_kind,
        "schematics": len(project.schematics),
        "pcbs": len(project.pcbs),
        "sch_components": len(proj_model.sch_components),
        "pcb_components": len(proj_model.pcb_components),
        "sch_nets": len(proj_model.sch_netlist),
        "pcb_nets": len(proj_model.pcb_netlist),
        "pcb_tracks": len(proj_model.pcb_tracks),
        "board_size_mil": (
            [proj_model.board_outline.width_mil, proj_model.board_outline.height_mil]
            if proj_model.board_outline
            else None
        ),
    }

    report = VerificationReport(
        project_name=project.name,
        project_path=str(project.root_path),
        overall_status=overall,
        release_verdict=release_verdict,
        summary=summary,
        timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        gates=gates,
        file_hashes=dict(project.file_hashes),
        project_stats=project_stats,
        eco_report=eco_report,
        limitations=all_limitations,
        tool_version=f"eda-guard/{__version__}",
    )

    # 计算完整证据包确定性 SHA-256（不包含时间戳外的 bundle_sha256 字段自身）
    canonical_payload = json.dumps(report.to_dict(), sort_keys=True, ensure_ascii=False).encode("utf-8")
    report.bundle_sha256 = hashlib.sha256(canonical_payload).hexdigest()
    return report, proj_model


__all__ = [
    "RULE_CATALOG",
    "run_all_gates",
    "run_l1_structure_gate",
    "run_l2_schematic_erc_gate",
    "run_l3_cross_sync_gate",
    "run_l4_pcb_geometry_gate",
]
