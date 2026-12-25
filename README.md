# EDA-Guard：面向嘉立创 EDA 专业版的硬件工程防幻觉核验与增量改版 Agent

> `#嘉立创EDA AI生态热身赛` · AI Agent 赛道（Agent / Skill / Workflow）  
> **主申报模型厂商**：DeepSeek（原生支持 `deepseek-chat` / `deepseek-reasoner`，同时兼容 OpenAI / Qwen / GLM / Ollama 及离线确定性引擎）

**EDA-Guard** 是一个专为嘉立创 EDA 专业版工程格式（`.eprj3` 目录工程 / `.epro2` ZIP 归档）打造的**硬件工程防幻觉核验、语义 ECO 增量拦截与带快照回滚的自动修复 Agent**。它不满足于“给 CLI 套一层自然语言外壳”，而是直接深入 `.eprj3` / `.esch2` / `.epcb2` 真实容器记录，把 AI 辅助硬件设计中最隐蔽、最致命的幻觉（视觉靠近未连通、幽灵 `PAD_NET`、SCH↔PCB 错网、删去耦电容、电源脚断网、UART 引脚漂移、越出板框、电源细线）全部拦截在流片之前。

---

## 为什么需要 EDA-Guard？

AI 生成或增量修改 PCB/原理图时，常见四类“表面好看、实则报废”的幻觉：
1. **视觉假连接**：原理图导线端点偏离芯片引脚 `10–80 mil`，肉眼几乎贴合但电气实际开路；
2. **跨文档静默漂移**：原理图网表与 PCB `PAD_NET` 脱节（或改版时误删 3V3 去耦电容、对调 TX/RX）；
3. **无备份野蛮改写**：直接用脚本全量覆写容器文件，丢掉未知字段与官方库元数据，且出错无法回滚；
4. **过度自信的“可投板”结论**：离线简化检查通过、甚至 Gateway 返回 `ok:true` 但 payload 为空，就被草率宣称“可以打样”。

**EDA-Guard 的核心解法**：无损 `.eprj3` 工程内核 + **L1–L6 分层证据门禁** + **语义级 ECO Diff** + **7 阶段快照修复闭环** + **诚实降级裁决（离线通过 ≠ 可投板授权）**。

---

## 系统架构

```text
  .eprj3 目录 / .epro2 ZIP 归档
               │
               ▼
  ┌───────────────────────────────────────────────────────────┐
  │  无损工程内核 (src/eda_guard/eprj3/)                       │
  │  • parser.py  : JSONDecoder.raw_decode 切分 header||body| │
  │                 多 DOCHEAD 库块/主文档识别 + SHA-256 锁定  │
  │  • model.py   : 原理图引脚精确拓扑网表 + PCB 几何/PAD_NET │
  │  • patcher.py : 写前自动快照回滚 + 未修改行字节级无损      │
  └──────────────────────────┬────────────────────────────────┘
                             ▼
  ┌───────────────────────────────────────────────────────────┐
  │  6 层防幻觉门禁与 ECO 引擎 (gates/ + eco/ + gateway/)      │
  │  • L1 结构与引用完整性 : Manifest / DOCHEAD / 悬空引用     │
  │  • L2 原理图防幻觉 ERC : 视觉假连接 / 中段假碰 / 短路悬空  │
  │  • L3 SCH ↔ PCB 对账  : BOM / 引脚-焊盘数 / 逐脚 PAD_NET  │
  │  • L4 PCB 简化几何    : 板框越界 / 电源线宽 / 孤线 / 去耦  │
  │  • L5 语义 ECO Diff   : 删去耦 / 电源断网 / 引脚漂移拦截   │
  │  • L6 官方客户端桥接   : lceda-pro CLI + Gateway 49800-09 │
  │                         (伪成功拦截 / 写前确认 / 超时写锁) │
  └──────────────────────────┬────────────────────────────────┘
                             ▼
  ┌───────────────────────────────────────────────────────────┐
  │  Agent 闭环 & 多端交互交付                                 │
  │  • 7 阶段 AutoFix 闭环 (DeepSeek / OpenAI / Deterministic)│
  │  • 标准 MCP Server (stdio JSON-RPC 2.0, 7 个标准工具)      │
  │  • 工程图纸风离线 HTML 报告 (真实坐标 PCB/原理图 SVG 靶心)  │
  └───────────────────────────────────────────────────────────┘
```

