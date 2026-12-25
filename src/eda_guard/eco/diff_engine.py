"""Gate L5：按稳定语义身份（Designator / Net / Footprint / Pin-Net）执行新旧两版 .eprj3 的 ECO 差异核验。

高危阻断规则（BLOCKER / HIGH）：
- ECO-DECAP-REMOVED (BLOCKER)：删除跨接电源轨与地网的去耦电容；
- ECO-PWR-OPEN      (BLOCKER)：器件原连接电源/地的引脚在新版中悬空断网；
- ECO-PIN-DRIFT     (BLOCKER)：同一器件引脚网络发生非预期漂移或对调（如 UART TX/RX 漂移）；
- ECO-OUTLINE-CHANGED (HIGH) ：PCB 板框几何尺寸变更；
- ECO-FOOTPRINT-CHANGED (HIGH)：器件封装替换；
- ECO-COMP-REMOVED  (HIGH)   ：核心器件被移除；

无害增量放行（INFO，不误报）：
- ECO-VALUE-CHANGED (INFO)   ：无源阻容参数值微调（如 10k -> 4.7k）；
- ECO-TP-ADDED      (INFO)   ：新增测试点（TP*）或安全辅助焊盘。
"""

from __future__ import annotations

import re
from typing import Any

from eda_guard.eprj3.model import ProjectModel
from eda_guard.gates.l2_schematic_erc import is_power_net
from eda_guard.schemas import (
    EcoChangeItem,
    EcoReport,
    Finding,
    GateResult,
    GateStatus,
    LocationRef,
    Severity,
)


_GND_RE = re.compile(r"^(GND|AGND|DGND|PGND|VSS)(\b|_|\d|$)", re.IGNORECASE)
_PWR_RAIL_RE = re.compile(r"^(VCC|VDD|VBUS|VIN|VBAT|VSYS|3V3|3\.3V|5V|12V|AVDD|DVDD)(\b|_|\d|$)", re.IGNORECASE)
_CRITICAL_SIG_RE = re.compile(
    r"(TX|RX|UART|SDA|SCL|I2C|MOSI|MISO|SCK|SPI|SWD|CLK|RST|RESET|EN|BOOT|USB|DM|DP|CAN|PWM|INT)",
    re.IGNORECASE,
)


def _canonical_pin_nets(model: ProjectModel, designator: str) -> dict[str, str]:
    """合并原理图与 PCB 视图，提取器件稳定的 {pin_num: net} 映射（优先采用原理图，缺省回退 PCB）。"""
    pin_map: dict[str, str] = {}
    scomp = model.sch_components.get(designator)
    if scomp:
        for p in scomp.pins:
            pin_map[p.pin_number] = p.net
    pcomp = model.pcb_components.get(designator)
    if pcomp:
        for pad in pcomp.pads:
            if pad.pad_num not in pin_map or (not pin_map[pad.pad_num] and pad.net):
                pin_map[pad.pad_num] = pad.net
    return pin_map


def _is_decap(designator: str, pin_nets: dict[str, str]) -> bool:
    if not designator.upper().startswith("C"):
        return False
    nets = {n for n in pin_nets.values() if n}
    has_gnd = any(_GND_RE.match(n) for n in nets)
    has_pwr = any(_PWR_RAIL_RE.match(n) for n in nets)
    return has_gnd and has_pwr


def _component_meta(model: ProjectModel, designator: str) -> dict[str, str]:
    scomp = model.sch_components.get(designator)
    pcomp = model.pcb_components.get(designator)
    return {
        "value": (scomp.value if scomp and scomp.value else (pcomp.value if pcomp else "")),
        "footprint": (pcomp.footprint_name if pcomp and pcomp.footprint_name else (scomp.footprint if scomp else "")),
    }


