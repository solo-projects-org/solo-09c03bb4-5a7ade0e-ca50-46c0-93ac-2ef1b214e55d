"""Generate the bundled 移交清册 (transfer inventory) sample.

Outputs into ``sample/qingce/`` by default:

* ``page_1.png`` / ``page_2.png`` -- two scanned-style inventory pages;
* ``ocr.csv`` -- OCR word boxes in original reading order (each box is the
  actual rendered glyph box plus a 1px pad, except one deliberately loose
  ``DISTRICT`` box used to exercise the cross-cell rule);
* ``grid_v1.csv`` -- first 格表 for page 1. It contains a deliberately loose
  OCR box (``DISTRICT`` on ledger row 3) that overlaps BOTH the 题名 cell and
  the 页数 cell with positive area, so row 3 is held out of the ledger CSV;
  the 备注 cell of rows 4-5 is a merged cell;
* ``grid_v2.csv`` -- corrected page-1 grid: the row-3 页数 cell's left edge
  is moved right so the loose word touches only the 题名 cell; row 3 then
  enters the ledger CSV with its full concatenated title;
* ``grid_page2.csv`` -- grid for page 2 (rows 7-10, with a merged remark);
* ``grid_bad_bounds.csv`` / ``grid_bad_conflict.csv`` -- invalid grids used
  to demonstrate all-or-nothing rejection (out-of-bounds box / same-column
  row overlap).

All coordinates are pixels with the origin at the top-left. Run::

    python scripts/generate_qingce_sample.py
"""

from __future__ import annotations

import csv
import os
import sys
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_FALLBACKS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
]
BOLD_FALLBACKS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
]

# Page geometry -------------------------------------------------------------
WIDTH = 1100
PAGE1_HEIGHT = 580
PAGE2_HEIGHT = 470

# Contiguous column boundaries: (key, Chinese ledger column, printed header, x0, x1)
COLUMNS: List[Tuple[str, str, str, int, int]] = [
    ("no", "序号", "NO.", 60, 120),
    ("arch", "档号", "ARCHIVE NO.", 120, 300),
    ("title", "题名", "TITLE", 300, 660),
    ("pages", "页数", "PAGES", 660, 740),
    ("ret", "保管期限", "RETENTION", 740, 872),
    ("remark", "备注", "REMARKS", 872, 1040),
]
COL_BY_KEY = {c[0]: c for c in COLUMNS}
TABLE_X0 = COLUMNS[0][3]
TABLE_X1 = COLUMNS[-1][4]

HEADER_Y0, HEADER_Y1 = 96, 150
ROW_TOP0 = 150
ROW_H = 60


def row_band(logical_row: int, first_row: int = 1) -> Tuple[int, int]:
    """Pixel y band for a logical ledger row on a page whose first row is
    ``first_row`` (page 1 starts at 1, page 2 at 7)."""
    idx = logical_row - first_row
    y0 = ROW_TOP0 + idx * ROW_H
    return y0, y0 + ROW_H


# Inventory content ---------------------------------------------------------
# remark: "" normal empty cell | str normal value | ("MERGED", text) spans this
# row and the next one (the next row's remark must be None).
PAGE1_ROWS: List[Dict[str, object]] = [
    {"row": 1, "no": "1", "arch": "A-2024-001", "title": "HANDOVER LIST JANUARY",
     "pages": "12", "ret": "PERMANENT", "remark": ""},
    {"row": 2, "no": "2", "arch": "A-2024-002", "title": "CORRESPONDENCE MARCH",
     "pages": "8", "ret": "30 YEARS", "remark": "SEALED"},
    {"row": 3, "no": "3", "arch": "A-2024-003", "title": "SURVEY RECORDS NORTH DISTRICT",
     "pages": "24", "ret": "10 YEARS", "remark": ""},
    {"row": 4, "no": "4", "arch": "A-2024-004", "title": "EQUIPMENT TRANSFER",
     "pages": "6", "ret": "PERMANENT", "remark": ("MERGED", "TRANSFER IN PERSON")},
    {"row": 5, "no": "5", "arch": "A-2024-005", "title": "ARCHIVE BOXES BATCH B",
     "pages": "18", "ret": "PERMANENT", "remark": None},
    {"row": 6, "no": "6", "arch": "A-2024-006", "title": "PHOTOGRAPH ALBUMS",
     "pages": "3", "ret": "25 YEARS", "remark": "CHECKED"},
]

