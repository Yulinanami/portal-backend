"""通用分页参数校验与内存切片工具。"""

from __future__ import annotations

from typing import TypeVar

from fastapi import HTTPException

T = TypeVar("T")


def parse_page_args(
    page: str | int | None = 1,
    page_size: str | int | None = 20,
    *,
    default_size: int = 20,
    max_size: int = 100,
) -> tuple[int, int]:
    try:
        p = int(1 if page in (None, "") else page)
        s = int(default_size if page_size in (None, "") else page_size)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "分页参数必须是整数。") from exc
    if p < 1 or s < 1 or s > max_size:
        raise HTTPException(400, "分页参数超出范围。")
    return p, s


def slice_page_items(
    items: list[T],
    *,
    page: str | int | None = 1,
    page_size: str | int | None = 20,
    default_size: int = 20,
    max_size: int = 100,
) -> tuple[list[T], int, int, int]:
    """返回 `(当前页切片, page, page_size, total)`。"""
    p, s = parse_page_args(page, page_size, default_size=default_size, max_size=max_size)
    start = (p - 1) * s
    return items[start : start + s], p, s, len(items)
