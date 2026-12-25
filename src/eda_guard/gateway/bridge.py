"""Gate L6：嘉立创 EDA 官方 CLI (`lceda-pro`/`easyeda-pro`) 与 Run API Gateway 桥接与防幻觉护栏。

严格遵循官方 `easyeda/eext-run-api-gateway` 与 `easyeda/easyeda-client-cli` 规范：
1. 官方 Run API Gateway 默认端口范围 49800–49809，HTTP MCP 端点 `http://127.0.0.1:<port>/mcp`，Bearer Token 鉴权；
2. 覆盖官方 13 个工具族（eda_context、eda_project、eda_api、eda_library、eda_call、eda_script、
   eda_pcb、eda_schematic、eda_check、eda_export、eda_task、eda_view、eda_order）；
3. 强制防幻觉护栏：
   - 伪成功拦截：即使响应返回 `ok: true`，若必需的核心数据字段为空或缺失，直接判定 FAIL；
   - 写前读状态确认：所有写操作（eda_pcb/eda_schematic/eda_project 写动作）必须先成功调用 eda_context 或读取当前状态；
   - 超时后禁止盲重试写操作：发生超时（TimeoutError / socket.timeout）后标记 write_locked=True，拒绝自动重发写调用，必须先经状态查询确认是否已落盘；
   - 离线诚实降级：本机未探测到客户端 CLI 或 Gateway 服务时，L6 必须诚实返回 NOT_RUN，绝不伪造客户端 DRC/覆铜通过。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from eda_guard.schemas import Finding, GateResult, GateStatus, LocationRef, Severity


OFFICIAL_GATEWAY_PORTS: tuple[int, ...] = tuple(range(49800, 49810))

OFFICIAL_TOOL_FAMILIES: tuple[str, ...] = (
    "eda_context",
    "eda_project",
    "eda_api",
    "eda_library",
    "eda_call",
    "eda_script",
    "eda_pcb",
    "eda_schematic",
    "eda_check",
    "eda_export",
    "eda_task",
    "eda_view",
    "eda_order",
)

# 每个核心工具返回中必须存在且非空的字段契约，用于拦截“ok:true 但内容为空”的伪成功
REQUIRED_NON_EMPTY_FIELDS: dict[str, tuple[str, ...]] = {
    "eda_context": ("runtime",),
    "eda_project": ("project",),
    "eda_check": ("summary",),
    "eda_export": ("files",),
}

WRITE_TOOL_FAMILIES: frozenset[str] = frozenset(
    {"eda_pcb", "eda_schematic", "eda_call", "eda_script", "eda_order"}
)


@dataclass
class GatewayProbeResult:
    """本机嘉立创 EDA CLI 与 Gateway 可用性探测结果。"""

    cli_binary: str | None = None
    cli_version: str = ""
    gateway_url: str | None = None
    gateway_port: int | None = None
    gateway_reachable: bool = False
    token_configured: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cli_binary": self.cli_binary,
            "cli_version": self.cli_version,
            "gateway_url": self.gateway_url,
            "gateway_port": self.gateway_port,
            "gateway_reachable": self.gateway_reachable,
            "token_configured": self.token_configured,
            "notes": self.notes,
        }


@dataclass
class GatewayToolResponse:
    """经过防幻觉护栏校验后的 Gateway 调用结果。"""

    tool: str
    action: str
    status: GateStatus
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    pseudo_success_detected: bool = False
    timed_out: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "action": self.action,
            "status": self.status.value,
            "ok": self.ok,
            "data": self.data,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "pseudo_success_detected": self.pseudo_success_detected,
            "timed_out": self.timed_out,
        }


TransportFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


def _default_http_transport(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_sec: float,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8"))


class GatewayClient:
    """带写前确认、伪成功拦截与超时写锁护栏的官方 Gateway 客户端。"""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout_sec: float = 10.0,
        transport: TransportFn | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("LCEDA_GATEWAY_URL", "")).rstrip("/")
        self.token = token if token is not None else os.environ.get("LCEDA_GATEWAY_TOKEN", "")
        self.timeout_sec = timeout_sec
        self._transport = transport or _default_http_transport
        self._context_verified = False
        self._write_locked_after_timeout = False
        self._rpc_id = 0

    @property
    def context_verified(self) -> bool:
        return self._context_verified

    @property
    def write_locked_after_timeout(self) -> bool:
        return self._write_locked_after_timeout

    def probe_local_environment(self) -> GatewayProbeResult:
        """探测本机 `lceda-pro` / `easyeda-pro` CLI 及 49800–49809 官方 Gateway 端口。"""
        result = GatewayProbeResult(token_configured=bool(self.token))

        # 1. 探测官方桌面客户端 CLI
        for candidate in ("lceda-pro", "easyeda-pro"):
            found = shutil.which(candidate)
            if found:
                result.cli_binary = found
                try:
                    proc = subprocess.run(
                        [found, "--version"],
                        capture_output=True,
                        text=True,
                        timeout=3,
                        check=False,
                    )
                    output = (proc.stdout or proc.stderr or "").strip()
                    result.cli_version = output.splitlines()[0] if output else "unknown"
                except Exception as exc:
                    result.notes.append(f"CLI 版本探测失败: {exc}")
                break
        if not result.cli_binary:
            result.notes.append("本机未探测到 lceda-pro 或 easyeda-pro 桌面客户端 CLI（需要 v4.1.70+）。")

        # 2. 探测官方 Gateway HTTP 端口（49800-49809）
        if self.base_url:
            result.gateway_url = self.base_url
            result.gateway_reachable = self._ping_url(self.base_url)
        else:
            for port in OFFICIAL_GATEWAY_PORTS:
                if self._tcp_port_open("127.0.0.1", port, timeout=0.08):
                    result.gateway_port = port
                    result.gateway_url = f"http://127.0.0.1:{port}/mcp"
                    result.gateway_reachable = True
                    break
        if not result.gateway_reachable:
            result.notes.append(
                "本机 127.0.0.1:49800-49809 未探测到运行中的官方 eext-run-api-gateway 服务。"
            )
        return result

    @staticmethod
    def _tcp_port_open(host: str, port: int, timeout: float = 0.1) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def _ping_url(self, url: str) -> bool:
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=0.5):
                return True
        except urllib.error.HTTPError:
            # HTTP 401/405 说明端点确实在线监听
            return True
        except Exception:
            return False

    def reset_timeout_lock_after_reconcile(self) -> GatewayToolResponse:
        """超时后必须先重新查询 eda_context / 状态对账成功，才允许解锁写操作。"""
        resp = self.call_tool("eda_context", "get_runtime", {})
        if resp.ok and resp.status == GateStatus.PASS:
            self._write_locked_after_timeout = False
        return resp

    def call_tool(
        self,
        tool: str,
        action: str,
        arguments: dict[str, Any] | None = None,
        *,
        is_write: bool | None = None,
        required_fields: tuple[str, ...] | None = None,
    ) -> GatewayToolResponse:
        """调用官方 Gateway 工具并强制执行防幻觉护栏。"""
        if tool not in OFFICIAL_TOOL_FAMILIES:
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.FAIL,
                ok=False,
                error_code="UNKNOWN_TOOL_FAMILY",
                error_message=f"未知的官方 Gateway 工具族: {tool}",
            )

        write_op = is_write if is_write is not None else self._infer_is_write(tool, action)

        # 护栏 1：超时后禁止盲目重试写操作
        if write_op and self._write_locked_after_timeout:
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.BLOCKED,
                ok=False,
                error_code="WRITE_LOCKED_AFTER_TIMEOUT",
                error_message=(
                    "上次调用发生超时，系统已锁定写操作以防重复落盘；"
                    "请先调用 reset_timeout_lock_after_reconcile() 核实真实状态。"
                ),
            )

        # 护栏 2：写前必须先读取并确认 eda_context 运行时状态
        if write_op and not self._context_verified:
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.BLOCKED,
                ok=False,
                error_code="CONTEXT_NOT_VERIFIED",
                error_message="写前状态确认未通过：执行写操作前必须先调用 eda_context 核实客户端会话与工程状态。",
            )

        if not self.base_url:
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.NOT_RUN,
                ok=False,
                error_code="GATEWAY_UNAVAILABLE",
                error_message="未配置或未探测到本机官方 Gateway 地址，已诚实降级为 NOT_RUN。",
            )

        self._rpc_id += 1
        rpc_payload = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": {"action": action, **(arguments or {})},
            },
        }
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            raw = self._transport(self.base_url, rpc_payload, headers, self.timeout_sec)
        except (TimeoutError, socket.timeout) as exc:
            if write_op:
                self._write_locked_after_timeout = True
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.BLOCKED if write_op else GateStatus.FAIL,
                ok=False,
                error_code="CALL_TIMEOUT",
                error_message=f"Gateway 调用超时（已启用防盲目重试写锁）: {exc}",
                timed_out=True,
            )
        except Exception as exc:
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.FAIL,
                ok=False,
                error_code="TRANSPORT_ERROR",
                error_message=str(exc),
            )

        return self._validate_response(tool, action, raw, required_fields)

    @staticmethod
    def _infer_is_write(tool: str, action: str) -> bool:
        act = action.lower()
        read_prefixes = ("get_", "list_", "read_", "snapshot", "query_", "search_", "inspect_", "run_drc")
        if act.startswith(read_prefixes):
            return False
        if tool in WRITE_TOOL_FAMILIES:
            return True
        if tool == "eda_project" and act in {"create_project", "save", "close", "delete"}:
            return True
        return False

    def _validate_response(
        self,
        tool: str,
        action: str,
        raw: dict[str, Any],
        required_fields: tuple[str, ...] | None,
    ) -> GatewayToolResponse:
        # 兼容 JSON-RPC result 包装与直接 JSON 返回
        result_obj = raw.get("result", raw)
        if not isinstance(result_obj, dict):
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.FAIL,
                ok=False,
                error_code="MALFORMED_RESPONSE",
                error_message="Gateway 返回体不是合法 JSON 对象。",
            )

        ok_flag = bool(result_obj.get("ok", False))
        if not ok_flag:
            err = result_obj.get("error") or {}
            err_code = str(err.get("code", "GATEWAY_ERROR")) if isinstance(err, dict) else "GATEWAY_ERROR"
            err_msg = str(err.get("message", err)) if isinstance(err, dict) else str(err)
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.FAIL,
                ok=False,
                data=result_obj,
                error_code=err_code,
                error_message=err_msg,
            )

        data = result_obj.get("data")
        if data is None:
            data = {k: v for k, v in result_obj.items() if k != "ok"}

        # 护栏 3：伪成功拦截（ok:true 但核心字段缺失或为空）
        fields_to_check = (
            required_fields if required_fields is not None else REQUIRED_NON_EMPTY_FIELDS.get(tool, ())
        )
        empty_fields: list[str] = []
        if not isinstance(data, dict) or (fields_to_check and not data):
            empty_fields = list(fields_to_check) or ["data"]
        else:
            for key in fields_to_check:
                val = data.get(key)
                if val is None or val == "" or val == [] or val == {}:
                    empty_fields.append(key)

        if empty_fields:
            return GatewayToolResponse(
                tool=tool,
                action=action,
                status=GateStatus.FAIL,
                ok=False,
                data=data if isinstance(data, dict) else {},
                error_code="PSEUDO_SUCCESS_EMPTY_PAYLOAD",
                error_message=(
                    f"拦截伪成功响应：{tool}.{action} 返回 ok:true，但必需核心字段为空: {', '.join(empty_fields)}"
                ),
                pseudo_success_detected=True,
            )

        if tool == "eda_context":
            self._context_verified = True

        return GatewayToolResponse(
            tool=tool,
            action=action,
            status=GateStatus.PASS,
            ok=True,
            data=data,
        )


def evaluate_gateway_gate(client: GatewayClient | None = None) -> GateResult:
    """执行 Gate L6：探测官方桌面客户端与 Gateway，若未在线则诚实输出 NOT_RUN。"""
    gw = client or GatewayClient()
    probe = gw.probe_local_environment()

    limitations = [
        "离线规则检查不能替代嘉立创 EDA 专业版桌面端的实时 DRC、真实叠层阻抗、铺铜填充计算与 Gerber/BOM 制造校验。",
    ]

    if not probe.gateway_reachable and not probe.cli_binary:
        return GateResult(
            gate_id="L6",
            name="官方客户端实时 ERC/DRC 与覆铜核验（CLI / Run API Gateway）",
            status=GateStatus.NOT_RUN,
            summary="本机未检测到嘉立创 EDA 专业版桌面端 CLI 或运行中的官方 Run API Gateway，L6 诚实标记为 NOT_RUN（不提供投板授权）。",
            findings=[],
            metrics=probe.to_dict(),
            limitations=limitations + probe.notes,
        )

    if probe.gateway_reachable and probe.gateway_url:
        gw.base_url = probe.gateway_url
        ctx = gw.call_tool("eda_context", "get_runtime")
        if not ctx.ok:
            return GateResult(
                gate_id="L6",
                name="官方客户端实时 ERC/DRC 与覆铜核验（CLI / Run API Gateway）",
                status=GateStatus.FAIL,
                summary=f"Gateway 端点在线但运行时握手校验失败：{ctx.error_message}",
                findings=[
                    Finding(
                        rule_id="L6-GW-001",
                        gate="L6",
                        severity=Severity.HIGH,
                        title="官方 Gateway 运行时校验失败或触发伪成功拦截",
                        message=ctx.error_message,
                        location=LocationRef(file=probe.gateway_url),
                        evidence=ctx.to_dict(),
                        suggestion="检查嘉立创 EDA 客户端是否打开对应工程及 Bearer Token 是否有效。",
                    )
                ],
                metrics={**probe.to_dict(), "context_check": ctx.to_dict()},
                limitations=limitations,
            )

        drc = gw.call_tool("eda_check", "run_drc")
        if not drc.ok:
            return GateResult(
                gate_id="L6",
                name="官方客户端实时 ERC/DRC 与覆铜核验（CLI / Run API Gateway）",
                status=GateStatus.FAIL,
                summary=f"客户端实时 DRC 调用失败：{drc.error_message}",
                findings=[
                    Finding(
                        rule_id="L6-DRC-001",
                        gate="L6",
                        severity=Severity.BLOCKER,
                        title="客户端实时 DRC 未通过或返回伪成功",
                        message=drc.error_message,
                        location=LocationRef(file=probe.gateway_url),
                        evidence=drc.to_dict(),
                        suggestion="在嘉立创 EDA 客户端修复实时 DRC 与未布线飞线后重新校验。",
                    )
                ],
                metrics={**probe.to_dict(), "drc_check": drc.to_dict()},
                limitations=limitations,
            )

        drc_errors = int(drc.data.get("summary", {}).get("error_count", 0))
        if drc_errors > 0:
            return GateResult(
                gate_id="L6",
                name="官方客户端实时 ERC/DRC 与覆铜核验（CLI / Run API Gateway）",
                status=GateStatus.FAIL,
                summary=f"嘉立创 EDA 客户端实时 DRC 报告 {drc_errors} 个错误，阻断投板。",
                findings=[
                    Finding(
                        rule_id="L6-DRC-002",
                        gate="L6",
                        severity=Severity.BLOCKER,
                        title="客户端实时 DRC 存在未清零错误",
                        message=f"eda_check.run_drc 报告 error_count={drc_errors}",
                        location=LocationRef(file=probe.gateway_url),
                        evidence=drc.data,
                        suggestion="根据客户端 DRC 面板逐项修正间距/线宽/铺铜违规。",
                    )
                ],
                metrics={**probe.to_dict(), "drc_check": drc.to_dict()},
                limitations=limitations,
            )

        return GateResult(
            gate_id="L6",
            name="官方客户端实时 ERC/DRC 与覆铜核验（CLI / Run API Gateway）",
            status=GateStatus.PASS,
            summary="已通过官方 Run API Gateway 完成客户端实时上下文与 DRC 校验（error_count=0）。",
            findings=[],
            metrics={**probe.to_dict(), "context_check": ctx.to_dict(), "drc_check": drc.to_dict()},
            limitations=[],
        )

    # 仅检测到 CLI 但 Gateway 未启动
    return GateResult(
        gate_id="L6",
        name="官方客户端实时 ERC/DRC 与覆铜核验（CLI / Run API Gateway）",
        status=GateStatus.NOT_RUN,
        summary="已探测到本机 CLI 但未检测到运行中的 Gateway 会话，请先执行 `lceda-pro session open` 并启用 Run API Gateway。",
        findings=[],
        metrics=probe.to_dict(),
        limitations=limitations + probe.notes,
    )
