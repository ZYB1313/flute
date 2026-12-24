"""Excel / CSV → paginated markdown tables for self-built libraries (v3.6.0).

表格在本地读，不交给视觉模型：单元格的值本来就是准确的，转写只会引入错误。每一页重复
一次表头，这样建库时无论从哪里切批，模型都知道每一列是什么。

图表与嵌入图片不提取；公式取 Excel 上次保存时算出的结果。
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Iterable, Iterator
from datetime import date, datetime, time
from typing import Any, Final

__all__ = ["count_sheet_pages", "sheet_to_markdown"]

#: 与文本类文件的伪页同量级，计费口径一致。
_PAGE_CHARS: Final[int] = 1500
_MAX_ROWS: Final[int] = 50_000
_MAX_COLS: Final[int] = 60
#: 解压后超过它就用流式读取：省内存，但读不到合并单元格。
_FULL_LOAD_BYTES: Final[int] = 25_000_000
#: 解压后的绝对上限，防压缩炸弹拖垮 2GB 的机器。
_MAX_UNZIPPED: Final[int] = 400_000_000

Row = list[str]


def _text(value: Any, number_format: str = "") -> str:
    """One cell as the reader sees it, safe inside a markdown table."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, datetime):
        plain = value.hour == value.minute == value.second == 0
        return value.strftime("%Y-%m-%d" if plain else "%Y-%m-%d %H:%M")
    if isinstance(value, date | time):
        return value.isoformat()
    if isinstance(value, int | float):
        if "%" in number_format:
            return f"{round(value * 100, 6):g}%"
        # 浮点误差：0.1+0.2 在表里显示的是 0.3。
        return str(int(value)) if float(value).is_integer() else f"{value:.12g}"
    return re.sub(r"\s*[\r\n]+\s*", "；", str(value).strip()).replace("|", "\\|")


def _xlsx(data: bytes) -> Iterator[tuple[str, Iterable[Row]]]:
    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            unzipped = sum(i.file_size for i in archive.infolist())
    except zipfile.BadZipFile:
        raise ValueError("unreadable") from None
    if unzipped > _MAX_UNZIPPED:
        raise ValueError("sheet_too_large")
    streaming = unzipped > _FULL_LOAD_BYTES
    try:
        book = load_workbook(io.BytesIO(data), data_only=True, read_only=streaming)
    except Exception:
        raise ValueError("unreadable") from None
    for sheet in book.worksheets:
        if sheet.sheet_state != "visible":
            continue
        filled: dict[tuple[int, int], str] = {}
        if not streaming:
            for area in sheet.merged_cells.ranges:
                top = sheet.cell(area.min_row, area.min_col)
                label = _text(top.value, top.number_format)
                # 合并单元格往往是「第一章」这类分组名，只留在首格的话后面几行就没了归属。
                # 只往下补；往右补会把标题重复成好几列。
                for r in range(area.min_row + 1, min(area.max_row, _MAX_ROWS) + 1):
                    filled[(r, area.min_col)] = label
        rows = (
            [
                filled.get((r, c)) or _text(cell.value, getattr(cell, "number_format", "") or "")
                for c, cell in enumerate(cells[:_MAX_COLS], start=1)
            ]
            for r, cells in enumerate(sheet.iter_rows(), start=1)
        )
        yield sheet.title, rows


def _xls(data: bytes) -> Iterator[tuple[str, Iterable[Row]]]:
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception:
        raise ValueError("unreadable") from None

    def cell(sheet: Any, r: int, c: int) -> str:
        kind, value = sheet.cell_type(r, c), sheet.cell_value(r, c)
        if kind == xlrd.XL_CELL_DATE:
            try:
                return _text(xlrd.xldate_as_datetime(value, book.datemode))
            except (ValueError, OverflowError):
                return _text(value)
        if kind == xlrd.XL_CELL_BOOLEAN:
            return _text(bool(value))
        return "" if kind == xlrd.XL_CELL_ERROR else _text(value)

    for sheet in book.sheets():
        if sheet.visibility:
            continue
        yield (
            sheet.name,
            (
                [cell(sheet, r, c) for c in range(min(sheet.row_len(r), _MAX_COLS))]
                for r in range(sheet.nrows)
            ),
        )


