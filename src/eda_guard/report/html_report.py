"""精密硬件工程图纸风离线可交互 HTML 审计与 ECO 报告生成器。"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from eda_guard.eprj3.model import ProjectModel
from eda_guard.report.svg_renderer import render_pcb_svg, render_schematic_svg
from eda_guard.schemas import EcoReport, Finding, GateStatus, Severity, VerificationReport


def _e(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _status_pill(status: GateStatus | str) -> str:
    s = status.value if isinstance(status, GateStatus) else str(status)
    cls_map = {
        "PASS": "pill-pass",
        "FAIL": "pill-fail",
        "BLOCKED": "pill-fail",
        "WARN": "pill-warn",
        "CONDITIONAL": "pill-cond",
        "NOT_RUN": "pill-muted",
    }
    return f'<span class="pill {cls_map.get(s, "pill-muted")}">{_e(s)}</span>'


def _severity_pill(sev: Severity | str) -> str:
    s = sev.value if isinstance(sev, Severity) else str(sev)
    cls_map = {
        "BLOCKER": "pill-fail",
        "HIGH": "pill-fail",
        "MEDIUM": "pill-warn",
        "LOW": "pill-muted",
        "INFO": "pill-pass",
    }
    return f'<span class="pill {cls_map.get(s, "pill-muted")}">{_e(s)}</span>'


def _verdict_label(verdict: str) -> str:
    mapping = {
        "BLOCKED": "已阻断 · 禁止流转与投板",
        "NOT_AUTHORIZED_FOR_FABRICATION": "有条件通过 · 离线通过不等于可投板授权",
        "VERIFIED_WITH_CLIENT": "已通过 · 含客户端实时 DRC 复验",
    }
    return mapping.get(verdict, verdict)


def _fmt_kv(val: Any) -> str:
    if val is None or val == "":
        return "—"
    if isinstance(val, dict):
        return ", ".join(f"{k}={v}" for k, v in val.items())
    s = str(val)
    return s if len(s) <= 72 else s[:69] + "..."


def generate_html_report(
    report: VerificationReport,
    model: ProjectModel,
    *,
    eco_report: EcoReport | None = None,
    autofix_summary: dict[str, Any] | None = None,
) -> str:
    """生成完整自包含、离线可交互的工程审计 HTML 文档。"""
    findings = report.all_findings
    active_eco = eco_report or report.eco_report

    pcb_svg = render_pcb_svg(model, findings, width=820, height=500)
    sch_svg = render_schematic_svg(model, findings, width=820, height=500)

    passed_gates = sum(1 for g in report.gates if g.status == GateStatus.PASS)
    total_gates = len(report.gates)
    blocker_n = sum(1 for f in findings if f.severity == Severity.BLOCKER)
    high_n = sum(1 for f in findings if f.severity == Severity.HIGH)
    stats = report.project_stats

    # 默认优先展示包含故障点的图纸视图
    pcb_fault_n = sum(1 for f in findings if f.location.doc_type == "PCB" and f.location.x is not None)
    sch_fault_n = sum(1 for f in findings if f.location.doc_type == "SCH_PAGE" and f.location.x is not None)
    default_view = "sch" if (sch_fault_n > 0 and pcb_fault_n == 0) else "pcb"

    # 门禁矩阵行
    gate_rows_html: list[str] = []
    for g in report.gates:
        gate_rows_html.append(
            "<tr>"
            f'<td class="mono fw-600">{_e(g.gate_id)}</td>'
            f"<td><div class=\"fw-500\">{_e(g.name)}</div><div class=\"sub\">{_e(g.summary)}</div></td>"
            f"<td>{_status_pill(g.status)}</td>"
            f'<td class="num mono">{len(g.findings)}</td>'
            "</tr>"
        )

    # 缺陷明细行
    finding_rows_html: list[str] = []
    for idx, f in enumerate(findings, start=1):
        loc_parts = [
            f.location.designator,
            f"Pin {f.location.pin}" if f.location.pin else "",
            f.location.net,
        ]
        loc_txt = " · ".join(p for p in loc_parts if p) or f.location.file
        coord_txt = (
            f"({f.location.x:.1f}, {f.location.y:.1f})"
            if f.location.x is not None and f.location.y is not None
            else "—"
        )
        doc_tag = "pcb" if f.location.doc_type == "PCB" else ("sch" if f.location.doc_type == "SCH_PAGE" else "")
        finding_rows_html.append(
            f'<tr class="finding-row" data-gate="{_e(f.gate)}" data-sev="{_e(f.severity.value)}" '
            f'data-fid="F{idx}" data-doc="{doc_tag}">'
            f'<td class="mono fw-600">F{idx}</td>'
            f'<td class="mono">{_e(f.rule_id)}</td>'
            f"<td>{_severity_pill(f.severity)}</td>"
            f'<td><div class="fw-500">{_e(f.title)}</div><div class="sub">{_e(f.message)}</div>'
            + (f'<div class="suggest">建议：{_e(f.suggestion)}</div>' if f.suggestion else "")
            + "</td>"
            f'<td class="mono nowrap">{_e(loc_txt)}</td>'
            f'<td class="num mono nowrap">{_e(coord_txt)}</td>'
            f'<td class="nowrap">{"可自动补丁" if f.auto_fixable else "人工复核"}</td>'
            "</tr>"
        )

    findings_table_body = (
        "\n".join(finding_rows_html)
        if finding_rows_html
        else '<tr><td colspan="7" class="empty-cell">所有已执行的离线门禁均未检出缺陷（0 项问题）。</td></tr>'
    )

    # ECO 变更清单区块（可选）
    eco_section_html = ""
    if active_eco is not None:
        eco_rows: list[str] = []
        for c in active_eco.changes:
            eco_rows.append(
                "<tr>"
                f'<td class="mono fw-600">{_e(c.change_id)}</td>'
                f'<td class="mono">{_e(c.rule_id or c.category)}</td>'
                f"<td>{_severity_pill(c.severity)}</td>"
                f'<td class="mono">{_e(c.entity)}</td>'
                f'<td><div class="fw-500">{_e(c.summary)}</div><div class="sub">{_e(c.risk_reason)}</div></td>'
                f'<td class="mono">{_e(_fmt_kv(c.before))}</td>'
                f'<td class="mono">{_e(_fmt_kv(c.after))}</td>'
                "</tr>"
            )
        eco_body = (
            "\n".join(eco_rows)
            if eco_rows
            else '<tr><td colspan="7" class="empty-cell">新旧两版工程语义完全一致，无 ECO 差异项。</td></tr>'
        )
        eco_section_html = f"""
        <section class="panel">
          <div class="panel-head">
            <div>
              <h2>Gate L5 · ECO 增量改版语义变更清单</h2>
              <p class="sub">{_e(active_eco.old_project)} → {_e(active_eco.new_project)} · {_e(active_eco.summary)}</p>
            </div>
            <div>{_status_pill(active_eco.status)}</div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>编号</th>
                  <th>规则</th>
                  <th>风险级别</th>
                  <th>目标对象</th>
                  <th>语义变更与影响分析</th>
                  <th>变更前</th>
                  <th>变更后</th>
                </tr>
              </thead>
              <tbody>{eco_body}</tbody>
            </table>
          </div>
        </section>
        """

    # AutoFix 修复前后对比区块（可选）
    autofix_section_html = ""
    if autofix_summary:
        before_s = autofix_summary.get("before_summary", {})
        after_s = autofix_summary.get("after_summary", {})
        patch_res = autofix_summary.get("patch_result") or {}
        ops = patch_res.get("applied_ops") or []
        snap_name = Path(str(patch_res.get("snapshot_dir"))).name if patch_res.get("snapshot_dir") else "DRY-RUN"
        op_rows = "".join(
            f"<tr><td class=\"mono fw-600 nowrap\">{_e(op.get('op_id'))}</td>"
            f"<td>{_e(op.get('description'))}</td>"
            f"<td class=\"mono nowrap\">{_e(op.get('target_file'))}</td>"
            f"<td class=\"mono\">{_e(_fmt_kv(op.get('before_snapshot')))}</td>"
            f"<td class=\"mono\">{_e(_fmt_kv(op.get('after_snapshot')))}</td></tr>"
            for op in ops
        ) or '<tr><td colspan="5" class="empty-cell">本次运行未执行补丁修改。</td></tr>'

        autofix_section_html = f"""
        <section class="panel">
          <div class="panel-head">
            <div style="min-width:0;">
              <h2>防幻觉自动修复闭环记录（Snapshot → Patch → Re-Verify）</h2>
              <p class="sub">修复前问题数 {before_s.get('total_findings', 0)}（{_e(before_s.get('overall_status'))}） → 修复后问题数 {after_s.get('total_findings', 0)}（{_e(after_s.get('overall_status'))}） · 回滚快照：<span class="mono">{_e(snap_name)}</span></p>
            </div>
            <div style="flex-shrink:0;">{_status_pill(after_s.get('overall_status', 'CONDITIONAL'))}</div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>补丁 ID</th>
                  <th>无损补丁动作</th>
                  <th>目标文件</th>
                  <th>修改前</th>
                  <th>修改后</th>
                </tr>
              </thead>
              <tbody>{op_rows}</tbody>
            </table>
          </div>
        </section>
        """

    # 局限性与 SHA-256 证据表
    lim_items = "".join(f"<li>{_e(lim)}</li>" for lim in report.limitations) or "<li>当前已运行全部在线与离线校验项。</li>"
    hash_rows = "".join(
        f'<tr><td class="mono">{_e(rel)}</td><td class="mono hash-cell">{_e(digest)}</td></tr>'
        for rel, digest in sorted(report.file_hashes.items())
    )

    board_dim_str = (
        f"{stats['board_size_mil'][0]:.0f} × {stats['board_size_mil'][1]:.0f} mil"
        if stats.get("board_size_mil")
        else "未定义"
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>EDA-Guard 工程核验报告 · {_e(report.project_name)}</title>
  <style>
    :root {{
      --ground: #f7f8fa;
      --surface: #ffffff;
      --raised: #f2f4f7;
      --border: #e3e6ec;
      --rule: #eef0f4;
      --control: #cbd2dc;
      --text: #111827;
      --muted: #4b5563;
      --faint: #6b7280;
      --accent: #1456a0;
      --pcb-green: #1d7a52;
      --copper: #b3641a;
      --pass-bg: #e7f6ee; --pass-ink: #115738;
      --fail-bg: #fdecec; --fail-ink: #9b1c20;
      --warn-bg: #fef5e7; --warn-ink: #92400e;
      --cond-bg: #edf4fc; --cond-ink: #134785;
      --muted-bg: #f1f3f5; --muted-ink: #4b5563;
      --font-sans: "Segoe UI", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
      --font-mono: "JetBrains Mono", "Cascadia Mono", Consolas, ui-monospace, monospace;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0; padding: 0;
      background: var(--ground); color: var(--text);
      font-family: var(--font-sans); font-size: 14px; line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }}
    .topbar {{
      height: 48px; background: var(--surface);
      border-bottom: 1px solid var(--border);
      display: flex; align-items: center;
    }}
    .topbar-inner {{
      width: 100%; max-width: 1220px; margin: 0 auto; padding: 0 24px;
      display: flex; align-items: center; justify-content: space-between; gap: 16px;
    }}
    .brand {{
      display: flex; align-items: center; gap: 10px;
      font-weight: 600; font-size: 14px; color: var(--text);
    }}
    .brand-sep {{ color: var(--control); }}
    .brand-scope {{ color: var(--muted); font-weight: 400; font-family: var(--font-mono); font-size: 13px; }}
    .topbar-meta {{
      display: flex; align-items: center; gap: 12px; font-size: 12px; color: var(--faint);
    }}
    .container {{
      max-width: 1220px; margin: 0 auto; padding: 24px 24px 48px;
      display: flex; flex-direction: column; gap: 16px;
    }}
    .title-row {{
      display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    }}
    h1 {{
      margin: 0; font-size: 24px; font-weight: 600; line-height: 1.25; letter-spacing: -0.01em;
    }}
    h2 {{
      margin: 0; font-size: 16px; font-weight: 600; line-height: 1.35;
    }}
    .lead {{ margin: 6px 0 0; color: var(--muted); font-size: 14px; max-width: 820px; }}
    .verdict-box {{
      display: flex; flex-direction: column; align-items: flex-end; gap: 4px;
    }}
    .verdict-sub {{ font-size: 12px; color: var(--faint); }}
    .kpi-strip {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
      display: grid; grid-template-columns: repeat(5, 1fr);
    }}
    .kpi-cell {{
      padding: 14px 18px; border-right: 1px solid var(--rule);
      display: flex; flex-direction: column; gap: 4px;
    }}
    .kpi-cell:last-child {{ border-right: none; }}
    .kpi-label {{ font-size: 12px; color: var(--faint); }}
    .kpi-val {{
      font-size: 22px; font-weight: 600; line-height: 1.2;
      font-variant-numeric: tabular-nums;
    }}
    .kpi-val.small-mono {{ font-size: 14px; font-family: var(--font-mono); padding-top: 5px; }}
    .kpi-note {{ font-size: 12px; color: var(--faint); }}
    .main-grid {{
      display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 16px;
      align-items: stretch;
    }}
    .panel {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
      display: flex; flex-direction: column; overflow: hidden;
    }}
    .panel-head {{
      padding: 14px 18px; border-bottom: 1px solid var(--rule);
      display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    }}
    .sub {{ font-size: 12px; color: var(--faint); margin: 2px 0 0; }}
    .suggest {{ font-size: 12px; color: var(--accent); margin-top: 3px; }}
    .seg-group {{
      display: inline-flex; background: var(--raised); border: 1px solid var(--border);
      border-radius: 6px; padding: 2px; gap: 2px;
    }}
    .seg-btn {{
      border: none; background: transparent; color: var(--muted);
      font-size: 12px; font-weight: 500; padding: 5px 12px; border-radius: 4px; cursor: pointer;
    }}
    .seg-btn.active {{
      background: var(--surface); color: var(--accent);
      border: 1px solid var(--border); font-weight: 600;
    }}
    .cad-stage {{
      padding: 12px; background: #fafbfc; flex: 1; display: flex; flex-direction: column; justify-content: center;
    }}
    .cad-svg {{
      width: 100%; height: auto; display: block;
      border: 1px solid var(--rule); border-radius: 4px; background: #fafbfc;
    }}
    .cad-legend {{
      padding: 10px 18px; border-top: 1px solid var(--rule);
      display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
      font-size: 12px; color: var(--muted);
    }}
    .swatch {{
      display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; vertical-align: -1px;
    }}
    .hidden {{ display: none !important; }}
    .table-wrap {{ width: 100%; overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th {{
      text-align: left; font-size: 12px; font-weight: 500; color: var(--faint);
      padding: 10px 14px; border-bottom: 1px solid var(--border); white-space: nowrap;
    }}
    td {{
      padding: 10px 14px; border-bottom: 1px solid var(--rule); vertical-align: top;
    }}
    tbody tr:last-child td {{ border-bottom: none; }}
    .finding-row {{ cursor: pointer; }}
    .finding-row:hover {{ background: #f8fafc; }}
    .finding-row.selected {{ background: #edf4fc; }}
    .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    .mono {{ font-family: var(--font-mono); font-size: 12px; }}
    .nowrap {{ white-space: nowrap; }}
    .fw-500 {{ font-weight: 500; }}
    .fw-600 {{ font-weight: 600; }}
    .empty-cell {{ text-align: center; color: var(--faint); padding: 24px 14px; }}
    .pill {{
      display: inline-block; padding: 2px 8px; border-radius: 4px;
      font-size: 11px; font-weight: 600; font-family: var(--font-mono); white-space: nowrap;
    }}
    .pill-pass {{ background: var(--pass-bg); color: var(--pass-ink); }}
    .pill-fail {{ background: var(--fail-bg); color: var(--fail-ink); }}
    .pill-warn {{ background: var(--warn-bg); color: var(--warn-ink); }}
    .pill-cond {{ background: var(--cond-bg); color: var(--cond-ink); }}
    .pill-muted {{ background: var(--muted-bg); color: var(--muted-ink); }}
    .filter-bar {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
    select, .btn {{
      height: 30px; padding: 0 10px; font-size: 12px; border-radius: 6px;
      border: 1px solid var(--control); background: var(--surface); color: var(--text); cursor: pointer;
    }}
    .btn:hover {{ background: var(--raised); }}
    .notice-box {{
      background: #fffbeb; border: 1px solid #fde68a; border-radius: 8px;
      padding: 12px 16px; color: #92400e; font-size: 13px;
    }}
    .notice-box strong {{ display: block; margin-bottom: 4px; }}
    .notice-box ul {{ margin: 4px 0 0; padding-left: 18px; }}
    .two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
    .hash-cell {{ word-break: break-all; color: var(--muted); }}
    .fault-marker.pulse circle:first-child {{
      stroke-width: 3.2; fill-opacity: 0.3;
    }}
    footer {{
      border-top: 1px solid var(--border); padding-top: 14px; margin-top: 8px;
      display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
      font-size: 12px; color: var(--faint);
    }}
    @media (max-width: 960px) {{
      .main-grid, .two-col {{ grid-template-columns: 1fr; }}
      .kpi-strip {{ grid-template-columns: repeat(2, 1fr); }}
      .kpi-cell {{ border-bottom: 1px solid var(--rule); }}
    }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="2" y="2" width="20" height="20" rx="4" fill="#1456a0"/>
          <circle cx="8.5" cy="8.5" r="2.6" fill="none" stroke="#ffffff" stroke-width="1.8"/>
          <circle cx="15.5" cy="15.5" r="2.6" fill="none" stroke="#ffffff" stroke-width="1.8"/>
          <path d="M10.8 10.8 L13.2 13.2 M15.5 7 L15.5 10 M8.5 14 L8.5 17" stroke="#ffffff" stroke-width="1.6" stroke-linecap="round"/>
        </svg>
        <span>EDA-Guard</span>
        <span class="brand-sep">/</span>
        <span class="brand-scope">{_e(report.project_name)}</span>
      </div>
      <div class="topbar-meta">
        <span>{_e(report.tool_version)}</span>
        <span>·</span>
        <span class="mono">{_e(report.timestamp_utc)}</span>
        <button type="button" class="btn" id="copy-hash-btn" data-hash="{_e(report.bundle_sha256)}">复制证据 SHA-256</button>
      </div>
    </div>
  </header>

  <main class="container">
    <div class="title-row">
      <div>
        <h1>{_e(report.project_name)} · 工程防幻觉核验报告</h1>
        <p class="lead">{_e(report.summary)}</p>
      </div>
      <div class="verdict-box">
        <div>{_status_pill(report.overall_status)}</div>
        <div class="verdict-sub">{_e(_verdict_label(report.release_verdict))}</div>
      </div>
    </div>

    <section class="kpi-strip" aria-label="核心核验指标">
      <div class="kpi-cell">
        <span class="kpi-label">门禁通过数</span>
        <span class="kpi-val">{passed_gates} / {total_gates}</span>
        <span class="kpi-note">L1–L4 离线 · L5 ECO · L6 客户端</span>
      </div>
      <div class="kpi-cell">
        <span class="kpi-label">阻断 / 高危问题</span>
        <span class="kpi-val" style="color: {'var(--fail-ink)' if (blocker_n + high_n) > 0 else 'var(--pass-ink)'};">{blocker_n} / {high_n}</span>
        <span class="kpi-note">总检出 {len(findings)} 项规则记录</span>
      </div>
      <div class="kpi-cell">
        <span class="kpi-label">器件与网络规模</span>
        <span class="kpi-val">{stats.get('sch_components', 0)} · {stats.get('sch_nets', 0)}</span>
        <span class="kpi-note">PCB {stats.get('pcb_components', 0)} 器件 · {stats.get('pcb_tracks', 0)} 走线</span>
      </div>
      <div class="kpi-cell">
        <span class="kpi-label">板框几何尺寸</span>
        <span class="kpi-val small-mono">{_e(board_dim_str)}</span>
        <span class="kpi-note">来源格式：{_e(stats.get('source_kind', 'eprj3_dir'))}</span>
      </div>
      <div class="kpi-cell">
        <span class="kpi-label">证据包 SHA-256</span>
        <span class="kpi-val small-mono">{_e(report.bundle_sha256[:14])}…</span>
        <span class="kpi-note">共锁定 {len(report.file_hashes)} 个工程文件</span>
      </div>
    </section>

    <section class="main-grid">
      <div class="panel">
        <div class="panel-head">
          <div>
            <h2>真实坐标工程图纸与故障靶心定位</h2>
            <p class="sub">依据 .eprj3 容器真实几何坐标渲染 · 点击下方缺陷行可定位对应红圈</p>
          </div>
          <div class="seg-group" role="tablist" aria-label="图纸视图切换">
            <button type="button" class="seg-btn {'active' if default_view == 'pcb' else ''}" data-view="pcb">PCB 布局 ({pcb_fault_n})</button>
            <button type="button" class="seg-btn {'active' if default_view == 'sch' else ''}" data-view="sch">原理图拓扑 ({sch_fault_n})</button>
          </div>
        </div>
        <div class="cad-stage">
          <div id="view-pcb" class="{'hidden' if default_view != 'pcb' else ''}">{pcb_svg}</div>
          <div id="view-sch" class="{'hidden' if default_view != 'sch' else ''}">{sch_svg}</div>
        </div>
        <div class="cad-legend">
          <span><i class="swatch" style="background:#1d7a52;"></i>板框 / 信号导线</span>
          <span><i class="swatch" style="background:#b3641a;"></i>电源铜线 / 电源轨</span>
          <span><i class="swatch" style="background:#1456a0;"></i>信号走线 / 符号框</span>
          <span><i class="swatch" style="background:#c4242a;"></i>故障定位靶心 (F#)</span>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <div>
            <h2>L1–L6 门禁裁决矩阵</h2>
            <p class="sub">区分 PASS / FAIL / CONDITIONAL / NOT_RUN，未运行项不冒充通过</p>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>门禁</th>
                <th>核验项与结论</th>
                <th>状态</th>
                <th class="num">发现</th>
              </tr>
            </thead>
            <tbody>
              {''.join(gate_rows_html)}
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <div>
          <h2>规则缺陷与证据明细</h2>
          <p class="sub">每条记录均附带精确的文件路径、记录 ID、坐标证据与修复动作</p>
        </div>
        <div class="filter-bar">
          <select id="filter-gate" aria-label="按门禁筛选">
            <option value="ALL">全部门禁</option>
            <option value="L1">L1 结构</option>
            <option value="L2">L2 原理图 ERC</option>
            <option value="L3">L3 跨文档对账</option>
            <option value="L4">L4 PCB 几何</option>
            <option value="L5">L5 ECO</option>
            <option value="L6">L6 客户端</option>
          </select>
          <select id="filter-sev" aria-label="按严重级别筛选">
            <option value="ALL">全部级别</option>
            <option value="BLOCKER">BLOCKER</option>
            <option value="HIGH">HIGH</option>
            <option value="MEDIUM">MEDIUM</option>
            <option value="LOW">LOW</option>
          </select>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>标号</th>
              <th>规则 ID</th>
              <th>级别</th>
              <th>问题描述与修复建议</th>
              <th>对象 / 网络</th>
              <th class="num">坐标</th>
              <th>处理方式</th>
            </tr>
          </thead>
          <tbody id="findings-tbody">
            {findings_table_body}
          </tbody>
        </table>
      </div>
    </section>

    {eco_section_html}
    {autofix_section_html}

    <div class="notice-box">
      <strong>诚实能力边界与未验证范围声明（Offline Verification Boundary）</strong>
      <ul>{lim_items}</ul>
    </div>

    <section class="panel">
      <div class="panel-head">
        <div>
          <h2>SHA-256 工程文件完整性证据清单</h2>
          <p class="sub">Bundle SHA-256: <span class="mono">{_e(report.bundle_sha256)}</span></p>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>工程相对路径</th>
              <th>SHA-256 摘要</th>
            </tr>
          </thead>
          <tbody>{hash_rows}</tbody>
        </table>
      </div>
    </section>

    <footer>
      <span>EDA-Guard 硬件工程防幻觉核验与增量改版 Agent · #嘉立创EDA AI生态热身赛</span>
      <span class="mono">{_e(report.project_path)}</span>
    </footer>
  </main>

  <script>
    (function() {{
      const buttons = document.querySelectorAll('.seg-btn[data-view]');
      const viewPcb = document.getElementById('view-pcb');
      const viewSch = document.getElementById('view-sch');

      function switchView(v) {{
        buttons.forEach(b => b.classList.toggle('active', b.dataset.view === v));
        if (viewPcb) viewPcb.classList.toggle('hidden', v !== 'pcb');
        if (viewSch) viewSch.classList.toggle('hidden', v !== 'sch');
      }}
      buttons.forEach(btn => btn.addEventListener('click', () => switchView(btn.dataset.view)));

      const gateSel = document.getElementById('filter-gate');
      const sevSel = document.getElementById('filter-sev');
      const rows = Array.from(document.querySelectorAll('.finding-row'));

      function applyFilter() {{
        const g = gateSel ? gateSel.value : 'ALL';
        const s = sevSel ? sevSel.value : 'ALL';
        rows.forEach(r => {{
          const okG = g === 'ALL' || r.dataset.gate === g;
          const okS = s === 'ALL' || r.dataset.sev === s;
          r.classList.toggle('hidden', !(okG && okS));
        }});
      }}
      if (gateSel) gateSel.addEventListener('change', applyFilter);
      if (sevSel) sevSel.addEventListener('change', applyFilter);

      rows.forEach(row => {{
        row.addEventListener('click', () => {{
          rows.forEach(r => r.classList.remove('selected'));
          row.classList.add('selected');
          if (row.dataset.doc) switchView(row.dataset.doc);
          document.querySelectorAll('.fault-marker').forEach(m => {{
            m.classList.toggle('pulse', m.dataset.finding === row.dataset.fid);
          }});
        }});
      }});

      const copyBtn = document.getElementById('copy-hash-btn');
      if (copyBtn) {{
        copyBtn.addEventListener('click', () => {{
          const hash = copyBtn.dataset.hash || '';
          if (navigator.clipboard) {{
            navigator.clipboard.writeText(hash).then(() => {{
              copyBtn.textContent = '已复制 SHA-256';
              setTimeout(() => copyBtn.textContent = '复制证据 SHA-256', 1800);
            }});
          }}
        }});
      }}
    }})();
  </script>
</body>
</html>
"""


def write_html_report(
    output_path: str | Path,
    report: VerificationReport,
    model: ProjectModel,
    *,
    eco_report: EcoReport | None = None,
    autofix_summary: dict[str, Any] | None = None,
) -> Path:
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    html_text = generate_html_report(report, model, eco_report=eco_report, autofix_summary=autofix_summary)
    dest.write_text(html_text, encoding="utf-8")
    return dest
