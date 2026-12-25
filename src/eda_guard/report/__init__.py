"""EDA-Guard 工程图纸风离线 HTML 审计报告与真实坐标 SVG 渲染器。"""

from eda_guard.report.html_report import generate_html_report, write_html_report
from eda_guard.report.svg_renderer import render_pcb_svg, render_schematic_svg

__all__ = ["generate_html_report", "render_pcb_svg", "render_schematic_svg", "write_html_report"]