---

## 快速上手（零第三方运行依赖，Python 3.10+ 开箱即用）

```bash
# 1. 安装（核心运行零外部依赖，测试仅需 pytest）
pip install -e ".[dev]"

# 2. 查看全量 L1–L6 防幻觉规则
eda-guard rules

# 3. 核验 Case 1（555 Type-C 呼吸灯板干净基线）并生成离线 HTML 报告
eda-guard verify cases/case1_555_typec_breather --html-out reports/case1_555_report.html

# 4. 运行 Case 2（ESP32-S3 ECO 正反例语义对比）
eda-guard eco-diff cases/case2_esp32_eco_old cases/case2_esp32_eco_new_safe
eda-guard eco-diff cases/case2_esp32_eco_old cases/case2_esp32_eco_new_risky --html-out reports/case2_esp32_risky_eco_report.html

# 5. 在副本上运行 Case 3（STM32 4 类 AI 幻觉故障注入 → 自动修复归零）
#    若配置 DEEPSEEK_API_KEY 自动调用 DeepSeek；无 Key 自动回退确定性引擎，100% 可复现
eda-guard autofix ./case3_copy --provider deepseek --html-out reports/case3_after.html --json-out reports/case3_bundle.json

# 6. 运行全量自动化测试与变异测试（22 项全部 PASS）
pytest -v
```

---

## 三大真实 `.eprj3` 测试案例实测结果

所有测试案例均由 [`scripts/build_fixtures.py`](scripts/build_fixtures.py) 确定性生成并随仓库提交（详细设计见 [`docs/测试案例设计.md`](docs/测试案例设计.md)，完整实跑证据见 [`docs/目标验收表.md`](docs/目标验收表.md)）：

| 案例 | 场景说明 | 离线 L1–L4 | ECO L5 | 客户端 L6 | 最终裁决 |
| --- | --- | --- | --- | --- | --- |
| **Case 1** (`case1_555_typec_breather`) | NE555 Type-C 呼吸灯板干净基线（9 器件 / 7 网络 / 1600×1000 mil） | 全 `PASS` (0 缺陷) | `NOT_RUN` | `NOT_RUN` | **`CONDITIONAL`**（不授权投板） |
| **Case 2 Safe** (`case2_esp32_eco_old` → `new_safe`) | 无害改版：`R2` 4.7k→2.2k + 新增测试点 `TP1` | 全 `PASS` | **`PASS`** (0 误报) | `NOT_RUN` | **`CONDITIONAL`**（放行） |
| **Case 2 Risky** (`case2_esp32_eco_old` → `new_risky`) | 高危改版：删去耦 `C1` + `U1.1` 3V3 断网 + `J1` TX/RX 互换 | L2 `FAIL` | **`FAIL`** (4 BLOCKER) | `NOT_RUN` | **`FAIL` (`BLOCKED`)** |
| **Case 3 Before** (`case3_stm32_fault_injection`) | STM32 传感器板注入 4 类 AI 幻觉故障（幽灵 `PAD_NET` / 偏移假连接 / 错网 / 越界+细线） | L1–L4 全 `FAIL` (8 问题) | `NOT_RUN` | `NOT_RUN` | **`FAIL` (`BLOCKED`)** |
| **Case 3 After AutoFix** | 执行 `eda-guard autofix`（自动快照 → 5 条原子无损补丁 → 磁盘重载复验） | **全 `PASS` (0 问题)** | `NOT_RUN` | `NOT_RUN` | **`CONDITIONAL`**（8→0 归零） |

