"""v3.6.0：Excel/CSV 读取与建库颗粒度。"""

from __future__ import annotations

import io
from datetime import datetime

import pytest

from app.api.v1.self_build import _count_one
from app.core.errors import BadRequest
from app.services.self_build_service import chunk_markdown
from app.services.setup_service import GRANULARITY
from app.services.sheet_service import count_sheet_pages, sheet_to_markdown


def _book(fill) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    fill(book)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_values_titles_merged_groups_and_hidden_sheets() -> None:
    def fill(book) -> None:
        ws = book.active
        ws.title = "成绩"
        ws["A1"] = "期末成绩表"
        ws.append(["章节", "知识点", "占比", "日期"])
        ws.append(["第一章", "极限|连续", 0.25, datetime(2026, 1, 2)])
        ws.append([None, "导数\n微分", 0.1 + 0.2, None])
        ws.merge_cells("A3:A4")
        ws["C3"].number_format = "0%"
        hidden = book.create_sheet("草稿")
        hidden["A1"] = "不要出现"
        hidden.sheet_state = "hidden"

    md = sheet_to_markdown(_book(fill), "xlsx")
    assert "期末成绩表" in md
    assert "| 章节 | 知识点 | 占比 | 日期 |" in md
    assert "| 第一章 | 极限\\|连续 | 25% | 2026-01-02 |" in md
    assert "| 第一章 | 导数；微分 | 0.3 |  |" in md
    assert "不要出现" not in md


def test_every_page_repeats_the_header_and_no_row_is_lost() -> None:
    def fill(book) -> None:
        book.active.append(["编号", "内容"])
        for i in range(400):
            book.active.append([i, f"条目{i}" + "字" * 10])

    data = _book(fill)
    md = sheet_to_markdown(data, "xlsx")
    pages = count_sheet_pages(data, "xlsx")
    assert pages > 3
    assert md.count("| 编号 | 内容 |") == pages == md.count("## 第 ")
    assert all(f"| {i} | 条目{i}字" in md for i in range(400))


def test_csv_encodings_and_single_column() -> None:
    assert "| 苹果 | 3 |" in sheet_to_markdown("名称,数量\n苹果,3\n".encode("gb18030"), "csv")
    assert "- 第二条" in sheet_to_markdown("第一条\n第二条\n".encode(), "csv")


@pytest.mark.parametrize(
    ("name", "data"),
    [("坏.xlsx", b"not a zip"), ("坏.xls", b"nope"), ("空.csv", b"\n\n"), ("空.csv", b"")],
)
def test_bad_files_are_refused_with_a_readable_reason(name: str, data: bytes) -> None:
    with pytest.raises(BadRequest):
        _count_one(name, data, 60)


def test_granularity_changes_batch_size_and_standard_is_unchanged() -> None:
    text = "".join(f"## 第 {i} 页\n\n{'内容' * 700}\n\n" for i in range(30))
    sizes = {k: len(chunk_markdown(text, max_chars=v[0])) for k, v in GRANULARITY.items()}
    assert sizes["coarse"] < sizes["standard"] < sizes["fine"]
    assert GRANULARITY["standard"] == (12000, "")
    assert chunk_markdown(text) == chunk_markdown(text, max_chars=GRANULARITY["standard"][0])
