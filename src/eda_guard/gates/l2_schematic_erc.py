"""Gate L2：原理图防幻觉 ERC 门禁。

重点拦截 AI 辅助绘图与增量修改中最隐蔽的 5 类电气幻觉：
1. L2-PIN-NEARMISS：引脚连接点视觉靠近导线端点但存在坐标偏移，实际未电气连通；
2. L2-PIN-MIDSEG：引脚落在导线中段而非端点（违反 EasyEDA Pro 原理图连通规则）；
3. L2-PWR-SHORT：不同电源轨或电源与地短路；
4. L2-PWR-FLOAT：器件电源/地引脚悬空未接网；
5. L2-NET-SINGLE：非 NC/测试点网络仅有单一引脚连接（疑似漏连或网标拼写错误）。
"""

from __future__ import annotations

import re

from eda_guard.eprj3.model import ProjectModel
from eda_guard.schemas import Finding, GateResult, GateStatus, LocationRef, Severity


_POWER_PIN_RE = re.compile(
    r"^(VCC|VDD|VBUS|VIN|VBAT|VSYS|AVDD|DVDD|PVDD|3V3|3\.3V|5V|12V|GND|AGND|DGND|PGND|VSS|VEE)(\b|_|\d|$)",
    re.IGNORECASE,
)
_NC_NET_RE = re.compile(r"^(NC|N/C|NO_CONNECT|TP\d*|TEST)", re.IGNORECASE)
_POWER_NET_RE = re.compile(
    r"^(VCC|VDD|VBUS|VIN|VBAT|VSYS|3V3|3\.3V|5V|12V|GND|AGND|DGND|VSS|VEE|PWR)",
    re.IGNORECASE,
)


def is_power_name(name: str) -> bool:
    return bool(name and _POWER_PIN_RE.match(name.strip()))


def is_power_net(net: str) -> bool:
    return bool(net and _POWER_NET_RE.match(net.strip()))


