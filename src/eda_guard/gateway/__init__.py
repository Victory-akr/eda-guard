"""官方嘉立创 EDA CLI 与 Run API Gateway 桥接层（Gate L6）。"""

from eda_guard.gateway.bridge import (
    GatewayClient,
    GatewayProbeResult,
    GatewayToolResponse,
    OFFICIAL_GATEWAY_PORTS,
    OFFICIAL_TOOL_FAMILIES,
    evaluate_gateway_gate,
)

__all__ = [
    "GatewayClient",
    "GatewayProbeResult",
    "GatewayToolResponse",
    "OFFICIAL_GATEWAY_PORTS",
    "OFFICIAL_TOOL_FAMILIES",
    "evaluate_gateway_gate",
]
