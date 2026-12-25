"""Gate L1：.eprj3 工程结构、manifest 一致性、DOCHEAD 与记录引用完整性校验。"""

from __future__ import annotations

from eda_guard.eprj3.model import ProjectModel
from eda_guard.schemas import Finding, GateResult, GateStatus, LocationRef, Severity


def run_l1_structure_gate(model: ProjectModel) -> GateResult:
    findings: list[Finding] = []
    project = model.project
    manifest = project.manifest

    # 1. Manifest 基本字段与 profile 一致性检查
    for req_key in ("name", "format", "profile"):
        if req_key not in manifest:
            findings.append(
                Finding(
                    rule_id="L1-MANIFEST-001",
                    gate="L1",
                    severity=Severity.BLOCKER,
                    title=f"Manifest 缺少必需键 `{req_key}`",
                    message=f"{project.manifest_rel_path} 中缺少标准 .eprj3 字段 `{req_key}`。",
                    location=LocationRef(file=project.manifest_rel_path),
                    suggestion=f"补全 {project.manifest_rel_path} 中的 `{req_key}` 字段并校验官方格式。",
                )
            )

    profile = manifest.get("profile") if isinstance(manifest.get("profile"), dict) else {}
    declared_sheets = profile.get("sheets") if isinstance(profile.get("sheets"), dict) else {}
    declared_pcbs = profile.get("pcbs") if isinstance(profile.get("pcbs"), dict) else {}

    if declared_sheets and not project.schematics:
        findings.append(
            Finding(
                rule_id="L1-MANIFEST-002",
                gate="L1",
                severity=Severity.BLOCKER,
                title="Manifest 声明了原理图图页但工程目录中无 .esch2 文件",
                message=f"profile.sheets 声明了 {len(declared_sheets)} 张图页，但未在目录树中找到任何 .esch2 文件。",
                location=LocationRef(file=project.manifest_rel_path),
                evidence={"declared_sheets": list(declared_sheets.keys())},
                suggestion="检查 sch/ 目录是否遗漏提交或与 manifest UUID 不一致。",
            )
        )

    if declared_pcbs and not project.pcbs:
        findings.append(
            Finding(
                rule_id="L1-MANIFEST-003",
                gate="L1",
                severity=Severity.BLOCKER,
                title="Manifest 声明了 PCB 但工程目录中无 .epcb2 文件",
                message=f"profile.pcbs 声明了 {len(declared_pcbs)} 块 PCB，但未在目录树中找到任何 .epcb2 文件。",
                location=LocationRef(file=project.manifest_rel_path),
                evidence={"declared_pcbs": list(declared_pcbs.keys())},
                suggestion="检查 pcb/ 目录是否遗漏 .epcb2 容器文件。",
            )
        )

    # 2. 容器解析错误
    for err in project.parse_errors:
        findings.append(
            Finding(
                rule_id="L1-PARSE-001",
                gate="L1",
                severity=Severity.BLOCKER,
                title="容器记录行语法错误",
                message=err,
                location=LocationRef(file=project.manifest_rel_path),
                suggestion="修复畸形的 headerJSON||bodyJSON| 管道行。",
            )
        )

    # 3. DOCHEAD 完整性与文档块内重复 ID 检查
    expected_main = {"esch2": "SCH_PAGE", "epcb2": "PCB", "epan2": "PANEL"}
    total_records = 0
    total_blocks = 0

    for container in project.all_containers:
        total_blocks += len(container.blocks)
        if not container.blocks or container.main_block is None:
            findings.append(
                Finding(
                    rule_id="L1-DOCHEAD-001",
                    gate="L1",
                    severity=Severity.BLOCKER,
                    title="容器文件不包含任何文档块",
                    message=f"{container.rel_path} 为空或缺少 DOCHEAD 记录。",
                    location=LocationRef(file=container.rel_path),
                    suggestion="确保容器以合法 DOCHEAD 开始且末尾包含主文档块。",
                )
            )
            continue

        main_blk = container.main_block
        exp_type = expected_main.get(container.kind)
        if exp_type and main_blk.doc_type != exp_type:
            findings.append(
                Finding(
                    rule_id="L1-DOCHEAD-002",
                    gate="L1",
                    severity=Severity.HIGH,
                    title="容器末尾主文档类型不匹配",
                    message=(
                        f"{container.rel_path} 末尾主文档 docType={main_blk.doc_type!r}，"
                        f"但 .{container.kind} 期望末尾主文档为 {exp_type!r}。"
                    ),
                    location=LocationRef(
                        file=container.rel_path,
                        doc_type=main_blk.doc_type,
                        doc_id=main_blk.doc_id,
                        line_no=main_blk.dochead.line_no if main_blk.dochead else None,
                    ),
                    suggestion="将主文档块放置在容器末尾，库文档块前置。",
                )
            )

        for blk in container.blocks:
            seen_ids: dict[str, int] = {}
            for rec in blk.records:
                total_records += 1
                if not rec.record_type:
                    findings.append(
                        Finding(
                            rule_id="L1-RECORD-001",
                            gate="L1",
                            severity=Severity.HIGH,
                            title="记录头部缺少 type 字段",
                            message=f"{container.rel_path}:{rec.line_no} 记录头部未声明 type。",
                            location=LocationRef(file=container.rel_path, line_no=rec.line_no),
                        )
                    )
                if rec.record_id:
                    if rec.record_id in seen_ids:
                        findings.append(
                            Finding(
                                rule_id="L1-ID-001",
                                gate="L1",
                                severity=Severity.HIGH,
                                title="同一文档块内出现重复记录 ID",
                                message=(
                                    f"{container.rel_path} 文档块 {blk.doc_type}({blk.doc_id}) 中 "
                                    f"id={rec.record_id!r} 在第 {seen_ids[rec.record_id]} 与 {rec.line_no} 行重复。"
                                ),
                                location=LocationRef(
                                    file=container.rel_path,
                                    doc_type=blk.doc_type,
                                    doc_id=blk.doc_id,
                                    record_type=rec.record_type,
                                    record_id=rec.record_id,
                                    line_no=rec.line_no,
                                ),
                                suggestion="为重复记录分配唯一 ID，避免客户端加载覆盖。",
                            )
                        )
                    else:
                        seen_ids[rec.record_id] = rec.line_no

    # 4. 悬空引用检查（LINE.lineGroup / ATTR.parentId / PAD_NET.componentId）
    for ref in model.dangling_references:
        is_dangling_pad_net = ref["record_type"] == "PAD_NET"
        findings.append(
            Finding(
                rule_id="L1-REF-001",
                gate="L1",
                severity=Severity.BLOCKER,
                title=f"悬空引用：{ref['record_type']}.{ref['target_field']} 指向不存在对象",
                message=(
                    f"{ref['file']}:{ref['line_no']} 的 {ref['record_type']}({ref['record_id']}) "
                    f"引用了不存在的 {ref['target_field']}={ref['missing_id']!r}。"
                ),
                location=LocationRef(
                    file=ref["file"],
                    doc_type=ref["doc_type"],
                    record_type=ref["record_type"],
                    record_id=ref["record_id"],
                    line_no=ref["line_no"],
                ),
                evidence=ref,
                suggestion=(
                    "移除指向已删除器件的幽灵 PAD_NET 记录。"
                    if is_dangling_pad_net
                    else f"修复 {ref['target_field']} 引用或补全缺失的父级记录。"
                ),
                auto_fixable=is_dangling_pad_net,
                fix_action="remove_dangling_pad_net" if is_dangling_pad_net else "",
            )
        )

    status = GateStatus.FAIL if any(f.severity in (Severity.BLOCKER, Severity.HIGH) for f in findings) else GateStatus.PASS
    summary = (
        f"结构与引用完整性通过：共解析 {len(project.all_containers)} 个容器、{total_blocks} 个文档块、{total_records} 条记录，无悬空引用。"
        if status == GateStatus.PASS
        else f"结构与引用完整性检出 {len(findings)} 项异常（含悬空引用或容器结构损坏）。"
    )
    return GateResult(
        gate_id="L1",
        name="结构与引用完整性门禁",
        status=status,
        summary=summary,
        findings=findings,
        metrics={
            "containers": len(project.all_containers),
            "document_blocks": total_blocks,
            "total_records": total_records,
            "dangling_references": len(model.dangling_references),
            "tracked_files": len(project.file_hashes),
        },
    )
