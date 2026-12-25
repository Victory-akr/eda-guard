---
name: eda-guard
description: >-
  面向嘉立创 EDA 专业版（.eprj3 / .epro2）的硬件工程防幻觉核验与增量改版 Agent Skill。
  提供无损工程解析、L1–L6 分层门禁核验、ECO 语义变更拦截、带快照回滚的自动修复闭环、
  官方 Run API Gateway 护栏桥接与工程图纸风 HTML 审计报告。
---

# EDA-Guard Agent Skill

> `#嘉立创EDA AI生态热身赛`

## 何时启用本 Skill

- 检查或评审由 AI 生成/修改的嘉立创 EDA 专业版工程（`.eprj3` 目录或 `.epro2` 归档）；
- 执行硬件改版（ECO）前后语义对比，拦截电源断网、去耦电容误删、UART/I2C/SWD 引脚漂移或板框变更；
- 对已检出的典型 AI 幻觉故障（幽灵 `PAD_NET`、原理图视觉靠近未连通、SCH↔PCB 错网、越界器件、过细电源走线）执行带快照回滚的无损修复与重载复验；
- 连接本地嘉立创 EDA 专业版桌面端 CLI（`lceda-pro`）或官方 `eext-run-api-gateway`（端口 `49800–49809`）执行客户端实时 DRC。

## 强制防幻觉铁律

1. **绝不将离线检查冒充投板授权**：本机未连接嘉立创 EDA 桌面客户端时，L6 必须保持 `NOT_RUN`，总体裁决最高为 `CONDITIONAL`（`NOT_AUTHORIZED_FOR_FABRICATION`）。
2. **先读后写、写前快照、写后重载复验**：任何 `.eprj3` 写入必须经由 `Eprj3Patcher` 自动创建可回滚快照与 SHA-256 清单，落盘后重新加载工程全门禁复验；阻断数上升立即回滚。
3. **官方 Gateway 三重护栏**：调用写接口前必须先成功执行 `eda_context`；拦截 `ok:true` 但核心数据字段为空的伪成功；发生超时后锁定写操作，严禁盲目重试。
4. **语义身份对齐**：ECO Diff 严格按 `Designator / Net / Footprint / (Designator, Pin)->Net` 比对，不依赖随机 `record_id`。

## MCP 工具清单（`eda-guard-mcp`）

| 工具名 | 作用 |
| --- | --- |
| `eda_guard_inspect` | 无损解析 `.eprj3`/`.epro2`，返回 BOM、原理图推导网表、PCB 板框与 SHA-256 |
| `eda_guard_verify` | 运行 L1–L6 门禁（可选 `baseline_path` 激活 L5），输出诚实裁决与证据包 |
| `eda_guard_eco_diff` | 比对新旧两版 `.eprj3` 的语义 ECO 差异与高危风险码 |
| `eda_guard_autofix` | 执行 7 阶段防幻觉自动修复闭环（支持 `dry_run` 与 DeepSeek/多模型选择） |
| `eda_guard_gateway_status` | 探测本机 `lceda-pro`/`easyeda-pro` CLI 与官方 Gateway（49800–49809） |
| `eda_guard_export_report` | 导出含真实坐标 PCB/原理图 SVG 故障靶心的离线 HTML 审计报告 |
| `eda_guard_list_rules` | 查询全部 L1–L6 规则目录 |

## MCP 客户端配置示例

```json
{
  "mcpServers": {
    "eda-guard": {
      "command": "eda-guard-mcp",
      "env": {
        "DEEPSEEK_API_KEY": "${DEEPSEEK_API_KEY}",
        "EDA_GUARD_LLM_PROVIDER": "deepseek"
      }
    }
  }
}
```

## 标准工作流命令

```bash
# 1. 基线核验 + 导出工程图纸风 HTML 报告
eda-guard verify cases/case1_555_typec_breather --html-out reports/case1.html

# 2. ECO 增量改版高危拦截
eda-guard eco-diff cases/case2_esp32_eco_old cases/case2_esp32_eco_new_risky --html-out reports/case2_eco.html

# 3. 故障注入工程防幻觉自动修复闭环（先 dry-run 再落盘）
eda-guard autofix ./my_board_eprj3 --dry-run
eda-guard autofix ./my_board_eprj3 --provider deepseek --html-out reports/autofix.html
```