def compare_projects(old_model: ProjectModel, new_model: ProjectModel) -> EcoReport:
    """比较新旧两版 ProjectModel，产出结构化语义 ECO 差异报告。"""
    changes: list[EcoChangeItem] = []
    seq = 0

    def next_id() -> str:
        nonlocal seq
        seq += 1
        return f"ECO-{seq:03d}"

    old_des_set = set(old_model.sch_components) | set(old_model.pcb_components)
    new_des_set = set(new_model.sch_components) | set(new_model.pcb_components)

    # 1. 器件删除检测（重点识别去耦电容删除）
    for des in sorted(old_des_set - new_des_set):
        old_pins = _canonical_pin_nets(old_model, des)
        old_meta = _component_meta(old_model, des)
        if _is_decap(des, old_pins):
            changes.append(
                EcoChangeItem(
                    change_id=next_id(),
                    category="COMPONENT_REMOVE",
                    severity=Severity.BLOCKER,
                    entity=des,
                    summary=f"高危删除：移除了电源去耦电容 {des}（{old_meta['value']} / {old_meta['footprint']}）",
                    before={"meta": old_meta, "pins": old_pins},
                    after=None,
                    risk_reason="删除电源-地去耦电容会导致芯片供电纹波增大、复位异常或 EMI 超标，必须人工签核或恢复。",
                    rule_id="ECO-DECAP-REMOVED",
                    location=LocationRef(designator=des),
                )
            )
        else:
            sev = Severity.INFO if des.upper().startswith("TP") else Severity.HIGH
            changes.append(
                EcoChangeItem(
                    change_id=next_id(),
                    category="COMPONENT_REMOVE",
                    severity=sev,
                    entity=des,
                    summary=f"删除器件：{des}（{old_meta['value']} / {old_meta['footprint']}）",
                    before={"meta": old_meta, "pins": old_pins},
                    after=None,
                    risk_reason="非测试点器件被移除，可能影响功能链路或 BOM 完整性。" if sev == Severity.HIGH else "移除测试点。",
                    rule_id="ECO-COMP-REMOVED",
                    location=LocationRef(designator=des),
                )
            )

    # 2. 器件新增检测（测试点安全放行）
    for des in sorted(new_des_set - old_des_set):
        new_pins = _canonical_pin_nets(new_model, des)
        new_meta = _component_meta(new_model, des)
        is_tp = des.upper().startswith("TP")
        changes.append(
            EcoChangeItem(
                change_id=next_id(),
                category="COMPONENT_ADD",
                severity=Severity.INFO,
                entity=des,
                summary=(
                    f"新增测试点：{des}（网络 {', '.join(sorted(set(new_pins.values()) - {''})) or '无'}）"
                    if is_tp
                    else f"新增器件：{des}（{new_meta['value']} / {new_meta['footprint']}）"
                ),
                before=None,
                after={"meta": new_meta, "pins": new_pins},
                risk_reason="无害增量测试点，自动放行。" if is_tp else "新增器件，需在全门禁中核验电气与几何合规。",
                rule_id="ECO-TP-ADDED" if is_tp else "ECO-COMP-ADDED",
                location=LocationRef(designator=des),
            )
        )

    # 3. 共存器件：值修改、封装修改、逐脚网络变更（电源断网 / 关键信号脚漂移或互换）
    for des in sorted(old_des_set & new_des_set):
        old_meta = _component_meta(old_model, des)
        new_meta = _component_meta(new_model, des)
        old_pins = _canonical_pin_nets(old_model, des)
        new_pins = _canonical_pin_nets(new_model, des)

        if old_meta["value"] != new_meta["value"]:
            changes.append(
                EcoChangeItem(
                    change_id=next_id(),
                    category="COMPONENT_MODIFY",
                    severity=Severity.INFO,
                    entity=des,
                    summary=f"参数值调整：{des} 从 {old_meta['value'] or '<空>'} 改为 {new_meta['value'] or '<空>'}",
                    before=old_meta["value"],
                    after=new_meta["value"],
                    risk_reason="常规阻容/参数值调优，未改变拓扑连接，自动放行。",
                    rule_id="ECO-VALUE-CHANGED",
                    location=LocationRef(designator=des),
                )
            )

        if old_meta["footprint"] != new_meta["footprint"]:
            changes.append(
                EcoChangeItem(
                    change_id=next_id(),
                    category="COMPONENT_MODIFY",
                    severity=Severity.HIGH,
                    entity=des,
                    summary=f"封装变更：{des} 从 {old_meta['footprint']} 更换为 {new_meta['footprint']}",
                    before=old_meta["footprint"],
                    after=new_meta["footprint"],
                    risk_reason="封装变化影响焊盘尺寸、丝印与机械干涉，需人工复核贴片可行性。",
                    rule_id="ECO-FOOTPRINT-CHANGED",
                    location=LocationRef(designator=des),
                )
            )

        # 逐脚网络变化检测
        changed_pins: list[tuple[str, str, str]] = []
        for pin_num in sorted(set(old_pins) | set(new_pins)):
            o_net = old_pins.get(pin_num, "")
            n_net = new_pins.get(pin_num, "")
            if o_net != n_net:
                changed_pins.append((pin_num, o_net, n_net))

        # 判断是否存在互换（如 TX <-> RX）
        swapped_nets = {o for _, o, _ in changed_pins if o} & {n for _, _, n in changed_pins if n}

        for pin_num, o_net, n_net in changed_pins:
            # 3a. 电源/地脚断网
            if is_power_net(o_net) and not n_net:
                changes.append(
                    EcoChangeItem(
                        change_id=next_id(),
                        category="PAD_NET_DRIFT",
                        severity=Severity.BLOCKER,
                        entity=f"{des}.{pin_num}",
                        summary=f"高危电源断网：{des} 第 {pin_num} 脚原接 {o_net}，新版悬空断网！",
                        before=o_net,
                        after="<OPEN>",
                        risk_reason="电源/地引脚在改版中意外断开将直接导致单板不上电或芯片损坏，强制阻断。",
                        rule_id="ECO-PWR-OPEN",
                        location=LocationRef(designator=des, pin=pin_num, net=o_net),
                    )
                )
            # 3b. 电源轨切换错误或关键信号漂移/互换
            elif o_net and n_net:
                is_swap = o_net in swapped_nets and n_net in swapped_nets
                is_critical = is_power_net(o_net) or is_power_net(n_net) or bool(
                    _CRITICAL_SIG_RE.search(o_net) or _CRITICAL_SIG_RE.search(n_net)
                )
                sev = Severity.BLOCKER if (is_swap or is_critical) else Severity.HIGH
                swap_note = "（疑似引脚网络互换/对调）" if is_swap else ""
                changes.append(
                    EcoChangeItem(
                        change_id=next_id(),
                        category="PAD_NET_DRIFT",
                        severity=sev,
                        entity=f"{des}.{pin_num}",
                        summary=f"引脚网络漂移{swap_note}：{des}.{pin_num} 从 {o_net} 变为 {n_net}",
                        before=o_net,
                        after=n_net,
                        risk_reason=(
                            "关键通信或供电引脚网络映射发生漂移/对调，存在严重硬件逻辑错连风险。"
                            if sev == Severity.BLOCKER
                            else "引脚所属网络发生变更，请确认属于预期 ECO 意图。"
                        ),
                        rule_id="ECO-PIN-DRIFT",
                        location=LocationRef(designator=des, pin=pin_num, net=n_net),
                    )
                )
            elif o_net and not n_net:
                changes.append(
                    EcoChangeItem(
                        change_id=next_id(),
                        category="NET_CHANGE",
                        severity=Severity.HIGH,
                        entity=f"{des}.{pin_num}",
                        summary=f"信号引脚断网：{des}.{pin_num} 从 {o_net} 变为悬空",
                        before=o_net,
                        after="<OPEN>",
                        risk_reason="原已连接引脚在新版悬空，疑似改版误删导线或 PAD_NET。",
                        rule_id="ECO-SIG-OPEN",
                        location=LocationRef(designator=des, pin=pin_num, net=o_net),
                    )
                )
            else:
                # 新增挂接（例如原有空脚或测试点接入网络）
                changes.append(
                    EcoChangeItem(
                        change_id=next_id(),
                        category="NET_CHANGE",
                        severity=Severity.INFO,
                        entity=f"{des}.{pin_num}",
                        summary=f"引脚新接入网络：{des}.{pin_num} 接入 {n_net}",
                        before="<OPEN>",
                        after=n_net,
                        risk_reason="空脚新接入网络。",
                        rule_id="ECO-PIN-ATTACHED",
                        location=LocationRef(designator=des, pin=pin_num, net=n_net),
                    )
                )

    # 4. 板框尺寸变更检测
    old_ol = old_model.board_outline
    new_ol = new_model.board_outline
    if old_ol and new_ol:
        if abs(old_ol.width_mil - new_ol.width_mil) > 1.0 or abs(old_ol.height_mil - new_ol.height_mil) > 1.0:
            changes.append(
                EcoChangeItem(
                    change_id=next_id(),
                    category="BOARD_OUTLINE",
                    severity=Severity.HIGH,
                    entity="BOARD_OUTLINE",
                    summary=(
                        f"板框尺寸变更：({old_ol.width_mil} x {old_ol.height_mil} mil) "
                        f"→ ({new_ol.width_mil} x {new_ol.height_mil} mil)"
                    ),
                    before=[old_ol.width_mil, old_ol.height_mil],
                    after=[new_ol.width_mil, new_ol.height_mil],
                    risk_reason="板框轮廓变更可能破坏外壳装配与定位孔兼容，需结构确认。",
                    rule_id="ECO-OUTLINE-CHANGED",
                    location=LocationRef(file=new_ol.file, doc_type="PCB", record_type="POLY"),
                )
            )

    blocker_n = sum(1 for c in changes if c.severity == Severity.BLOCKER)
    high_n = sum(1 for c in changes if c.severity == Severity.HIGH)
    info_n = sum(1 for c in changes if c.severity in (Severity.INFO, Severity.LOW, Severity.MEDIUM))

    status = GateStatus.FAIL if (blocker_n > 0 or high_n > 0) else GateStatus.PASS
    if not changes:
        summary = "两版工程在稳定语义层面完全一致，无 ECO 变更。"
    elif status == GateStatus.PASS:
        summary = f"ECO 语义审查放行：共 {len(changes)} 项变更全部为无害增量（阻断=0，高危=0，常规={info_n}）。"
    else:
        summary = f"ECO 语义审查阻断：检出 {blocker_n} 项 BLOCKER 与 {high_n} 项 HIGH 级高危变更（共 {len(changes)} 项），禁止未经人工签核直接合入。"

    return EcoReport(
        old_project=old_model.project.name,
        new_project=new_model.project.name,
        status=status,
        summary=summary,
        changes=changes,
        stats={
            "total_changes": len(changes),
            "blocker": blocker_n,
            "high": high_n,
            "safe_or_info": info_n,
        },
        old_hashes=dict(old_model.project.file_hashes),
        new_hashes=dict(new_model.project.file_hashes),
    )


