"""通用内存分页切片工具；页码与条数边界统一交由 Pydantic Schema 校验。"""

from __future__ import annotations

from typing import TypeVar

T = TypeVar("T")


def slice_page_items(
    items: list[T],
    *,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[T], int, int, int]:
    """返回 `(当前页切片, page, page_size, total)`。"""
    start = (page - 1) * page_size
    return items[start : start + page_size], page, page_size, len(items)
