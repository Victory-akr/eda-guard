"""Gate L4：PCB 简化几何与基础可制造规则门禁。

诚实能力边界声明：
本门禁基于 `.epcb2` 离散记录执行离线简化几何核验（板框越界、电源最小线宽、孤立悬空走线、IC 去耦电容距离），
**不替代**嘉立创 EDA 客户端的完整实时 DRC（铜距 Clearance、铺铜孤岛/填充、差分阻抗、丝印重叠、3D 干涉）。
"""

from __future__ import annotations

import re

from eda_guard.eprj3.model import ProjectModel, point_distance, point_in_polygon
from eda_guard.gates.l2_schematic_erc import is_power_net
from eda_guard.schemas import Finding, GateResult, GateStatus, LocationRef, Severity


_GND_RE = re.compile(r"^(GND|AGND|DGND|PGND|VSS)(\b|_|\d|$)", re.IGNORECASE)
_PWR_RAIL_RE = re.compile(r"^(VCC|VDD|VBUS|VIN|VBAT|VSYS|3V3|3\.3V|5V|12V|AVDD|DVDD)(\b|_|\d|$)", re.IGNORECASE)

MIN_POWER_TRACK_WIDTH_MIL = 15.0
RECOMMENDED_POWER_TRACK_WIDTH_MIL = 20.0
MIN_SIGNAL_TRACK_WIDTH_MIL = 5.0
MAX_DECAP_DISTANCE_MIL = 300.0
ENDPOINT_TOL_MIL = 2.0