def run_l5_eco_gate(old_model: ProjectModel | None, new_model: ProjectModel) -> tuple[GateResult, EcoReport | None]:
    """执行 Gate L5；若未提供基线旧版工程则诚实标记为 NOT_RUN。"""
    if old_model is None:
        return (
            GateResult(
                gate_id="L5",
                name="ECO 增量改版语义 Diff 与高危拦截门禁",
                status=GateStatus.NOT_RUN,
                summary="单工程核验模式未提供旧版基线工程，L5 增量对比标记为 NOT_RUN。",
                limitations=["传入 --baseline <old_eprj3> 或调用 eco-diff 命令可激活 L5 语义变更拦截。"],
            ),
            None,
        )

    eco = compare_projects(old_model, new_model)
    findings: list[Finding] = []
    for item in eco.changes:
        if item.severity in (Severity.BLOCKER, Severity.HIGH, Severity.MEDIUM):
            findings.append(
                Finding(
                    rule_id=item.rule_id or "ECO-RISK",
                    gate="L5",
                    severity=item.severity,
                    title=item.summary,
                    message=item.risk_reason,
                    location=item.location,
                    evidence={"change_id": item.change_id, "before": item.before, "after": item.after},
                    suggestion="核实该高危 ECO 变更是否属于预期设计意图，必要时恢复基线连接或补充人工签核。",
                )
            )

    gate = GateResult(
        gate_id="L5",
        name="ECO 增量改版语义 Diff 与高危拦截门禁",
        status=eco.status,
        summary=eco.summary,
        findings=findings,
        metrics=eco.stats,
    )
    return (gate, eco)
