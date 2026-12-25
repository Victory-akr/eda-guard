"""EDA-Guard 命令行主入口（inspect / verify / eco-diff / autofix / gateway-status / rules / mcp）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from eda_guard import __version__
from eda_guard.agent.workflow import run_autofix_workflow
from eda_guard.eco.diff_engine import compare_projects
from eda_guard.eprj3.model import build_project_model
from eda_guard.eprj3.parser import load_project
from eda_guard.gateway.bridge import GatewayClient
from eda_guard.gates import RULE_CATALOG, run_all_gates
from eda_guard.llm import LLMConfig
from eda_guard.mcp_server import serve_stdio
from eda_guard.report.html_report import write_html_report
from eda_guard.schemas import GateStatus


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_inspect(args: argparse.Namespace) -> int:
    project = load_project(args.project)
    model = build_project_model(project)
    payload = {
        "project_name": project.name,
        "source_kind": project.source_kind,
        "manifest": project.manifest_rel_path,
        "schematics": [c.rel_path for c in project.schematics],
        "pcbs": [c.rel_path for c in project.pcbs],
        "sch_components": sorted(model.sch_components.keys()),
        "pcb_components": sorted(model.pcb_components.keys()),
        "sch_nets": sorted(model.sch_netlist.keys()),
        "pcb_nets": sorted(model.pcb_netlist.keys()),
        "board_outline_mil": (
            [model.board_outline.width_mil, model.board_outline.height_mil] if model.board_outline else None
        ),
        "file_count": len(project.file_hashes),
        "file_hashes": project.file_hashes,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"工程: {project.name} ({project.source_kind})")
        print(f"容器: {len(project.schematics)} 原理图, {len(project.pcbs)} PCB, 共 {len(project.file_hashes)} 文件")
        print(f"器件: SCH={len(model.sch_components)} ({', '.join(payload['sch_components'])})")
        print(f"      PCB={len(model.pcb_components)} ({', '.join(payload['pcb_components'])})")
        print(f"网络: SCH={len(model.sch_netlist)} | PCB={len(model.pcb_netlist)}")
        if model.board_outline:
            print(f"板框: {model.board_outline.width_mil:.1f} x {model.board_outline.height_mil:.1f} mil")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    project = load_project(args.project)
    baseline = load_project(args.baseline) if args.baseline else None
    report, model = run_all_gates(project, baseline_project=baseline)

    if args.json_out:
        out_j = Path(args.json_out)
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    if args.html_out:
        write_html_report(args.html_out, report, model)

    if args.json:
        _print_json(report.to_dict())
    else:
        print(f"=== EDA-Guard 核验裁决: {report.project_name} ===")
        print(f"总体状态 : {report.overall_status.value} ({report.release_verdict})")
        print(f"裁决结论 : {report.summary}")
        print(f"证据哈希 : {report.bundle_sha256}")
        print("-" * 64)
        for g in report.gates:
            print(f"  [{g.gate_id}] {g.status.value:11s} | 发现={len(g.findings):2d} | {g.name}")
            for f in g.findings:
                print(f"       -> ({f.severity.value}) {f.rule_id}: {f.title}")
        if args.html_out:
            print(f"HTML 报告: {Path(args.html_out).resolve()}")

    return 2 if report.overall_status in (GateStatus.FAIL, GateStatus.BLOCKED) else 0


def _cmd_eco_diff(args: argparse.Namespace) -> int:
    old_proj = load_project(args.old_project)
    new_proj = load_project(args.new_project)
    old_model = build_project_model(old_proj)
    new_model = build_project_model(new_proj)
    eco = compare_projects(old_model, new_model)

    if args.html_out:
        report, _ = run_all_gates(new_proj, baseline_project=old_proj, model=new_model)
        write_html_report(args.html_out, report, new_model, eco_report=eco)

    if args.json_out:
        out_j = Path(args.json_out)
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps(eco.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        _print_json(eco.to_dict())
    else:
        print(f"=== EDA-Guard ECO 语义变更审查: {eco.old_project} -> {eco.new_project} ===")
        print(f"ECO 裁决 : {eco.status.value}")
        print(f"审查摘要 : {eco.summary}")
        for c in eco.changes:
            print(f"  [{c.change_id}] ({c.severity.value:7s}) {c.rule_id or c.category}: {c.summary}")
        if args.html_out:
            print(f"HTML 报告: {Path(args.html_out).resolve()}")

    return 2 if eco.status in (GateStatus.FAIL, GateStatus.BLOCKED) else 0


def _cmd_autofix(args: argparse.Namespace) -> int:
    cfg = LLMConfig.from_env(provider=args.provider, model=args.model)
    res = run_autofix_workflow(args.project, dry_run=args.dry_run, llm_config=cfg)

    if args.json_out:
        out_j = Path(args.json_out)
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps(res.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    if args.html_out:
        reloaded = load_project(args.project)
        write_html_report(
            args.html_out,
            res.after_report,
            build_project_model(reloaded),
            autofix_summary=res.to_dict(),
        )

    if args.json:
        _print_json(res.to_dict())
    else:
        print(f"=== EDA-Guard 防幻觉自动修复闭环: {res.after_report.project_name} ===")
        print(
            f"修复前后 : {res.before_report.overall_status.value} ({len(res.before_report.all_findings)} 项问题)"
            f" -> {res.after_report.overall_status.value} ({len(res.after_report.all_findings)} 项问题)"
        )
        print(f"诊断引擎 : {res.diagnosis.provider} / {res.diagnosis.model} (live_call={res.diagnosis.live_call})")
        if res.patch_result:
            print(f"回滚快照 : {res.patch_result.snapshot_dir or 'DRY-RUN'}")
            for op in res.patch_result.applied_ops:
                print(f"  [{op.op_id}] {'OK' if op.applied else 'SKIP'} | {op.description}")
        print(f"证据包 SHA-256: {res.evidence_bundle_sha256}")
        if args.html_out:
            print(f"HTML 报告: {Path(args.html_out).resolve()}")

    return 2 if res.after_report.overall_status in (GateStatus.FAIL, GateStatus.BLOCKED) else 0


def _cmd_gateway_status(args: argparse.Namespace) -> int:
    probe = GatewayClient().probe_local_environment()
    if args.json:
        _print_json(probe.to_dict())
    else:
        print("=== 嘉立创 EDA 客户端 CLI / Run API Gateway 状态 ===")
        print(f"CLI 路径   : {probe.cli_binary or '未安装'}")
        print(f"CLI 版本   : {probe.cli_version or '—'}")
        print(f"Gateway    : {probe.gateway_url or '未检测到 (端口 49800–49809)'}")
        print(f"可达状态   : {probe.gateway_reachable}")
        for note in probe.notes:
            print(f"  说明: {note}")
    return 0


def _cmd_rules(args: argparse.Namespace) -> int:
    rules = [r for r in RULE_CATALOG if not args.gate or r["gate"] == args.gate.upper()]
    if args.json:
        _print_json(rules)
    else:
        for r in rules:
            print(f"[{r['gate']}] {r['rule_id']:22s} ({r['severity']:7s}) {r['description']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eda-guard",
        description="EDA-Guard：嘉立创 EDA 专业版 (.eprj3/.epro2) 硬件工程防幻觉核验与增量改版 Agent",
    )
    parser.add_argument("--version", action="version", version=f"eda-guard {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="无损解析工程结构、网表与文件 SHA-256")
    p_ins.add_argument("project", help=".eprj3 目录、*.eprj3 文件或 .epro2 归档路径")
    p_ins.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_ins.set_defaults(func=_cmd_inspect)

    p_ver = sub.add_parser("verify", help="执行 L1–L6 防幻觉核验并生成证据包 / HTML 报告")
    p_ver.add_argument("project", help="待核验工程路径")
    p_ver.add_argument("--baseline", help="可选：旧版基线工程路径，激活 L5 ECO 拦截")
    p_ver.add_argument("--html-out", help="输出工程图纸风离线 HTML 报告路径")
    p_ver.add_argument("--json-out", help="输出机器可读 JSON 证据包路径")
    p_ver.add_argument("--json", action="store_true", help="标准输出打印 JSON")
    p_ver.set_defaults(func=_cmd_verify)

    p_eco = sub.add_parser("eco-diff", help="比对新旧两版 .eprj3 的语义 ECO 变更与高危风险")
    p_eco.add_argument("old_project", help="旧版基线 .eprj3 路径")
    p_eco.add_argument("new_project", help="新版改版 .eprj3 路径")
    p_eco.add_argument("--html-out", help="输出含 ECO 变更表的离线 HTML 报告路径")
    p_eco.add_argument("--json-out", help="输出 JSON 路径")
    p_eco.add_argument("--json", action="store_true", help="标准输出打印 JSON")
    p_eco.set_defaults(func=_cmd_eco_diff)

    p_fix = sub.add_parser("autofix", help="运行 7 阶段防幻觉自动修复闭环（含快照回滚与重载复验）")
    p_fix.add_argument("project", help="目录型 .eprj3 工程路径")
    p_fix.add_argument("--dry-run", action="store_true", help="仅预览补丁计划，不修改磁盘文件")
    p_fix.add_argument("--provider", default="deepseek", help="诊断模型厂商（默认 deepseek，无 Key 自动回退 deterministic）")
    p_fix.add_argument("--model", default=None, help="可选模型名（如 deepseek-chat / deepseek-reasoner）")
    p_fix.add_argument("--html-out", help="输出修复后含对比审计轨迹的 HTML 报告路径")
    p_fix.add_argument("--json-out", help="输出完整修复前后证据包 JSON 路径")
    p_fix.add_argument("--json", action="store_true", help="标准输出打印 JSON")
    p_fix.set_defaults(func=_cmd_autofix)

    p_gw = sub.add_parser("gateway-status", help="探测本机嘉立创 EDA CLI 与官方 Run API Gateway")
    p_gw.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_gw.set_defaults(func=_cmd_gateway_status)

    p_rules = sub.add_parser("rules", help="列出全部 L1–L6 防幻觉与 ECO 规则")
    p_rules.add_argument("--gate", help="按门禁过滤（L1-L6）")
    p_rules.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_rules.set_defaults(func=_cmd_rules)

    p_mcp = sub.add_parser("mcp", help="启动标准 stdio JSON-RPC 2.0 MCP Server")
    p_mcp.set_defaults(func=lambda _a: (serve_stdio(), 0)[1])

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Windows 控制台兼容 UTF-8 输出
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
