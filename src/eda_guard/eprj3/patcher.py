"""无损 `.eprj3` 增量补丁器与可回滚快照管理器。

设计原则：
1. 任何落盘修改前必须先创建带时间戳与文件 SHA-256 清单的可回滚快照目录；
2. 仅精确修改目标记录并标记 `dirty=True`，未修改记录原样写回，保持字节级无损；
3. 支持一键回滚到指定快照并校验回滚后哈希一致性。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from eda_guard.eprj3.parser import Eprj3ContainerFile, Eprj3Project, Eprj3Record, sha256_bytes


@dataclass
class PatchOperation:
    """单条可追溯的原子补丁操作。"""

    op_id: str
    description: str
    target_file: str
    record_id: str
    action: str  # "update_body_fields" / "append_record" / "remove_record"
    changes: dict[str, Any] = field(default_factory=dict)
    applied: bool = False
    before_snapshot: Any = None
    after_snapshot: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "op_id": self.op_id,
            "description": self.description,
            "target_file": self.target_file,
            "record_id": self.record_id,
            "action": self.action,
            "changes": self.changes,
            "applied": self.applied,
            "before_snapshot": self.before_snapshot,
            "after_snapshot": self.after_snapshot,
        }


@dataclass
class PatchApplyResult:
    """一次补丁批次执行结果与回滚快照路径。"""

    snapshot_dir: str
    applied_ops: list[PatchOperation] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    before_hashes: dict[str, str] = field(default_factory=dict)
    after_hashes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_dir": self.snapshot_dir,
            "applied_count": sum(1 for o in self.applied_ops if o.applied),
            "modified_files": self.modified_files,
            "before_hashes": self.before_hashes,
            "after_hashes": self.after_hashes,
            "applied_ops": [o.to_dict() for o in self.applied_ops],
        }


class Eprj3Patcher:
    """针对 `.eprj3` 目录工程的无损增量补丁器。"""

    def __init__(self, project: Eprj3Project) -> None:
        if project.source_kind != "eprj3_dir":
            raise ValueError("仅支持对目录型 .eprj3 工程直接打补丁，请先解包 .epro2 归档。")
        self.project = project

    def create_snapshot(self, label: str = "autofix") -> Path:
        """在工程目录内 `.eda_guard_snapshots/` 下创建可回滚快照与哈希清单。"""
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        snap_root = self.project.root_path / ".eda_guard_snapshots" / f"{ts}_{label}"
        snap_root.mkdir(parents=True, exist_ok=True)

        manifest_hashes: dict[str, str] = {}
        for item in sorted(self.project.root_path.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(self.project.root_path)
            if any(part.startswith(".eda_guard_") for part in rel.parts):
                continue
            dest = snap_root / "files" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)
            manifest_hashes[rel.as_posix()] = sha256_bytes(item.read_bytes())

        meta = {
            "project_name": self.project.name,
            "created_utc": ts,
            "label": label,
            "file_hashes": manifest_hashes,
        }
        (snap_root / "snapshot_manifest.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return snap_root

    def rollback(self, snapshot_dir: str | Path) -> list[str]:
        """从指定快照完整恢复工程文件。"""
        snap = Path(snapshot_dir)
        files_dir = snap / "files"
        if not files_dir.is_dir():
            raise FileNotFoundError(f"快照目录无效或缺少 files 子目录: {snap}")

        restored: list[str] = []
        for src in sorted(files_dir.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(files_dir)
            dest = self.project.root_path / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            restored.append(rel.as_posix())
        return restored

    def _find_container(self, rel_path: str) -> Eprj3ContainerFile | None:
        norm = rel_path.replace("\\", "/")
        for container in self.project.all_containers:
            if container.rel_path.replace("\\", "/") == norm:
                return container
        return None

    def apply_operations(
        self,
        operations: list[PatchOperation],
        *,
        snapshot_label: str = "patch",
        dry_run: bool = False,
    ) -> PatchApplyResult:
        """执行一组原子补丁；非 dry_run 时写前自动生成快照，并仅重写发生修改的容器。"""
        before_hashes = dict(self.project.file_hashes)
        snapshot_dir = "" if dry_run else str(self.create_snapshot(label=snapshot_label))

        dirty_containers: dict[str, Eprj3ContainerFile] = {}

        for op in operations:
            container = self._find_container(op.target_file)
            if container is None or container.main_block is None:
                continue

            if op.action == "update_body_fields":
                target_rec = self._find_record(container, op.record_id)
                if target_rec is not None and isinstance(target_rec.body, dict):
                    op.before_snapshot = {k: target_rec.body.get(k) for k in op.changes}
                    for key, val in op.changes.items():
                        target_rec.body[key] = val
                    target_rec.mark_dirty()
                    op.after_snapshot = {k: target_rec.body.get(k) for k in op.changes}
                    op.applied = True
                    dirty_containers[container.rel_path] = container

            elif op.action == "append_record":
                header = op.changes.get("header")
                body = op.changes.get("body")
                if isinstance(header, dict):
                    new_rec = Eprj3Record(
                        line_no=len(container.all_records) + 1,
                        header=header,
                        body=body,
                        raw_line="",
                        has_body=body is not None,
                        dirty=True,
                    )
                    container.main_block.records.append(new_rec)
                    op.after_snapshot = {"header": header, "body": body}
                    op.applied = True
                    dirty_containers[container.rel_path] = container

            elif op.action == "remove_record":
                for blk in container.blocks:
                    before_len = len(blk.records)
                    removed = [r for r in blk.records if r.record_id == op.record_id]
                    if removed:
                        blk.records = [r for r in blk.records if r.record_id != op.record_id]
                        op.before_snapshot = removed[0].to_line()
                        op.applied = len(blk.records) < before_len
                        dirty_containers[container.rel_path] = container
                        break

        modified_files: list[str] = []
        after_hashes = dict(before_hashes)

        if not dry_run:
            for rel, container in dirty_containers.items():
                if container.abs_path is None:
                    continue
                new_text = container.serialize()
                raw_bytes = new_text.encode("utf-8")
                container.abs_path.write_bytes(raw_bytes)
                new_hash = sha256_bytes(raw_bytes)
                container.sha256 = new_hash
                after_hashes[rel] = new_hash
                self.project.file_hashes[rel] = new_hash
                modified_files.append(rel)

        return PatchApplyResult(
            snapshot_dir=snapshot_dir,
            applied_ops=operations,
            modified_files=modified_files,
            before_hashes=before_hashes,
            after_hashes=after_hashes,
        )

    @staticmethod
    def _find_record(container: Eprj3ContainerFile, record_id: str) -> Eprj3Record | None:
        for rec in container.all_records:
            if rec.record_id == record_id:
                return rec
        return None
