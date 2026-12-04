"""Tests for the grid-table (格表) -> ledger CSV feature.

Covers the archive rules end to end:

* grid CSV parsing with Chinese / English / headerless / range layouts;
* all-or-nothing validation (out-of-bounds box, same-column row overlap) and
  retention of the previous grid after a rejected upload;
* OCR word assignment: exactly one positive-area cell -> assigned in OCR
  order; >1 cells -> cross-cell word held back; 0 cells -> unassigned;
* merged cell value copied to every covered row;
* whole-book CSV keeps original page/row columns and drops rows affected by
  cross-cell words;
* per-page grid independence; ledger job snapshot immutability under a swap
  while the job is rendering; HTTP routes and downloads.

Runs standalone: ``python tests/test_ledger.py`` (also pytest-compatible).
"""

import io
import os
import sys
import tempfile
import threading
import time

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.grid import (  # noqa: E402
    GridError,
    build_ledger_csv,
    evaluate_grid,
    parse_grid_csv,
)


# -- helpers ---------------------------------------------------------------

def stream(text: str) -> io.BytesIO:
    return io.BytesIO(text.encode("utf-8"))


def word(wid, text, x0, y0, x1, y1):
    return {"id": wid, "text": text, "rect": {"x0": float(x0), "y0": float(y0),
                                              "x1": float(x1), "y1": float(y1)}}


GRID_CSV = """列名,起始行,结束行,x0,y0,x1,y1
序号,1,1,0,0,40,30
题名,1,1,50,0,200,30
备注,1,2,210,0,300,60
"""

WORDS = [
    word("w1", "ONE", 5, 5, 35, 25),          # inside 序号 r1 cell
    word("w2", "HELLO", 60, 5, 120, 25),      # inside 题名 r1 cell
    word("w3", "WORLD", 130, 5, 190, 25),     # inside 题名 r1 cell (order!)
    word("w4", "MERGED", 220, 10, 290, 25),   # inside merged 备注 r1-2
    word("w5", "AGAIN", 220, 35, 280, 55),    # inside merged 备注 r1-2 (row 2 band)
    word("w6", "CROSS", 190, 5, 230, 25),     # overlaps 题名 (..200) and 备注 (210..)
    word("w7", "OUTSIDE", 400, 400, 460, 430),  # no cell overlap
]


def parse_sample_grid():
    return parse_grid_csv(stream(GRID_CSV), 500, 500, source_name="grid.csv")


# -- parser tests ----------------------------------------------------------

def test_parse_chinese_header_and_merged_span():
    grid = parse_sample_grid()
    assert [c["column"] for c in grid["cells"]] == ["序号", "题名", "备注"]
    assert grid["cells"][2]["row_start"] == 1 and grid["cells"][2]["row_end"] == 2
    assert grid["cells"][0]["id"] == "g0001"


def test_parse_english_aliases_and_xywh():
    text = (
        "Column,RowStart,RowEnd,X,Y,Width,Height\n"
        "No,1,1,0,0,40,30\n"
        "Title,2,3,50,10,150,40\n"
    )
    grid = parse_grid_csv(stream(text), 500, 500)
    assert grid["cells"][0]["rect"] == {"x0": 0.0, "y0": 0.0, "x1": 40.0, "y1": 30.0}
    assert grid["cells"][1]["rect"] == {"x0": 50.0, "y0": 10.0, "x1": 200.0, "y1": 50.0}
    assert (grid["cells"][1]["row_start"], grid["cells"][1]["row_end"]) == (2, 3)


def test_parse_headerless_seven_columns():
    text = "A,1,1,0,0,10,10\nB,2,4,0,20,10,60\n"
    grid = parse_grid_csv(stream(text), 100, 100)
    assert [(c["column"], c["row_start"], c["row_end"]) for c in grid["cells"]] == [
        ("A", 1, 1), ("B", 2, 4)]


