"""EDA-Guard 标准 stdio JSON-RPC 2.0 MCP Server。

暴露 7 个面向硬件工程防幻觉核验与增量改版的标准化工具：
- eda_guard_inspect
- eda_guard_verify
- eda_guard_eco_diff
- eda_guard_autofix
- eda_guard_gateway_status
- eda_guard_export_report
- eda_guard_list_rules
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from eda_guard import __version__
from eda_guard.agent.workflow import run_autofix_workflow
from eda_guard.eco.diff_engine import compare_projects
from eda_guard.eprj3.model import build_project_model
from eda_guard.eprj3.parser import load_project
from eda_guard.gateway.bridge import GatewayClient, OFFICIAL_GATEWAY_PORTS, OFFICIAL_TOOL_FAMILIES
from eda_guard.gates import RULE_CATALOG, run_all_gates
from eda_guard.llm import LLMConfig
from eda_guard.report.html_report import write_html_report


MCP_PROTOCOL_VERSION = "2024-11-05"

TOOLS_DEFINITION: list[dict[str, Any]] = [
    {
        "name": "eda_guard_inspect",
        "description": "无损解析 .eprj3 目录工程或 .epro2 ZIP 归档，输出器件清单、原理图推导网表、PCB 板框与 SHA-256 文件摘要。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": ".eprj3 目录、*.eprj3 文件或 .epro2 路径"}
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "eda_guard_verify",
        "description": "运行 L1–L6 防幻觉核验门禁（可选 baseline_path 激活 L5 ECO），输出诚实裁决（区分 PASS/FAIL/CONDITIONAL/NOT_RUN）与 SHA-256 证据包。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "待核验工程路径"},
                "baseline_path": {"type": "string", "description": "可选：旧版基线工程路径，用于激活 L5 语义 ECO 核验"},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "eda_guard_eco_diff",
        "description": "按稳定语义身份（Designator / Net / Footprint / Pad-Net）比对 old/new 两版 .eprj3，拦截电源断网、去耦删除与关键引脚漂移。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_path": {"type": "string", "description": "旧版基线 .eprj3 路径"},
                "new_path": {"type": "string", "description": "新版改版 .eprj3 路径"},
            },
            "required": ["old_path", "new_path"],
        },
    },
    {
        "name": "eda_guard_autofix",
        "description": "执行 7 阶段防幻觉自动修复闭环（Inspect → Verify → Diagnose → Patch Plan → Snapshot & Apply → Re-Verify → Evidence Bundle）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "目标目录型 .eprj3 工程路径"},
                "dry_run": {"type": "boolean", "description": "为 true 时仅预览补丁不落盘", "default": False},
                "provider": {
                    "type": "string",
                    "description": "诊断模型厂商（deepseek / deepseek-reasoner / openai / qwen / glm / ollama / deterministic）",
                    "default": "deepseek",
                },
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "eda_guard_gateway_status",
        "description": "探测本机嘉立创 EDA 专业版 CLI（lceda-pro / easyeda-pro）与官方 Run API Gateway（端口 49800–49809）可用状态。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "eda_guard_export_report",
        "description": "导出离线可交互的精密工程图纸风 HTML 审计报告（内嵌真实坐标 PCB/原理图 SVG 故障定位图与 SHA-256 清单）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "目标 .eprj3 / .epro2 工程路径"},
                "output_html": {"type": "string", "description": "输出 HTML 文件路径"},
                "baseline_path": {"type": "string", "description": "可选：旧版基线工程路径"},
            },
            "required": ["project_path", "output_html"],
        },
    },
    {
        "name": "eda_guard_list_rules",
        "description": "列出 EDA-Guard 全部 L1–L6 防幻觉核验与 ECO 阻断规则目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "gate": {"type": "string", "description": "可选门禁过滤（L1/L2/L3/L4/L5/L6）"}
            },
        },
    },
]


def execute_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行指定 MCP 工具并返回结构化 Python 字典。"""
    args = arguments or {}

    if name == "eda_guard_inspect":
        project = load_project(args["project_path"])
        model = build_project_model(project)
        return {
            "project_name": project.name,
            "source_kind": project.source_kind,
            "manifest_path": project.manifest_rel_path,
            "schematics": [c.rel_path for c in project.schematics],
            "pcbs": [c.rel_path for c in project.pcbs],
            "sch_components": {
                des: {
                    "value": c.value,
                    "footprint": c.footprint,
                    "pins": {p.pin_number: p.net for p in c.pins},
                }
                for des, c in sorted(model.sch_components.items())
            },
            "pcb_components": {
                des: {
                    "value": c.value,
                    "footprint": c.footprint_name,
                    "xy_mil": [c.x, c.y],
                    "pads": {p.pad_num: p.net for p in c.pads},
                }
                for des, c in sorted(model.pcb_components.items())
            },
            "sch_netlist": {k: sorted(list(v)) for k, v in sorted(model.sch_netlist.items())},
            "pcb_netlist": {k: sorted(list(v)) for k, v in sorted(model.pcb_netlist.items())},
            "board_outline_mil": (
                {
                    "width": model.board_outline.width_mil,
                    "height": model.board_outline.height_mil,
                    "bbox": list(model.board_outline.bbox),
                }
                if model.board_outline
                else None
            ),
            "file_hashes": project.file_hashes,
        }

    if name == "eda_guard_verify":
        project = load_project(args["project_path"])
        baseline = load_project(args["baseline_path"]) if args.get("baseline_path") else None
        report, _ = run_all_gates(project, baseline_project=baseline)
        return report.to_dict()

    if name == "eda_guard_eco_diff":
        old_proj = load_project(args["old_path"])
        new_proj = load_project(args["new_path"])
        eco = compare_projects(build_project_model(old_proj), build_project_model(new_proj))
        return eco.to_dict()

    if name == "eda_guard_autofix":
        cfg = LLMConfig.from_env(provider=args.get("provider", "deepseek"))
        res = run_autofix_workflow(
            args["project_path"],
            dry_run=bool(args.get("dry_run", False)),
            llm_config=cfg,
        )
        return res.to_dict()

    if name == "eda_guard_gateway_status":
        probe = GatewayClient().probe_local_environment()
        return {
            "probe": probe.to_dict(),
            "official_port_range": [OFFICIAL_GATEWAY_PORTS[0], OFFICIAL_GATEWAY_PORTS[-1]],
            "supported_tool_families": list(OFFICIAL_TOOL_FAMILIES),
        }

    if name == "eda_guard_export_report":
        project = load_project(args["project_path"])
        baseline = load_project(args["baseline_path"]) if args.get("baseline_path") else None
        report, model = run_all_gates(project, baseline_project=baseline)
        out_path = write_html_report(args["output_html"], report, model)
        return {
            "output_html": str(out_path.resolve()),
            "overall_status": report.overall_status.value,
            "release_verdict": report.release_verdict,
            "bundle_sha256": report.bundle_sha256,
        }

    if name == "eda_guard_list_rules":
        gate_filter = str(args.get("gate", "")).upper().strip()
        rules = [r for r in RULE_CATALOG if not gate_filter or r["gate"] == gate_filter]
        return {"count": len(rules), "rules": rules}

    raise KeyError(f"未知的 MCP 工具: {name}")


def handle_jsonrpc_request(request: dict[str, Any]) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 MCP 请求；通知消息（无 id）返回 None。"""
    req_id = request.get("id")
    method = str(request.get("method", ""))
    params = request.get("params") or {}

    # JSON-RPC 通知无需响应
    if method.startswith("notifications/"):
        return None

    try:
        if method == "initialize":
            result = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "eda-guard", "version": __version__},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS_DEFINITION}
        elif method == "tools/call":
            tool_name = str(params.get("name", ""))
            tool_args = params.get("arguments") or {}
            payload = execute_tool(tool_name, tool_args)
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2),
                    }
                ],
                "structuredContent": payload,
                "isError": False,
            }
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }

        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except Exception as exc:
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"工具执行失败: {exc}"}],
                    "isError": True,
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32000, "message": str(exc)},
        }


def serve_stdio() -> None:
    """启动标准 stdio JSON-RPC 2.0 监听循环（支持按行 JSON 输入）。"""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_jsonrpc_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main() -> None:
    serve_stdio()


if __name__ == "__main__":
    main()