def run_l4_pcb_geometry_gate(model: ProjectModel) -> GateResult:
    findings: list[Finding] = []
    limitations = [
        "L4 为离线简化几何规则（板框包含、电源线宽、孤线检测、IC 去耦距离），不包含完整板厂 Clearance/丝印/铺铜填充与阻抗仿真。"
    ]

    if not model.project.pcbs:
        return GateResult(
            gate_id="L4",
            name="PCB 简化几何与可制造基础门禁",
            status=GateStatus.NOT_RUN,
            summary="工程不含 .epcb2 文件，L4 未执行。",
            limitations=limitations,
        )

    pcb_file = model.project.pcbs[0].rel_path

    # 1. 板框完整性与器件/焊盘越界检查
    outline = model.board_outline
    if outline is None or len(outline.points) < 3:
        findings.append(
            Finding(
                rule_id="L4-OUTLINE-MISSING",
                gate="L4",
                severity=Severity.BLOCKER,
                title="PCB 缺少有效 BOARD_OUTLINE 板框定义",
                message="PCB 主文档中未找到有效的 POLY(polyType='BOARD_OUTLINE') 闭合板框。",
                location=LocationRef(file=pcb_file, doc_type="PCB"),
                suggestion="在边框层（Layer 11）绘制闭合的 BOARD_OUTLINE 多边形板框。",
            )
        )
    else:
        min_x, min_y, max_x, max_y = outline.bbox
        margin = 60.0
        safe_x_min = min_x + min(margin, (max_x - min_x) * 0.2)
        safe_x_max = max_x - min(margin, (max_x - min_x) * 0.2)
        safe_y_min = min_y + min(margin, (max_y - min_y) * 0.2)
        safe_y_max = max_y - min(margin, (max_y - min_y) * 0.2)

        for des, pcomp in sorted(model.pcb_components.items()):
            oob_points: list[tuple[str, float, float]] = []
            if not point_in_polygon((pcomp.x, pcomp.y), outline.points):
                oob_points.append(("center", pcomp.x, pcomp.y))
            for pad in pcomp.pads:
                if not point_in_polygon((pad.x, pad.y), outline.points):
                    oob_points.append((f"pad:{pad.pad_num}", pad.x, pad.y))

            if oob_points:
                clamped_x = round(max(safe_x_min, min(safe_x_max, pcomp.x)), 2)
                clamped_y = round(max(safe_y_min, min(safe_y_max, pcomp.y)), 2)
                findings.append(
                    Finding(
                        rule_id="L4-OUTLINE-OOB",
                        gate="L4",
                        severity=Severity.BLOCKER,
                        title=f"PCB 器件/焊盘超出板框：{des} 位于 ({pcomp.x}, {pcomp.y})",
                        message=(
                            f"器件 {des}（封装 {pcomp.footprint_name}）坐标或焊盘超出板框 "
                            f"[{min_x}, {min_y}]–[{max_x}, {max_y}] mil，越界点: {oob_points[:4]}。"
                        ),
                        location=LocationRef(
                            file=pcomp.file,
                            doc_type="PCB",
                            record_type="COMPONENT",
                            record_id=pcomp.record_id,
                            line_no=pcomp.line_no,
                            designator=des,
                            x=pcomp.x,
                            y=pcomp.y,
                            layer=pcomp.layer_id,
                        ),
                        evidence={
                            "component_id": pcomp.record_id,
                            "current_xy": [pcomp.x, pcomp.y],
                            "board_bbox": [min_x, min_y, max_x, max_y],
                            "suggested_xy": [clamped_x, clamped_y],
                            "oob_points": oob_points,
                        },
                        suggestion=f"将器件 {des} 移回板框安全区域内（例如 ({clamped_x}, {clamped_y}) mil）并复核走线。",
                        auto_fixable=True,
                        fix_action="clamp_pcb_component_inside_outline",
                    )
                )

    # 2. 电源/信号走线最小线宽检查 + 悬空孤线检测
    # 先收集各网络所有焊盘坐标与走线端点
    pads_by_net: dict[str, list[tuple[float, float]]] = {}
    for pcomp in model.pcb_components.values():
        for pad in pcomp.pads:
            if pad.net:
                pads_by_net.setdefault(pad.net, []).append((pad.x, pad.y))

    tracks_by_net: dict[str, list[tuple[str, tuple[float, float], tuple[float, float]]]] = {}
    for trk in model.pcb_tracks:
        if trk.net:
            tracks_by_net.setdefault(trk.net, []).append(
                (trk.record_id, (trk.start_x, trk.start_y), (trk.end_x, trk.end_y))
            )

    for trk in model.pcb_tracks:
        # 2a. 线宽核验
        if is_power_net(trk.net) and trk.width < MIN_POWER_TRACK_WIDTH_MIL:
            findings.append(
                Finding(
                    rule_id="L4-PWR-WIDTH",
                    gate="L4",
                    severity=Severity.HIGH,
                    title=f"电源/地走线过细：{trk.net} 线宽仅 {trk.width} mil（建议 ≥ {MIN_POWER_TRACK_WIDTH_MIL} mil）",
                    message=(
                        f"网络 {trk.net!r} 的走线 {trk.record_id}（Layer {trk.layer_id}）宽度为 {trk.width} mil，"
                        f"低于电源载流安全基线 {MIN_POWER_TRACK_WIDTH_MIL} mil，存在压降与温升风险。"
                    ),
                    location=LocationRef(
                        file=trk.file,
                        doc_type="PCB",
                        record_type="LINE",
                        record_id=trk.record_id,
                        line_no=trk.line_no,
                        net=trk.net,
                        x=round((trk.start_x + trk.end_x) / 2, 2),
                        y=round((trk.start_y + trk.end_y) / 2, 2),
                        layer=trk.layer_id,
                    ),
                    evidence={
                        "track_id": trk.record_id,
                        "net": trk.net,
                        "current_width_mil": trk.width,
                        "recommended_width_mil": RECOMMENDED_POWER_TRACK_WIDTH_MIL,
                    },
                    suggestion=f"将电源走线 {trk.record_id} 宽度加宽至 {RECOMMENDED_POWER_TRACK_WIDTH_MIL} mil。",
                    auto_fixable=True,
                    fix_action="widen_power_track",
                )
            )
        elif trk.width < MIN_SIGNAL_TRACK_WIDTH_MIL:
            findings.append(
                Finding(
                    rule_id="L4-SIG-WIDTH",
                    gate="L4",
                    severity=Severity.HIGH,
                    title=f"信号走线低于最小制程线宽：{trk.width} mil",
                    message=f"走线 {trk.record_id}({trk.net}) 宽度 {trk.width} mil < {MIN_SIGNAL_TRACK_WIDTH_MIL} mil。",
                    location=LocationRef(
                        file=trk.file,
                        doc_type="PCB",
                        record_type="LINE",
                        record_id=trk.record_id,
                        line_no=trk.line_no,
                        net=trk.net,
                        x=trk.start_x,
                        y=trk.start_y,
                        layer=trk.layer_id,
                    ),
                    suggestion="将线宽加宽至至少 6 mil（常规嘉立创免费工艺线宽建议 ≥ 6 mil）。",
                )
            )

        # 2b. 悬空孤线检查（两端既未贴合同网焊盘，也未连接同网其他走线端点）
        if trk.net:
            net_pads = pads_by_net.get(trk.net, [])
            other_endpoints: list[tuple[float, float]] = []
            for other_id, s_pt, e_pt in tracks_by_net.get(trk.net, []):
                if other_id != trk.record_id:
                    other_endpoints.append(s_pt)
                    other_endpoints.append(e_pt)

            def _anchored(pt: tuple[float, float]) -> bool:
                for pad_pt in net_pads:
                    if point_distance(pt, pad_pt) <= ENDPOINT_TOL_MIL:
                        return True
                for ep in other_endpoints:
                    if point_distance(pt, ep) <= ENDPOINT_TOL_MIL:
                        return True
                return False

            if not _anchored((trk.start_x, trk.start_y)) and not _anchored((trk.end_x, trk.end_y)):
                findings.append(
                    Finding(
                        rule_id="L4-TRACK-ORPHAN",
                        gate="L4",
                        severity=Severity.HIGH,
                        title=f"PCB 悬空孤线：网络 {trk.net} 走线 {trk.record_id} 两端未连接任何同网焊盘/铜线",
                        message=(
                            f"走线 {trk.record_id}（{trk.net}，({trk.start_x},{trk.start_y})→({trk.end_x},{trk.end_y})）"
                            "两端均未命中同网焊盘或其他同网走线，属于无效铜线或孤岛天线。"
                        ),
                        location=LocationRef(
                            file=trk.file,
                            doc_type="PCB",
                            record_type="LINE",
                            record_id=trk.record_id,
                            line_no=trk.line_no,
                            net=trk.net,
                            x=round((trk.start_x + trk.end_x) / 2, 2),
                            y=round((trk.start_y + trk.end_y) / 2, 2),
                            layer=trk.layer_id,
                        ),
                        suggestion="将走线端点对齐到目标焊盘中心，或删除无效遗留孤线。",
                    )
                )

    # 3. IC 电源去耦电容存在性与布局距离检查
    # 找出所有并联在电源轨与地网之间的电容 C*
    decaps: list[tuple[str, str, float, float]] = []  # (des, pwr_net, x, y)
    for des, pcomp in model.pcb_components.items():
        if not des.upper().startswith("C"):
            continue
        pad_nets = {p.net for p in pcomp.pads if p.net}
        gnd_nets = [n for n in pad_nets if _GND_RE.match(n)]
        pwr_nets = [n for n in pad_nets if _PWR_RAIL_RE.match(n)]
        if gnd_nets and pwr_nets:
            for pn in pwr_nets:
                decaps.append((des, pn, pcomp.x, pcomp.y))

    for des, pcomp in sorted(model.pcb_components.items()):
        if not des.upper().startswith("U"):
            continue
        ic_pwr_pads = [p for p in pcomp.pads if p.net and _PWR_RAIL_RE.match(p.net)]
        ic_gnd_pads = [p for p in pcomp.pads if p.net and _GND_RE.match(p.net)]
        if not ic_pwr_pads or not ic_gnd_pads:
            continue

        checked_rails: set[str] = set()
        for ppad in ic_pwr_pads:
            if ppad.net in checked_rails:
                continue
            checked_rails.add(ppad.net)
            matching_caps = [c for c in decaps if c[1] == ppad.net]
            if not matching_caps:
                findings.append(
                    Finding(
                        rule_id="L4-DECAP-MISSING",
                        gate="L4",
                        severity=Severity.HIGH,
                        title=f"IC 电源轨缺少去耦电容：{des} ({ppad.net})",
                        message=f"集成电路 {des} 使用供电轨 {ppad.net}，但 PCB 上未找到跨接 {ppad.net} 与 GND 的去耦电容。",
                        location=LocationRef(
                            file=pcomp.file,
                            doc_type="PCB",
                            record_id=pcomp.record_id,
                            designator=des,
                            net=ppad.net,
                            x=ppad.x,
                            y=ppad.y,
                        ),
                        suggestion=f"在 {des} 的 {ppad.net} 引脚附近补充 100nF (0402/0603) 陶瓷去耦电容并短直回地。",
                    )
                )
            else:
                nearest_cap, _, cx, cy = min(
                    matching_caps, key=lambda c: point_distance((ppad.x, ppad.y), (c[2], c[3]))
                )
                dist = round(point_distance((ppad.x, ppad.y), (cx, cy)), 2)
                if dist > MAX_DECAP_DISTANCE_MIL:
                    findings.append(
                        Finding(
                            rule_id="L4-DECAP-FAR",
                            gate="L4",
                            severity=Severity.MEDIUM,
                            title=f"去耦电容距离 IC 电源引脚过远：{nearest_cap} 距 {des}.{ppad.pad_num} 达 {dist} mil",
                            message=(
                                f"供电轨 {ppad.net} 上距 {des} 最近的去耦电容 {nearest_cap} 间距为 {dist} mil "
                                f"（约 {dist * 0.0254:.1f} mm，建议 ≤ {MAX_DECAP_DISTANCE_MIL} mil）。"
                            ),
                            location=LocationRef(
                                file=pcomp.file,
                                doc_type="PCB",
                                record_id=pcomp.record_id,
                                designator=nearest_cap,
                                net=ppad.net,
                                x=cx,
                                y=cy,
                            ),
                            evidence={"ic": des, "cap": nearest_cap, "distance_mil": dist},
                            suggestion=f"将去耦电容 {nearest_cap} 贴近 {des} 的 {ppad.net} 电源焊盘摆放以降低电源环路电感。",
                        )
                    )

    has_fail = any(f.severity in (Severity.BLOCKER, Severity.HIGH) for f in findings)
    status = GateStatus.FAIL if has_fail else (GateStatus.WARN if findings else GateStatus.PASS)
    summary = (
        f"PCB 简化几何与基础可制造规则通过：{len(model.pcb_components)} 个器件均在板框内，{len(model.pcb_tracks)} 条走线线宽与连通性正常，IC 去耦就位。"
        if status == GateStatus.PASS
        else f"PCB 简化几何门禁检出 {len(findings)} 项隐患（板框越界 / 电源细线 / 孤线 / 去耦风险）。"
    )
    return GateResult(
        gate_id="L4",
        name="PCB 简化几何与可制造基础门禁",
        status=status,
        summary=summary,
        findings=findings,
        metrics={
            "board_width_mil": outline.width_mil if outline else 0.0,
            "board_height_mil": outline.height_mil if outline else 0.0,
            "pcb_components": len(model.pcb_components),
            "pcb_tracks": len(model.pcb_tracks),
            "pcb_pours": len(model.pcb_pours),
            "decap_count": len(decaps),
        },
        limitations=limitations,
    )
