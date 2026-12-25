"""多模型 LLM 适配器：主申报 DeepSeek + OpenAI-compatible 多厂商 + 离线确定性推理后端。

核心设计原则：
1. 仅使用 Python 标准库 urllib 实现 HTTP 调用，零第三方运行依赖；
2. 优先支持 DeepSeek（deepseek-chat / deepseek-reasoner），同时平滑兼容 OpenAI / Qwen / GLM / Ollama；
3. 内置 deterministic 离线后端，评审者在无 API Key 环境下依然可 100% 复现完整核验与修复闭环；
4. 所有 LLM 输出均须通过确定性规则核验，严禁将模型自由文本直接写入 .eprj3 工程文件。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from eda_guard.schemas import Finding, VerificationReport


PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "env_key": "DEEPSEEK_API_KEY",
    },
    "deepseek-reasoner": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-reasoner",
        "env_key": "DEEPSEEK_API_KEY",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "env_key": "OPENAI_API_KEY",
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "env_key": "DASHSCOPE_API_KEY",
    },
    "glm": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-plus",
        "env_key": "ZHIPUAI_API_KEY",
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:14b",
        "env_key": "OLLAMA_API_KEY",
    },
    "deterministic": {
        "base_url": "",
        "model": "deterministic-rule-reasoner-v1",
        "env_key": "",
    },
}


@dataclass
class LLMConfig:
    """大模型接入配置。"""

    provider: str = "deepseek"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    timeout_sec: float = 30.0
    temperature: float = 0.1

    @classmethod
    def from_env(cls, provider: str | None = None, model: str | None = None) -> "LLMConfig":
        chosen = (provider or os.environ.get("EDA_GUARD_LLM_PROVIDER") or "deepseek").strip().lower()
        preset = PROVIDER_PRESETS.get(chosen, PROVIDER_PRESETS["deepseek"])
        env_key = preset["env_key"]
        api_key = os.environ.get("EDA_GUARD_LLM_API_KEY") or (os.environ.get(env_key, "") if env_key else "")
        base_url = os.environ.get("EDA_GUARD_LLM_BASE_URL") or preset["base_url"]
        resolved_model = model or os.environ.get("EDA_GUARD_LLM_MODEL") or preset["model"]

        # 若未提供 Key 且不是 ollama，自动优雅降级到 deterministic，绝不虚报调用成功
        if chosen != "ollama" and not api_key:
            return cls(
                provider="deterministic",
                model=PROVIDER_PRESETS["deterministic"]["model"],
                base_url="",
                api_key="",
            )
        return cls(
            provider=chosen,
            model=resolved_model,
            base_url=base_url.rstrip("/"),
            api_key=api_key,
        )


@dataclass
class LLMDiagnosis:
    """根因解释与安全补丁建议的结构化结果。"""

    provider: str
    model: str
    live_call: bool
    executive_summary: str
    root_causes: list[dict[str, Any]] = field(default_factory=list)
    recommended_steps: list[str] = field(default_factory=list)
    hallucination_warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "live_call": self.live_call,
            "executive_summary": self.executive_summary,
            "root_causes": self.root_causes,
            "recommended_steps": self.recommended_steps,
            "hallucination_warnings": self.hallucination_warnings,
        }


class LLMAdapter:
    """支持 DeepSeek 与 OpenAI 兼容协议的防幻觉诊断适配器。"""

    def __init__(self, config: LLMConfig | None = None) -> None:
        self.config = config or LLMConfig.from_env()

    def diagnose_report(self, report: VerificationReport) -> LLMDiagnosis:
        """基于核验报告生成根因诊断与修复建议；无 Key 或请求异常时确定性回退。"""
        if self.config.provider == "deterministic" or not self.config.base_url:
            return self._deterministic_diagnose(report)

        try:
            return self._remote_chat_diagnose(report)
        except Exception as exc:
            fallback = self._deterministic_diagnose(report)
            fallback.hallucination_warnings.append(
                f"远端模型 {self.config.provider}/{self.config.model} 调用失败（{exc}），已安全回退至确定性规则引擎。"
            )
            return fallback

    def _remote_chat_diagnose(self, report: VerificationReport) -> LLMDiagnosis:
        findings_compact = [
            {
                "rule_id": f.rule_id,
                "gate": f.gate,
                "severity": f.severity.value,
                "title": f.title,
                "message": f.message,
                "designator": f.location.designator,
                "net": f.location.net,
                "pin": f.location.pin,
                "auto_fixable": f.auto_fixable,
            }
            for f in report.all_findings[:25]
        ]

        system_prompt = (
            "你是 EDA-Guard 硬件工程防幻觉审核专家。"
            "只能依据输入的真实门禁发现（findings）做根因分析与修复建议，"
            "严禁编造输入中未出现的位号、网络名或宣称离线检查等于可投板。"
            "请以纯 JSON 返回，字段包含：executive_summary (string), "
            "root_causes (array of {rule_id, cause, impact}), recommended_steps (array of string)。"
        )
        user_payload = json.dumps(
            {
                "project_name": report.project_name,
                "overall_status": report.overall_status.value,
                "release_verdict": report.release_verdict,
                "findings": findings_compact,
            },
            ensure_ascii=False,
        )

        body = json.dumps(
            {
                "model": self.config.model,
                "temperature": self.config.temperature,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
                "response_format": {"type": "json_object"},
            }
        ).encode("utf-8")

        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        req = urllib.request.Request(
            f"{self.config.base_url}/chat/completions",
            data=body,
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.config.timeout_sec) as resp:
            raw = json.loads(resp.read().decode("utf-8"))

        content = raw["choices"][0]["message"]["content"]
        parsed = json.loads(content)

        # 防幻觉校验：确认返回的 rule_id 均来自真实 finding 集合
        valid_rules = {f.rule_id for f in report.all_findings}
        warnings: list[str] = []
        verified_causes: list[dict[str, Any]] = []
        for item in parsed.get("root_causes", []):
            rid = str(item.get("rule_id", ""))
            if valid_rules and rid and rid not in valid_rules:
                warnings.append(f"已拦截模型幻觉引用的未知规则 ID: {rid}")
                continue
            verified_causes.append(item)

        return LLMDiagnosis(
            provider=self.config.provider,
            model=self.config.model,
            live_call=True,
            executive_summary=str(parsed.get("executive_summary", report.summary)),
            root_causes=verified_causes,
            recommended_steps=[str(s) for s in parsed.get("recommended_steps", [])],
            hallucination_warnings=warnings,
        )

    def _deterministic_diagnose(self, report: VerificationReport) -> LLMDiagnosis:
        findings = report.all_findings
        if not findings:
            return LLMDiagnosis(
                provider="deterministic",
                model=PROVIDER_PRESETS["deterministic"]["model"],
                live_call=False,
                executive_summary=(
                    f"工程 {report.project_name} 的离线结构、原理图 ERC、跨文档对账与基础几何门禁未发现异常；"
                    f"当前总体状态为 {report.overall_status.value}（需在嘉立创 EDA 桌面端完成实时 DRC/覆铜后方可投板）。"
                ),
                root_causes=[],
                recommended_steps=[
                    "在嘉立创 EDA 专业版桌面端打开工程并执行实时 DRC、覆铜重建与制造文件导出核验。",
                ],
            )

        root_causes: list[dict[str, Any]] = []
        steps: list[str] = []
        seen_steps: set[str] = set()

        for f in findings:
            target = " / ".join(
                p for p in [f.location.designator, f"Pin {f.location.pin}" if f.location.pin else "", f.location.net] if p
            )
            root_causes.append(
                {
                    "rule_id": f.rule_id,
                    "gate": f.gate,
                    "severity": f.severity.value,
                    "target": target or f.location.file,
                    "cause": f.message,
                    "auto_fixable": f.auto_fixable,
                }
            )
            step = f"[{f.rule_id}] {f.suggestion or f.title}"
            if step not in seen_steps:
                seen_steps.add(step)
                steps.append(step)

        blocker_n = sum(1 for f in findings if f.severity.value == "BLOCKER")
        high_n = sum(1 for f in findings if f.severity.value == "HIGH")
        fixable_n = sum(1 for f in findings if f.auto_fixable)

        summary = (
            f"在 {report.project_name} 中共检出 {len(findings)} 项问题"
            f"（BLOCKER={blocker_n}，HIGH={high_n}，可自动无损补丁修复={fixable_n}）。"
            "建议先生成回滚快照执行安全补丁，再进行 L1-L4 全量复验，并最终在嘉立创 EDA 桌面端完成实时 DRC/覆铜签核。"
        )
        return LLMDiagnosis(
            provider="deterministic",
            model=PROVIDER_PRESETS["deterministic"]["model"],
            live_call=False,
            executive_summary=summary,
            root_causes=root_causes,
            recommended_steps=steps,
        )
