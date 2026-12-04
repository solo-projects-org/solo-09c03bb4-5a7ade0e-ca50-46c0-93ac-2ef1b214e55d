"""Grid-table (格表) parsing, validation and OCR-word assignment.

A *grid table* CSV describes one 格 (cell) per row of the ledger:

* ``column``   -- the ledger column name (列名), e.g. ``序号`` / ``TITLE``;
* ``row_start`` / ``row_end`` -- the original ledger row numbers (起止行号)
  covered by the cell. A normal cell has ``row_start == row_end``; a merged
  cell (合并格) spans several rows and its value is copied to every row it
  covers when the whole-book ledger CSV is built;
* ``x0,y0,x1,y1`` -- the pixel box of the cell on the page image (origin
  top-left; ``x,y,width,height`` is also accepted).

Assignment rule (archive requirement)
-------------------------------------
An OCR word is assigned to a cell **only** when its word box has a positive
area overlap with exactly one cell box. Words overlapping zero cells are
outside the grid; words overlapping two or more cells are 跨格词 and are held
back (never assigned). Inside a cell the assigned words are concatenated in
the OCR CSV's original order.

Upload validation is all-or-nothing: a box outside the page image or two cells
of the same column occupying the same row rejects the whole upload; the
previously active grid for that page stays in place.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .redaction import EPS, intersection_area, make_rect

# Maximum logical row span accepted for one cell (guards against a typo like
# row_end=999999999 turning row expansion into a memory blow-up).
MAX_ROW_SPAN = 10_000

COLUMN_ALIASES = {
    "column", "col", "name", "field", "header", "title", "cell_column",
    "列名", "列", "字段", "栏目", "栏名", "栏目标题", "项目", "名称",
}
ROW_START_ALIASES = {
    "row_start", "start_row", "row_from", "row_begin", "first_row", "r0",
    "start", "startrow", "rowstart", "rstart", "r_start", "row_start_no",
    "起始行", "开始行", "起行", "行起", "起始行号", "开始行号", "首行", "起",
}
ROW_END_ALIASES = {
    "row_end", "end_row", "row_to", "row_finish", "last_row", "r1", "end",
    "endrow", "rowend", "rend", "r_end", "row_end_no",
    "结束行", "止行", "行止", "结束行号", "终止行号", "末行", "止",
}
ROW_RANGE_ALIASES = {
    "rows", "row_range", "range", "rowspan", "row_span", "row_numbers",
    "行号", "起止行", "行范围", "行区间", "起止行号",
}
XYXY_ALIASES = {"x0", "y0", "x1", "y1"}
XYWH_ALIASES = {"x", "y", "width", "height", "w", "h"}

_NUMBER_RE = re.compile(r"\d+")
_WS_RE = re.compile(r"\s+")


class GridError(ValueError):
    """Raised when a grid-table CSV is invalid; the old grid must remain."""


def norm_header(name: str) -> str:
    return _WS_RE.sub("", name.strip().lower().replace("-", "_").replace(" ", "_"))


def norm_column(name: str) -> str:
    """Canonical key for a column name (strip + collapse whitespace).

    The display name keeps the original spelling; this key only decides when
    two cells belong to the same column for the row-overlap check.
    """
    return _WS_RE.sub(" ", name.strip())


def parse_row_range(value: Any) -> Tuple[int, int]:
    """Parse a row-number or range cell into ``(start, end)``.

    Accepts ``3``, ``"3"``, ``"3-5"``, ``"3~5"``, ``"3–5"`` / ``"3—5"``,
    ``"第3行至第5行"`` etc.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value, value
    text = str(value).strip()
    if not text:
        raise GridError("row number is empty")
    numbers = [int(m) for m in _NUMBER_RE.findall(text)]
    if not numbers:
        raise GridError(f"cannot parse row number/range from {value!r}")
    if len(numbers) == 1:
        return numbers[0], numbers[0]
    return min(numbers[0], numbers[-1]), max(numbers[0], numbers[-1])


def _as_int_row(value: Any, what: str, line_no: int) -> int:
    text = str(value).strip()
    if not _NUMBER_RE.fullmatch(text):
        raise GridError(f"grid CSV line {line_no}: {what} must be an integer row number, got {text!r}")
    row = int(text)
    if row < 1:
        raise GridError(f"grid CSV line {line_no}: {what} must be >= 1")
    return row


def _looks_like_grid_header(row: List[str]) -> bool:
    normalized = {norm_header(c) for c in row}
    has_col = bool(normalized & COLUMN_ALIASES)
    has_rows = bool(normalized & (ROW_START_ALIASES | ROW_END_ALIASES | ROW_RANGE_ALIASES))
    has_box = bool(normalized & XYXY_ALIASES) or bool(normalized & XYWH_ALIASES)
    return has_col and has_rows and has_box