def test_parse_range_column_variants():
    for rng in ("3-5", "3~5", "3–5", "第3行至第5行"):
        text = f"列名,行范围,x0,y0,x1,y1\n备注,{rng},0,0,10,10\n"
        grid = parse_grid_csv(stream(text), 100, 100)
        assert (grid["cells"][0]["row_start"], grid["cells"][0]["row_end"]) == (3, 5), rng


def test_out_of_bounds_box_rejected():
    bad = GRID_CSV.replace("210,0,300,60", "210,0,501,60")
    try:
        parse_grid_csv(stream(bad), 500, 500)
    except GridError as exc:
        assert "越界" in str(exc)
    else:
        raise AssertionError("expected GridError for out-of-bounds cell")


def test_same_column_row_overlap_rejected():
    bad = (
        "列名,起始行,结束行,x0,y0,x1,y1\n"
        "序号,1,2,0,0,40,30\n"
        "序号,2,3,0,40,40,70\n"   # shares row 2
        "题名,1,1,50,0,200,30\n"
    )
    try:
        parse_grid_csv(stream(bad), 500, 500)
    except GridError as exc:
        assert "同列" in str(exc) and "同一行" in str(exc)
    else:
        raise AssertionError("expected GridError for same-column overlap")


def test_adjacent_row_spans_do_not_conflict():
    text = (
        "列名,起始行,结束行,x0,y0,x1,y1\n"
        "备注,1,2,210,0,300,60\n"
        "备注,3,4,210,60,300,120\n"   # [1,2] and [3,4] touch but share no row
    )
    grid = parse_grid_csv(stream(text), 500, 500)
    assert len(grid["cells"]) == 2


def test_bad_row_order_and_empty_file_rejected():
    try:
        parse_grid_csv(stream("列名,起始行,结束行,x0,y0,x1,y1\nA,5,2,0,0,10,10\n"), 100, 100)
    except GridError as exc:
        assert "早于" in str(exc)
    else:
        raise AssertionError("expected rejection for inverted row range")
    try:
        parse_grid_csv(stream("\n\n"), 100, 100)
    except GridError:
        pass
    else:
        raise AssertionError("expected rejection for empty grid CSV")


# -- assignment / evaluation tests -----------------------------------------

def test_assignment_order_merged_and_cross():
    ev = evaluate_grid(parse_sample_grid(), WORDS)
    # w1 -> 序号; w2,w3 -> 题名 in OCR order; w4,w5 -> merged 备注.
    assert ev["assignment"]["w1"] == "g0001"
    assert ev["assignment"]["w2"] == "g0002"
    assert ev["assignment"]["w3"] == "g0002"
    assert ev["assignment"]["w4"] == "g0003"
    assert ev["assignment"]["w5"] == "g0003"
    title_cell = next(c for c in ev["cells"] if c["column"] == "题名")
    assert title_cell["text"] == "HELLO WORLD"  # OCR original order, space joined
    merged_cell = next(c for c in ev["cells"] if c["column"] == "备注")
    assert merged_cell["text"] == "MERGED AGAIN"
    assert merged_cell["merged"] is True
    # w6 overlaps two cells -> held back as cross-cell. The overlapped 备注
    # cell is merged across rows 1-2, so BOTH rows are in the ambiguity's
    # footprint and are excluded from the whole-book CSV.
    assert [a["word_id"] for a in ev["ambiguous_words"]] == ["w6"]
    assert set(ev["ambiguous_words"][0]["cell_ids"]) == {"g0002", "g0003"}
    assert ev["ambiguous_words"][0]["rows"] == [1, 2]
    # w7 overlaps nothing.
    assert ev["unassigned_word_ids"] == ["w7"]
    status = {rs["row"]: rs for rs in ev["row_status"]}
    assert status[1]["included"] is False and status[1]["cross_word_ids"] == ["w6"]
    assert status[2]["included"] is False and status[2]["cross_word_ids"] == ["w6"]
    assert ev["included_rows"] == []
    assert ev["excluded_rows"] == [
        {"row": 1, "cross_word_ids": ["w6"]},
        {"row": 2, "cross_word_ids": ["w6"]},
    ]


