"""工程语义模型：从无损 .eprj3 容器推导原理图网表、PCB 焊盘映射与板框几何。

坐标约定（严格遵循官方格式参考）：
- 原理图（SCH_PAGE）：单位 10 mil，Y 轴向上；引脚连接点必须精确命中导线端点；
- PCB 与 FOOTPRINT：单位 mil（即便 CANVAS.unit 标为 mm 也不自动缩放）。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from eda_guard.eprj3.parser import DocumentBlock, Eprj3ContainerFile, Eprj3Project, Eprj3Record


Point2D = tuple[float, float]


@dataclass
class SymbolPinDef:
    pin_id: str
    number: str
    name: str
    pin_type: str  # POWER / INPUT / OUTPUT / BIDIRECTIONAL / PASSIVE / UNSPECIFIED
    dot_x: float
    dot_y: float
    rotation: float = 0.0
    length: float = 10.0


@dataclass
class SymbolDef:
    symbol_id: str
    name: str
    pins: list[SymbolPinDef] = field(default_factory=list)
    global_net: str = ""


@dataclass
class FootprintPadDef:
    pad_id: str
    num: str
    center_x: float
    center_y: float
    layer_id: int = 1
    width: float = 24.0
    height: float = 24.0
    hole: float = 0.0
    plated: bool = True


@dataclass
class FootprintDef:
    footprint_id: str
    name: str
    pads: list[FootprintPadDef] = field(default_factory=list)


@dataclass
class SchPinInstance:
    designator: str
    component_id: str
    pin_number: str
    pin_name: str
    pin_type: str
    x: float
    y: float
    net: str = ""
    connected_wire_ids: list[str] = field(default_factory=list)
    near_miss_distance: float | None = None
    near_miss_wire_id: str = ""
    near_miss_net: str = ""
    mid_segment_wire_id: str = ""
    mid_segment_net: str = ""


@dataclass
class SchComponent:
    record_id: str
    file: str
    line_no: int
    designator: str
    value: str
    footprint: str
    symbol_id: str
    device_id: str
    x: float
    y: float
    rotation: float = 0.0
    mirror: bool = False
    is_power_symbol: bool = False
    global_net: str = ""
    pins: list[SchPinInstance] = field(default_factory=list)
    attrs: dict[str, str] = field(default_factory=dict)


@dataclass
class SchWireSegment:
    record_id: str
    file: str
    line_no: int
    line_group: str
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    net: str = ""


@dataclass
class PcbPadInstance:
    component_id: str
    designator: str
    pad_num: str
    pad_element_id: str
    x: float
    y: float
    layer_id: int
    net: str = ""
    pad_net_record_id: str = ""
    pad_net_line_no: int | None = None


@dataclass
class PcbComponent:
    record_id: str
    file: str
    line_no: int
    designator: str
    value: str
    footprint_name: str
    footprint_id: str
    x: float
    y: float
    rotation: float = 0.0
    layer_id: int = 1
    pads: list[PcbPadInstance] = field(default_factory=list)
    attrs: dict[str, str] = field(default_factory=dict)


@dataclass
class PcbTrack:
    record_id: str
    file: str
    line_no: int
    net: str
    layer_id: int
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    width: float


@dataclass
class PcbPour:
    record_id: str
    file: str
    line_no: int
    net: str
    layer_id: int
    points: list[Point2D] = field(default_factory=list)


@dataclass
class BoardOutline:
    record_id: str
    file: str
    line_no: int
    points: list[Point2D] = field(default_factory=list)

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        if not self.points:
            return (0.0, 0.0, 0.0, 0.0)
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return (min(xs), min(ys), max(xs), max(ys))

    @property
    def width_mil(self) -> float:
        x0, _, x1, _ = self.bbox
        return round(x1 - x0, 3)

    @property
    def height_mil(self) -> float:
        _, y0, _, y1 = self.bbox
        return round(y1 - y0, 3)


@dataclass
class ProjectModel:
    """完整的工程电气与几何语义模型，供 L1–L5 校验与 HTML SVG 渲染共享。"""

    project: Eprj3Project
    symbols: dict[str, SymbolDef] = field(default_factory=dict)
    footprints: dict[str, FootprintDef] = field(default_factory=dict)
    sch_components: dict[str, SchComponent] = field(default_factory=dict)  # key=designator（非电源符）
    sch_power_symbols: list[SchComponent] = field(default_factory=list)
    sch_wires: list[SchWireSegment] = field(default_factory=list)
    sch_netlist: dict[str, set[tuple[str, str]]] = field(default_factory=dict)  # net -> {(des, pin_num)}
    pcb_components: dict[str, PcbComponent] = field(default_factory=dict)  # key=designator
    pcb_components_by_id: dict[str, PcbComponent] = field(default_factory=dict)
    pcb_declared_nets: set[str] = field(default_factory=set)
    pcb_netlist: dict[str, set[tuple[str, str]]] = field(default_factory=dict)  # net -> {(des, pad_num)}
    pcb_tracks: list[PcbTrack] = field(default_factory=list)
    pcb_pours: list[PcbPour] = field(default_factory=list)
    board_outline: BoardOutline | None = None
    dangling_references: list[dict[str, Any]] = field(default_factory=list)


def transform_point(
    local_x: float,
    local_y: float,
    origin_x: float,
    origin_y: float,
    rotation_deg: float = 0.0,
    mirror: bool = False,
) -> Point2D:
    """将库局部坐标按镜像+旋转+平移变换至图页/PCB 世界坐标。"""
    lx = -local_x if mirror else local_x
    ly = local_y
    rad = math.radians(rotation_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rx = lx * cos_a - ly * sin_a
    ry = lx * sin_a + ly * cos_a
    return (round(origin_x + rx, 4), round(origin_y + ry, 4))


def point_distance(a: Point2D, b: Point2D) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def point_to_segment_distance(p: Point2D, a: Point2D, b: Point2D) -> tuple[float, float]:
    """返回点 p 到线段 ab 的最短距离，以及投影参数 t∈[0,1]。"""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return (point_distance(p, a), 0.0)
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / seg_len_sq
    t_clamped = max(0.0, min(1.0, t))
    proj = (a[0] + t_clamped * dx, a[1] + t_clamped * dy)
    return (point_distance(p, proj), t_clamped)


def point_in_polygon(p: Point2D, polygon: list[Point2D], eps: float = 1e-3) -> bool:
    """射线法判定点是否在板框多边形内（含边界容差）。"""
    if len(polygon) < 3:
        return True
    x, y = p
    inside = False
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        # 边界容差：正好落在板框线上视为在边界内
        dist, _ = point_to_segment_distance(p, (x1, y1), (x2, y2))
        if dist <= eps:
            return True
        if ((y1 > y) != (y2 > y)) and (x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-15) + x1):
            inside = not inside
    return inside


def parse_pad_net_id(record_id: str) -> tuple[str, str, str] | None:
    """解析官方 `PAD_NET.id` 格式 `["PAD_NET", componentId, padNum, padElementId]`。"""
    try:
        parsed = json.loads(record_id)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(parsed, list) and len(parsed) >= 4 and parsed[0] == "PAD_NET":
        return (str(parsed[1]), str(parsed[2]), str(parsed[3]))
    return None


def parse_net_id(record_id: str) -> str | None:
    """解析官方 `NET.id` 格式 `["NET", "VCC"]`（空字符串网络合法）。"""
    try:
        parsed = json.loads(record_id)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(parsed, list) and len(parsed) >= 2 and parsed[0] == "NET":
        return str(parsed[1])
    return None


def _collect_attrs_by_parent(block: DocumentBlock) -> dict[str, dict[str, str]]:
    """收集一个文档块中所有 ATTR 记录，按 parentId 归类为 {key: value}。"""
    mapping: dict[str, dict[str, str]] = {}
    for rec in block.records:
        if rec.record_type != "ATTR" or not isinstance(rec.body, dict):
            continue
        parent_id = str(rec.body.get("parentId", ""))
        key = str(rec.body.get("key", ""))
        if not parent_id or not key:
            continue
        val = rec.body.get("value", "")
        mapping.setdefault(parent_id, {})[key] = "" if val is None else str(val)
    return mapping


def _extract_symbol_block(block: DocumentBlock) -> SymbolDef:
    attrs_by_parent = _collect_attrs_by_parent(block)
    global_net = ""
    for rec in block.records_of_type("META"):
        if isinstance(rec.body, dict):
            meta_attrs = rec.body.get("attributes") or {}
            if isinstance(meta_attrs, dict) and meta_attrs.get("Global Net Name"):
                global_net = str(meta_attrs["Global Net Name"])

    pins: list[SymbolPinDef] = []
    for rec in block.records_of_type("PIN"):
        if not isinstance(rec.body, dict):
            continue
        pin_attrs = attrs_by_parent.get(rec.record_id, {})
        number = str(pin_attrs.get("Pin Number") or rec.body.get("number") or rec.body.get("pinNumber") or "")
        name = str(pin_attrs.get("Pin Name") or rec.body.get("name") or rec.body.get("pinName") or number)
        pin_type = str(
            pin_attrs.get("Pin Type") or rec.body.get("pinType") or rec.body.get("electricalType") or "UNSPECIFIED"
        ).upper()
        pins.append(
            SymbolPinDef(
                pin_id=rec.record_id,
                number=number,
                name=name,
                pin_type=pin_type,
                dot_x=float(rec.body.get("dotX", rec.body.get("x", 0.0))),
                dot_y=float(rec.body.get("dotY", rec.body.get("y", 0.0))),
                rotation=float(rec.body.get("rotation", 0.0)),
                length=float(rec.body.get("length", 10.0)),
            )
        )
    return SymbolDef(symbol_id=block.doc_id, name=block.doc_name, pins=pins, global_net=global_net)


def _extract_footprint_block(block: DocumentBlock) -> FootprintDef:
    pads: list[FootprintPadDef] = []
    for rec in block.records_of_type("PAD"):
        if not isinstance(rec.body, dict):
            continue
        num = str(rec.body.get("num") or rec.body.get("padNumber") or "")
        default_pad = rec.body.get("defaultPad") or {}
        width = float(default_pad.get("width", rec.body.get("width", 24.0))) if isinstance(default_pad, dict) else 24.0
        height = (
            float(default_pad.get("height", rec.body.get("height", 24.0))) if isinstance(default_pad, dict) else 24.0
        )
        hole_raw = rec.body.get("hole", 0.0)
        if isinstance(hole_raw, dict):
            hole = float(hole_raw.get("diameter", hole_raw.get("width", 0.0)))
        else:
            hole = float(hole_raw or 0.0)
        pads.append(
            FootprintPadDef(
                pad_id=rec.record_id,
                num=num,
                center_x=float(rec.body.get("centerX", 0.0)),
                center_y=float(rec.body.get("centerY", 0.0)),
                layer_id=int(rec.body.get("layerId", 1)),
                width=width,
                height=height,
                hole=hole,
                plated=bool(rec.body.get("plated", True)),
            )
        )
    return FootprintDef(footprint_id=block.doc_id, name=block.doc_name, pads=pads)


def _extract_polygon_points(body: dict[str, Any]) -> list[Point2D]:
    """解析官方 POLY/POUR 路径：兼容 ['R', x, y, w, h, ...]、['M', x, y, 'L', ...] 及 [[x,y], ...]。"""
    raw_pts = body.get("points") or body.get("path") or body.get("polygon") or []
    if not isinstance(raw_pts, list) or not raw_pts:
        return []

    # POUR 常将路径包在二维数组中，如 [["R", -25, 960, 1535, 985, 0, 0]]
    if len(raw_pts) == 1 and isinstance(raw_pts[0], list) and raw_pts[0] and isinstance(raw_pts[0][0], str):
        raw_pts = raw_pts[0]

    # 官方矩形原语 ["R", x, y, w, h, rx, ry]：EasyEDA 中 y 为顶边，板体向下延伸 h（即 [y-h, y]）
    if isinstance(raw_pts[0], str):
        cmd = raw_pts[0].upper()
        if cmd == "R" and len(raw_pts) >= 5:
            x, y, w, h = float(raw_pts[1]), float(raw_pts[2]), float(raw_pts[3]), float(raw_pts[4])
            y_bottom = y - h if y >= h else y + h
            y_min, y_max = min(y, y_bottom), max(y, y_bottom)
            return [(x, y_min), (x + w, y_min), (x + w, y_max), (x, y_max)]

        # 路径指令流 ["M", x0, y0, "L", x1, y1, ...]
        pts: list[Point2D] = []
        i = 0
        while i < len(raw_pts):
            tok = raw_pts[i]
            if isinstance(tok, str) and tok.upper() in ("M", "L"):
                if i + 2 < len(raw_pts):
                    pts.append((float(raw_pts[i + 1]), float(raw_pts[i + 2])))
                i += 3
            elif isinstance(tok, (int, float)) and i + 1 < len(raw_pts) and isinstance(raw_pts[i + 1], (int, float)):
                pts.append((float(tok), float(raw_pts[i + 1])))
                i += 2
            else:
                i += 1
        return pts

    pts = []
    for item in raw_pts:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            pts.append((float(item[0]), float(item[1])))
        elif isinstance(item, dict) and "x" in item and "y" in item:
            pts.append((float(item["x"]), float(item["y"])))
    return pts


def build_project_model(project: Eprj3Project) -> ProjectModel:
    """将已解析的 `Eprj3Project` 构建为完整电气与几何 `ProjectModel`。"""
    model = ProjectModel(project=project)

    # 1. 先提取所有容器中的嵌入库块（SYMBOL / FOOTPRINT / DEVICE）
    device_meta: dict[str, dict[str, Any]] = {}
    for container in project.all_containers:
        for blk in container.library_blocks:
            dt = blk.doc_type
            if dt == "SYMBOL":
                sym = _extract_symbol_block(blk)
                model.symbols[sym.symbol_id] = sym
            elif dt == "FOOTPRINT":
                fp = _extract_footprint_block(blk)
                model.footprints[fp.footprint_id] = fp
            elif dt == "DEVICE":
                for rec in blk.records_of_type("META"):
                    if isinstance(rec.body, dict):
                        device_meta[blk.doc_id] = rec.body

    # 2. 解析所有原理图主文档（SCH_PAGE）
    for sch in project.schematics:
        _populate_schematic(model, sch, device_meta)

    # 3. 解析所有 PCB 主文档（PCB）
    for pcb in project.pcbs:
        _populate_pcb(model, pcb)

    return model


def _populate_schematic(
    model: ProjectModel,
    sch: Eprj3ContainerFile,
    device_meta: dict[str, dict[str, Any]],
) -> None:
    blk = sch.main_block
    if blk is None:
        return

    attrs_by_parent = _collect_attrs_by_parent(blk)
    wire_ids: set[str] = {r.record_id for r in blk.records_of_type("WIRE")}
    wire_net_map: dict[str, str] = {}

    for rec in blk.records_of_type("ATTR"):
        if not isinstance(rec.body, dict):
            continue
        parent_id = str(rec.body.get("parentId", ""))
        key = str(rec.body.get("key", ""))
        if key == "NET" and parent_id:
            wire_net_map[parent_id] = str(rec.body.get("value", "")).strip()

    # 记录所有有效 ID 用于检测悬空引用
    all_block_ids = {r.record_id for r in blk.records if r.record_id}
    for rec in blk.records_of_type("ATTR"):
        if not isinstance(rec.body, dict):
            continue
        parent_id = str(rec.body.get("parentId", ""))
        if parent_id and parent_id not in all_block_ids:
            model.dangling_references.append(
                {
                    "file": sch.rel_path,
                    "doc_type": blk.doc_type,
                    "record_type": "ATTR",
                    "record_id": rec.record_id,
                    "line_no": rec.line_no,
                    "target_field": "parentId",
                    "missing_id": parent_id,
                }
            )

    # 收集导线 LINE
    page_wires: list[SchWireSegment] = []
    for rec in blk.records_of_type("LINE"):
        if not isinstance(rec.body, dict):
            continue
        lg = str(rec.body.get("lineGroup", ""))
        if lg and lg not in wire_ids:
            model.dangling_references.append(
                {
                    "file": sch.rel_path,
                    "doc_type": blk.doc_type,
                    "record_type": "LINE",
                    "record_id": rec.record_id,
                    "line_no": rec.line_no,
                    "target_field": "lineGroup",
                    "missing_id": lg,
                }
            )
        net_name = wire_net_map.get(lg) or wire_net_map.get(rec.record_id) or str(rec.body.get("netName", "")).strip()
        seg = SchWireSegment(
            record_id=rec.record_id,
            file=sch.rel_path,
            line_no=rec.line_no,
            line_group=lg,
            start_x=float(rec.body.get("startX", 0.0)),
            start_y=float(rec.body.get("startY", 0.0)),
            end_x=float(rec.body.get("endX", 0.0)),
            end_y=float(rec.body.get("endY", 0.0)),
            net=net_name,
        )
        page_wires.append(seg)
        model.sch_wires.append(seg)

    # 并查集按端点重合归并导线连通分量，并传播网络名
    parent_idx = list(range(len(page_wires)))

    def find(i: int) -> int:
        while parent_idx[i] != i:
            parent_idx[i] = parent_idx[parent_idx[i]]
            i = parent_idx[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent_idx[ra] = rb

    def _quant(pt: Point2D) -> tuple[int, int]:
        return (round(pt[0] * 100), round(pt[1] * 100))

    endpoint_to_wires: dict[tuple[int, int], list[int]] = {}
    for idx, w in enumerate(page_wires):
        for pt in ((w.start_x, w.start_y), (w.end_x, w.end_y)):
            q = _quant(pt)
            endpoint_to_wires.setdefault(q, []).append(idx)

    for indices in endpoint_to_wires.values():
        for j in range(1, len(indices)):
            union(indices[0], indices[j])

    # 组件解析与电源符提取
    page_components: list[SchComponent] = []
    for rec in blk.records_of_type("COMPONENT"):
        if not isinstance(rec.body, dict):
            continue
        comp_attrs = attrs_by_parent.get(rec.record_id, {})
        symbol_id = str(rec.body.get("symbolId") or rec.body.get("partId") or "")
        device_id = str(rec.body.get("deviceId") or "")
        dev_info = device_meta.get(device_id, {})
        dev_attrs = dev_info.get("attributes") if isinstance(dev_info.get("attributes"), dict) else {}

        global_net = str(
            comp_attrs.get("Global Net Name")
            or rec.body.get("globalNet")
            or dev_attrs.get("Global Net Name")
            or (model.symbols[symbol_id].global_net if symbol_id in model.symbols else "")
            or ""
        ).strip()
        is_power_sym = bool(global_net) or str(rec.body.get("deviceType", "")).upper() == "POWER"

        designator = str(
            comp_attrs.get("Designator") or rec.body.get("designator") or dev_attrs.get("Designator") or rec.record_id
        ).strip()
        value = str(comp_attrs.get("Value") or rec.body.get("value") or dev_attrs.get("Value") or "").strip()
        footprint = str(
            comp_attrs.get("Footprint") or rec.body.get("footprint") or dev_attrs.get("Footprint") or ""
        ).strip()

        cx = float(rec.body.get("x", 0.0))
        cy = float(rec.body.get("y", 0.0))
        rot = float(rec.body.get("rotation", rec.body.get("angle", 0.0)))
        mirror = bool(rec.body.get("isMirror", rec.body.get("mirror", False)))

        comp = SchComponent(
            record_id=rec.record_id,
            file=sch.rel_path,
            line_no=rec.line_no,
            designator=designator,
            value=value,
            footprint=footprint,
            symbol_id=symbol_id,
            device_id=device_id,
            x=cx,
            y=cy,
            rotation=rot,
            mirror=mirror,
            is_power_symbol=is_power_sym,
            global_net=global_net,
            attrs=comp_attrs,
        )

        sym = model.symbols.get(symbol_id)
        if sym:
            for pdef in sym.pins:
                px, py = transform_point(pdef.dot_x, pdef.dot_y, cx, cy, rot, mirror)
                comp.pins.append(
                    SchPinInstance(
                        designator=designator,
                        component_id=rec.record_id,
                        pin_number=pdef.number,
                        pin_name=pdef.name,
                        pin_type=pdef.pin_type,
                        x=px,
                        y=py,
                    )
                )
        page_components.append(comp)

    # 先让电源符号把全局网络名注入与其精确相连的导线连通分量
    comp_nets: dict[int, set[str]] = {}
    for idx, w in enumerate(page_wires):
        root = find(idx)
        comp_nets.setdefault(root, set())
        if w.net:
            comp_nets[root].add(w.net)

    for comp in page_components:
        if comp.is_power_symbol and comp.global_net:
            for pin in comp.pins:
                q = _quant((pin.x, pin.y))
                for w_idx in endpoint_to_wires.get(q, []):
                    comp_nets.setdefault(find(w_idx), set()).add(comp.global_net)

    # 为每个导线连通分量确定最终规范网络名（若同一连通分量含多个不同明确网络名，保留冲突信息供 L2 检测）
    root_to_net: dict[int, str] = {}
    for root, names in comp_nets.items():
        if len(names) == 1:
            root_to_net[root] = next(iter(names))
        elif len(names) > 1:
            # 排序后用 '+' 标记短路冲突，让 L2 精确捕获
            root_to_net[root] = "SHORT::" + "+".join(sorted(names))
        else:
            root_to_net[root] = f"N$ANON_{root}"

    for idx, w in enumerate(page_wires):
        w.net = root_to_net.get(find(idx), w.net)

    # 将每个非电源器件的引脚与导线端点匹配，同时探测近距悬空（AI 常见微偏幻觉）与导线中段假碰
    for comp in page_components:
        if comp.is_power_symbol:
            model.sch_power_symbols.append(comp)
            continue

        model.sch_components[comp.designator] = comp
        for pin in comp.pins:
            q = _quant((pin.x, pin.y))
            matched_indices = endpoint_to_wires.get(q, [])
            if matched_indices:
                pin.connected_wire_ids = [page_wires[i].record_id for i in matched_indices]
                nets = {page_wires[i].net for i in matched_indices if page_wires[i].net}
                if len(nets) == 1:
                    pin.net = next(iter(nets))
                elif len(nets) > 1:
                    pin.net = "SHORT::" + "+".join(sorted(nets))
                if pin.net:
                    model.sch_netlist.setdefault(pin.net, set()).add((comp.designator, pin.pin_number))
            else:
                # 检测是否落在了导线中段或距离端点微偏移（0.01 < d <= 8.0，即 0.1~80 mil，低于常规引脚栅格间距避免误吸附相邻脚）
                best_dist = 1e9
                best_wire: SchWireSegment | None = None
                for w in page_wires:
                    d_start = point_distance((pin.x, pin.y), (w.start_x, w.start_y))
                    d_end = point_distance((pin.x, pin.y), (w.end_x, w.end_y))
                    d_ep = min(d_start, d_end)
                    if 0.01 < d_ep <= 8.0 and d_ep < best_dist:
                        best_dist = d_ep
                        best_wire = w

                    d_seg, t = point_to_segment_distance((pin.x, pin.y), (w.start_x, w.start_y), (w.end_x, w.end_y))
                    if d_seg <= 0.05 and 0.02 < t < 0.98:
                        pin.mid_segment_wire_id = w.record_id
                        pin.mid_segment_net = w.net

                if best_wire is not None:
                    pin.near_miss_distance = round(best_dist, 3)
                    pin.near_miss_wire_id = best_wire.record_id
                    pin.near_miss_net = best_wire.net


def _populate_pcb(model: ProjectModel, pcb: Eprj3ContainerFile) -> None:
    blk = pcb.main_block
    if blk is None:
        return

    attrs_by_parent = _collect_attrs_by_parent(blk)

    # 1. NET 声明
    for rec in blk.records_of_type("NET"):
        net_name = parse_net_id(rec.record_id)
        if net_name is not None:
            model.pcb_declared_nets.add(net_name)

    # 2. 板框 POLY(polyType="BOARD_OUTLINE")
    for rec in blk.records_of_type("POLY"):
        if not isinstance(rec.body, dict):
            continue
        if str(rec.body.get("polyType", "")).upper() == "BOARD_OUTLINE":
            pts = _extract_polygon_points(rec.body)
            model.board_outline = BoardOutline(
                record_id=rec.record_id,
                file=pcb.rel_path,
                line_no=rec.line_no,
                points=pts,
            )

    # 3. PCB 器件与封装焊盘世界坐标
    for rec in blk.records_of_type("COMPONENT"):
        if not isinstance(rec.body, dict):
            continue
        comp_attrs = attrs_by_parent.get(rec.record_id, {})
        designator = str(comp_attrs.get("Designator") or rec.body.get("designator") or rec.record_id).strip()
        value = str(comp_attrs.get("Value") or rec.body.get("value") or "").strip()
        fp_id = str(rec.body.get("footprintId") or rec.body.get("partId") or "")
        fp_name = str(comp_attrs.get("Footprint") or rec.body.get("footprint") or "")
        if not fp_name and fp_id in model.footprints:
            fp_name = model.footprints[fp_id].name

        cx = float(rec.body.get("x", 0.0))
        cy = float(rec.body.get("y", 0.0))
        rot = float(rec.body.get("angle", rec.body.get("rotation", 0.0)))
        layer_id = int(rec.body.get("layerId", 1))

        pcomp = PcbComponent(
            record_id=rec.record_id,
            file=pcb.rel_path,
            line_no=rec.line_no,
            designator=designator,
            value=value,
            footprint_name=fp_name,
            footprint_id=fp_id,
            x=cx,
            y=cy,
            rotation=rot,
            layer_id=layer_id,
            attrs=comp_attrs,
        )

        fp = model.footprints.get(fp_id)
        if fp:
            for pad_def in fp.pads:
                px, py = transform_point(pad_def.center_x, pad_def.center_y, cx, cy, rot, mirror=False)
                pcomp.pads.append(
                    PcbPadInstance(
                        component_id=rec.record_id,
                        designator=designator,
                        pad_num=pad_def.num,
                        pad_element_id=pad_def.pad_id,
                        x=px,
                        y=py,
                        layer_id=pad_def.layer_id if layer_id == 1 else layer_id,
                    )
                )

        model.pcb_components[designator] = pcomp
        model.pcb_components_by_id[rec.record_id] = pcomp

    # 4. PAD_NET 映射绑定
    for rec in blk.records_of_type("PAD_NET"):
        parsed = parse_pad_net_id(rec.record_id)
        if parsed is None:
            model.dangling_references.append(
                {
                    "file": pcb.rel_path,
                    "doc_type": blk.doc_type,
                    "record_type": "PAD_NET",
                    "record_id": rec.record_id,
                    "line_no": rec.line_no,
                    "target_field": "id",
                    "missing_id": rec.record_id,
                }
            )
            continue

        comp_id, pad_num, pad_elem_id = parsed
        net_name = str(rec.body.get("padNet", "")).strip() if isinstance(rec.body, dict) else ""
        pcomp = model.pcb_components_by_id.get(comp_id)
        if pcomp is None:
            model.dangling_references.append(
                {
                    "file": pcb.rel_path,
                    "doc_type": blk.doc_type,
                    "record_type": "PAD_NET",
                    "record_id": rec.record_id,
                    "line_no": rec.line_no,
                    "target_field": "componentId",
                    "missing_id": comp_id,
                }
            )
            continue

        matched_pad = next((p for p in pcomp.pads if p.pad_num == pad_num), None)
        if matched_pad is None:
            # 封装未展开或自定义焊盘，仍挂接记录以便对账
            matched_pad = PcbPadInstance(
                component_id=comp_id,
                designator=pcomp.designator,
                pad_num=pad_num,
                pad_element_id=pad_elem_id,
                x=pcomp.x,
                y=pcomp.y,
                layer_id=pcomp.layer_id,
            )
            pcomp.pads.append(matched_pad)

        matched_pad.net = net_name
        matched_pad.pad_net_record_id = rec.record_id
        matched_pad.pad_net_line_no = rec.line_no

        if net_name:
            model.pcb_netlist.setdefault(net_name, set()).add((pcomp.designator, pad_num))

    # 5. PCB 走线 LINE
    for rec in blk.records_of_type("LINE"):
        if not isinstance(rec.body, dict):
            continue
        model.pcb_tracks.append(
            PcbTrack(
                record_id=rec.record_id,
                file=pcb.rel_path,
                line_no=rec.line_no,
                net=str(rec.body.get("netName", "")).strip(),
                layer_id=int(rec.body.get("layerId", 1)),
                start_x=float(rec.body.get("startX", 0.0)),
                start_y=float(rec.body.get("startY", 0.0)),
                end_x=float(rec.body.get("endX", 0.0)),
                end_y=float(rec.body.get("endY", 0.0)),
                width=float(rec.body.get("width", 10.0)),
            )
        )

    # 6. PCB 铺铜区域 POUR
    for rec in blk.records_of_type("POUR"):
        if not isinstance(rec.body, dict):
            continue
        model.pcb_pours.append(
            PcbPour(
                record_id=rec.record_id,
                file=pcb.rel_path,
                line_no=rec.line_no,
                net=str(rec.body.get("netName", "")).strip(),
                layer_id=int(rec.body.get("layerId", 1)),
                points=_extract_polygon_points(rec.body),
            )
        )