### 离线工程图纸风 HTML 审计报告实拍（Edge 真实渲染）

> 以下截图均来自真实生成的离线 HTML 报告，支持 **PCB 物理布局 ↔ 原理图拓扑** 切换、按门禁/严重度筛选、点击缺陷行联动定位 SVG 故障红圈与一键复制 Bundle SHA-256。

| Case 3 修复前（红圈精准定位越界 `U2` / 错网 / 细线 / 假连接） | Case 3 AutoFix 闭环后（5 条补丁自动快照落盘，复验 0 缺陷归零） |
| :---: | :---: |
| ![Case 3 Before](reports/screenshots/case3_stm32_before.png) | ![Case 3 After](reports/screenshots/case3_stm32_after.png) |

---

## DeepSeek 主申报与多模型兼容架构

`src/eda_guard/llm.py` 采用零第三方依赖的标准库 HTTP 适配器，**主申报 DeepSeek** 并支持任意 OpenAI-compatible 模型厂商：

| Provider | 默认模型 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `deepseek`（主申报） | `deepseek-chat` | `DEEPSEEK_API_KEY` | 根因诊断与修复建议默认后端 |
| `deepseek-reasoner` | `deepseek-reasoner` | `DEEPSEEK_API_KEY` | 复杂跨层电气故障深度推理 |
| `openai` / `qwen` / `glm` | `gpt-4o-mini` / `qwen-plus` / `glm-4-plus` | 对应 API Key 或 `EDA_GUARD_LLM_API_KEY` | 统一 OpenAI-compatible 协议 |
| `ollama` | `qwen2.5:14b` | `EDA_GUARD_LLM_BASE_URL` | 本地私有部署模型 |
| `deterministic` | `deterministic-rule-reasoner-v1` | 无需 Key | **无 Key 自动安全降级**，保证评审 100% 离线复现 |

> **LLM 防幻觉机制**：无论接入哪家大模型，模型仅用于根因解释与建议，输出中引用任何不存在的 `rule_id` 会被直接拦截；所有落盘补丁均由确定性门禁证据编译并经磁盘重载复验保护。

---

## 标准 MCP Server 与 Agent Skill 接入

本项目提供原生 stdio JSON-RPC 2.0 MCP Server（`eda-guard-mcp`）与 [`SKILL.md`](SKILL.md)，支持直接接入 Claude Code、Cursor、Codex、Antigravity、OpenCode 等主流 Agent 宿主：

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

---

## 诚实能力边界声明（Honest Boundaries）

1. **离线通过不等于可投板授权**：本仓库 CI 与离线测试环境未安装嘉立创 EDA 专业版桌面端（`lceda-pro`），因此 Gate L6 如实标记为 `NOT_RUN`，所有离线通过工程的总体裁决严格保持为 `CONDITIONAL`（`NOT_AUTHORIZED_FOR_FABRICATION`）。
2. **简化离线几何检查边界**：L4 覆盖板框越界、电源/信号最小线宽、悬空孤线与 IC 去耦电容存在性/距离，但不替代桌面端真实铜距 Clearance、铺铜最终填充孤岛计算、阻抗叠层、SPICE 仿真与板厂 DFM 工艺复核。
3. **官方 Gateway 安全护栏**：已按 `easyeda/eext-run-api-gateway`（端口 `49800–49809`，13 工具族）实现协议封装与三重防幻觉护栏，并通过 Mock 协议单测验证；真实桌面端联调需在已安装 `lceda-pro` v4.1.70+ 的本机运行。

---

## 文档索引

- [Agent Skill 接入规范 (`SKILL.md`)](SKILL.md)
- [三大测试案例设计说明 (`docs/测试案例设计.md`)](docs/测试案例设计.md)
- [逐项目标验收表 (`docs/目标验收表.md`)](docs/目标验收表.md)

*话题标签：`#嘉立创EDA AI生态热身赛`*