PAGE2_ROWS: List[Dict[str, object]] = [
    {"row": 7, "no": "7", "arch": "A-2024-007", "title": "MAPS AND PLANS",
     "pages": "2", "ret": "PERMANENT", "remark": ""},
    {"row": 8, "no": "8", "arch": "A-2024-008", "title": "AUDIO RECORDINGS",
     "pages": "11", "ret": "30 YEARS", "remark": "DAMAGED"},
    {"row": 9, "no": "9", "arch": "A-2024-009", "title": "DIGITAL MEDIA DISKS",
     "pages": "5", "ret": "10 YEARS", "remark": ("MERGED", "COPY MADE AT REQUEST")},
    {"row": 10, "no": "10", "arch": "A-2024-010", "title": "REGISTER LOG BOOKS",
     "pages": "9", "ret": "PERMANENT", "remark": None},
]

# Deliberate loose OCR box: (page, row, word) -> explicit x1 override.
LOOSE_BOX_X1 = {(1, 3, "DISTRICT"): 676}


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    paths = BOLD_FALLBACKS if bold else [FONT_PATH] + FONT_FALLBACKS
    for path in paths:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def fit_font(draw: ImageDraw.ImageDraw, text: str, max_width: int, start: int = 21,
             bold: bool = False) -> ImageFont.FreeTypeFont:
    size = start
    while size > 10:
        font = load_font(size, bold=bold)
        if draw.textlength(text, font=font) <= max_width:
            return font
        size -= 1
    return load_font(10, bold=bold)


def draw_word_group(
    draw: ImageDraw.ImageDraw,
    ocr_rows: List[List[object]],
    page_no: int,
    words: List[str],
    y: int,
    font: ImageFont.FreeTypeFont,
    x_start: Optional[int] = None,
    center: Optional[Tuple[int, int]] = None,
    gap: int = 10,
    page_row: Optional[int] = None,
    pad: int = 1,
) -> None:
    """Draw each word individually and emit one OCR row per word.

    The spacing rule is the same one the original sample generator uses: the
    next word's origin sits ``gap`` pixels after the previous word's ink
    right edge, so the recorded OCR boxes hug the rendered glyphs. When
    ``center=(x0,x1)`` is given the whole group is centered in that interval.
    """
    # Dry layout at origin x=0 to measure the group's ink extent.
    placements = []
    cursor = 0.0
    for word in words:
        bbox = draw.textbbox((cursor, y), word, font=font)
        placements.append([word, cursor, bbox])
        cursor = bbox[2] + gap
    ink_left = placements[0][2][0]
    ink_right = placements[-1][2][2]

    if center is not None:
        shift = (center[0] + center[1]) / 2.0 - (ink_left + ink_right) / 2.0
    else:
        assert x_start is not None
        shift = float(x_start) - ink_left

    for word, origin_x, _bbox in placements:
        x = origin_x + shift
        draw.text((int(round(x)), y), word, fill="black", font=font)
        bbox = draw.textbbox((x, y), word, font=font)
        x0 = max(0, bbox[0] - pad)
        y0 = bbox[1] - 1
        x1 = min(WIDTH, bbox[2] + pad)
        y1 = bbox[3] + 1
        if page_row is not None:
            override = LOOSE_BOX_X1.get((page_no, page_row, word))
            if override is not None:
                x1 = override
        ocr_rows.append([page_no, word, int(round(x0)), int(round(y0)),
                         int(round(x1)), int(round(y1))])


