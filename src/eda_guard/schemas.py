"""EDA-Guard 统一裁决、缺陷发现、ECO 差异与证据包数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any


class Severity(str, Enum):
    """缺陷与变更风险严重等级。"""

    BLOCKER = "BLOCKER"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class GateStatus(str, Enum):
    """单个门禁或整体验收的诚实裁决状态（严禁将未执行冒充通过）。"""

    PASS = "PASS"
    FAIL = "FAIL"
    WARN = "WARN"
    CONDITIONAL = "CONDITIONAL"
    NOT_RUN = "NOT_RUN"
    BLOCKED = "BLOCKED"


@dataclass
class LocationRef:
    """精确指向 .eprj3 文件/文档块/记录与图纸坐标的证据定位。"""

    file: str = ""
    doc_type: str = ""
    doc_id: str = ""
    record_type: str = ""
    record_id: str = ""
    line_no: int | None = None
    designator: str = ""
    net: str = ""
    pin: str = ""
    x: float | None = None
    y: float | None = None
    layer: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in ("", None)}


@dataclass
class Finding:
    """一条带完整来源证据的规则命中记录。"""

    rule_id: str
    gate: str
    severity: Severity
    title: str
    message: str
    location: LocationRef = field(default_factory=LocationRef)
    evidence: dict[str, Any] = field(default_factory=dict)
    suggestion: str = ""
    auto_fixable: bool = False
    fix_action: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "gate": self.gate,
            "severity": self.severity.value,
            "title": self.title,
            "message": self.message,
            "location": self.location.to_dict(),
            "evidence": self.evidence,
            "suggestion": self.suggestion,
            "auto_fixable": self.auto_fixable,
            "fix_action": self.fix_action,
        }


@dataclass
class GateResult:
    """单个门禁（L1-L6）的独立执行结果。"""

    gate_id: str
    name: str
    status: GateStatus
    summary: str
    findings: list[Finding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)
    checker_version: str = "eda-guard/0.1.0"

    @property
    def blocker_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.BLOCKER)

    @property
    def high_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.HIGH)

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "name": self.name,
            "status": self.status.value,
            "summary": self.summary,
            "finding_count": len(self.findings),
            "blocker_count": self.blocker_count,
            "high_count": self.high_count,
            "findings": [f.to_dict() for f in self.findings],
            "metrics": self.metrics,
            "limitations": self.limitations,
            "checker_version": self.checker_version,
        }


@dataclass
class EcoChangeItem:
    """一条语义级 ECO 增量变更项。"""

    change_id: str
    category: str  # COMPONENT_ADD / COMPONENT_REMOVE / COMPONENT_MODIFY / NET_CHANGE / PAD_NET_DRIFT / BOARD_OUTLINE
    severity: Severity
    entity: str
    summary: str
    before: Any = None
    after: Any = None
    risk_reason: str = ""
    rule_id: str = ""
    location: LocationRef = field(default_factory=LocationRef)

    def to_dict(self) -> dict[str, Any]:
        return {
            "change_id": self.change_id,
            "category": self.category,
            "severity": self.severity.value,
            "entity": self.entity,
            "summary": self.summary,
            "before": self.before,
            "after": self.after,
            "risk_reason": self.risk_reason,
            "rule_id": self.rule_id,
            "location": self.location.to_dict(),
        }


@dataclass
class EcoReport:
    """新旧两版 .eprj3 的语义 ECO 报告。"""

    old_project: str
    new_project: str
    status: GateStatus
    summary: str
    changes: list[EcoChangeItem] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    old_hashes: dict[str, str] = field(default_factory=dict)
    new_hashes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_project": self.old_project,
            "new_project": self.new_project,
            "status": self.status.value,
            "summary": self.summary,
            "stats": self.stats,
            "changes": [c.to_dict() for c in self.changes],
            "old_hashes": self.old_hashes,
            "new_hashes": self.new_hashes,
        }


@dataclass
class VerificationReport:
    """完整的工程防幻觉核验报告与 SHA-256 证据包。"""

    project_name: str
    project_path: str
    overall_status: GateStatus
    release_verdict: str  # 例如 "NOT_AUTHORIZED_FOR_FABRICATION" / "BLOCKED" / "VERIFIED_WITH_CLIENT"
    summary: str
    timestamp_utc: str
    gates: list[GateResult] = field(default_factory=list)
    file_hashes: dict[str, str] = field(default_factory=dict)
    project_stats: dict[str, Any] = field(default_factory=dict)
    eco_report: EcoReport | None = None
    limitations: list[str] = field(default_factory=list)
    bundle_sha256: str = ""
    tool_version: str = "eda-guard/0.1.0"

    @property
    def all_findings(self) -> list[Finding]:
        items: list[Finding] = []
        for gate in self.gates:
            items.extend(gate.findings)
        return items

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_version": self.tool_version,
            "timestamp_utc": self.timestamp_utc,
            "project_name": self.project_name,
            "project_path": self.project_path,
            "overall_status": self.overall_status.value,
            "release_verdict": self.release_verdict,
            "summary": self.summary,
            "project_stats": self.project_stats,
            "gates": [g.to_dict() for g in self.gates],
            "eco_report": self.eco_report.to_dict() if self.eco_report else None,
            "file_hashes": self.file_hashes,
            "limitations": self.limitations,
            "bundle_sha256": self.bundle_sha256,
        }
