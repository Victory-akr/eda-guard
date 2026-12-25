"""L1–L4 规则变异测试（Mutation Testing）：干净基线 PASS + 最小变异必命中目标规则。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from eda_guard.eprj3.parser import load_project, serialize_record
from eda_guard.gates import run_all_gates
from eda_guard.schemas import GateStatus


CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def _clone_baseline(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(CASES_DIR / "case1_555_typec_breather", dest)
    return dest


def _rule_ids(project_dir: Path) -> set[str]:
    report, _ = run_all_gates(load_project(project_dir))
    return {f.rule_id for f in report.all_findings}


def test_pristine_baseline_has_zero_offline_findings() -> None:
    report, _ = run_all_gates(load_project(CASES_DIR / "case1_555_typec_breather"))
    assert [g.status for g in report.gates[:4]] == [GateStatus.PASS] * 4
    assert report.gates[5].status == GateStatus.NOT_RUN
    assert report.overall_status == GateStatus.CONDITIONAL
    assert report.release_verdict == "NOT_AUTHORIZED_FOR_FABRICATION"
    assert len(report.all_findings) == 0


def test_mutation_l1_dangling_line_group(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l1_ref")
    sch = d / "sch" / "Schematic1" / "P1.esch2"
    txt = sch.read_text(encoding="utf-8")
    sch.write_text(txt.replace('"lineGroup":"wg_R3_2"', '"lineGroup":"wg_missing_999"'), encoding="utf-8")
    assert "L1-REF-001" in _rule_ids(d)


def test_mutation_l2_pin_near_miss(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l2_nearmiss")
    sch = d / "sch" / "Schematic1" / "P1.esch2"
    txt = sch.read_text(encoding="utf-8")
    # 将 R3.2 导线端点从 720 偏移 3 单位（30 mil）
    target = '"id":"wl_R3_2"}||{"startX":720'
    assert target in txt
    sch.write_text(txt.replace(target, '"id":"wl_R3_2"}||{"startX":723'), encoding="utf-8")
    assert "L2-PIN-NEARMISS" in _rule_ids(d)


def test_mutation_l2_pin_mid_segment_touch(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l2_midseg")
    sch = d / "sch" / "Schematic1" / "P1.esch2"
    txt = sch.read_text(encoding="utf-8")
    # 将 R3.2 导线向左侧延伸穿过引脚点 (720, 260)，使引脚仅落在导线中段而非端点
    target = '"id":"wl_R3_2"}||{"startX":720.0,"startY":260.0,"endX":750.0,"endY":260.0'
    assert target in txt
    sch.write_text(txt.replace(target, '"id":"wl_R3_2"}||{"startX":700.0,"startY":260.0,"endX":750.0,"endY":260.0'), encoding="utf-8")
    assert "L2-PIN-MIDSEG" in _rule_ids(d)


def test_mutation_l2_power_short(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l2_short")
    sch = d / "sch" / "Schematic1" / "P1.esch2"
    # 追加一根把 VBUS 支线端点与 GND 支线端点短接的导线
    extra_wg = serialize_record({"type": "WIRE", "ticket": 901, "id": "wg_short"}, {"zIndex": 10})
    extra_ln = serialize_record(
        {"type": "LINE", "ticket": 902, "id": "wl_short"},
        {"startX": 340.0, "startY": 400.0, "endX": 380.0, "endY": 400.0, "lineGroup": "wg_short"},
    )
    with sch.open("a", encoding="utf-8") as fh:
        fh.write(extra_wg + "\n" + extra_ln + "\n")
    assert "L2-PWR-SHORT" in _rule_ids(d)


def test_mutation_l2_power_pin_floating(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l2_pwr_float")
    sch = d / "sch" / "Schematic1" / "P1.esch2"
    lines = [ln for ln in sch.read_text(encoding="utf-8").splitlines() if "wg_U1_8" not in ln]
    sch.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert "L2-PWR-FLOAT" in _rule_ids(d)


def test_mutation_l2_single_pin_net(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l2_single")
    sch = d / "sch" / "Schematic1" / "P1.esch2"
    txt = sch.read_text(encoding="utf-8")
    sch.write_text(txt.replace('"parentId":"wg_R3_2","key":"NET","value":"LED_A"',
                               '"parentId":"wg_R3_2","key":"NET","value":"LED_TYPO"'), encoding="utf-8")
    assert "L2-NET-SINGLE" in _rule_ids(d)


def test_mutation_l3_bom_missing_and_net_mismatch(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l3_sync")
    pcb = d / "pcb" / "PCB1.epcb2"
    txt = pcb.read_text(encoding="utf-8")
    # 1) 改错 R3.2 的 PAD_NET
    wrong_pn = txt.replace(
        '"id":"[\\"PAD_NET\\",\\"pcb_c8_R3\\",\\"2\\",\\"R0603_e2\\"]"}||{"partitionId":"","padNet":"LED_A"',
        '"id":"[\\"PAD_NET\\",\\"pcb_c8_R3\\",\\"2\\",\\"R0603_e2\\"]"}||{"partitionId":"","padNet":"GND"',
    )
    assert wrong_pn != txt
    pcb.write_text(wrong_pn, encoding="utf-8")
    assert "L3-NET-MISMATCH" in _rule_ids(d)

    # 2) 删除 LED1 PCB 器件和其 PAD_NET，触发 L3-BOM-MISSING-PCB
    lines = [ln for ln in txt.splitlines() if "pcb_c9_LED1" not in ln]
    pcb.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert "L3-BOM-MISSING-PCB" in _rule_ids(d)


def test_mutation_l4_oob_width_orphan_and_decap(tmp_path: Path) -> None:
    d = _clone_baseline(tmp_path, "m_l4_geo")
    pcb = d / "pcb" / "PCB1.epcb2"
    txt = pcb.read_text(encoding="utf-8")

    # 1) LED1 越界 + 电源细线 + 悬空孤线
    mut = txt.replace('"designator":"LED1","value":"LED_GREEN","x":1400', '"designator":"LED1","value":"LED_GREEN","x":1950')
    mut = mut.replace('"id":"trk_1_VBUS"}||{"partitionId":"","groupId":0,"netName":"VBUS","layerId":1,"startX":170,"startY":500,"endX":650,"endY":650,"width":24.0',
                      '"id":"trk_1_VBUS"}||{"partitionId":"","groupId":0,"netName":"VBUS","layerId":1,"startX":170,"startY":500,"endX":650,"endY":650,"width":6.0')
    orphan = serialize_record(
        {"type": "LINE", "ticket": 990, "id": "trk_orphan_1"},
        {"netName": "PWM_OUT", "layerId": 1, "startX": 100, "startY": 100, "endX": 220, "endY": 100, "width": 10.0},
    )
    pcb.write_text(mut + orphan + "\n", encoding="utf-8")
    ids = _rule_ids(d)
    assert "L4-OUTLINE-OOB" in ids
    assert "L4-PWR-WIDTH" in ids
    assert "L4-TRACK-ORPHAN" in ids

    # 2) 删除 C1 去耦电容触发 L4-DECAP-MISSING
    d2 = _clone_baseline(tmp_path, "m_l4_decap")
    pcb2 = d2 / "pcb" / "PCB1.epcb2"
    lines = [ln for ln in pcb2.read_text(encoding="utf-8").splitlines() if "pcb_c3_C1" not in ln]
    pcb2.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert "L4-DECAP-MISSING" in _rule_ids(d2)