def draw_single_centered(
    draw: ImageDraw.ImageDraw,
    ocr_rows: List[List[object]],
    page_no: int,
    text: str,
    col: Tuple[str, str, str, int, int],
    band: Tuple[int, int],
    font_size: int = 21,
) -> None:
    _key, _cn, _header, cx0, cx1 = col
    y0, y1 = band
    font = fit_font(draw, text, cx1 - cx0 - 16, start=font_size)
    tw = draw.textlength(text, font=font)
    x = cx0 + (cx1 - cx0 - tw) / 2
    y = (y0 + y1) / 2 - 13
    draw.text((int(x), int(y)), text, fill="black", font=font)
    bbox = draw.textbbox((x, y), text, font=font)
    ocr_rows.append([page_no, text, int(round(max(0, bbox[0] - 1))),
                     int(round(bbox[1] - 1)), int(round(min(WIDTH, bbox[2] + 1))),
                     int(round(bbox[3] + 1))])


def render_page(page_no: int, height: int, title: str,
                rows_data: List[Dict[str, object]], first_row: int,
                out_dir: str, ocr_rows: List[List[object]]) -> None:
    image = Image.new("RGB", (WIDTH, height), "white")
    draw = ImageDraw.Draw(image)

    # Page title / caption (outside the table grid -> zero cell overlap).
    title_font = load_font(26, bold=True)
    draw.text((60, 30), title, fill="black", font=title_font)
    sub_font = load_font(15)
    draw.text((60, 66), "TRANSFER HANDOVER REGISTER  -  SCANNED LEDGER PAGE",
              fill=(90, 90, 90), font=sub_font)

    last_row = int(rows_data[-1]["row"])
    table_bottom = row_band(last_row, first_row)[1]
    line = (70, 70, 70)

    # Merged remark spans (key, first_row, last_row): their internal boundary
    # line must not cut across the merged column.
    merge_crossings = set()  # (column_key, boundary_y)
    for entry in rows_data:
        remark = entry["remark"]
        if isinstance(remark, tuple) and remark[0] == "MERGED":
            r = int(entry["row"])
            merge_crossings.add(("remark", row_band(r + 1, first_row)[0]))

    # Outer frame.
    draw.rectangle([TABLE_X0, HEADER_Y0, TABLE_X1, table_bottom],
                   outline=line, width=2)
    # Header separator.
    draw.line([(TABLE_X0, HEADER_Y1), (TABLE_X1, HEADER_Y1)], fill=line, width=2)

    # Horizontal row rules, segment by column so merged cells stay open.
    boundary_ys = [row_band(r, first_row)[0]
                  for r in range(rows_data[0]["row"] + 1, last_row + 1)]
    for y in boundary_ys:
        for key, _cn, _h, cx0, cx1 in COLUMNS:
            if (key, y) in merge_crossings:
                continue
            draw.line([(cx0, y), (cx1, y)], fill=line, width=1)

    # Vertical column rules (full table height).
    for _key, _cn, _header, x0, _x1 in COLUMNS:
        draw.line([(x0, HEADER_Y0), (x0, table_bottom)], fill=line, width=1)

    # Printed column headers (bold, auto-fitted); emitted as OCR words.
    header_y = HEADER_Y0 + 14
    for key, _cn, header, x0, x1 in COLUMNS:
        header_font = fit_font(draw, header, x1 - x0 - 14, start=18, bold=True)
        if key in ("no", "pages"):
            draw_word_group(draw, ocr_rows, page_no, header.split(), header_y,
                            header_font, center=(x0, x1), gap=6)
        else:
            draw_word_group(draw, ocr_rows, page_no, header.split(), header_y,
                            header_font, x_start=x0 + 10, gap=6)

    # Data cells. The emission order follows the CSV's column arrangement
    # (no / pages centered first, then arch / title / ret left-aligned, then
    # remark) -- within each cell words stay in reading order.
    data_font = load_font(21)
    for entry in rows_data:
        r = int(entry["row"])
        band = row_band(r, first_row)
        y_center = (band[0] + band[1]) / 2

        draw_single_centered(draw, ocr_rows, page_no, str(entry["no"]),
                              COL_BY_KEY["no"], band)
        draw_single_centered(draw, ocr_rows, page_no, str(entry["pages"]),
                             COL_BY_KEY["pages"], band)

        for key in ("arch", "title", "ret"):
            _k, _cn, _h, cx0, cx1 = COL_BY_KEY[key]
            value = str(entry[key])
            font = fit_font(draw, value, cx1 - cx0 - 20, start=21)
            y = int(y_center - 13)
            draw_word_group(draw, ocr_rows, page_no, value.split(), y, font,
                            x_start=cx0 + 12, gap=10, page_row=r)

        remark = entry["remark"]
        _k, _cn, _h, cx0, cx1 = COL_BY_KEY["remark"]
        if isinstance(remark, tuple) and remark[0] == "MERGED":
            text = remark[1]
            merged_band = (band[0], row_band(r + 1, first_row)[1])
            font = fit_font(draw, text, cx1 - cx0 - 24, start=19)
            y = int((merged_band[0] + merged_band[1]) / 2 - 11)
            draw_word_group(draw, ocr_rows, page_no, text.split(), y, font,
                            center=(cx0 + 8, cx1 - 8), gap=9, page_row=r)
        elif remark:
            text = str(remark)
            font = fit_font(draw, text, cx1 - cx0 - 20, start=19)
            y = int(y_center - 12)
            draw_word_group(draw, ocr_rows, page_no, text.split(), y, font,
                            x_start=cx0 + 10, gap=9, page_row=r)
        # remark is None (second half of a merge) or "" -> nothing rendered.

    path = os.path.join(out_dir, f"page_{page_no}.png")
    image.save(path, format="PNG")


