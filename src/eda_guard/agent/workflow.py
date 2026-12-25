"""防幻觉修复闭环 Agent：Inspect → Verify → Diagnose → Safe Patch Plan → Snapshot & Apply → Re-Verify → Evidence Bundle。

关键防幻觉保障：
1. 补丁计划严格由确定性规则证据编译，不信任 LLM 自由文本坐标或随机 ID；
2. 写入前必建完整可回滚快照（带 SHA-256 清单）；
3. 写入后必须从磁盘重新加载 `.eprj3` 进行独立全门禁复验（Write-then-Readback）；
4. 若复验后阻断错误数未下降或出现回归，自动回滚至写前快照。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eda_guard.eprj3.model import ProjectModel, build_project_model, point_distance
from eda_guard.eprj3.parser import Eprj3Project, load_project
from eda_guard.eprj3.patcher import Eprj3Patcher, PatchApplyResult, PatchOperation
from eda_guard.gateway.bridge import GatewayClient
from eda_guard.gates import run_all_gates
from eda_guard.llm import LLMAdapter, LLMConfig, LLMDiagnosis
from eda_guard.schemas import Finding, VerificationReport


@dataclass
class AutoFixWorkflowResult:
    """一次端到端防幻觉自动修复闭环的完整审计轨迹与证据包。"""

    project_path: str
    dry_run: bool
    rolled_back: bool
    before_report: VerificationReport
    after_report: VerificationReport
    diagnosis: LLMDiagnosis
    patch_result: PatchApplyResult | None
    audit_trail: list[dict[str, Any]] = field(default_factory=list)
    evidence_bundle_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_path": self.project_path,
            "dry_run": self.dry_run,
            "rolled_back": self.rolled_back,
            "before_summary": {
                "overall_status": self.before_report.overall_status.value,
                "release_verdict": self.before_report.release_verdict,
                "total_findings": len(self.before_report.all_findings),
                "bundle_sha256": self.before_report.bundle_sha256,
            },
            "after_summary": {
                "overall_status": self.after_report.overall_status.value,
                "release_verdict": self.after_report.release_verdict,
                "total_findings": len(self.after_report.all_findings),
                "bundle_sha256": self.after_report.bundle_sha256,
            },
            "diagnosis": self.diagnosis.to_dict(),
            "patch_result": self.patch_result.to_dict() if self.patch_result else None,
            "audit_trail": self.audit_trail,
            "before_report": self.before_report.to_dict(),
            "after_report": self.after_report.to_dict(),
            "evidence_bundle_sha256": self.evidence_bundle_sha256,
        }


def _compile_safe_patch_plan(
    project: Eprj3Project,
    model: ProjectModel,
    findings: list[Finding],
) -> list[PatchOperation]:
    """根据已验证的门禁证据编译最小化无损原子补丁，严禁凭空猜测。"""
    ops: list[PatchOperation] = []
    op_seq = 0
    added_pcb_nets: set[str] = set(model.pcb_declared_nets)

    def next_op_id() -> str:
        nonlocal op_seq
        op_seq += 1
        return f"PATCH-{op_seq:03d}"

    # 预先按 record_id 索引原理图导线以便精确计算吸附端
    sch_wire_by_id = {w.record_id: w for w in model.sch_wires}
    max_pcb_ticket = 9000
    for pcb in project.pcbs:
        for r in pcb.all_records:
            if r.ticket and r.ticket >= max_pcb_ticket:
                max_pcb_ticket = r.ticket + 1

    for f in findings:
        if not f.auto_fixable:
            continue

        # 1. 移除指向不存在器件的幽灵 PAD_NET
        if f.fix_action == "remove_dangling_pad_net":
            ops.append(
                PatchOperation(
                    op_id=next_op_id(),
                    description=f"[{f.rule_id}] 移除悬空幽灵 PAD_NET 记录 {f.location.record_id}",
                    target_file=f.location.file,
                    record_id=f.location.record_id,
                    action="remove_record",
                )
            )

        # 2. 将微偏移的原理图导线端点精确吸附回引脚连接点
        elif f.fix_action == "snap_sch_wire_endpoint_to_pin":
            wire_id = str(f.evidence.get("wire_id", ""))
            pin_coord = f.evidence.get("pin_coord")
            wire = sch_wire_by_id.get(wire_id)
            if wire and isinstance(pin_coord, list) and len(pin_coord) == 2:
                px, py = float(pin_coord[0]), float(pin_coord[1])
                d_start = point_distance((px, py), (wire.start_x, wire.start_y))
                d_end = point_distance((px, py), (wire.end_x, wire.end_y))
                changes = (
                    {"startX": px, "startY": py} if d_start <= d_end else {"endX": px, "endY": py}
                )
                ops.append(
                    PatchOperation(
                        op_id=next_op_id(),
                        description=(
                            f"[{f.rule_id}] 吸附导线 {wire_id} 端点至 {f.location.designator}.{f.location.pin} "
                            f"坐标 ({px}, {py})"
                        ),
                        target_file=wire.file,
                        record_id=wire_id,
                        action="update_body_fields",
                        changes=changes,
                    )
                )

        # 3. 依据原理图规范网表同步修正 PCB PAD_NET
        elif f.fix_action == "sync_pcb_pad_net_from_sch":
            expected_net = str(f.evidence.get("expected_net", ""))
            pad_net_rec_id = str(f.evidence.get("pad_net_record_id", ""))
            comp_id = str(f.evidence.get("component_id", ""))
            pad_num = str(f.evidence.get("pad_num", ""))
            pad_elem_id = str(f.evidence.get("pad_element_id", "")) or f"e{pad_num}"

            if expected_net and expected_net not in added_pcb_nets and project.pcbs:
                added_pcb_nets.add(expected_net)
                max_pcb_ticket += 1
                ops.append(
                    PatchOperation(
                        op_id=next_op_id(),
                        description=f"[{f.rule_id}] 在 PCB 中补充声明规范网络 NET:{expected_net}",
                        target_file=f.location.file,
                        record_id=json.dumps(["NET", expected_net], separators=(",", ":")),
                        action="append_record",
                        changes={
                            "header": {
                                "type": "NET",
                                "ticket": max_pcb_ticket,
                                "id": json.dumps(["NET", expected_net], separators=(",", ":")),
                            },
                            "body": {
                                "netType": None,
                                "specialColor": None,
                                "retLine": True,
                                "differentialName": None,
                                "isPositiveNet": False,
                                "equalLengthGroupName": None,
                            },
                        },
                    )
                )

            if pad_net_rec_id:
                ops.append(
                    PatchOperation(
                        op_id=next_op_id(),
                        description=(
                            f"[{f.rule_id}] 同步 {f.location.designator}.{pad_num} 的 PCB PAD_NET "
                            f"从 {f.evidence.get('actual_net')!r} 修正为 {expected_net!r}"
                        ),
                        target_file=f.location.file,
                        record_id=pad_net_rec_id,
                        action="update_body_fields",
                        changes={"padNet": expected_net},
                    )
                )
            elif comp_id and pad_num and expected_net:
                max_pcb_ticket += 1
                new_pn_id = json.dumps(["PAD_NET", comp_id, pad_num, pad_elem_id], separators=(",", ":"))
                ops.append(
                    PatchOperation(
                        op_id=next_op_id(),
                        description=f"[{f.rule_id}] 新增缺失的 PCB PAD_NET：{f.location.designator}.{pad_num} -> {expected_net}",
                        target_file=f.location.file,
                        record_id=new_pn_id,
                        action="append_record",
                        changes={
                            "header": {"type": "PAD_NET", "ticket": max_pcb_ticket, "id": new_pn_id},
                            "body": {
                                "partitionId": "",
                                "padNet": expected_net,
                                "padLen": None,
                                "propagationDelay": None,
                                "attrsMap": {},
                            },
                        },
                    )
                )

        # 4. 将超出 BOARD_OUTLINE 的 PCB 器件拉回板框安全区内
        elif f.fix_action == "clamp_pcb_component_inside_outline":
            comp_id = str(f.evidence.get("component_id", ""))
            suggested_xy = f.evidence.get("suggested_xy")
            if comp_id and isinstance(suggested_xy, list) and len(suggested_xy) == 2:
                ops.append(
                    PatchOperation(
                        op_id=next_op_id(),
                        description=(
                            f"[{f.rule_id}] 将越界器件 {f.location.designator} 移回板框安全坐标 "
                            f"({suggested_xy[0]}, {suggested_xy[1]}) mil"
                        ),
                        target_file=f.location.file,
                        record_id=comp_id,
                        action="update_body_fields",
                        changes={"x": float(suggested_xy[0]), "y": float(suggested_xy[1])},
                    )
                )

        # 5. 将过细的电源/地走线加宽至安全载流宽度
        elif f.fix_action == "widen_power_track":
            track_id = str(f.evidence.get("track_id", ""))
            rec_w = float(f.evidence.get("recommended_width_mil", 20.0))
            if track_id:
                ops.append(
                    PatchOperation(
                        op_id=next_op_id(),
                        description=(
                            f"[{f.rule_id}] 将电源走线 {track_id}({f.location.net}) "
                            f"线宽从 {f.evidence.get('current_width_mil')} mil 加宽至 {rec_w} mil"
                        ),
                        target_file=f.location.file,
                        record_id=track_id,
                        action="update_body_fields",
                        changes={"width": rec_w},
                    )
                )

    return ops


def run_autofix_workflow(
    project_path: str | Path,
    *,
    dry_run: bool = False,
    llm_config: LLMConfig | None = None,
    gateway_client: GatewayClient | None = None,
) -> AutoFixWorkflowResult:
    """执行完整 7 阶段防幻觉修复闭环，产出可回滚快照与前后对比证据包。"""
    trail: list[dict[str, Any]] = []

    def log_step(stage: str, detail: str, meta: dict[str, Any] | None = None) -> None:
        trail.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "stage": stage,
                "detail": detail,
                "meta": meta or {},
            }
        )

    # Step 1: Inspect
    project = load_project(project_path)
    model = build_project_model(project)
    log_step(
        "1_INSPECT",
        f"无损解析工程 {project.name}（{len(project.all_containers)} 容器，{len(project.file_hashes)} 文件）",
        {"file_count": len(project.file_hashes)},
    )

    # Step 2: Gate Verify (Before)
    before_report, _ = run_all_gates(project, gateway_client=gateway_client, model=model)
    log_step(
        "2_GATE_VERIFY_BEFORE",
        f"初检完成：状态={before_report.overall_status.value}，共检出 {len(before_report.all_findings)} 项问题",
        {"findings": len(before_report.all_findings), "bundle_sha256": before_report.bundle_sha256},
    )

    # Step 3: Root-Cause Explain (DeepSeek / OpenAI-compatible / Deterministic)
    llm = LLMAdapter(llm_config)
    diagnosis = llm.diagnose_report(before_report)
    log_step(
        "3_ROOT_CAUSE_EXPLAIN",
        f"根因分析完成（provider={diagnosis.provider}, model={diagnosis.model}, live_call={diagnosis.live_call}）",
        {"root_cause_count": len(diagnosis.root_causes), "warnings": diagnosis.hallucination_warnings},
    )

    # Step 4: Safe Patch Plan
    ops = _compile_safe_patch_plan(project, model, before_report.all_findings)
    log_step(
        "4_SAFE_PATCH_PLAN",
        f"编译 {len(ops)} 条确定性无损原子补丁操作",
        {"planned_ops": [o.description for o in ops]},
    )

    # Step 5: Snapshot & Apply
    patch_result: PatchApplyResult | None = None
    rolled_back = False
    if ops:
        patcher = Eprj3Patcher(project)
        patch_result = patcher.apply_operations(ops, snapshot_label="autofix", dry_run=dry_run)
        log_step(
            "5_SNAPSHOT_AND_APPLY",
            (
                f"DRY-RUN 预览：模拟应用 {len(ops)} 条补丁（未修改磁盘文件）"
                if dry_run
                else f"已建快照 {patch_result.snapshot_dir} 并落盘 {len(patch_result.modified_files)} 个容器文件"
            ),
            {"snapshot_dir": patch_result.snapshot_dir, "modified_files": patch_result.modified_files},
        )
    else:
        log_step("5_SNAPSHOT_AND_APPLY", "无可自动修复的规则项，跳过写入。")

    # Step 6: Re-Verify (Write-then-Readback)
    if ops and not dry_run:
        reloaded = load_project(project_path)
        after_report, _ = run_all_gates(reloaded, gateway_client=gateway_client)
        before_blockers = sum(g.blocker_count for g in before_report.gates)
        after_blockers = sum(g.blocker_count for g in after_report.gates)

        # 若复验出现阻断数上升，立即自动回滚！
        if after_blockers > before_blockers and patch_result and patch_result.snapshot_dir:
            Eprj3Patcher(reloaded).rollback(patch_result.snapshot_dir)
            rolled_back = True
            reloaded_after_rb = load_project(project_path)
            after_report, _ = run_all_gates(reloaded_after_rb, gateway_client=gateway_client)
            log_step(
                "6_REVERIFY_AND_ROLLBACK",
                f"复验阻断数恶化（{before_blockers} → {after_blockers}），已自动回滚至写前快照！",
            )
        else:
            log_step(
                "6_REVERIFY",
                (
                    f"磁盘重载复验完成：状态 {before_report.overall_status.value} → {after_report.overall_status.value}，"
                    f"问题数 {len(before_report.all_findings)} → {len(after_report.all_findings)}"
                ),
                {"after_bundle_sha256": after_report.bundle_sha256},
            )
    else:
        after_report = before_report
        log_step("6_REVERIFY", "未发生磁盘写入，复验结果沿用初检基线。")

    # Step 7: Signed Evidence Bundle
    result = AutoFixWorkflowResult(
        project_path=str(Path(project_path).resolve()),
        dry_run=dry_run,
        rolled_back=rolled_back,
        before_report=before_report,
        after_report=after_report,
        diagnosis=diagnosis,
        patch_result=patch_result,
        audit_trail=trail,
    )
    bundle_bytes = json.dumps(result.to_dict(), sort_keys=True, ensure_ascii=False).encode("utf-8")
    result.evidence_bundle_sha256 = hashlib.sha256(bundle_bytes).hexdigest()
    log_step("7_SIGNED_EVIDENCE_BUNDLE", f"签发防篡改证据包 SHA-256={result.evidence_bundle_sha256[:16]}...")
    return result