def _read_grid_rows(stream) -> List[List[str]]:
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
    reader = csv.reader(text)
    return [row for row in reader if row and any(cell.strip() for cell in row)]


def parse_grid_csv(
    stream,
    page_width: int,
    page_height: int,
    source_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse and fully validate a grid CSV against one page's dimensions.

    Returns a grid dict ``{"source_name", "cells": [...]}`` where each cell is
    ``{"id", "column", "row_start", "row_end", "rect"}``. Raises
    :class:`GridError` for any problem -- callers must not mutate the active
    grid before this returns successfully.
    """
    rows = _read_grid_rows(stream)
    if not rows:
        raise GridError("格表 CSV 为空")

    first = [c.strip() for c in rows[0]]
    has_header = _looks_like_grid_header(first)
    data_rows = rows[1:] if has_header else rows

    if has_header:
        header = [norm_header(c) for c in first]
        try:
            col_idx = next(i for i, h in enumerate(header) if h in COLUMN_ALIASES)
        except StopIteration as exc:
            raise GridError("格表表头必须包含列名列（column/列名）") from exc

        start_idx = next((i for i, h in enumerate(header) if h in ROW_START_ALIASES), None)
        end_idx = next((i for i, h in enumerate(header) if h in ROW_END_ALIASES), None)
        range_idx = next((i for i, h in enumerate(header) if h in ROW_RANGE_ALIASES), None)
        if start_idx is None and range_idx is None:
            raise GridError(
                "格表表头必须包含起始行/结束行列（row_start,row_end）或合并行范围列（rows）"
            )

        if set(header) >= XYXY_ALIASES:
            x_idx = header.index("x0")
            y_idx = header.index("y0")
            x1_idx = header.index("x1")
            y1_idx = header.index("y1")
            box_mode = "xyxy"
        elif {"x", "y"} <= set(header) and (
            {"width", "height"} <= set(header) or {"w", "h"} <= set(header)
        ):
            x_idx = header.index("x")
            y_idx = header.index("y")
            w_idx = header.index("width") if "width" in header else header.index("w")
            h_idx = header.index("height") if "height" in header else header.index("h")
            x1_idx, y1_idx = w_idx, h_idx
            box_mode = "xywh"
        else:
            raise GridError(
                "格表表头必须包含 x0,y0,x1,y1 或 x,y,width,height 像素框列"
            )
    else:
        # Headerless layouts:
        #   7 cols: column, row_start, row_end, x0, y0, x1, y1
        #   6 cols: column, row_range,          x0, y0, x1, y1
        if len(first) == 7:
            col_idx, start_idx, end_idx, x_idx, y_idx, x1_idx, y1_idx = range(7)
            range_idx = None
            box_mode = "xyxy"
        elif len(first) == 6:
            col_idx, range_idx, x_idx, y_idx, x1_idx, y1_idx = range(6)
            start_idx = end_idx = None
            box_mode = "xyxy"
        else:
            raise GridError(
                "无表头格表每行必须是 7 列（列名,起始行,结束行,x0,y0,x1,y1）"
                f"或 6 列（列名,行范围,x0,y0,x1,y1），实际 {len(first)} 列"
            )

    cells: List[Dict[str, Any]] = []
    # column key -> list of (row_start, row_end, cell_id, line_no)
    column_intervals: Dict[str, List[Tuple[int, int, str, int]]] = {}

    for offset, raw in enumerate(data_rows):
        line_no = offset + (2 if has_header else 1)
        needed = max(i for i in (col_idx, x_idx, y_idx, x1_idx, y1_idx) if i is not None) + 1
        if len(raw) < needed:
            raise GridError(f"格表 CSV 第 {line_no} 行：列数不足，期望至少 {needed} 列")
        column = raw[col_idx].strip()
        if not column:
            raise GridError(f"格表 CSV 第 {line_no} 行：列名为空")

        if range_idx is not None and range_idx < len(raw) and raw[range_idx].strip():
            try:
                row_start, row_end = parse_row_range(raw[range_idx])
            except GridError as exc:
                raise GridError(f"格表 CSV 第 {line_no} 行：{exc}") from exc
        else:
            if start_idx is None or end_idx is None:
                raise GridError(f"格表 CSV 第 {line_no} 行：缺少起止行号")
            row_start = _as_int_row(raw[start_idx], "起始行号", line_no)
            row_end = _as_int_row(raw[end_idx], "结束行号", line_no)

        if row_end < row_start:
            raise GridError(
                f"格表 CSV 第 {line_no} 行：结束行 {row_end} 早于起始行 {row_start}"
            )
        if row_end - row_start + 1 > MAX_ROW_SPAN:
            raise GridError(
                f"格表 CSV 第 {line_no} 行：行跨度 {row_start}-{row_end} 超过上限 {MAX_ROW_SPAN}"
            )

        try:
            x = float(raw[x_idx])
            y = float(raw[y_idx])
            a = float(raw[x1_idx])
            b = float(raw[y1_idx])
        except (ValueError, IndexError) as exc:
            raise GridError(f"格表 CSV 第 {line_no} 行：像素坐标无法解析 ({exc})") from exc

        if box_mode == "xyxy":
            rect = make_rect(x, y, a, b)
        else:
            rect = make_rect(x, y, x + a, y + b)

        if (
            rect["x0"] < -EPS
            or rect["y0"] < -EPS
            or rect["x1"] > page_width + EPS
            or rect["y1"] > page_height + EPS
        ):
            raise GridError(
                f"格表第 {line_no} 行（列「{column}」行 {row_start}-{row_end}）"
                f"像素框 {_fmt_rect(rect)} 越界，本页图像尺寸为 "
                f"{page_width}x{page_height}；本次上传已退回，仍沿用上一份格表"
            )

        cell_id = f"g{len(cells) + 1:04d}"
        key = norm_column(column)
        for prev_rs, prev_re, prev_id, prev_line in column_intervals.get(key, []):
            # Integer row intervals conflict iff they share at least one row.
            if row_start <= prev_re and prev_rs <= row_end:
                raise GridError(
                    f"同列「{column}」的两个格占用了同一行：第 {line_no} 行的格"
                    f"占行 {row_start}-{row_end} 与第 {prev_line} 行的格"
                    f"占行 {prev_rs}-{prev_re} 重叠；本次上传已退回，仍沿用上一份格表"
                )
        column_intervals.setdefault(key, []).append(
            (row_start, row_end, cell_id, line_no)
        )

        cells.append(
            {
                "id": cell_id,
                "column": column,
                "row_start": row_start,
                "row_end": row_end,
                "rect": rect,
            }
        )

    if not cells:
        raise GridError("格表 CSV 没有任何格数据行")

    return {"source_name": source_name or "grid.csv", "cells": cells}


def _fmt_rect(rect: Mapping[str, float]) -> str:
    return (
        f"({rect['x0']:.0f},{rect['y0']:.0f})-"
        f"({rect['x1']:.0f},{rect['y1']:.0f})"
    )


def join_cell_words(words: Sequence[Mapping[str, Any]]) -> str:
    """Concatenate assigned OCR words in OCR order with single spaces."""
    return " ".join(str(w["text"]).strip() for w in words if str(w.get("text", "")).strip())


def evaluate_grid(
    grid: Optional[Mapping[str, Any]],
    words: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Assign OCR words to cells and derive per-row inclusion status.

    See module docstring for the assignment and cross-cell rules. The result
    is JSON-serializable (sets are sorted into lists).
    """
    cells: List[Dict[str, Any]] = list((grid or {}).get("cells", []))
    cell_by_id = {c["id"]: c for c in cells}
    words_by_cell: Dict[str, List[Dict[str, Any]]] = {c["id"]: [] for c in cells}
    assignment: Dict[str, str] = {}
    ambiguous: List[Dict[str, Any]] = []
    unassigned: List[str] = []

    for word in words:  # ``words`` is already in OCR/CSV original order
        word_rect = word["rect"]
        hits = [
            cell
            for cell in cells
            if intersection_area(word_rect, cell["rect"]) > EPS
        ]
        if len(hits) == 1:
            cell = hits[0]
            assignment[word["id"]] = cell["id"]
            words_by_cell[cell["id"]].append(word)
        elif len(hits) > 1:
            ambiguous.append(
                {
                    "word_id": word["id"],
                    "text": word["text"],
                    "rect": dict(word_rect),
                    "cell_ids": [c["id"] for c in hits],
                    "columns": [c["column"] for c in hits],
                    "rows": sorted(
                        {
                            r
                            for c in hits
                            for r in range(c["row_start"], c["row_end"] + 1)
                        }
                    ),
                }
            )
        else:
            unassigned.append(word["id"])

    # Rows touched by any cross-cell word, and which words affect them.
    affected_rows: Dict[int, List[str]] = {}
    for amb in ambiguous:
        for row in amb["rows"]:
            affected_rows.setdefault(row, [])
            if amb["word_id"] not in affected_rows[row]:
                affected_rows[row].append(amb["word_id"])

    covered_rows = sorted(
        {r for c in cells for r in range(c["row_start"], c["row_end"] + 1)}
    )

    cells_out: List[Dict[str, Any]] = []
    for cell in cells:
        cell_words = words_by_cell[cell["id"]]
        cells_out.append(
            {
                "id": cell["id"],
                "column": cell["column"],
                "row_start": cell["row_start"],
                "row_end": cell["row_end"],
                "rect": dict(cell["rect"]),
                "word_ids": [w["id"] for w in cell_words],
                "text": join_cell_words(cell_words),
                "merged": cell["row_end"] > cell["row_start"],
            }
        )

    row_status: List[Dict[str, Any]] = []
    for row in covered_rows:
        cross_ids = sorted(affected_rows.get(row, []))
        row_cells = [
            c["id"]
            for c in cells
            if c["row_start"] <= row <= c["row_end"]
        ]
        row_status.append(
            {
                "row": row,
                "included": not cross_ids,
                "cross_word_ids": cross_ids,
                "cell_ids": row_cells,
            }
        )

    excluded_rows = [
        {"row": row, "cross_word_ids": sorted(ids)}
        for row, ids in sorted(affected_rows.items())
    ]
    included_rows = [r["row"] for r in row_status if r["included"]]

    return {
        "source_name": (grid or {}).get("source_name"),
        "cell_count": len(cells),
        "cells": cells_out,
        "assignment": assignment,
        "ambiguous_words": ambiguous,
        "unassigned_word_ids": unassigned,
        "covered_rows": covered_rows,
        "row_status": row_status,
        "included_rows": included_rows,
        "excluded_rows": excluded_rows,
        "cross_word_count": len(ambiguous),
    }


def grid_columns(snapshot_pages: Sequence[Mapping[str, Any]]) -> List[str]:
    """Distinct column names across pages, in first-seen (CSV) order."""
    columns: List[str] = []
    seen = set()
    for item in sorted(snapshot_pages, key=lambda p: p["page_no"]):
        grid = item.get("grid") or {}
        for cell in grid.get("cells", []):
            name = cell["column"]
            key = norm_column(name)
            if key not in seen:
                seen.add(key)
                columns.append(name)
    return columns


def build_ledger_csv(snapshot_pages: Sequence[Mapping[str, Any]]) -> str:
    """Build the whole-book ledger CSV from an export snapshot.

    The snapshot is the deep-copied page state captured at download initiation
    (see ``Document.snapshot``). Only pages with an active grid contribute;
    only rows that are grid-covered and untouched by cross-cell words are
    emitted. The first two columns are the original ``page`` and ``row``
    numbers, followed by every grid column in first-seen order. A merged
    cell's text is written to every row it covers.
    """
    columns = grid_columns(snapshot_pages)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["page", "row", *columns])

    emitted = 0
    for item in sorted(snapshot_pages, key=lambda p: p["page_no"]):
        grid = item.get("grid")
        if not grid or not grid.get("cells"):
            continue
        evaluation = evaluate_grid(grid, item.get("words", []))
        text_by_cell = {c["id"]: c["text"] for c in evaluation["cells"]}

        for status in evaluation["row_status"]:
            row = status["row"]
            if not status["included"]:
                continue
            # Validation guarantees at most one cell per column per row on a
            # page; a merged cell simply matches every row in its span.
            values: Dict[str, str] = {}
            for cell in evaluation["cells"]:
                if cell["row_start"] <= row <= cell["row_end"]:
                    values[cell["column"]] = text_by_cell[cell["id"]]
            writer.writerow(
                [item["page_no"], row, *[values.get(col, "") for col in columns]]
            )
            emitted += 1

    return buffer.getvalue()


def ledger_snapshot_summary(snapshot_pages: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Human-readable summary stored on a ledger export job."""
    pages = []
    total_cells = 0
    total_cross = 0
    total_rows = 0
    total_included = 0
    for item in sorted(snapshot_pages, key=lambda p: p["page_no"]):
        grid = item.get("grid")
        if not grid or not grid.get("cells"):
            continue
        evaluation = evaluate_grid(grid, item.get("words", []))
        total_cells += evaluation["cell_count"]
        total_cross += evaluation["cross_word_count"]
        total_rows += len(evaluation["covered_rows"])
        total_included += len(evaluation["included_rows"])
        pages.append(
            {
                "page_no": item["page_no"],
                "grid_source": grid.get("source_name"),
                "cell_count": evaluation["cell_count"],
                "covered_row_count": len(evaluation["covered_rows"]),
                "included_row_count": len(evaluation["included_rows"]),
                "cross_word_count": evaluation["cross_word_count"],
            }
        )
    return {
        "kind": "ledger",
        "pages": pages,
        "grid_page_total": len(pages),
        "cell_total": total_cells,
        "covered_row_total": total_rows,
        "included_row_total": total_included,
        "cross_word_total": total_cross,
    }