def cell_rect(key: str, row: int, first_row: int,
              x0_override: Optional[int] = None) -> Tuple[int, int, int, int]:
    _k, _cn, _h, cx0, cx1 = COL_BY_KEY[key]
    y0, y1 = row_band(row, first_row)
    return (x0_override if x0_override is not None else cx0, y0, cx1, y1)


def write_grid(path: str, rows: List[Tuple[str, int, int, Tuple[int, int, int, int]]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["列名", "起始行", "结束行", "x0", "y0", "x1", "y1"])
        for column, rs, re_, rect in rows:
            writer.writerow([column, rs, re_, *[int(round(v)) for v in rect]])


def build_page1_grid(x_pages_left: int = 660) -> List[Tuple[str, int, int, tuple]]:
    """All page-1 cells in CSV order. ``x_pages_left`` tweaks the row-3 页数
    cell (660 in v1 = printed boundary; 678 in v2 = corrected edge)."""
    rows: List[Tuple[str, int, int, tuple]] = []
    cn = {k: v[1] for k, v in COL_BY_KEY.items()}
    for r in range(1, 7):
        for key in ("no", "arch", "title", "pages", "ret", "remark"):
            if key == "remark" and r == 5:
                continue  # covered by the merged remark cell emitted at row 4
            if key == "remark" and r == 4:
                rect = (COL_BY_KEY["remark"][3], ROW_TOP0 + 3 * ROW_H,
                        COL_BY_KEY["remark"][4], ROW_TOP0 + 5 * ROW_H)
                rows.append((cn["remark"], 4, 5, rect))
                continue
            x0ov = x_pages_left if (key == "pages" and r == 3) else None
            rows.append((cn[key], r, r, cell_rect(key, r, 1, x0_override=x0ov)))
    return rows


def build_page2_grid() -> List[Tuple[str, int, int, tuple]]:
    rows: List[Tuple[str, int, int, tuple]] = []
    cn = {k: v[1] for k, v in COL_BY_KEY.items()}
    for r in range(7, 11):
        for key in ("no", "arch", "title", "pages", "ret", "remark"):
            if key == "remark" and r == 10:
                continue
            if key == "remark" and r == 9:
                rect = (COL_BY_KEY["remark"][3], row_band(9, 7)[0],
                        COL_BY_KEY["remark"][4], row_band(10, 7)[1])
                rows.append((cn["remark"], 9, 10, rect))
                continue
            rows.append((cn[key], r, r, cell_rect(key, r, 7)))
    return rows


def write_readme(out_dir: str) -> None:
    text = """# 移交清册样例（格表 → 台账 CSV）

这套文件配合主应用的「本页格表」功能使用：

1. 在首页上传本目录的 `page_1.png`、`page_2.png`（多选）和 `ocr.csv`，
   进入编辑页。
2. 切到第 1 页，在右侧「本页格表」上传 `grid_v1.csv`：
   - 共 35 个格，列名为 `序号 / 档号 / 题名 / 页数 / 保管期限 / 备注`；
   - 第 4–5 行的「备注」是合并格（`起始行=4, 结束行=5`），值
     `TRANSFER IN PERSON` 会填入输出的第 4、5 行；
   - 第 3 行题名末尾的 `DISTRICT` 是一个刻意放宽的 OCR 词框
     （x1=676），与「题名」格（x1=660）和「页数」格（x0=660）都有
     正面积重叠，因此被判为**跨格词**暂不归格，第 3 行不进入整册 CSV。
3. 用 `grid_bad_bounds.csv`（格框 x1=1200 超出 1100 宽页图）或
   `grid_bad_conflict.csv`（同列「序号」两行区间重叠）试传：接口返回
   400，本页仍沿用上一份格表 `grid_v1.csv`。
4. 切到第 2 页上传 `grid_page2.csv`（行号 7–10，第 9–10 行备注合并）；
   第 1 页的格表与结果不受影响。
5. 点「生成并下载整册台账 CSV」（或直接打开 `/api/documents/<id>/ledger.csv`）。
   v1 下输出 9 行（第 1 页缺第 3 行，第 2 页 4 行齐全），表头为
   `page,row,序号,档号,题名,页数,保管期限,备注`，`page/row` 保留原页号
   与原行号。
6. 回到第 1 页改传 `grid_v2.csv`：它把第 3 行「页数」格左缘从 660
   右移到 678，放宽的 `DISTRICT` 只与「题名」格正面积重叠，于是归入
   题名（格内按 OCR 顺序拼接为 `SURVEY RECORDS NORTH DISTRICT`），
   第 3 行恢复收录，整册变为 10 行。

`grid_v1.csv` 与 `grid_v2.csv` 的唯一差异是第 3 行「页数」格的 x0。
重新生成图片与 CSV：`python scripts/generate_qingce_sample.py`。
"""
    with open(os.path.join(out_dir, "README.md"), "w", encoding="utf-8") as fh:
        fh.write(text)


def main(out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    ocr_rows: List[List[object]] = []

    render_page(1, PAGE1_HEIGHT, "TRANSFER INVENTORY  -  PAGE 1",
                PAGE1_ROWS, first_row=1, out_dir=out_dir, ocr_rows=ocr_rows)
    render_page(2, PAGE2_HEIGHT, "TRANSFER INVENTORY  -  PAGE 2",
                PAGE2_ROWS, first_row=7, out_dir=out_dir, ocr_rows=ocr_rows)

    ocr_path = os.path.join(out_dir, "ocr.csv")
    with open(ocr_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["page", "word", "x0", "y0", "x1", "y1"])
        writer.writerows(ocr_rows)

    write_grid(os.path.join(out_dir, "grid_v1.csv"), build_page1_grid(660))
    write_grid(os.path.join(out_dir, "grid_v2.csv"), build_page1_grid(678))
    write_grid(os.path.join(out_dir, "grid_page2.csv"), build_page2_grid())

    # Invalid grid A: one box extends past the 1100x580 page-1 image.
    bad_bounds = build_page1_grid(660)
    col, rs, re_, rect = bad_bounds[0]  # first cell: 序号 row 1
    bad_bounds[0] = (col, rs, re_, (rect[0], rect[1], 1200, rect[3]))
    write_grid(os.path.join(out_dir, "grid_bad_bounds.csv"), bad_bounds)

    # Invalid grid B: same column 序号, row intervals overlap at row 3.
    bad_conflict = [
        ("序号", 1, 1, (60, 150, 120, 210)),
        ("序号", 2, 3, (60, 210, 120, 330)),
        ("序号", 3, 3, (60, 270, 120, 330)),
        ("题名", 1, 1, (300, 150, 660, 210)),
    ]
    write_grid(os.path.join(out_dir, "grid_bad_conflict.csv"), bad_conflict)
    write_readme(out_dir)

    print(f"wrote qingce sample ({len(ocr_rows)} OCR words, 2 pages, "
          f"grid v1/v2/page2 + 2 invalid grids + README) to {out_dir}")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample", "qingce"
    )
    main(target)