def test_edge_only_contact_is_not_overlap():
    grid = parse_grid_csv(stream(
        "列名,起始行,结束行,x0,y0,x1,y1\nA,1,1,0,0,10,10\n"), 100, 100)
    # Word box shares only the edge x=10 -> zero area -> no assignment.
    ev = evaluate_grid(grid, [word("w1", "EDGE", 10, 0, 30, 10)])
    assert ev["assignment"] == {}
    assert ev["unassigned_word_ids"] == ["w1"]
    assert ev["ambiguous_words"] == []


def test_build_ledger_csv_keeps_pages_rows_and_fills_merged():
    # Clean page-1 grid: a merged 备注 cell spans rows 1-2 with no cross word.
    grid1 = parse_grid_csv(stream(
        "列名,起始行,结束行,x0,y0,x1,y1\n"
        "序号,1,1,0,0,40,30\n"
        "题名,1,1,50,0,200,30\n"
        "备注,1,2,210,0,300,60\n"), 500, 500, source_name="g1.csv")
    page1_words = [
        word("w1", "ONE", 5, 5, 35, 25),
        word("w2", "HELLO", 60, 5, 120, 25),
        word("w3", "WORLD", 130, 5, 190, 25),
        word("w4", "MERGED", 220, 10, 290, 25),
        word("w5", "AGAIN", 220, 35, 280, 55),
        word("w7", "OUTSIDE", 400, 400, 460, 430),
    ]
    grid2 = parse_grid_csv(stream(
        "列名,起始行,结束行,x0,y0,x1,y1\n"
        "序号,7,7,0,0,40,30\n"
        "备注,8,9,50,0,200,60\n"), 500, 500, source_name="g2.csv")
    page2_words = [
        word("p2w1", "SEVEN", 5, 5, 35, 25),
        word("p2w2", "SECOND", 60, 10, 120, 50),
    ]
    snap = [
        {"page_no": 1, "words": page1_words, "grid": grid1},
        {"page_no": 2, "words": page2_words, "grid": grid2},
    ]
    csv_text = build_ledger_csv(snap)
    lines = csv_text.strip().splitlines()
    assert lines[0] == "page,row,序号,题名,备注"
    # Row 1: every column filled; row 2: only the merged 备注 repeats its value.
    assert lines[1] == "1,1,ONE,HELLO WORLD,MERGED AGAIN"
    assert lines[2] == "1,2,,,MERGED AGAIN"
    # Page 2 row 7 has 序号; rows 8 and 9 both receive the merged 备注 value.
    assert lines[3] == "2,7,SEVEN,,"
    assert lines[4] == "2,8,,,SECOND"
    assert lines[5] == "2,9,,,SECOND"
    # Ordered by original page then original row number.
    assert [l.split(",")[0:2] for l in lines[1:]] == [
        ["1", "1"], ["1", "2"], ["2", "7"], ["2", "8"], ["2", "9"]
    ]


def test_pages_without_grid_are_skipped():
    csv_text = build_ledger_csv([
        {"page_no": 1, "words": WORDS, "grid": None},
        {"page_no": 2, "words": [], "grid": {"cells": [], "source_name": "x"}},
    ])
    assert csv_text == "page,row\n"


# -- HTTP integration ------------------------------------------------------

def make_png(path, w=600, h=400):
    Image.new("RGB", (w, h), "white").save(path, format="PNG")


def new_client_with_two_pages():
    tmp = tempfile.mkdtemp(prefix="ledger-test-")
    p1 = os.path.join(tmp, "page_1.png")
    p2 = os.path.join(tmp, "page_2.png")
    make_png(p1, 600, 500)
    make_png(p2, 600, 500)
    ocr = os.path.join(tmp, "ocr.csv")
    with open(ocr, "w", encoding="utf-8") as fh:
        fh.write("page,word,x0,y0,x1,y1\n")
        # Page 1 mirrors WORDS geometry (scaled into 600x400).
        for w in WORDS:
            r = w["rect"]
            fh.write(f"1,{w['text']},{r['x0']:.0f},{r['y0']:.0f},{r['x1']:.0f},{r['y1']:.0f}\n")
        fh.write("2,PAGE2WORD,10,10,90,40\n")
    app = create_app(data_dir=os.path.join(tmp, "data"))
    client = app.test_client()
    with open(p1, "rb") as a, open(p2, "rb") as b, open(ocr, "rb") as c:
        resp = client.post(
            "/documents",
            data={"title": "ledger-test", "pages": [(a, "page_1.png"), (b, "page_2.png")],
                  "ocr_csv": [(c, "ocr.csv")]},
            content_type="multipart/form-data",
        )
    assert resp.status_code in (302, 303), resp.data
    doc_id = resp.headers["Location"].rstrip("/").split("/")[-1]
    return client, doc_id, tmp


