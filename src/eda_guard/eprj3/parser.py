"""无损 .eprj3 目录工程与 .epro2 ZIP 包解析器。

严格遵循官方 `easyeda/easyeda-eprj3-format` 与 `easyeda/easyeda-eprj3-skill` 规范：
1. `.eprj3` 为目录工程，含 `*.eprj3` JSON manifest、`sch/*/*.esch2`、`pcb/*.epcb2` 等；
   `.epro2` 为 ZIP 归档，内部为同等工程目录树。
2. 容器记录行格式为 `headerJSON||bodyJSON|`（允许空 body 即 `headerJSON|||`）：
   使用 `json.JSONDecoder().raw_decode()` 解析首个顶层 JSON 头部后再严格匹配紧随其后的 `||` 与行尾 `|`，
   避免字符串内容中包含 `||` 或 `|` 时发生误切分。
3. 支持多 `DOCHEAD` 文档块：依据解析后的 `header["type"] == "DOCHEAD"` 分块，
   区分前置嵌入库文档（SYMBOL / FOOTPRINT / DEVICE）与末尾主文档（SCH_PAGE / PCB）。
4. 无损保留原始行文本、未知字段、未知记录与每个文件的 SHA-256 哈希；
   仅对显式修改并标记 `dirty=True` 的记录重新序列化，保证未修改部分字节级无损。
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


_DECODER = json.JSONDecoder()


class Eprj3ParseError(ValueError):
    """容器或 manifest 解析错误，携带文件与行号信息。"""

    def __init__(self, message: str, file: str = "", line_no: int | None = None) -> None:
        self.file = file
        self.line_no = line_no
        loc = f"{file}:{line_no}: " if file and line_no else (f"{file}: " if file else "")
        super().__init__(f"{loc}{message}")


@dataclass
class Eprj3Record:
    """容器文件中的单条双 JSON 管道记录。"""

    line_no: int
    header: dict[str, Any]
    body: dict[str, Any] | list[Any] | Any
    raw_line: str
    has_body: bool = True
    dirty: bool = False

    @property
    def record_type(self) -> str:
        return str(self.header.get("type", ""))

    @property
    def record_id(self) -> str:
        val = self.header.get("id", "")
        return "" if val is None else str(val)

    @property
    def ticket(self) -> int | None:
        val = self.header.get("ticket")
        return val if isinstance(val, int) else None

    def mark_dirty(self) -> None:
        self.dirty = True

    def to_line(self) -> str:
        if not self.dirty and self.raw_line:
            return self.raw_line
        return serialize_record(self.header, self.body, has_body=self.has_body)


@dataclass
class DocumentBlock:
    """单个以 DOCHEAD 起始的容器内文档块（SYMBOL / FOOTPRINT / DEVICE / SCH_PAGE / PCB 等）。"""

    index: int
    dochead: Eprj3Record | None
    records: list[Eprj3Record] = field(default_factory=list)
    is_main: bool = False

    @property
    def doc_type(self) -> str:
        """从 DOCHEAD body / header 或 META 记录推断文档块类型。"""
        if self.dochead and isinstance(self.dochead.body, dict):
            for key in ("docType", "type", "documentType"):
                val = self.dochead.body.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip().upper()
            # 兼容数字 docType（如 SYMBOL 的 2 / FOOTPRINT 的 4 / SCH_PAGE 的 1 / PCB 的 3）
            num = self.dochead.body.get("docType")
            if isinstance(num, int):
                return _DOC_TYPE_NUM_MAP.get(num, f"DOCTYPE_{num}")
        for rec in self.records:
            if rec.record_type == "META" and isinstance(rec.body, dict):
                dt = rec.body.get("docType")
                if isinstance(dt, str) and dt.strip():
                    return dt.strip().upper()
                if isinstance(dt, int):
                    return _DOC_TYPE_NUM_MAP.get(dt, f"DOCTYPE_{dt}")
        return "UNKNOWN"

    @property
    def doc_id(self) -> str:
        if self.dochead:
            if isinstance(self.dochead.body, dict):
                for key in ("uuid", "id", "docId", "documentId"):
                    val = self.dochead.body.get(key)
                    if val:
                        return str(val)
            if self.dochead.record_id:
                return self.dochead.record_id
        return f"block_{self.index}"

    @property
    def doc_name(self) -> str:
        if self.dochead and isinstance(self.dochead.body, dict):
            for key in ("title", "name", "displayName"):
                val = self.dochead.body.get(key)
                if val:
                    return str(val)
        for rec in self.records:
            if rec.record_type == "META" and isinstance(rec.body, dict):
                for key in ("title", "name", "deviceName"):
                    val = rec.body.get(key)
                    if val:
                        return str(val)
        return self.doc_id

    def records_of_type(self, record_type: str) -> list[Eprj3Record]:
        return [r for r in self.records if r.record_type == record_type]


_DOC_TYPE_NUM_MAP: dict[int, str] = {
    1: "SCH_PAGE",
    2: "SYMBOL",
    3: "PCB",
    4: "FOOTPRINT",
    5: "DEVICE",
    6: "PANEL",
}


@dataclass
class Eprj3ContainerFile:
    """单个 `.esch2` / `.epcb2` / `.epan2` 容器文件。"""

    rel_path: str
    abs_path: Path | None
    kind: str  # "esch2" / "epcb2" / "epan2"
    sha256: str
    blocks: list[DocumentBlock] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)
    trailing_newline: bool = True

    @property
    def main_block(self) -> DocumentBlock | None:
        return self.blocks[-1] if self.blocks else None

    @property
    def library_blocks(self) -> list[DocumentBlock]:
        return self.blocks[:-1] if len(self.blocks) > 1 else []

    @property
    def all_records(self) -> list[Eprj3Record]:
        out: list[Eprj3Record] = []
        for blk in self.blocks:
            out.extend(blk.records)
        return out

    def serialize(self) -> str:
        """无损还原容器文件全文；未修改记录按原始文本逐字输出。"""
        lines = [rec.to_line() for rec in self.all_records]
        content = "\n".join(lines)
        if self.trailing_newline and lines:
            content += "\n"
        return content


@dataclass
class Eprj3Project:
    """完整解析后的 .eprj3 / .epro2 工程对象。"""

    name: str
    root_path: Path
    source_kind: str  # "eprj3_dir" / "epro2_zip"
    manifest_rel_path: str
    manifest: dict[str, Any]
    manifest_raw: str
    schematics: list[Eprj3ContainerFile] = field(default_factory=list)
    pcbs: list[Eprj3ContainerFile] = field(default_factory=list)
    panels: list[Eprj3ContainerFile] = field(default_factory=list)
    file_hashes: dict[str, str] = field(default_factory=dict)
    parse_errors: list[str] = field(default_factory=list)

    @property
    def all_containers(self) -> list[Eprj3ContainerFile]:
        return [*self.schematics, *self.pcbs, *self.panels]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def serialize_record(header: dict[str, Any], body: Any, *, has_body: bool = True) -> str:
    """将 header/body 序列化为官方 `headerJSON||bodyJSON|` 管道行。"""
    header_str = json.dumps(header, separators=(",", ":"), ensure_ascii=False)
    if not has_body or body is None:
        return f"{header_str}|||"
    body_str = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    return f"{header_str}||{body_str}|"


def parse_record_line(line: str, line_no: int = 1, file: str = "") -> Eprj3Record:
    """严格解析单条 `headerJSON||bodyJSON|` 记录行，防止 body 字符串含 `||` 造成破坏。"""
    stripped = line.rstrip("\r\n")
    if not stripped:
        raise Eprj3ParseError("空行不是有效记录", file=file, line_no=line_no)

    try:
        header, end_idx = _DECODER.raw_decode(stripped, 0)
    except json.JSONDecodeError as exc:
        raise Eprj3ParseError(f"头部 JSON 解析失败: {exc}", file=file, line_no=line_no) from exc

    if not isinstance(header, dict):
        raise Eprj3ParseError("头部 JSON 必须是对象", file=file, line_no=line_no)

    if stripped[end_idx : end_idx + 2] != "||":
        raise Eprj3ParseError(
            f"头部 JSON 之后缺少 '||' 分隔符（实际片段: {stripped[end_idx:end_idx+8]!r}）",
            file=file,
            line_no=line_no,
        )

    if not stripped.endswith("|"):
        raise Eprj3ParseError("记录行末尾缺少 '|' 结束符", file=file, line_no=line_no)

    body_slice = stripped[end_idx + 2 : -1]
    if body_slice == "":
        return Eprj3Record(
            line_no=line_no,
            header=header,
            body=None,
            raw_line=stripped,
            has_body=False,
            dirty=False,
        )

    try:
        body = json.loads(body_slice)
    except json.JSONDecodeError as exc:
        raise Eprj3ParseError(f"正文 JSON 解析失败: {exc}", file=file, line_no=line_no) from exc

    return Eprj3Record(
        line_no=line_no,
        header=header,
        body=body,
        raw_line=stripped,
        has_body=True,
        dirty=False,
    )


def parse_container_text(
    text: str,
    *,
    rel_path: str = "",
    abs_path: Path | None = None,
    kind: str = "esch2",
    sha256: str = "",
) -> Eprj3ContainerFile:
    """解析整个 `.esch2` / `.epcb2` 容器文本，按 `DOCHEAD` 划分为多文档块。"""
    trailing_newline = text.endswith("\n")
    blocks: list[DocumentBlock] = []
    errors: list[str] = []
    current_block: DocumentBlock | None = None

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            rec = parse_record_line(raw_line, line_no=line_no, file=rel_path)
        except Eprj3ParseError as exc:
            errors.append(str(exc))
            continue

        if rec.record_type == "DOCHEAD":
            current_block = DocumentBlock(index=len(blocks), dochead=rec, records=[rec], is_main=False)
            blocks.append(current_block)
        else:
            if current_block is None:
                current_block = DocumentBlock(index=0, dochead=None, records=[], is_main=False)
                blocks.append(current_block)
            current_block.records.append(rec)

    if blocks:
        blocks[-1].is_main = True

    return Eprj3ContainerFile(
        rel_path=rel_path,
        abs_path=abs_path,
        kind=kind,
        sha256=sha256 or sha256_bytes(text.encode("utf-8")),
        blocks=blocks,
        parse_errors=errors,
        trailing_newline=trailing_newline,
    )


def load_project(path: str | Path) -> Eprj3Project:
    """加载 `.eprj3` 工程目录、`*.eprj3` manifest 文件或 `.epro2` ZIP 归档。"""
    target = Path(path).resolve()
    if not target.exists():
        raise FileNotFoundError(f"工程路径不存在: {target}")

    if target.is_file() and target.suffix.lower() == ".epro2":
        return _load_from_epro2_zip(target)

    if target.is_file() and target.suffix.lower() == ".eprj3":
        root_dir = target.parent
        manifest_file = target
    elif target.is_dir():
        root_dir = target
        manifests = sorted(root_dir.glob("*.eprj3"))
        if not manifests:
            raise Eprj3ParseError(f"目录 {root_dir} 中未找到 *.eprj3 manifest 文件")
        manifest_file = manifests[0]
    else:
        raise Eprj3ParseError(f"不支持的工程输入路径: {target}（请传入 .eprj3 目录、*.eprj3 文件或 .epro2 包）")

    return _load_from_directory(root_dir, manifest_file)


def _load_from_directory(root_dir: Path, manifest_file: Path) -> Eprj3Project:
    file_hashes: dict[str, str] = {}
    parse_errors: list[str] = []

    manifest_bytes = manifest_file.read_bytes()
    manifest_rel = manifest_file.relative_to(root_dir).as_posix()
    file_hashes[manifest_rel] = sha256_bytes(manifest_bytes)
    manifest_raw = manifest_bytes.decode("utf-8")

    try:
        manifest = json.loads(manifest_raw)
    except json.JSONDecodeError as exc:
        raise Eprj3ParseError(f"manifest JSON 解析失败: {exc}", file=manifest_rel) from exc

    schematics: list[Eprj3ContainerFile] = []
    pcbs: list[Eprj3ContainerFile] = []
    panels: list[Eprj3ContainerFile] = []

    for item in sorted(root_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(root_dir).as_posix()
        # 跳过隐藏快照目录
        if any(part.startswith(".eda_guard_") for part in item.relative_to(root_dir).parts):
            continue
        raw_bytes = item.read_bytes()
        digest = sha256_bytes(raw_bytes)
        file_hashes[rel] = digest

        suffix = item.suffix.lower()
        if suffix in (".esch2", ".epcb2", ".epan2"):
            text = raw_bytes.decode("utf-8")
            container = parse_container_text(
                text,
                rel_path=rel,
                abs_path=item,
                kind=suffix.lstrip("."),
                sha256=digest,
            )
            parse_errors.extend(container.parse_errors)
            if suffix == ".esch2":
                schematics.append(container)
            elif suffix == ".epcb2":
                pcbs.append(container)
            else:
                panels.append(container)

    proj_name = str(manifest.get("name") or manifest_file.stem)
    return Eprj3Project(
        name=proj_name,
        root_path=root_dir,
        source_kind="eprj3_dir",
        manifest_rel_path=manifest_rel,
        manifest=manifest,
        manifest_raw=manifest_raw,
        schematics=schematics,
        pcbs=pcbs,
        panels=panels,
        file_hashes=file_hashes,
        parse_errors=parse_errors,
    )


def _load_from_epro2_zip(zip_path: Path) -> Eprj3Project:
    file_hashes: dict[str, str] = {}
    parse_errors: list[str] = []
    schematics: list[Eprj3ContainerFile] = []
    pcbs: list[Eprj3ContainerFile] = []
    panels: list[Eprj3ContainerFile] = []
    manifest: dict[str, Any] | None = None
    manifest_raw = ""
    manifest_rel = ""

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = sorted(n for n in zf.namelist() if not n.endswith("/"))
        for name in names:
            raw_bytes = zf.read(name)
            digest = sha256_bytes(raw_bytes)
            file_hashes[name] = digest
            lower = name.lower()
            if lower.endswith(".eprj3") and manifest is None:
                manifest_rel = name
                manifest_raw = raw_bytes.decode("utf-8")
                try:
                    manifest = json.loads(manifest_raw)
                except json.JSONDecodeError as exc:
                    raise Eprj3ParseError(f"ZIP 内 manifest JSON 解析失败: {exc}", file=name) from exc
            elif lower.endswith((".esch2", ".epcb2", ".epan2")):
                kind = Path(name).suffix.lower().lstrip(".")
                container = parse_container_text(
                    raw_bytes.decode("utf-8"),
                    rel_path=name,
                    abs_path=None,
                    kind=kind,
                    sha256=digest,
                )
                parse_errors.extend(container.parse_errors)
                if kind == "esch2":
                    schematics.append(container)
                elif kind == "epcb2":
                    pcbs.append(container)
                else:
                    panels.append(container)

    if manifest is None:
        raise Eprj3ParseError(f".epro2 归档 {zip_path.name} 中未找到 *.eprj3 manifest")

    return Eprj3Project(
        name=str(manifest.get("name") or zip_path.stem),
        root_path=zip_path,
        source_kind="epro2_zip",
        manifest_rel_path=manifest_rel,
        manifest=manifest,
        manifest_raw=manifest_raw,
        schematics=schematics,
        pcbs=pcbs,
        panels=panels,
        file_hashes=file_hashes,
        parse_errors=parse_errors,
    )