def run_l2_schematic_erc_gate(model: ProjectModel) -> GateResult:
    findings: list[Finding] = []

    if not model.project.schematics:
        return GateResult(
            gate_id="L2",
            name="原理图防幻觉 ERC 门禁",
            status=GateStatus.NOT_RUN,
            summary="工程不含原理图 .esch2 文件，L2 未执行。",
            limitations=["缺少原理图输入。"],
        )

    # 1. 电源/网络冲突短路检测（同一连通分量汇入多个明确网络名）
    short_nets_reported: set[str] = set()
    for net_name, members in sorted(model.sch_netlist.items()):
        if net_name.startswith("SHORT::") and net_name not in short_nets_reported:
            short_nets_reported.add(net_name)
            conflicting = net_name.removeprefix("SHORT::").split("+")
            sample_des = sorted(members)[0][0] if members else ""
            findings.append(
                Finding(
                    rule_id="L2-PWR-SHORT",
                    gate="L2",
                    severity=Severity.BLOCKER,
                    title=f"原理图网络短路冲突：{' 与 '.join(conflicting)} 被错误短接",
                    message=(
                        f"同一原理图连通导线同时绑定了冲突网络名 {conflicting}，"
                        f"波及引脚: {sorted(list(members))[:8]}。"
                    ),
                    location=LocationRef(
                        file=model.project.schematics[0].rel_path,
                        doc_type="SCH_PAGE",
                        designator=sample_des,
                        net=net_name,
                    ),
                    evidence={"conflicting_nets": conflicting, "members": sorted(list(members))},
                    suggestion="检查是否存在多余跨接线、电源符放错或网标重名冲突，断开短接支路。",
                )
            )

    # 2. 逐器件逐引脚检查：视觉靠近未接通 / 中段假碰 / 电源脚悬空
    total_pins = 0
    connected_pins = 0
    for des, comp in sorted(model.sch_components.items()):
        for pin in comp.pins:
            total_pins += 1
            if pin.net:
                connected_pins += 1
                continue

            # 2a. 导线中段假碰
            if pin.mid_segment_wire_id:
                findings.append(
                    Finding(
                        rule_id="L2-PIN-MIDSEG",
                        gate="L2",
                        severity=Severity.BLOCKER,
                        title=f"引脚落在导线中段未电气连通：{des}.{pin.pin_number} ({pin.pin_name})",
                        message=(
                            f"器件 {des} 引脚 {pin.pin_number}({pin.pin_name}) 坐标 ({pin.x}, {pin.y}) "
                            f"仅接触导线 {pin.mid_segment_wire_id}({pin.mid_segment_net}) 中段，未落在导线端点。"
                        ),
                        location=LocationRef(
                            file=comp.file,
                            doc_type="SCH_PAGE",
                            record_type="COMPONENT",
                            record_id=comp.record_id,
                            line_no=comp.line_no,
                            designator=des,
                            pin=pin.pin_number,
                            net=pin.mid_segment_net,
                            x=pin.x,
                            y=pin.y,
                        ),
                        evidence={
                            "wire_id": pin.mid_segment_wire_id,
                            "wire_net": pin.mid_segment_net,
                            "pin_coord": [pin.x, pin.y],
                        },
                        suggestion="在该引脚坐标处拆分导线为两段，使导线端点精确命中引脚连接点。",
                    )
                )
                continue

            # 2b. 视觉靠近未接通（典型 AI 坐标偏移幻觉）
            if pin.near_miss_wire_id and pin.near_miss_distance is not None:
                findings.append(
                    Finding(
                        rule_id="L2-PIN-NEARMISS",
                        gate="L2",
                        severity=Severity.BLOCKER,
                        title=f"疑似 AI 视觉假连接：{des}.{pin.pin_number} ({pin.pin_name}) 距导线偏离 {pin.near_miss_distance} (10mil)",
                        message=(
                            f"器件 {des} 引脚 {pin.pin_number}({pin.pin_name}) 位于 ({pin.x}, {pin.y})，"
                            f"未命中任何导线端点，但距离网络 {pin.near_miss_net!r} 导线 {pin.near_miss_wire_id} 仅 "
                            f"{pin.near_miss_distance} 单位（{pin.near_miss_distance * 10:.1f} mil），属于典型的视觉靠近但电气开路。"
                        ),
                        location=LocationRef(
                            file=comp.file,
                            doc_type="SCH_PAGE",
                            record_type="LINE",
                            record_id=pin.near_miss_wire_id,
                            designator=des,
                            pin=pin.pin_number,
                            net=pin.near_miss_net,
                            x=pin.x,
                            y=pin.y,
                        ),
                        evidence={
                            "wire_id": pin.near_miss_wire_id,
                            "wire_net": pin.near_miss_net,
                            "pin_coord": [pin.x, pin.y],
                            "offset_10mil": pin.near_miss_distance,
                        },
                        suggestion=f"将导线 {pin.near_miss_wire_id} 的近邻端点精确吸附至 ({pin.x}, {pin.y})。",
                        auto_fixable=True,
                        fix_action="snap_sch_wire_endpoint_to_pin",
                    )
                )
                continue

            # 2c. 关键电源/地引脚彻底悬空
            if pin.pin_type == "POWER" or is_power_name(pin.pin_name):
                findings.append(
                    Finding(
                        rule_id="L2-PWR-FLOAT",
                        gate="L2",
                        severity=Severity.BLOCKER,
                        title=f"电源/地引脚悬空未连接：{des}.{pin.pin_number} ({pin.pin_name})",
                        message=(
                            f"器件 {des} 的电源/地引脚 {pin.pin_number}({pin.pin_name}) 处于悬空状态，未接入任何网络。"
                        ),
                        location=LocationRef(
                            file=comp.file,
                            doc_type="SCH_PAGE",
                            record_type="COMPONENT",
                            record_id=comp.record_id,
                            line_no=comp.line_no,
                            designator=des,
                            pin=pin.pin_number,
                            x=pin.x,
                            y=pin.y,
                        ),
                        evidence={"pin_type": pin.pin_type, "pin_name": pin.pin_name},
                        suggestion=f"将 {des}.{pin.pin_number}({pin.pin_name}) 接入对应的供电轨或地网络。",
                    )
                )

    # 3. 单端悬空网络检测（跳过 NC/TEST 和测试点 TP* 仅接单个非关键点除外）
    for net_name, members in sorted(model.sch_netlist.items()):
        if net_name.startswith(("SHORT::", "N$ANON_")) or _NC_NET_RE.match(net_name):
            continue
        if len(members) == 1:
            des, pin_num = next(iter(members))
            if des.upper().startswith("TP"):
                continue
            comp = model.sch_components.get(des)
            findings.append(
                Finding(
                    rule_id="L2-NET-SINGLE",
                    gate="L2",
                    severity=Severity.HIGH,
                    title=f"单端悬空网络：{net_name} 仅连接 1 个引脚 ({des}.{pin_num})",
                    message=(
                        f"网络 {net_name!r} 在原理图中仅连接到 {des}.{pin_num}，没有对端负载或驱动，"
                        "常见于 AI 拼错网络标签名（如 TX/TXD 不一致）或漏画对端连线。"
                    ),
                    location=LocationRef(
                        file=comp.file if comp else "",
                        doc_type="SCH_PAGE",
                        designator=des,
                        pin=pin_num,
                        net=net_name,
                        x=comp.x if comp else None,
                        y=comp.y if comp else None,
                    ),
                    evidence={"net": net_name, "member": [des, pin_num]},
                    suggestion=f"核对网络名 {net_name!r} 拼写或确认是否应连接对端引脚（若确认空置请标为 NC）。",
                )
            )

    has_fail = any(f.severity in (Severity.BLOCKER, Severity.HIGH) for f in findings)
    status = GateStatus.FAIL if has_fail else GateStatus.PASS
    summary = (
        f"原理图防幻觉 ERC 通过：核验 {len(model.sch_components)} 个器件、{total_pins} 个引脚、{len(model.sch_netlist)} 个网络，未发现假连接或电源悬空/短路。"
        if status == GateStatus.PASS
        else f"原理图防幻觉 ERC 拦截 {len(findings)} 项电气隐患（含坐标偏离假连接、短路或单端悬空）。"
    )
    return GateResult(
        gate_id="L2",
        name="原理图防幻觉 ERC 门禁",
        status=status,
        summary=summary,
        findings=findings,
        metrics={
            "sch_components": len(model.sch_components),
            "total_pins": total_pins,
            "connected_pins": connected_pins,
            "sch_nets": len(model.sch_netlist),
            "wire_segments": len(model.sch_wires),
        },
        limitations=[
            "离线 ERC 基于 .esch2 引脚坐标与导线端点拓扑推导，不包含 SPICE 瞬态/热仿真与芯片数据手册电气参数核对。"
        ],
    )