def grid_upload(client, doc_id, page, csv_text, filename="grid.csv"):
    return client.post(
        f"/api/documents/{doc_id}/pages/{page}/grid",
        data={"grid_csv": (io.BytesIO(csv_text.encode("utf-8")), filename)},
        content_type="multipart/form-data",
    )


def wait_ledger_job(client, doc_id, job_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/documents/{doc_id}/ledger-jobs/{job_id}").get_json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError("ledger job timed out")


def test_http_upload_validation_rollback_and_independence():
    client, doc_id, _tmp = new_client_with_two_pages()

    r = grid_upload(client, doc_id, 1, GRID_CSV, "grid_v1.csv")
    assert r.status_code == 200, r.get_data(as_text=True)
    state = r.get_json()
    assert state["grid"]["source_name"] == "grid_v1.csv"
    assert state["grid"]["cross_word_count"] == 1

    # Out-of-bounds upload is rejected and the previous grid stays active.
    bad_bounds = GRID_CSV.replace("210,0,300,60", "210,0,601,60")
    r = grid_upload(client, doc_id, 1, bad_bounds, "grid_bad.csv")
    assert r.status_code == 400
    assert "越界" in r.get_json()["error"]
    state = client.get(f"/api/documents/{doc_id}/pages/1").get_json()
    assert state["grid_source"] == "grid_v1.csv"
    assert state["grid"]["cell_count"] == 3

    # Same-column conflict is rejected too.
    bad_conflict = (
        "列名,起始行,结束行,x0,y0,x1,y1\n"
        "序号,1,2,0,0,40,30\n"
        "序号,2,3,0,40,40,70\n"
    )
    r = grid_upload(client, doc_id, 1, bad_conflict)
    assert r.status_code == 400 and "同一行" in r.get_json()["error"]
    state = client.get(f"/api/documents/{doc_id}/pages/1").get_json()
    assert state["grid_source"] == "grid_v1.csv"

    # A missing file field is a clean 400.
    r = client.post(f"/api/documents/{doc_id}/pages/1/grid", data={},
                    content_type="multipart/form-data")
    assert r.status_code == 400

    # Grid for page 2 does not touch page 1's grid.
    page2_grid = "列名,起始行,结束行,x0,y0,x1,y1\n列名,7,7,0,0,100,60\n"
    r = grid_upload(client, doc_id, 2, page2_grid, "grid_p2.csv")
    assert r.status_code == 200
    p1 = client.get(f"/api/documents/{doc_id}/pages/1").get_json()
    p2 = client.get(f"/api/documents/{doc_id}/pages/2").get_json()
    assert p1["grid_source"] == "grid_v1.csv"
    assert p2["grid_source"] == "grid_p2.csv"

    # Missing page -> 404.
    assert grid_upload(client, doc_id, 99, GRID_CSV).status_code == 404


def test_http_sync_csv_and_ledger_job_download():
    client, doc_id, _tmp = new_client_with_two_pages()
    grid_upload(client, doc_id, 1, GRID_CSV)
    grid_upload(client, doc_id, 2,
                "列名,起始行,结束行,x0,y0,x1,y1\n备注,7,7,0,0,100,60\n")

    r = client.get(f"/api/documents/{doc_id}/ledger.csv")
    assert r.status_code == 200
    assert r.mimetype == "text/csv"
    body = r.data.decode("utf-8")
    assert body.splitlines()[0] == "page,row,序号,题名,备注"
    # Page 1 rows 1-2 are both excluded: the CROSS word overlaps the 题名 cell
    # and the merged 备注 cell spanning rows 1-2.
    assert not any(l.startswith("1,1,") for l in body.splitlines())
    assert not any(l.startswith("1,2,") for l in body.splitlines())
    # Page 2 row 7 present with its original row number and 备注 value.
    p2row = next(l for l in body.splitlines() if l.startswith("2,7,"))
    assert p2row == "2,7,,,PAGE2WORD"

    # No-grid document -> 409.
    tmp = tempfile.mkdtemp(prefix="ledger-empty-")
    img = os.path.join(tmp, "page_1.png")
    make_png(img)
    ocr = os.path.join(tmp, "ocr.csv")
    with open(ocr, "w") as fh:
        fh.write("page,word,x0,y0,x1,y1\n1,HI,0,0,10,10\n")
    app = create_app(data_dir=os.path.join(tmp, "data"))
    c2 = app.test_client()
    with open(img, "rb") as a, open(ocr, "rb") as b:
        resp = c2.post("/documents", data={"pages": [(a, "page_1.png")],
                                           "ocr_csv": [(b, "ocr.csv")]},
                       content_type="multipart/form-data")
    doc2 = resp.headers["Location"].rstrip("/").split("/")[-1]
    assert c2.get(f"/api/documents/{doc2}/ledger.csv").status_code == 409

    # Async job + dedicated download route.
    job = client.post(f"/api/documents/{doc_id}/ledger-exports").get_json()
    assert job["kind"] == "ledger" and job["status"] in ("pending", "running")
    finished = wait_ledger_job(client, doc_id, job["id"])
    assert finished["status"] == "done", finished.get("error")
    assert finished["snapshot_summary"]["grid_page_total"] == 2
    dl = client.get(f"/api/documents/{doc_id}/ledger-jobs/{job['id']}/download")
    assert dl.status_code == 200
    assert "text/csv" in dl.content_type
    assert dl.data.decode("utf-8") == body

    # Ledger jobs are listed separately from PDF jobs.
    ledger_jobs = client.get(f"/api/documents/{doc_id}/ledger-jobs").get_json()["jobs"]
    pdf_jobs = client.get(f"/api/documents/{doc_id}/jobs").get_json()["jobs"]
    assert len(ledger_jobs) == 1 and pdf_jobs == []
    # Download of a missing/unknown ledger job -> 404.
    assert client.get(f"/api/documents/{doc_id}/ledger-jobs/nope/download").status_code == 404


def test_ledger_job_snapshot_is_immune_to_midflight_grid_swap():
    import app.ledger_jobs as lj

    client, doc_id, _tmp = new_client_with_two_pages()
    grid_upload(client, doc_id, 1, GRID_CSV, "grid_before.csv")

    real_build = lj.build_ledger_csv
    captured = {}
    entered = threading.Event()
    release = threading.Event()

    def slow_build(snapshot):
        captured["snapshot"] = snapshot
        entered.set()
        release.wait(timeout=10)
        return real_build(snapshot)

    original = lj.build_ledger_csv
    lj.build_ledger_csv = slow_build
    try:
        job = client.post(f"/api/documents/{doc_id}/ledger-exports").get_json()
        assert entered.wait(timeout=10)
        # The job captured the "before" grid; now swap the page-1 grid while the
        # worker is still rendering. The after grid moves the merged 备注 cell's
        # left edge from 210 to 240, so the CROSS word (x 190..230) no longer
        # overlaps it and becomes a normal 题名 word.
        grid_after = GRID_CSV.replace("备注,1,2,210,0,300,60", "备注,1,2,240,0,300,60")
        r = grid_upload(client, doc_id, 1, grid_after, "grid_after.csv")
        assert r.status_code == 200
        release.set()
        finished = wait_ledger_job(client, doc_id, job["id"])
        assert finished["status"] == "done", finished.get("error")
    finally:
        lj.build_ledger_csv = original
        release.set()

    # The captured snapshot must carry the BEFORE grid source.
    snap = captured["snapshot"]
    p1 = next(p for p in snap if p["page_no"] == 1)
    assert p1["grid"]["source_name"] == "grid_before.csv"
    assert p1["grid"]["cells"][2]["rect"]["x0"] == 210.0

    dl = client.get(f"/api/documents/{doc_id}/ledger-jobs/{job['id']}/download")
    csv_before = dl.data.decode("utf-8")
    before_lines = csv_before.splitlines()
    # Before grid: rows 1-2 excluded (CROSS ambiguous via 题名 + merged 备注)
    # -> no "1,1," / "1,2," lines.
    assert not any(l.startswith("1,1,") for l in before_lines)
    assert not any(l.startswith("1,2,") for l in before_lines)

    # A fresh job from the live (after) grid includes row 1 now: CROSS box
    # (190..230) no longer touches 备注 starting at 240, so it joins 题名 only.
    job2 = client.post(f"/api/documents/{doc_id}/ledger-exports").get_json()
    finished2 = wait_ledger_job(client, doc_id, job2["id"])
    assert finished2["status"] == "done", finished2.get("error")
    csv_after = client.get(
        f"/api/documents/{doc_id}/ledger-jobs/{job2['id']}/download").data.decode("utf-8")
    after_lines = csv_after.splitlines()
    assert any(l.startswith("1,1,") for l in after_lines)
    row1 = next(l for l in after_lines if l.startswith("1,1,"))
    assert "HELLO WORLD CROSS" in row1  # CROSS now assigned to 题名 in OCR order
    assert any(l.startswith("1,2,") for l in after_lines)  # merged 备注 still fills row 2


def test_form_post_grid_route_redirects_with_feedback():
    client, doc_id, _tmp = new_client_with_two_pages()
    r = client.post(
        f"/documents/{doc_id}/pages/1/grid",
        data={"grid_csv": (io.BytesIO(GRID_CSV.encode()), "grid.csv")},
        content_type="multipart/form-data",
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert "grid_ok=1" in r.headers["Location"]

    bad = GRID_CSV.replace("210,0,300,60", "210,0,999,60")
    r = client.post(
        f"/documents/{doc_id}/pages/1/grid",
        data={"grid_csv": (io.BytesIO(bad.encode()), "bad.csv")},
        content_type="multipart/form-data",
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert "grid_error=" in r.headers["Location"]
    state = client.get(f"/api/documents/{doc_id}/pages/1").get_json()
    assert state["grid_source"] == "grid.csv"


def test_editor_page_renders_bootstrap_with_query_params():
    client, doc_id, _tmp = new_client_with_two_pages()
    # Plain editor render (no query) must work.
    r = client.get(f"/documents/{doc_id}")
    assert r.status_code == 200, r.data[:300]
    html = r.data.decode("utf-8")
    assert f'window.DOC_ID = "{doc_id}"' in html
    assert "grid-form" in html and "ledger-rows-table" in html

    # Query params from the no-JS form-post redirect must render without 500
    # (regression: Jinja has no ``int`` constructor global).
    r = client.get(
        f"/documents/{doc_id}?page=2&grid_error="
        + "格表越界" + "&grid_ok=1"
    )
    assert r.status_code == 200, r.data[:300]
    html = r.data.decode("utf-8")
    assert "window.INITIAL_PAGE = 2" in html
    # tojson emits ASCII-escaped JS string literals: 越 = u8d8a, 界 = u754c.
    assert "\\u8d8a\\u754c" in html
    assert "window.GRID_OK = \"1\"" in html

    # Bad page number falls back to the first page.
    r = client.get(f"/documents/{doc_id}?page=99")
    assert r.status_code == 200
    assert "window.INITIAL_PAGE = 1" in r.data.decode("utf-8")


# -- runner ----------------------------------------------------------------

if __name__ == "__main__":
    import inspect

    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                import traceback
                failures += 1
                print(f"FAIL {name}: {exc!r}")
                traceback.print_exc()
    raise SystemExit(1 if failures else 0)
