"""无损 .eprj3 / .epro2 解析器与快照补丁器单元测试。"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from eda_guard.eprj3.model import build_project_model
from eda_guard.eprj3.parser import load_project, parse_container_text, parse_record_line
from eda_guard.eprj3.patcher import Eprj3Patcher, PatchOperation


CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def test_parse_record_with_embedded_pipes_and_empty_body() -> None:
    """正文字符串内部包含 || 和 | 时不能破坏解析，且支持空正文 header|||。"""
    line = '{"type":"ATTR","ticket":10,"id":"a1"}||{"key":"Note","value":"A||B|C","parentId":"c1"}|'
    rec = parse_record_line(line, line_no=1, file="test.esch2")
    assert rec.record_type == "ATTR"
    assert rec.record_id == "a1"
    assert rec.body["value"] == "A||B|C"
    assert rec.to_line() == line

    empty_line = '{"type":"ATTR","ticket":11,"id":"a2"}|||'
    empty_rec = parse_record_line(empty_line, line_no=2, file="test.esch2")
    assert empty_rec.has_body is False
    assert empty_rec.body is None
    assert empty_rec.to_line() == empty_line


def test_multi_dochead_and_lossless_roundtrip() -> None:
    """加载真实 Case 1 目录并验证每个容器的序列化结果字节级无损。"""
    proj = load_project(CASES_DIR / "case1_555_typec_breather")
    assert proj.name == "case1_555_typec_breather"
    assert proj.source_kind == "eprj3_dir"
    assert len(proj.schematics) == 1
    assert len(proj.pcbs) == 1

    # 前置库块 + 末尾主文档
    sch = proj.schematics[0]
    assert len(sch.library_blocks) >= 4
    assert sch.main_block is not None and sch.main_block.doc_type == "SCH_PAGE"
    assert sch.serialize() == sch.abs_path.read_text(encoding="utf-8")

    pcb = proj.pcbs[0]
    assert len(pcb.library_blocks) >= 4
    assert pcb.main_block is not None and pcb.main_block.doc_type == "PCB"
    assert pcb.serialize() == pcb.abs_path.read_text(encoding="utf-8")


def test_epro2_zip_archive_loading(tmp_path: Path) -> None:
    """将 .eprj3 目录打包为 .epro2 ZIP 归档后应能等价解析。"""
    src_dir = CASES_DIR / "case1_555_typec_breather"
    epro2 = tmp_path / "case1.epro2"
    with zipfile.ZipFile(epro2, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(src_dir.rglob("*")):
            if item.is_file():
                zf.write(item, arcname=item.relative_to(src_dir).as_posix())

    proj = load_project(epro2)
    assert proj.source_kind == "epro2_zip"
    model = build_project_model(proj)
    assert len(model.sch_components) == 9
    assert len(model.pcb_components) == 9
    assert model.board_outline is not None
    assert model.board_outline.width_mil == 1600.0
    assert model.board_outline.height_mil == 1000.0


def test_official_poly_rect_outline_parsing() -> None:
    """验证官方 easyeda-eprj3-format 真实 POLY(BOARD_OUTLINE) 矩形路径 ['R', 0, 940, 1475, 940, 0, 0]。"""
    text = (
        '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"p1"}|\n'
        '{"type":"POLY","ticket":1534,"id":"06bf"}||{"layerId":11,"path":["R",0,940,1475,940,0,0],"polyType":"BOARD_OUTLINE"}|\n'
    )
    container = parse_container_text(text, rel_path="pcb/PCB1.epcb2", kind="epcb2")
    assert container.main_block is not None
    assert container.main_block.doc_type == "PCB"
    assert len(container.parse_errors) == 0


def test_patcher_lossless_edit_and_snapshot_rollback(tmp_path: Path) -> None:
    """补丁器写前必建快照、仅改目标行，并支持精确回滚还原 SHA-256。"""
    work_dir = tmp_path / "case1_copy"
    shutil.copytree(CASES_DIR / "case1_555_typec_breather", work_dir)
    proj = load_project(work_dir)
    orig_pcb_lines = (work_dir / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8").splitlines()
    orig_hash = proj.file_hashes["pcb/PCB1.epcb2"]

    patcher = Eprj3Patcher(proj)
    op = PatchOperation(
        op_id="PATCH-TEST-1",
        description="加宽单条 VBUS 走线",
        target_file="pcb/PCB1.epcb2",
        record_id="trk_1_VBUS",
        action="update_body_fields",
        changes={"width": 30.0},
    )
    res = patcher.apply_operations([op], snapshot_label="unit")
    assert Path(res.snapshot_dir).is_dir()
    assert res.modified_files == ["pcb/PCB1.epcb2"]

    new_pcb_lines = (work_dir / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8").splitlines()
    diffs = [i for i, (a, b) in enumerate(zip(orig_pcb_lines, new_pcb_lines)) if a != b]
    assert len(diffs) == 1  # 未修改行字节级零改动

    restored = patcher.rollback(res.snapshot_dir)
    assert "pcb/PCB1.epcb2" in restored
    reloaded = load_project(work_dir)
    assert reloaded.file_hashes["pcb/PCB1.epcb2"] == orig_hash
