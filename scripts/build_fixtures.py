"""确定性生成严格符合官方 `easyeda/easyeda-eprj3-format` 规范的 3 大测试案例工程。"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eda_guard.eprj3.parser import serialize_record


@dataclass
class PinSpec:
    num: str
    name: str
    pin_type: str
    dx: float
    dy: float


@dataclass
class PadSpec:
    num: str
    dx: float
    dy: float
    w: float = 28.0
    h: float = 28.0
    layer: int = 1


@dataclass
class PartSpec:
    designator: str
    value: str
    footprint: str
    symbol_key: str
    sch_xy: tuple[float, float]
    pcb_xy: tuple[float, float]
    pins: dict[str, str]  # pin_num -> net_name ("" 表示悬空)
    pcb_pad_nets: dict[str, str] | None = None  # 若为 None 则与 pins 一致
    sch_rot: float = 0.0
    pcb_angle: float = 0.0


@dataclass
class TrackSpec:
    net: str
    x1: float
    y1: float
    x2: float
    y2: float
    width: float = 10.0
    layer: int = 1


@dataclass
class ProjectBlueprint:
    name: str
    board_w: float
    board_h: float
    parts: list[PartSpec]
    tracks: list[TrackSpec] = field(default_factory=list)
    extra_sch_wire_offsets: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)
    extra_dangling_pad_net: bool = False


SYMBOL_LIBRARY: dict[str, list[PinSpec]] = {
    "RES_2P": [
        PinSpec("1", "1", "PASSIVE", -20, 0),
        PinSpec("2", "2", "PASSIVE", 20, 0),
    ],
    "CAP_2P": [
        PinSpec("1", "1", "PASSIVE", -20, 0),
        PinSpec("2", "2", "PASSIVE", 20, 0),
    ],
    "LED_2P": [
        PinSpec("1", "A", "PASSIVE", -20, 0),
        PinSpec("2", "K", "PASSIVE", 20, 0),
    ],
    "TP_1P": [
        PinSpec("1", "TP", "PASSIVE", 0, -10),
    ],
    "CONN_4P": [
        PinSpec("1", "P1", "POWER", -30, 30),
        PinSpec("2", "P2", "POWER", -30, 10),
        PinSpec("3", "P3", "BIDIRECTIONAL", -30, -10),
        PinSpec("4", "P4", "BIDIRECTIONAL", -30, -30),
    ],
    "NE555_8P": [
        PinSpec("1", "GND", "POWER", -40, -30),
        PinSpec("2", "TRIG", "INPUT", -40, 10),
        PinSpec("3", "OUT", "OUTPUT", 40, 10),
        PinSpec("4", "RESET", "INPUT", -40, 30),
        PinSpec("5", "CTRL", "PASSIVE", 40, -30),
        PinSpec("6", "THRES", "INPUT", -40, -10),
        PinSpec("7", "DISCH", "OUTPUT", 40, -10),
        PinSpec("8", "VCC", "POWER", 40, 30),
    ],
    "MCU_6P": [
        PinSpec("1", "VDD", "POWER", -40, 30),
        PinSpec("2", "GND", "POWER", -40, -30),
        PinSpec("3", "NRST", "INPUT", -40, 0),
        PinSpec("4", "IO1", "BIDIRECTIONAL", 40, 30),
        PinSpec("5", "IO2", "BIDIRECTIONAL", 40, 0),
        PinSpec("6", "IO3", "BIDIRECTIONAL", 40, -30),
    ],
    "SENSOR_4P": [
        PinSpec("1", "VDD", "POWER", -30, 20),
        PinSpec("2", "GND", "POWER", -30, -20),
        PinSpec("3", "SDA", "BIDIRECTIONAL", 30, 20),
        PinSpec("4", "SCL", "INPUT", 30, -20),
    ],
}

FOOTPRINT_LIBRARY: dict[str, list[PadSpec]] = {
    "R0603": [PadSpec("1", -30, 0), PadSpec("2", 30, 0)],
    "C0603": [PadSpec("1", -30, 0), PadSpec("2", 30, 0)],
    "LED0603": [PadSpec("1", -30, 0), PadSpec("2", 30, 0)],
    "TP_1MM": [PadSpec("1", 0, 0, w=40, h=40)],
    "HDR_1X4": [
        PadSpec("1", -150, 0),
        PadSpec("2", -50, 0),
        PadSpec("3", 50, 0),
        PadSpec("4", 150, 0),
    ],
    "USB_C_PWR4": [
        PadSpec("1", -90, 0),
        PadSpec("2", -30, 0),
        PadSpec("3", 30, 0),
        PadSpec("4", 90, 0),
    ],
    "SOIC-8": [
        PadSpec("1", -100, 75),
        PadSpec("2", -100, 25),
        PadSpec("3", -100, -25),
        PadSpec("4", -100, -75),
        PadSpec("5", 100, -75),
        PadSpec("6", 100, -25),
        PadSpec("7", 100, 25),
        PadSpec("8", 100, 75),
    ],
    "QFN-6-MOD": [
        PadSpec("1", -90, 50),
        PadSpec("2", -90, 0),
        PadSpec("3", -90, -50),
        PadSpec("4", 90, 50),
        PadSpec("5", 90, 0),
        PadSpec("6", 90, -50),
    ],
    "DFN-4": [
        PadSpec("1", -45, 30),
        PadSpec("2", -45, -30),
        PadSpec("3", 45, 30),
        PadSpec("4", 45, -30),
    ],
}


def _rec(rtype: str, body: Any, *, rid: str | None = None, ticket: int | None = None) -> str:
    header: dict[str, Any] = {"type": rtype}
    if ticket is not None:
        header["ticket"] = ticket
    if rid is not None:
        header["id"] = rid
    return serialize_record(header, body)


def _dochead(doc_type: str, uuid: str) -> str:
    return _rec(
        "DOCHEAD",
        {
            "docType": doc_type,
            "client": "eda-guard-fixture-gen",
            "uuid": uuid,
            "updateTime": 1788000000000,
            "version": "1788000000000",
            "editVersion": "2.3.0",
            "user": {},
        },
    )


def write_eprj3_project(bp: ProjectBlueprint, out_dir: Path) -> Path:
    """将蓝图确定性写入严格符合官方格式规范的 `.eprj3` 工程目录。"""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "sch" / "Schematic1").mkdir(parents=True, exist_ok=True)
    (out_dir / "pcb").mkdir(parents=True, exist_ok=True)

    board_uuid = f"brd_{bp.name}"
    sch_uuid = f"sch_{bp.name}"
    sheet_uuid = f"sht_{bp.name}_p1"
    pcb_uuid = f"pcb_{bp.name}_1"

    manifest = {
        "name": bp.name,
        "owner_uuid": "000000000000000000000000edaguard",
        "creator_uuid": "000000000000000000000000edaguard",
        "created_at": "2026-12-25 14:00:00",
        "updated_at": "2026-12-25 14:00:00",
        "modifier_uuid": "000000000000000000000000edaguard",
        "content": "",
        "archive": False,
        "cbb_project": 0,
        "thumb": "",
        "ticket": 1,
        "g_ticket": 1,
        "boards": [],
        "block_symbol_attrs_groups": {},
        "default_sheet": "",
        "branch_uuid": "",
        "pcb_count": 1,
        "format": "folder",
        "profile": {
            "boards": {board_uuid: {"uuid": board_uuid, "title": "Board1", "zIndex": 1}},
            "schematics": {
                sch_uuid: {"uuid": sch_uuid, "name": "Schematic1", "board": board_uuid, "source": "", "version": "1"}
            },
            "sheets": {
                sheet_uuid: {"uuid": sheet_uuid, "title": "P1", "schematic_uuid": sch_uuid, "zIndex": 1, "source": ""}
            },
            "pcbs": {
                pcb_uuid: {"uuid": pcb_uuid, "title": "PCB1", "board": board_uuid, "parent_uuid": "", "source": ""}
            },
            "panels": {},
            "blockSymbols": {},
            "owner": {"uuid": "000000000000000000000000edaguard"},
            "simSchematics": {},
            "simulations": {},
        },
        "config": {"defaultSheet": "", "settings": {"UNIVERSAL": {"data": {}}}},
    }
    (out_dir / f"{bp.name}.eprj3").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "sch" / "Schematic1" / "Schematic1.ecfg").write_text("{}\n", encoding="utf-8")

    # ---------- 构造 .esch2（前置 SYMBOL 嵌入库 + 末尾 SCH_PAGE 主文档） ----------
    sch_lines: list[str] = []
    used_syms = sorted({p.symbol_key for p in bp.parts})
    for skey in used_syms:
        sym_uuid = f"sym_{skey}"
        sch_lines.append(_dochead("SYMBOL", sym_uuid))
        sch_lines.append(_rec("META", {"docType": 2, "name": skey, "attributes": {}}, rid=f"meta_{skey}", ticket=1))
        sch_lines.append(_rec("CANVAS", {"unit": "mil", "originX": 0, "originY": 0}, rid=f"cvs_{skey}", ticket=2))
        t = 10
        for pdef in SYMBOL_LIBRARY[skey]:
            pid = f"{skey}_p{pdef.num}"
            sch_lines.append(
                _rec(
                    "PIN",
                    {
                        "partId": sym_uuid,
                        "x": pdef.dx,
                        "y": pdef.dy,
                        "dotX": pdef.dx,
                        "dotY": pdef.dy,
                        "length": 10,
                        "rotation": 0,
                        "display": True,
                        "pinShape": "NONE",
                    },
                    rid=pid,
                    ticket=t,
                )
            )
            t += 1
            for k, v in (("Pin Number", pdef.num), ("Pin Name", pdef.name), ("Pin Type", pdef.pin_type)):
                sch_lines.append(
                    _rec("ATTR", {"parentId": pid, "key": k, "value": v}, rid=f"{pid}_{k.replace(' ', '')}", ticket=t)
                )
                t += 1

    # SCH_PAGE 主文档
    sch_lines.append(_dochead("SCH_PAGE", sheet_uuid))
    sch_lines.append(_rec("CANVAS", {"unit": "mil", "originX": 0, "originY": 0}, rid="sch_canvas", ticket=1))
    t = 100
    for idx, part in enumerate(bp.parts, start=1):
        cid = f"sch_c{idx}_{part.designator}"
        sch_lines.append(
            _rec(
                "COMPONENT",
                {
                    "partId": f"sym_{part.symbol_key}",
                    "symbolId": f"sym_{part.symbol_key}",
                    "x": part.sch_xy[0],
                    "y": part.sch_xy[1],
                    "rotation": part.sch_rot,
                    "isMirror": False,
                    "zIndex": 2,
                },
                rid=cid,
                ticket=t,
            )
        )
        t += 1
        for k, v in (("Designator", part.designator), ("Value", part.value), ("Footprint", part.footprint)):
            sch_lines.append(_rec("ATTR", {"parentId": cid, "key": k, "value": v}, rid=f"{cid}_{k}", ticket=t))
            t += 1

        # 为每个非空网络引脚绘制从引脚点精确引出的短支线 + ATTR(NET)
        sym_pins = {p.num: p for p in SYMBOL_LIBRARY[part.symbol_key]}
        for pnum, net_name in sorted(part.pins.items()):
            if not net_name:
                continue
            pdef = sym_pins[pnum]
            px = part.sch_xy[0] + pdef.dx
            py = part.sch_xy[1] + pdef.dy
            ox, oy = bp.extra_sch_wire_offsets.get((part.designator, pnum), (0.0, 0.0))
            sx, sy = px + ox, py + oy
            ex = sx + (-30.0 if pdef.dx < 0 else (30.0 if pdef.dx > 0 else 0.0))
            ey = sy + (-20.0 if pdef.dx == 0 else 0.0)
            wg_id = f"wg_{part.designator}_{pnum}"
            ln_id = f"wl_{part.designator}_{pnum}"
            sch_lines.append(_rec("WIRE", {"zIndex": 10}, rid=wg_id, ticket=t))
            t += 1
            sch_lines.append(
                _rec(
                    "LINE",
                    {"startX": sx, "startY": sy, "endX": ex, "endY": ey, "lineGroup": wg_id},
                    rid=ln_id,
                    ticket=t,
                )
            )
            t += 1
            sch_lines.append(
                _rec("ATTR", {"parentId": wg_id, "key": "NET", "value": net_name}, rid=f"wn_{wg_id}", ticket=t)
            )
            t += 1

    (out_dir / "sch" / "Schematic1" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

    # ---------- 构造 .epcb2（前置 FOOTPRINT 嵌入库 + 末尾 PCB 主文档） ----------
    pcb_lines: list[str] = []
    used_fps = sorted({p.footprint for p in bp.parts})
    for fp_name in used_fps:
        fp_uuid = f"fp_{fp_name}"
        pcb_lines.append(_dochead("FOOTPRINT", fp_uuid))
        pcb_lines.append(_rec("META", {"docType": 4, "name": fp_name}, rid=f"meta_{fp_name}", ticket=1))
        t = 10
        for pad in FOOTPRINT_LIBRARY[fp_name]:
            pcb_lines.append(
                _rec(
                    "PAD",
                    {
                        "groupId": 0,
                        "netName": "",
                        "layerId": pad.layer,
                        "num": pad.num,
                        "centerX": pad.dx,
                        "centerY": pad.dy,
                        "padAngle": 0,
                        "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                        "defaultPad": {"padType": "RECT", "width": pad.w, "height": pad.h},
                        "specialPad": [],
                        "padOffsetX": 0,
                        "padOffsetY": 0,
                        "relativeAngle": 0,
                        "plated": True,
                    },
                    rid=f"{fp_name}_e{pad.num}",
                    ticket=t,
                )
            )
            t += 1

    # PCB 主文档
    pcb_lines.append(_dochead("PCB", pcb_uuid))
    pcb_lines.append(_rec("CANVAS", {"unit": "mil", "originX": 0, "originY": 0}, rid="pcb_canvas", ticket=1))
    pcb_lines.append(
        _rec(
            "POLY",
            {
                "partitionId": "",
                "groupId": 0,
                "netName": "",
                "layerId": 11,
                "width": 10,
                "path": ["R", 0, bp.board_h, bp.board_w, bp.board_h, 0, 0],
                "locked": False,
                "zIndex": -1,
                "polyType": "BOARD_OUTLINE",
            },
            rid="board_outline_1",
            ticket=5,
        )
    )
    # 铺铜定义 POUR (GND)
    pcb_lines.append(
        _rec(
            "POUR",
            {
                "partitionId": "",
                "groupId": 0,
                "netName": "GND",
                "layerId": 2,
                "width": 10,
                "name": "POUR_GND",
                "order": 0,
                "path": [["R", 20, bp.board_h - 20, bp.board_w - 40, bp.board_h - 40, 0, 0]],
                "pourType": {"pourType": "SOLID", "fineness": 8},
                "keepIsland": False,
                "locked": False,
                "zIndex": -1,
            },
            rid="pour_gnd_1",
            ticket=6,
        )
    )

    # NET 记录（含合法空网络）
    all_pcb_nets: set[str] = {""}
    for part in bp.parts:
        p_nets = part.pcb_pad_nets if part.pcb_pad_nets is not None else part.pins
        all_pcb_nets.update(n for n in p_nets.values() if n)
    for trk in bp.tracks:
        if trk.net:
            all_pcb_nets.add(trk.net)

    t = 20
    for net in sorted(all_pcb_nets):
        net_id = json.dumps(["NET", net], separators=(",", ":"))
        body = {} if net == "" else {"netType": None, "specialColor": None, "retLine": True}
        pcb_lines.append(_rec("NET", body, rid=net_id, ticket=t))
        t += 1

    # PCB COMPONENT 与 PAD_NET
    t = 200
    for idx, part in enumerate(bp.parts, start=1):
        cid = f"pcb_c{idx}_{part.designator}"
        pcb_lines.append(
            _rec(
                "COMPONENT",
                {
                    "partitionId": "",
                    "groupId": 0,
                    "layerId": 1,
                    "footprintId": f"fp_{part.footprint}",
                    "footprint": part.footprint,
                    "designator": part.designator,
                    "value": part.value,
                    "x": part.pcb_xy[0],
                    "y": part.pcb_xy[1],
                    "angle": part.pcb_angle,
                    "locked": False,
                    "zIndex": -1,
                    "footprintPrimitives": True,
                },
                rid=cid,
                ticket=t,
            )
        )
        t += 1
        p_nets = part.pcb_pad_nets if part.pcb_pad_nets is not None else part.pins
        for pad in FOOTPRINT_LIBRARY[part.footprint]:
            net_val = p_nets.get(pad.num, "")
            pn_id = json.dumps(["PAD_NET", cid, pad.num, f"{part.footprint}_e{pad.num}"], separators=(",", ":"))
            pcb_lines.append(
                _rec(
                    "PAD_NET",
                    {"partitionId": "", "padNet": net_val, "padLen": None, "propagationDelay": None, "attrsMap": {}},
                    rid=pn_id,
                    ticket=t,
                )
            )
            t += 1

    if bp.extra_dangling_pad_net:
        ghost_pn = json.dumps(["PAD_NET", "ghost_comp_99", "1", "e1"], separators=(",", ":"))
        pcb_lines.append(_rec("PAD_NET", {"partitionId": "", "padNet": "3V3", "attrsMap": {}}, rid=ghost_pn, ticket=t))
        t += 1

    # PCB 走线 LINE
    t = 500
    for idx, trk in enumerate(bp.tracks, start=1):
        pcb_lines.append(
            _rec(
                "LINE",
                {
                    "partitionId": "",
                    "groupId": 0,
                    "netName": trk.net,
                    "layerId": trk.layer,
                    "startX": trk.x1,
                    "startY": trk.y1,
                    "endX": trk.x2,
                    "endY": trk.y2,
                    "width": trk.width,
                    "locked": False,
                    "zIndex": -1,
                },
                rid=f"trk_{idx}_{trk.net}",
                ticket=t,
            )
        )
        t += 1

    (out_dir / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return out_dir


def build_case1_555_blueprint() -> ProjectBlueprint:
    return ProjectBlueprint(
        name="case1_555_typec_breather",
        board_w=1600.0,
        board_h=1000.0,
        parts=[
            PartSpec("J1", "USB-C-4P", "USB_C_PWR4", "CONN_4P", (140, 260), (260, 500),
                     {"1": "VBUS", "2": "VBUS", "3": "GND", "4": "GND"}),
            PartSpec("U1", "NE555D", "SOIC-8", "NE555_8P", (360, 260), (700, 500),
                     {"1": "GND", "2": "TRIG_TH", "3": "PWM_OUT", "4": "VBUS",
                      "5": "CTRL_C", "6": "TRIG_TH", "7": "DISCH", "8": "VBUS"}),
            PartSpec("C1", "100nF", "C0603", "CAP_2P", (360, 400), (680, 650),
                     {"1": "VBUS", "2": "GND"}),
            PartSpec("C2", "10uF", "C0603", "CAP_2P", (220, 120), (450, 350),
                     {"1": "TRIG_TH", "2": "GND"}),
            PartSpec("C3", "10nF", "C0603", "CAP_2P", (500, 120), (980, 350),
                     {"1": "CTRL_C", "2": "GND"}),
            PartSpec("R1", "10k", "R0603", "RES_2P", (540, 340), (1020, 650),
                     {"1": "VBUS", "2": "DISCH"}),
            PartSpec("R2", "47k", "R0603", "RES_2P", (540, 240), (1020, 500),
                     {"1": "DISCH", "2": "TRIG_TH"}),
            PartSpec("R3", "1k", "R0603", "RES_2P", (700, 260), (1220, 500),
                     {"1": "PWM_OUT", "2": "LED_A"}),
            PartSpec("LED1", "LED_GREEN", "LED0603", "LED_2P", (840, 260), (1400, 500),
                     {"1": "LED_A", "2": "GND"}),
        ],
        tracks=[
            TrackSpec("VBUS", 170, 500, 650, 650, width=24.0, layer=1),
            TrackSpec("VBUS", 650, 650, 800, 575, width=24.0, layer=1),
            TrackSpec("GND", 350, 500, 600, 575, width=24.0, layer=1),
            TrackSpec("GND", 600, 575, 710, 650, width=24.0, layer=1),
            TrackSpec("PWM_OUT", 600, 475, 1190, 500, width=10.0, layer=1),
            TrackSpec("LED_A", 1250, 500, 1370, 500, width=10.0, layer=1),
            TrackSpec("DISCH", 800, 525, 990, 500, width=10.0, layer=1),
        ],
    )


def build_case2_esp32_blueprints() -> tuple[ProjectBlueprint, ProjectBlueprint, ProjectBlueprint]:
    base_parts = [
        PartSpec("U1", "ESP32-S3", "QFN-6-MOD", "MCU_6P", (340, 260), (760, 500),
                 {"1": "3V3", "2": "GND", "3": "EN", "4": "UART_TX", "5": "UART_RX", "6": "I2C_SDA"}),
        PartSpec("C1", "100nF", "C0603", "CAP_2P", (200, 380), (560, 620),
                 {"1": "3V3", "2": "GND"}),
        PartSpec("R1", "10k", "R0603", "RES_2P", (200, 160), (560, 400),
                 {"1": "3V3", "2": "EN"}),
        PartSpec("R2", "4.7k", "R0603", "RES_2P", (540, 160), (1060, 400),
                 {"1": "3V3", "2": "I2C_SDA"}),
        PartSpec("J1", "UART_HDR4", "HDR_1X4", "CONN_4P", (620, 320), (1260, 620),
                 {"1": "3V3", "2": "GND", "3": "UART_TX", "4": "UART_RX"}),
    ]
    base_tracks = [
        TrackSpec("3V3", 530, 620, 670, 550, width=22.0, layer=1),
        TrackSpec("3V3", 670, 550, 1110, 620, width=22.0, layer=1),
        TrackSpec("GND", 590, 620, 670, 500, width=22.0, layer=1),
        TrackSpec("UART_TX", 850, 550, 1310, 620, width=10.0, layer=1),
        TrackSpec("UART_RX", 850, 500, 1410, 620, width=10.0, layer=1),
    ]
    old_bp = ProjectBlueprint("case2_esp32_eco_old", 1600.0, 1000.0, parts=base_parts, tracks=base_tracks)

    # 无害改版：R2 4.7k -> 2.2k + 新增测试点 TP1 (UART_TX)
    safe_parts = [
        PartSpec("U1", "ESP32-S3", "QFN-6-MOD", "MCU_6P", (340, 260), (760, 500),
                 {"1": "3V3", "2": "GND", "3": "EN", "4": "UART_TX", "5": "UART_RX", "6": "I2C_SDA"}),
        PartSpec("C1", "100nF", "C0603", "CAP_2P", (200, 380), (560, 620),
                 {"1": "3V3", "2": "GND"}),
        PartSpec("R1", "10k", "R0603", "RES_2P", (200, 160), (560, 400),
                 {"1": "3V3", "2": "EN"}),
        PartSpec("R2", "2.2k", "R0603", "RES_2P", (540, 160), (1060, 400),
                 {"1": "3V3", "2": "I2C_SDA"}),
        PartSpec("J1", "UART_HDR4", "HDR_1X4", "CONN_4P", (620, 320), (1260, 620),
                 {"1": "3V3", "2": "GND", "3": "UART_TX", "4": "UART_RX"}),
        PartSpec("TP1", "TP_TX", "TP_1MM", "TP_1P", (500, 380), (1060, 620),
                 {"1": "UART_TX"}),
    ]
    safe_bp = ProjectBlueprint("case2_esp32_eco_new_safe", 1600.0, 1000.0, parts=safe_parts, tracks=base_tracks)

    # 高危改版：删除 3V3 去耦电容 C1 + U1.1 电源断网 + J1 UART_TX/RX 互换漂移
    risky_parts = [
        PartSpec("U1", "ESP32-S3", "QFN-6-MOD", "MCU_6P", (340, 260), (760, 500),
                 {"1": "", "2": "GND", "3": "EN", "4": "UART_TX", "5": "UART_RX", "6": "I2C_SDA"}),
        PartSpec("R1", "10k", "R0603", "RES_2P", (200, 160), (560, 400),
                 {"1": "3V3", "2": "EN"}),
        PartSpec("R2", "4.7k", "R0603", "RES_2P", (540, 160), (1060, 400),
                 {"1": "3V3", "2": "I2C_SDA"}),
        PartSpec("J1", "UART_HDR4", "HDR_1X4", "CONN_4P", (620, 320), (1260, 620),
                 {"1": "3V3", "2": "GND", "3": "UART_RX", "4": "UART_TX"}),
    ]
    risky_bp = ProjectBlueprint(
        "case2_esp32_eco_new_risky",
        1600.0,
        1000.0,
        parts=risky_parts,
        tracks=[
            TrackSpec("3V3", 530, 400, 1110, 620, width=22.0, layer=1),
            TrackSpec("UART_TX", 850, 550, 1410, 620, width=10.0, layer=1),
            TrackSpec("UART_RX", 850, 500, 1310, 620, width=10.0, layer=1),
        ],
    )
    return old_bp, safe_bp, risky_bp


def build_case3_stm32_fault_blueprint() -> ProjectBlueprint:
    return ProjectBlueprint(
        name="case3_stm32_fault_injection",
        board_w=1600.0,
        board_h=1000.0,
        parts=[
            PartSpec("U1", "STM32F103", "QFN-6-MOD", "MCU_6P", (340, 280), (600, 500),
                     {"1": "3V3", "2": "GND", "3": "NRST", "4": "SWDIO", "5": "SWCLK", "6": "I2C_SDA"}),
            PartSpec("C1", "100nF", "C0603", "CAP_2P", (180, 400), (420, 620),
                     {"1": "3V3", "2": "GND"}),
            PartSpec("R1", "10k", "R0603", "RES_2P", (180, 180), (420, 400),
                     {"1": "3V3", "2": "NRST"}),
            PartSpec("J1", "SWD_4P", "HDR_1X4", "CONN_4P", (620, 380), (1160, 740),
                     pins={"1": "3V3", "2": "GND", "3": "SWDIO", "4": "SWCLK"},
                     pcb_pad_nets={"1": "3V3", "2": "GND", "3": "SWCLK", "4": "SWCLK"}),  # 故障3: L3 错网
            PartSpec("U2", "SHT30", "DFN-4", "SENSOR_4P", (620, 180), (1760, 440),  # 故障4a: L4 越出板框
                     {"1": "3V3", "2": "GND", "3": "I2C_SDA", "4": "I2C_SCL"}),
            PartSpec("C2", "100nF", "C0603", "CAP_2P", (480, 260), (1400, 460),
                     {"1": "3V3", "2": "GND"}),
            PartSpec("R2", "4.7k", "R0603", "RES_2P", (480, 100), (980, 320),
                     {"1": "3V3", "2": "I2C_SCL"}),
        ],
        tracks=[
            TrackSpec("3V3", 390, 620, 510, 550, width=6.0, layer=1),  # 故障4b: L4 电源细线 (6 mil < 15 mil)
            TrackSpec("GND", 450, 620, 510, 500, width=22.0, layer=1),
            TrackSpec("SWDIO", 690, 550, 1210, 740, width=10.0, layer=1),
            TrackSpec("SWCLK", 690, 500, 1310, 740, width=10.0, layer=1),
        ],
        extra_sch_wire_offsets={("R1", "2"): (4.0, 0.0)},  # 故障2: L2 视觉靠近未接通（偏移 40 mil）
        extra_dangling_pad_net=True,  # 故障1: L1 悬空幽灵 PAD_NET
    )


def build_all_cases(cases_root: Path) -> list[Path]:
    c1 = build_case1_555_blueprint()
    c2_old, c2_safe, c2_risky = build_case2_esp32_blueprints()
    c3 = build_case3_stm32_fault_blueprint()
    built: list[Path] = []
    for bp in (c1, c2_old, c2_safe, c2_risky, c3):
        built.append(write_eprj3_project(bp, cases_root / bp.name))
    return built


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "cases"
    paths = build_all_cases(root)
    for p in paths:
        print(f"Generated: {p}")
