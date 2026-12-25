"""根据 .eprj3 真实坐标渲染高精度 PCB 与原理图 SVG 故障定位图。"""

from __future__ import annotations

import html
from typing import Iterable

from eda_guard.eprj3.model import ProjectModel
from eda_guard.gates.l2_schematic_erc import is_power_net
from eda_guard.schemas import Finding, Severity


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _compute_bounds(
    points: Iterable[tuple[float, float]],
    pad_ratio: float = 0.14,
    min_pad: float = 60.0,
) -> tuple[float, float, float, float]:
    pts = list(points)
    if not pts:
        return (0.0, 0.0, 1000.0, 600.0)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    w = max(x1 - x0, 100.0)
    h = max(y1 - y0, 100.0)
    px = max(w * pad_ratio, min_pad)
    py = max(h * pad_ratio, min_pad)
    return (x0 - px, y0 - py, x1 + px, y1 + py)


def render_pcb_svg(
    model: ProjectModel,
    findings: list[Finding],
    *,
    width: int = 860,
    height: int = 440,
) -> str:
    """将 PCB 板框、走线、器件、焊盘与故障靶心圈渲染为真实比例 SVG。"""
    pts: list[tuple[float, float]] = []
    if model.board_outline:
        pts.extend(model.board_outline.points)
    for c in model.pcb_components.values():
        pts.append((c.x, c.y))
        for pad in c.pads:
            pts.append((pad.x, pad.y))
    for t in model.pcb_tracks:
        pts.append((t.start_x, t.start_y))
        pts.append((t.end_x, t.end_y))

    pcb_findings = [
        (idx, f)
        for idx, f in enumerate(findings, start=1)
        if f.location.doc_type == "PCB" and f.location.x is not None and f.location.y is not None
    ]
    for _, f in pcb_findings:
        pts.append((float(f.location.x or 0.0), float(f.location.y or 0.0)))

    if not pts:
        return (
            f'<svg viewBox="0 0 {width} {height}" class="cad-svg" role="img" aria-label="无 PCB 几何数据">'
            f'<rect width="{width}" height="{height}" fill="#FAFBFC"/>'
            f'<text x="{width/2}" y="{height/2}" text-anchor="middle" fill="#64748B" font-size="14">'
            "当前工程不含可绘制的 PCB 几何记录</text></svg>"
        )

    bx0, by0, bx1, by1 = _compute_bounds(pts, pad_ratio=0.16, min_pad=90.0)
    bw = bx1 - bx0
    bh = by1 - by0
    scale = min((width - 48) / bw, (height - 48) / bh)
    ox = (width - bw * scale) / 2.0
    oy = (height - bh * scale) / 2.0

    def tx(x: float) -> float:
        return round(ox + (x - bx0) * scale, 2)

    def ty(y: float) -> float:
        # EasyEDA PCB Y 轴向上，翻转到 SVG 向下坐标系
        return round(height - (oy + (y - by0) * scale), 2)

    parts: list[str] = [
        f'<svg id="svg-pcb" viewBox="0 0 {width} {height}" class="cad-svg" role="img" aria-label="PCB 物理布局与故障定位图">',
        "<defs>",
        '<pattern id="cad-grid" width="24" height="24" patternUnits="userSpaceOnUse">',
        '<path d="M 24 0 L 0 0 0 24" fill="none" stroke="#EAEEF4" stroke-width="0.7"/>',
        "</pattern>",
        "</defs>",
        f'<rect width="{width}" height="{height}" fill="#FAFBFC"/>',
        f'<rect width="{width}" height="{height}" fill="url(#cad-grid)"/>',
    ]

    # 1. 板框 BOARD_OUTLINE
    if model.board_outline and len(model.board_outline.points) >= 3:
        poly_str = " ".join(f"{tx(x)},{ty(y)}" for x, y in model.board_outline.points)
        parts.append(
            f'<polygon points="{poly_str}" fill="#EEF6F1" stroke="#1D7A52" stroke-width="2" '
            'stroke-linejoin="miter"/>'
        )
        # 标注板框尺寸
        ox0, oy0, ox1, oy1 = model.board_outline.bbox
        dim_x = round((tx(ox0) + tx(ox1)) / 2, 2)
        dim_y = round(ty(oy1) - 10, 2)
        parts.append(
            f'<text x="{dim_x}" y="{max(16, dim_y)}" text-anchor="middle" fill="#1D7A52" '
            'font-family="ui-monospace, Consolas, monospace" font-size="11" font-weight="600">'
            f"BOARD OUTLINE {model.board_outline.width_mil:.0f} × {model.board_outline.height_mil:.0f} mil "
            f"({model.board_outline.width_mil*0.0254:.1f} × {model.board_outline.height_mil*0.0254:.1f} mm)</text>"
        )

    # 2. 铺铜区域 POUR（轻透提示）
    for pour in model.pcb_pours:
        if len(pour.points) >= 3:
            p_str = " ".join(f"{tx(x)},{ty(y)}" for x, y in pour.points)
            parts.append(
                f'<polygon points="{p_str}" fill="#1D7A52" fill-opacity="0.06" '
                'stroke="#1D7A52" stroke-width="0.8" stroke-dasharray="4 3"/>'
            )

    # 3. PCB 走线 LINE
    for trk in model.pcb_tracks:
        is_pwr = is_power_net(trk.net)
        stroke_col = "#B3641A" if is_pwr else "#1456A0"
        sw = max(1.6, min(6.5, trk.width * scale * 0.9))
        parts.append(
            f'<line x1="{tx(trk.start_x)}" y1="{ty(trk.start_y)}" '
            f'x2="{tx(trk.end_x)}" y2="{ty(trk.end_y)}" '
            f'stroke="{stroke_col}" stroke-width="{sw:.2f}" stroke-linecap="round" opacity="0.85">'
            f"<title>{_esc(trk.net)} · {trk.width} mil · L{trk.layer_id}</title></line>"
        )

    # 4. 器件丝印框与焊盘
    for des, comp in sorted(model.pcb_components.items()):
        if comp.pads:
            pxs = [p.x for p in comp.pads]
            pys = [p.y for p in comp.pads]
            cx0, cx1 = min(pxs) - 24, max(pxs) + 24
            cy0, cy1 = min(pys) - 24, max(pys) + 24
        else:
            cx0, cx1 = comp.x - 36, comp.x + 36
            cy0, cy1 = comp.y - 26, comp.y + 26

        rx, ry = tx(cx0), ty(cy1)
        rw = max(18.0, tx(cx1) - tx(cx0))
        rh = max(14.0, ty(cy0) - ty(cy1))

        # 区分 IC / 连接器 / 被动件丝印色
        is_ic = des.upper().startswith(("U", "J"))
        fill_c = "#FFFFFF" if is_ic else "#F8FAFC"
        stroke_c = "#1F2937" if is_ic else "#64748B"

        parts.append(
            f'<g class="cad-comp" data-des="{_esc(des)}">'
            f'<rect x="{rx}" y="{ry}" width="{rw:.2f}" height="{rh:.2f}" rx="2" '
            f'fill="{fill_c}" fill-opacity="0.92" stroke="{stroke_c}" stroke-width="1.2"/>'
        )
        for pad in comp.pads:
            p_fill = "#C97A2B" if is_power_net(pad.net) else "#D4A13E"
            parts.append(
                f'<circle cx="{tx(pad.x)}" cy="{ty(pad.y)}" r="3.4" fill="{p_fill}" '
                'stroke="#1E293B" stroke-width="0.7">'
                f"<title>{_esc(des)}.{_esc(pad.pad_num)} ({_esc(pad.net or 'OPEN')})</title></circle>"
            )

        label_x = round(rx + rw / 2, 2)
        label_y = round(ry - 4, 2)
        parts.append(
            f'<text x="{label_x}" y="{label_y}" text-anchor="middle" fill="#111827" '
            'font-family="ui-monospace, Consolas, monospace" font-size="10.5" font-weight="600">'
            f"{_esc(des)}</text></g>"
        )

    # 5. 故障靶心高亮标注
    for idx, f in pcb_findings:
        fx = tx(float(f.location.x or 0.0))
        fy = ty(float(f.location.y or 0.0))
        col = "#C4242A" if f.severity in (Severity.BLOCKER, Severity.HIGH) else "#B45309"
        parts.append(
            f'<g class="fault-marker" data-finding="F{idx}" data-rule="{_esc(f.rule_id)}">'
            f'<circle cx="{fx}" cy="{fy}" r="14" fill="{col}" fill-opacity="0.14" '
            f'stroke="{col}" stroke-width="1.8" stroke-dasharray="3 2"/>'
            f'<circle cx="{fx}" cy="{fy}" r="3" fill="{col}"/>'
            f'<rect x="{fx + 10}" y="{fy - 19}" width="32" height="16" rx="2" fill="{col}"/>'
            f'<text x="{fx + 26}" y="{fy - 7}" text-anchor="middle" fill="#FFFFFF" '
            'font-family="ui-monospace, Consolas, monospace" font-size="10" font-weight="700">'
            f"F{idx}</text>"
            f"<title>F{idx} [{_esc(f.rule_id)}] {_esc(f.title)}</title></g>"
        )

    parts.append("</svg>")
    return "\n".join(parts)


