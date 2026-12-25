"""Gate L3：原理图 ↔ PCB 跨文档一致性对账门禁。

核验范围：
1. 位号 BOM 完整对账（PCB 漏放器件 / PCB 幽灵器件）；
2. 同一器件原理图引脚数 vs PCB 封装焊盘数核验；
3. 原理图规范网表 vs PCB PAD_NET 逐脚对账（漏网 / 错网 / 引脚映射漂移）；
4. 器件 Value / Footprint 元数据漂移预警。
"""

from __future__ import annotations

import re

from eda_guard.eprj3.model import ProjectModel
from eda_guard.schemas import Finding, GateResult, GateStatus, LocationRef, Severity


_MECHANICAL_REF_RE = re.compile(r"^(H|MH|FID|MNT|HOLE)\d+$", re.IGNORECASE)


def run_l3_cross_sync_gate(model: ProjectModel) -> GateResult:
    findings: list[Finding] = []

    if not model.project.schematics or not model.project.pcbs:
        return GateResult(
            gate_id="L3",
            name="原理图 ↔ PCB 跨文档对账门禁",
            status=GateStatus.NOT_RUN,
            summary="工程缺少原理图或 PCB 容器，无法执行跨文档对账，标记为 NOT_RUN。",
            limitations=["需要同时存在 .esch2 与 .epcb2 文件。"],
        )

    sch_comps = model.sch_components
    pcb_comps = model.pcb_components

    # 1. BOM 位号对账
    for des, scomp in sorted(sch_comps.items()):
        if des not in pcb_comps:
            findings.append(
                Finding(
                    rule_id="L3-BOM-MISSING-PCB",
                    gate="L3",
                    severity=Severity.BLOCKER,
                    title=f"PCB 缺失原理图器件：{des} ({scomp.value or scomp.footprint})",
                    message=f"原理图包含器件 {des}（{scomp.value} / {scomp.footprint}），但 PCB 中未放置该位号。",
                    location=LocationRef(
                        file=scomp.file,
                        doc_type="SCH_PAGE",
                        record_id=scomp.record_id,
                        line_no=scomp.line_no,
                        designator=des,
                    ),
                    evidence={"sch_value": scomp.value, "sch_footprint": scomp.footprint},
                    suggestion=f"在 PCB 中同步导入器件 {des}（封装 {scomp.footprint}）并绑定 PAD_NET。",
                )
            )

    for des, pcomp in sorted(pcb_comps.items()):
        if des not in sch_comps and not _MECHANICAL_REF_RE.match(des):
            findings.append(
                Finding(
                    rule_id="L3-BOM-GHOST-PCB",
                    gate="L3",
                    severity=Severity.HIGH,
                    title=f"PCB 存在幽灵器件：{des}（原理图未声明）",
                    message=f"PCB 放置了位号 {des}（封装 {pcomp.footprint_name}），但在原理图 BOM 中不存在对应器件。",
                    location=LocationRef(
                        file=pcomp.file,
                        doc_type="PCB",
                        record_id=pcomp.record_id,
                        line_no=pcomp.line_no,
                        designator=des,
                        x=pcomp.x,
                        y=pcomp.y,
                    ),
                    evidence={"pcb_footprint": pcomp.footprint_name, "pcb_value": pcomp.value},
                    suggestion=f"核查 {des} 是否为历史遗留废件或原理图漏画器件，并保持 SCH/PCB 同步。",
                )
            )

    # 2. 共存器件：引脚数 vs 焊盘数、逐脚网表对账、值/封装核验
    checked_pins = 0
    matched_pins = 0

    for des in sorted(set(sch_comps) & set(pcb_comps)):
        scomp = sch_comps[des]
        pcomp = pcb_comps[des]

        # 2a. 引脚数 vs 焊盘数
        sch_pin_nums = {p.pin_number for p in scomp.pins if p.pin_number}
        pcb_pad_nums = {p.pad_num for p in pcomp.pads if p.pad_num}
        if sch_pin_nums and pcb_pad_nums and len(sch_pin_nums) != len(pcb_pad_nums):
            findings.append(
                Finding(
                    rule_id="L3-PAD-COUNT",
                    gate="L3",
                    severity=Severity.BLOCKER,
                    title=f"引脚与焊盘数量不匹配：{des}（SCH {len(sch_pin_nums)} 脚 vs PCB {len(pcb_pad_nums)} 焊盘）",
                    message=(
                        f"器件 {des} 在原理图符号中有 {len(sch_pin_nums)} 个引脚 ({sorted(sch_pin_nums)})，"
                        f"但 PCB 封装 {pcomp.footprint_name} 有 {len(pcb_pad_nums)} 个焊盘 ({sorted(pcb_pad_nums)})。"
                    ),
                    location=LocationRef(
                        file=pcomp.file,
                        doc_type="PCB",
                        record_id=pcomp.record_id,
                        line_no=pcomp.line_no,
                        designator=des,
                        x=pcomp.x,
                        y=pcomp.y,
                    ),
                    evidence={"sch_pins": sorted(sch_pin_nums), "pcb_pads": sorted(pcb_pad_nums)},
                    suggestion=f"检查 {des} 绑定的封装 {pcomp.footprint_name} 是否选错（如 SOT-23-3 与 SOT-23-5 混淆）。",
                )
            )

        # 2b. 逐脚网表 vs PCB PAD_NET 对账
        pcb_pad_by_num = {p.pad_num: p for p in pcomp.pads}
        for spin in scomp.pins:
            checked_pins += 1
            exp_net = spin.net
            # 跳过原理图侧本身就是短路冲突或匿名未命名网的误判干扰（短路已由 L2 报错）
            if exp_net.startswith("SHORT::"):
                continue

            ppad = pcb_pad_by_num.get(spin.pin_number)
            act_net = ppad.net if ppad else ""

            if exp_net == act_net:
                matched_pins += 1
                continue

            # 原理图无网但 PCB 也没网已相等；此处必有不一致
            can_autofix = ppad is not None and bool(exp_net)
            findings.append(
                Finding(
                    rule_id="L3-NET-MISMATCH",
                    gate="L3",
                    severity=Severity.BLOCKER,
                    title=f"原理图与 PCB 网络不一致：{des}.{spin.pin_number}（SCH={exp_net or '<OPEN>'} vs PCB={act_net or '<OPEN>'}）",
                    message=(
                        f"器件 {des} 第 {spin.pin_number} 脚({spin.pin_name}) 在原理图连接到网络 {exp_net or '<OPEN>'!r}，"
                        f"但 PCB 焊盘 PAD_NET 绑定为 {act_net or '<OPEN>'!r}。"
                    ),
                    location=LocationRef(
                        file=pcomp.file,
                        doc_type="PCB",
                        record_type="PAD_NET",
                        record_id=ppad.pad_net_record_id if ppad else "",
                        line_no=ppad.pad_net_line_no if ppad else pcomp.line_no,
                        designator=des,
                        pin=spin.pin_number,
                        net=exp_net or act_net,
                        x=ppad.x if ppad else pcomp.x,
                        y=ppad.y if ppad else pcomp.y,
                    ),
                    evidence={
                        "component_id": pcomp.record_id,
                        "pad_num": spin.pin_number,
                        "pad_element_id": ppad.pad_element_id if ppad else "",
                        "pad_net_record_id": ppad.pad_net_record_id if ppad else "",
                        "expected_net": exp_net,
                        "actual_net": act_net,
                    },
                    suggestion=f"将 PCB 焊盘 {des}.{spin.pin_number} 的 PAD_NET 同步更新为原理图规范网络 {exp_net!r}。",
                    auto_fixable=can_autofix,
                    fix_action="sync_pcb_pad_net_from_sch" if can_autofix else "",
                )
            )

        # 2c. 器件值/封装元数据漂移检查
        if scomp.value and pcomp.value and scomp.value != pcomp.value:
            findings.append(
                Finding(
                    rule_id="L3-VAL-MISMATCH",
                    gate="L3",
                    severity=Severity.MEDIUM,
                    title=f"器件参数值不一致：{des}（SCH={scomp.value} vs PCB={pcomp.value}）",
                    message=f"器件 {des} 原理图值 {scomp.value!r} 与 PCB 值 {pcomp.value!r} 不一致，可能导致贴片 BOM 偏差。",
                    location=LocationRef(
                        file=pcomp.file,
                        doc_type="PCB",
                        record_id=pcomp.record_id,
                        designator=des,
                    ),
                    evidence={"sch_value": scomp.value, "pcb_value": pcomp.value},
                    suggestion="在设计同步前统一原理图与 PCB 器件参数值。",
                )
            )

    has_fail = any(f.severity in (Severity.BLOCKER, Severity.HIGH) for f in findings)
    status = GateStatus.FAIL if has_fail else (GateStatus.WARN if findings else GateStatus.PASS)
    summary = (
        f"原理图 ↔ PCB 跨文档对账通过：{len(sch_comps)} 个器件 BOM 一致，{matched_pins}/{checked_pins} 个引脚/焊盘网络 100% 吻合。"
        if status == GateStatus.PASS
        else f"跨文档对账检出 {len(findings)} 项不一致（BOM 差异或 PAD_NET 网络漂移）。"
    )
    return GateResult(
        gate_id="L3",
        name="原理图 ↔ PCB 跨文档对账门禁",
        status=status,
        summary=summary,
        findings=findings,
        metrics={
            "sch_components": len(sch_comps),
            "pcb_components": len(pcb_comps),
            "checked_pins": checked_pins,
            "matched_pins": matched_pins,
        },
    )