def _csv(data: bytes) -> Iterator[tuple[str, Iterable[Row]]]:
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("unreadable")
    if "\x00" in text:
        raise ValueError("unreadable")
    try:
        dialect: Any = csv.Sniffer().sniff(text[:4096], delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    yield "表格", ([_text(v) for v in row[:_MAX_COLS]] for row in reader)


_READERS: Final = {"xlsx": _xlsx, "xls": _xls, "csv": _csv}


def _pages(data: bytes, ext: str) -> list[str]:
    pages: list[str] = []
    seen = 0
    try:
        for name, source in _READERS[ext](data):
            rows: list[tuple[int, Row]] = []
            for number, row in enumerate(source, start=1):
                if not any(row):
                    continue
                seen += 1
                if seen > _MAX_ROWS:
                    raise ValueError("sheet_too_large")
                rows.append((number, row))
            pages.extend(_sheet_pages(name.strip() or "未命名", rows))
    except csv.Error:
        raise ValueError("unreadable") from None
    return pages


def _sheet_pages(name: str, rows: list[tuple[int, Row]]) -> list[str]:
    """Split one worksheet into pages, each repeating the header row."""
    used = [i for i in range(max((len(r) for _n, r in rows), default=0))
            if any(i < len(r) and r[i] for _n, r in rows)]
    if not used:
        return []
    grid = [(n, [r[i] if i < len(r) else "" for i in used]) for n, r in rows]
    # 表头之前只有一格有字的行是标题或说明。
    intro: list[str] = []
    while grid and len(used) > 1 and sum(1 for v in grid[0][1] if v) == 1:
        intro.append(next(v for v in grid.pop(0)[1] if v))
    if not grid:
        return [f"工作表「{name}」\n\n" + "\n\n".join(intro)]
    if len(used) == 1:
        # 只有一列：不是表格，按条目列出。
        header, lines = "", [(n, f"- {r[0]}") for n, r in grid]
    else:
        head = [v or f"第{i}列" for i, v in enumerate(grid[0][1], start=1)]
        header = f"| {' | '.join(head)} |\n|{' --- |' * len(head)}\n"
        lines = [(n, f"| {' | '.join(r)} |") for n, r in grid[1:]] or [(grid[0][0], "")]
    pages: list[str] = []
    current: list[tuple[int, str]] = []
    size = 0
    for line in lines:
        if current and size + len(line[1]) > _PAGE_CHARS:
            pages.append(_page(name, header, current))
            current, size = [], 0
        current.append(line)
        size += len(line[1]) + 1
    if current:
        pages.append(_page(name, header, current))
    if intro:
        pages[0] = pages[0].replace("\n\n", "\n\n" + "\n\n".join(intro) + "\n\n", 1)
    return pages


def _page(name: str, header: str, lines: list[tuple[int, str]]) -> str:
    span = f"第 {lines[0][0]}–{lines[-1][0]} 行"
    return f"工作表「{name}」（{span}）\n\n{header}" + "\n".join(text for _n, text in lines)


def sheet_to_markdown(data: bytes, ext: str) -> str:
    """Read a spreadsheet into the pipeline's paginated markdown.

    Args:
        data: file bytes.
        ext: ``xlsx`` / ``xls`` / ``csv``.

    Returns:
        str: ``## 第 N 页`` sections, one markdown table each; empty when no cell has content.

    Raises:
        ValueError: ``unreadable`` or ``sheet_too_large``.
    """
    return "\n\n".join(
        f"## 第 {i} 页\n\n{page}" for i, page in enumerate(_pages(data, ext), start=1)
    )


def count_sheet_pages(data: bytes, ext: str) -> int:
    """Page count used for quota and charging; equals the pages of the markdown."""
    return len(_pages(data, ext))