def render_schematic_svg(
    model: ProjectModel,
    findings: list[Finding],
    *,
    width: int = 860,
    height: int = 440,
) -> str:
    """将原理图器件、引脚、导线与 AI 假连接故障靶心渲染为真实坐标 SVG。"""
    pts: list[tuple[float, float]] = []
    for c in model.sch_components.values():
        pts.append((c.x, c.y))
        for p in c.pins:
            pts.append((p.x, p.y))
    for w in model.sch_wires:
        pts.append((w.start_x, w.start_y))
        pts.append((w.end_x, w.end_y))

    sch_findings = [
        (idx, f)
        for idx, f in enumerate(findings, start=1)
        if f.location.doc_type == "SCH_PAGE" and f.location.x is not None and f.location.y is not None
    ]
    for _, f in sch_findings:
        pts.append((float(f.location.x or 0.0), float(f.location.y or 0.0)))

    if not pts:
        return (
            f'<svg viewBox="0 0 {width} {height}" class="cad-svg" role="img" aria-label="无原理图数据">'
            f'<rect width="{width}" height="{height}" fill="#FAFBFC"/>'
            f'<text x="{width/2}" y="{height/2}" text-anchor="middle" fill="#64748B" font-size="14">'
            "当前工程不含可绘制的原理图记录</text></svg>"
        )

    bx0, by0, bx1, by1 = _compute_bounds(pts, pad_ratio=0.16, min_pad=45.0)
    bw = bx1 - bx0
    bh = by1 - by0
    scale = min((width - 48) / bw, (height - 48) / bh)
    ox = (width - bw * scale) / 2.0
    oy = (height - bh * scale) / 2.0

    def tx(x: float) -> float:
        return round(ox + (x - bx0) * scale, 2)

    def ty(y: float) -> float:
        return round(height - (oy + (y - by0) * scale), 2)

    parts: list[str] = [
        f'<svg id="svg-sch" viewBox="0 0 {width} {height}" class="cad-svg" role="img" aria-label="原理图拓扑与假连接定位图">',
        f'<rect width="{width}" height="{height}" fill="#FCFDFE"/>',
    ]

    # 1. 原理图导线 LINE
    labeled_nets: set[str] = set()
    for w in model.sch_wires:
        stroke_c = "#B3641A" if is_power_net(w.net) else "#1D7A52"
        parts.append(
            f'<line x1="{tx(w.start_x)}" y1="{ty(w.start_y)}" x2="{tx(w.end_x)}" y2="{ty(w.end_y)}" '
            f'stroke="{stroke_c}" stroke-width="1.8" stroke-linecap="round">'
            f"<title>Wire {w.record_id} · Net {_esc(w.net)}</title></line>"
        )
        if w.net and not w.net.startswith("N$ANON_") and w.net not in labeled_nets:
            labeled_nets.add(w.net)
            mx = round((tx(w.start_x) + tx(w.end_x)) / 2, 2)
            my = round((ty(w.start_y) + ty(w.end_y)) / 2 - 5, 2)
            parts.append(
                f'<text x="{mx}" y="{my}" text-anchor="middle" fill="{stroke_c}" '
                'font-family="ui-monospace, Consolas, monospace" font-size="9.5" font-weight="600">'
                f"{_esc(w.net)}</text>"
            )

    # 2. 原理图器件框与引脚圆点
    for des, comp in sorted(model.sch_components.items()):
        if comp.pins:
            pxs = [p.x for p in comp.pins]
            pys = [p.y for p in comp.pins]
            cx0, cx1 = min(pxs), max(pxs)
            cy0, cy1 = min(pys), max(pys)
            # 若引脚共线，扩展本体框以便清晰辨识
            if cx1 - cx0 < 20:
                cx0 -= 14
                cx1 += 14
            if cy1 - cy0 < 20:
                cy0 -= 12
                cy1 += 12
        else:
            cx0, cx1 = comp.x - 16, comp.x + 16
            cy0, cy1 = comp.y - 12, comp.y + 12

        rx, ry = tx(cx0), ty(cy1)
        rw = max(24.0, tx(cx1) - tx(cx0))
        rh = max(18.0, ty(cy0) - ty(cy1))

        parts.append(
            f'<g class="cad-comp" data-des="{_esc(des)}">'
            f'<rect x="{rx}" y="{ry}" width="{rw:.2f}" height="{rh:.2f}" rx="2" '
            'fill="#FFFFFF" stroke="#1456A0" stroke-width="1.3"/>'
            f'<text x="{rx + rw/2:.2f}" y="{ry - 4:.2f}" text-anchor="middle" fill="#111827" '
            'font-family="ui-monospace, Consolas, monospace" font-size="10.5" font-weight="600">'
            f"{_esc(des)} {_esc(comp.value)}</text>"
        )
        for p in comp.pins:
            p_col = "#1D7A52" if p.net else "#C4242A"
            parts.append(
                f'<circle cx="{tx(p.x)}" cy="{ty(p.y)}" r="3.2" fill="{p_col}" stroke="#FFFFFF" stroke-width="0.9">'
                f"<title>{_esc(des)}.{_esc(p.pin_number)} ({_esc(p.pin_name)}) -> {_esc(p.net or 'OPEN')}</title></circle>"
            )
        parts.append("</g>")

    # 3. 故障靶心圈
    for idx, f in sch_findings:
        fx = tx(float(f.location.x or 0.0))
        fy = ty(float(f.location.y or 0.0))
        col = "#C4242A" if f.severity in (Severity.BLOCKER, Severity.HIGH) else "#B45309"
        parts.append(
            f'<g class="fault-marker" data-finding="F{idx}" data-rule="{_esc(f.rule_id)}">'
            f'<circle cx="{fx}" cy="{fy}" r="14" fill="{col}" fill-opacity="0.14" '
            f'stroke="{col}" stroke-width="1.8" stroke-dasharray="3 2"/>'
            f'<circle cx="{fx}" cy="{fy}" r="3" fill="{col}"/>'
            f'<rect x="{fx + 10}" y="{fy - 19}" width="32" height="16" rx="2" fill="{col}"/>'
            f'<text x="{fx + 26}" y="{fy - 7}" text-anchor="middle" fill="#FFFFFF" '
            'font-family="ui-monospace, Consolas, monospace" font-size="10" font-weight="700">'
            f"F{idx}</text>"
            f"<title>F{idx} [{_esc(f.rule_id)}] {_esc(f.title)}</title></g>"
        )

    parts.append("</svg>")
    return "\n".join(parts)
