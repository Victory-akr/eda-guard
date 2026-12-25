"""MCP JSON-RPC 2.0 协议测试、Gateway L6 防幻觉护栏测试与多模型适配器测试。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from eda_guard.eprj3.parser import load_project
from eda_guard.gateway.bridge import GatewayClient, evaluate_gateway_gate
from eda_guard.gates import run_all_gates
from eda_guard.llm import LLMAdapter, LLMConfig
from eda_guard.mcp_server import handle_jsonrpc_request
from eda_guard.schemas import GateStatus


CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_mcp_initialize_list_and_call_tools(tmp_path: Path) -> None:
    init = handle_jsonrpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "eda-guard"

    # 通知消息不产生响应
    assert handle_jsonrpc_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    listed = handle_jsonrpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert listed is not None
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert tool_names == {
        "eda_guard_inspect",
        "eda_guard_verify",
        "eda_guard_eco_diff",
        "eda_guard_autofix",
        "eda_guard_gateway_status",
        "eda_guard_export_report",
        "eda_guard_list_rules",
    }

    # 调用 inspect 与 verify
    r_ins = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "eda_guard_inspect", "arguments": {"project_path": str(CASES_DIR / "case1_555_typec_breather")}},
        }
    )
    assert r_ins is not None and r_ins["result"]["isError"] is False
    assert r_ins["result"]["structuredContent"]["project_name"] == "case1_555_typec_breather"

    # 调用 export_report
    out_html = tmp_path / "mcp_report.html"
    r_exp = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "eda_guard_export_report",
                "arguments": {
                    "project_path": str(CASES_DIR / "case1_555_typec_breather"),
                    "output_html": str(out_html),
                },
            },
        }
    )
    assert r_exp is not None and r_exp["result"]["isError"] is False
    assert out_html.is_file()

    # 调用 autofix（副本上）
    c3_copy = tmp_path / "c3"
    shutil.copytree(CASES_DIR / "case3_stm32_fault_injection", c3_copy)
    r_fix = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "eda_guard_autofix",
                "arguments": {"project_path": str(c3_copy), "provider": "deterministic"},
            },
        }
    )
    assert r_fix is not None and r_fix["result"]["isError"] is False
    assert r_fix["result"]["structuredContent"]["after_summary"]["total_findings"] == 0

    # 未知工具应返回 isError=True 而非崩溃
    r_bad = handle_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "nonexistent_tool", "arguments": {}},
        }
    )
    assert r_bad is not None and r_bad["result"]["isError"] is True


def test_gateway_pseudo_success_and_write_guardrails() -> None:
    """验证官方 Gateway 三大防幻觉护栏：伪成功拦截、写前读状态确认、超时后禁止盲重试写操作。"""
    calls: list[tuple[str, str]] = []

    def mock_transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
        tool = payload["params"]["name"]
        action = payload["params"]["arguments"]["action"]
        calls.append((tool, action))
        if tool == "eda_check" and action == "run_drc_pseudo":
            # 典型伪成功：ok=True 但核心字段 summary 为空
            return {"result": {"ok": True, "data": {"summary": {}}}}
        if tool == "eda_context":
            return {"result": {"ok": True, "data": {"runtime": {"edaVersion": "4.2.1", "platform": "desktop"}}}}
        if tool == "eda_pcb" and action == "place_component":
            raise TimeoutError("simulated timeout during write")
        if tool == "eda_check" and action == "run_drc":
            return {"result": {"ok": True, "data": {"summary": {"error_count": 0, "warning_count": 0}}}}
        return {"result": {"ok": True, "data": {"done": True}}}

    gw = GatewayClient(base_url="http://127.0.0.1:49800/mcp", token="test-token", transport=mock_transport)

    # 护栏 1：未先确认 eda_context 时拒绝写操作
    r_unverified = gw.call_tool("eda_pcb", "place_component", {"id": "R1"})
    assert r_unverified.status == GateStatus.BLOCKED
    assert r_unverified.error_code == "CONTEXT_NOT_VERIFIED"

    # 护栏 2：拦截 ok:true 但核心字段为空的伪成功
    r_pseudo = gw.call_tool("eda_check", "run_drc_pseudo", required_fields=("summary",))
    assert r_pseudo.status == GateStatus.FAIL
    assert r_pseudo.pseudo_success_detected is True
    assert r_pseudo.error_code == "PSEUDO_SUCCESS_EMPTY_PAYLOAD"

    # 正常读取 eda_context 后允许写操作；若写操作超时则立即触发写锁
    r_ctx = gw.call_tool("eda_context", "get_runtime")
    assert r_ctx.ok is True and gw.context_verified is True

    r_timeout = gw.call_tool("eda_pcb", "place_component", {"id": "R1"})
    assert r_timeout.timed_out is True
    assert gw.write_locked_after_timeout is True

    # 护栏 3：写锁激活期间盲目重试写操作必须被直接阻断，不再发出网络请求
    prev_call_count = len(calls)
    r_retry = gw.call_tool("eda_pcb", "move_component", {"id": "R1"})
    assert r_retry.status == GateStatus.BLOCKED
    assert r_retry.error_code == "WRITE_LOCKED_AFTER_TIMEOUT"
    assert len(calls) == prev_call_count

    # 经由状态对账后才允许解锁写锁
    r_reconcile = gw.reset_timeout_lock_after_reconcile()
    assert r_reconcile.ok is True
    assert gw.write_locked_after_timeout is False


def test_gateway_mock_online_l6_pass_upgrades_verdict() -> None:
    """当模拟官方 Gateway 在线且实时 DRC=0 时，L6=PASS 且总体裁决升级为 VERIFIED_WITH_CLIENT。"""

    def ok_transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
        tool = payload["params"]["name"]
        if tool == "eda_context":
            return {"result": {"ok": True, "data": {"runtime": {"edaVersion": "4.2.1"}}}}
        return {"result": {"ok": True, "data": {"summary": {"error_count": 0}}}}

    gw = GatewayClient(base_url="http://127.0.0.1:49800/mcp", token="tok", transport=ok_transport)
    # 模拟探测端点在线
    gw._ping_url = lambda _u: True  # type: ignore[method-assign]
    g6 = evaluate_gateway_gate(gw)
    assert g6.status == GateStatus.PASS

    report, _ = run_all_gates(load_project(CASES_DIR / "case1_555_typec_breather"), gateway_client=gw)
    assert report.overall_status == GateStatus.PASS
    assert report.release_verdict == "VERIFIED_WITH_CLIENT"


def test_llm_adapter_deterministic_fallback_without_key(monkeypatch: Any) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("EDA_GUARD_LLM_API_KEY", raising=False)
    cfg = LLMConfig.from_env(provider="deepseek")
    assert cfg.provider == "deterministic"

    report, _ = run_all_gates(load_project(CASES_DIR / "case3_stm32_fault_injection"))
    diag = LLMAdapter(cfg).diagnose_report(report)
    assert diag.live_call is False
    assert len(diag.root_causes) == len(report.all_findings)
    assert len(diag.recommended_steps) >= 5
