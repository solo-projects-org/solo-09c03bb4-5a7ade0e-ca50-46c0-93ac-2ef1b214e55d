"""Real-server trial for the 格表 -> 台账 CSV feature.

Run against a live server (the same entrypoint the Docker image uses)::

    # terminal 1
    DATA_DIR=/tmp/qingce-data .venv/bin/gunicorn \\
        --bind 127.0.0.1:8000 --workers 1 --threads 8 --timeout 300 app.wsgi:app
    # terminal 2
    .venv/bin/python tests/smoke_ledger.py

It drives the exact archivist flow from the task:

  upload qingce document -> upload grid v1 -> inspect assignment / cross-cell
  rows -> reject two invalid grids and confirm the old grid survives -> upload
  page-2 grid and confirm page 1 is untouched -> download ledger CSV before
  the grid swap -> swap to grid v2 -> inspect again -> download after ->
  prove a job file is bound to the grids at initiation even when the grid is
  swapped immediately after starting the job.

Artifacts (CSV downloads) are saved under /tmp/ledger-smoke-<pid>/.
"""

import os
import sys
import time

import requests

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
SAMPLE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample", "qingce"
)
RUN_DIR = f"/tmp/ledger-smoke-{os.getpid()}"
os.makedirs(RUN_DIR, exist_ok=True)


def wait_job(http, doc_id, job_id, path="ledger-jobs", timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = http.get(f"{BASE}/api/documents/{doc_id}/{path}/{job_id}").json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.1)
    raise RuntimeError(f"job {job_id} timed out")


def upload_grid(http, doc_id, page, filename):
    with open(os.path.join(SAMPLE, filename), "rb") as fh:
        return http.post(
            f"{BASE}/api/documents/{doc_id}/pages/{page}/grid",
            files={"grid_csv": (filename, fh, "text/csv")},
        )


def download_ledger_job(http, doc_id, job_id, save_as):
    r = http.get(f"{BASE}/api/documents/{doc_id}/ledger-jobs/{job_id}/download")
    assert r.status_code == 200, (r.status_code, r.text[:200])
    assert "text/csv" in r.headers.get("Content-Type", ""), r.headers
    path = os.path.join(RUN_DIR, save_as)
    with open(path, "wb") as fh:
        fh.write(r.content)
    return r.text, path


def main():
    http = requests.Session()
    print(f"BASE = {BASE}")
    assert os.path.isdir(SAMPLE), f"sample dir missing: {SAMPLE}"

    # 0. Server up?
    for _ in range(50):
        try:
            if http.get(BASE + "/", timeout=2).status_code == 200:
                break
        except requests.RequestException:
            pass
        time.sleep(0.2)
    else:
        raise SystemExit("server is not reachable at " + BASE)
    print("0. server reachable; trial artifacts in", RUN_DIR)

    # 1. Upload the qingce document (2 pages + OCR CSV).
    with open(os.path.join(SAMPLE, "page_1.png"), "rb") as p1, \
         open(os.path.join(SAMPLE, "page_2.png"), "rb") as p2, \
         open(os.path.join(SAMPLE, "ocr.csv"), "rb") as csv_f:
        r = http.post(
            f"{BASE}/documents",
            data={"title": "移交清册-样例"},
            files=[
                ("pages", ("page_1.png", p1, "image/png")),
                ("pages", ("page_2.png", p2, "image/png")),
                ("ocr_csv", ("ocr.csv", csv_f, "text/csv")),
            ],
            allow_redirects=False,
        )
    assert r.status_code in (302, 303), r.text[:500]
    doc_id = r.headers["Location"].rstrip("/").split("/")[-1]
    print("1. qingce document uploaded, doc_id =", doc_id)

    page1 = http.get(f"{BASE}/api/documents/{doc_id}/pages/1").json()
    assert page1["grid"] is None and len(page1["words"]) > 50
    print("2. page 1 loaded:", len(page1["words"]), "OCR words, no grid yet")

    # 3. Upload grid v1 and inspect the verification result.
    r = upload_grid(http, doc_id, 1, "grid_v1.csv")
    assert r.status_code == 200, (r.status_code, r.text)
    p1 = r.json()
    g = p1["grid"]
    amb = [(a["text"], a["columns"], a["rows"]) for a in g["ambiguous_words"]]
    print("3. grid_v1 accepted:", g["cell_count"], "cells;",
          "ambiguous =", amb)
    assert len(amb) == 1 and amb[0][0] == "DISTRICT" and amb[0][1] == ["题名", "页数"]
    cross_id = g["ambiguous_words"][0]["word_id"]
    assert g["excluded_rows"] == [{"row": 3, "cross_word_ids": [cross_id]}], g["excluded_rows"]
    assert g["included_rows"] == [1, 2, 4, 5, 6], g["included_rows"]
    merged = next(c for c in g["cells"] if c["column"] == "备注" and c["row_start"] == 4)
    assert merged["text"] == "TRANSFER IN PERSON", merged
    print("   row 3 excluded by cross-cell DISTRICT; merged 备注(4-5) value =",
          repr(merged["text"]))

    # 4. Invalid grids must be rejected and the previous grid retained.
    r = upload_grid(http, doc_id, 1, "grid_bad_bounds.csv")
    assert r.status_code == 400 and "越界" in r.json()["error"], r.text
    print("4a. out-of-bounds grid rejected:", r.json()["error"][:80], "...")
    r = upload_grid(http, doc_id, 1, "grid_bad_conflict.csv")
    assert r.status_code == 400 and "同一行" in r.json()["error"], r.text
    print("4b. same-column row conflict rejected:", r.json()["error"][:80], "...")
    p1 = http.get(f"{BASE}/api/documents/{doc_id}/pages/1").json()
    assert p1["grid_source"] == "grid_v1.csv" and p1["grid"]["cell_count"] == 35
    print("4c. previous grid grid_v1.csv still active (35 cells)")

    # 5. Page 2 grid is independent of page 1.
    r = upload_grid(http, doc_id, 2, "grid_page2.csv")
    assert r.status_code == 200, r.text
    p2 = r.json()
    assert p2["grid"]["covered_rows"] == [7, 8, 9, 10]
    m2 = next(c for c in p2["grid"]["cells"] if c["column"] == "备注" and c["row_start"] == 9)
    assert m2["text"] == "COPY MADE AT REQUEST", m2
    p1 = http.get(f"{BASE}/api/documents/{doc_id}/pages/1").json()
    assert p1["grid_source"] == "grid_v1.csv"
    print("5. page 2 grid accepted (rows 7-10, merged 备注 9-10); page 1 stays",
          p1["grid_source"])

    # 6. Synchronous current CSV quick check + save.
    r = http.get(f"{BASE}/api/documents/{doc_id}/ledger.csv")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/csv")
    sync_before = r.text
    with open(os.path.join(RUN_DIR, "ledger_sync_before.csv"), "w", encoding="utf-8") as fh:
        fh.write(sync_before)
    sync_lines = sync_before.splitlines()
    assert not any(l.startswith("1,3,") for l in sync_lines)
    assert any(line.startswith("1,4,") and line.endswith("TRANSFER IN PERSON")
               for line in sync_lines)
    assert any(line.startswith("1,5,") and line.endswith("TRANSFER IN PERSON")
               for line in sync_lines)
    print("6. sync ledger.csv (v1): row 3 absent; merged value fills rows 4 and 5")

    # 7. Async job #1 from the v1 snapshot -> download BEFORE swap.
    job = http.post(f"{BASE}/api/documents/{doc_id}/ledger-exports").json()
    job = wait_job(http, doc_id, job["id"])
    assert job["status"] == "done", job
    before_text, before_path = download_ledger_job(http, doc_id, job["id"], "ledger_before_v1.csv")
    before_lines = before_text.splitlines()
    assert before_lines[0] == "page,row,序号,档号,题名,页数,保管期限,备注"
    assert not any(l.startswith("1,3,") for l in before_lines)
    assert any(l.startswith("2,10,") and l.endswith("COPY MADE AT REQUEST") for l in before_lines)
    print("7. ledger job #1 (v1 snapshot) downloaded:", before_path,
          f"({len(before_lines) - 1} data rows)")

    # 8. Swap page 1 to grid v2 and re-check.
    r = upload_grid(http, doc_id, 1, "grid_v2.csv")
    assert r.status_code == 200, r.text
    p1 = r.json()
    g2 = p1["grid"]
    assert g2["ambiguous_words"] == [] and g2["excluded_rows"] == []
    assert g2["included_rows"] == [1, 2, 3, 4, 5, 6]
    row3 = next(c for c in g2["cells"] if c["column"] == "题名" and c["row_start"] == 3)
    assert row3["text"] == "SURVEY RECORDS NORTH DISTRICT", row3["text"]
    print("8. swapped to grid_v2: no cross-cell words; row 3 included with",
          repr(row3["text"]))

    # 9. Async job #2 from v2 -> download AFTER swap.
    job2 = http.post(f"{BASE}/api/documents/{doc_id}/ledger-exports").json()
    job2 = wait_job(http, doc_id, job2["id"])
    assert job2["status"] == "done", job2
    after_text, after_path = download_ledger_job(http, doc_id, job2["id"], "ledger_after_v2.csv")
    after_lines = after_text.splitlines()
    row3_line = next(l for l in after_lines if l.startswith("1,3,"))
    assert "SURVEY RECORDS NORTH DISTRICT" in row3_line, row3_line
    assert any(l.startswith("1,4,") and l.endswith("TRANSFER IN PERSON") for l in after_lines)
    assert any(l.startswith("2,9,") and l.endswith("COPY MADE AT REQUEST") for l in after_lines)
    assert len(after_lines) - 1 == 10  # 6 page-1 rows + 4 page-2 rows
    print("9. ledger job #2 (v2) downloaded:", after_path,
          f"({len(after_lines) - 1} data rows); row3 =", row3_line)

    # 10. Snapshot binding during a swap: job started on v2, swap to v1 right
    #     after initiation -> its file must still be the v2 (initiation) data.
    j3 = http.post(f"{BASE}/api/documents/{doc_id}/ledger-exports").json()
    r = upload_grid(http, doc_id, 1, "grid_v1.csv")
    assert r.status_code == 200
    j3 = wait_job(http, doc_id, j3["id"])
    assert j3["status"] == "done", j3
    j3_text, j3_path = download_ledger_job(http, doc_id, j3["id"], "ledger_j3_started_on_v2_then_swapped_v1.csv")
    assert any(l.startswith("1,3,") for l in j3_text.splitlines()), "J3 must use v2 snapshot"
    print("10a. job started at v2 then grid swapped to v1: file still contains row 3 (snapshot bound at initiation)")

    # And the reverse: job started on v1, swap to v2 immediately -> file is v1.
    j4 = http.post(f"{BASE}/api/documents/{doc_id}/ledger-exports").json()
    r = upload_grid(http, doc_id, 1, "grid_v2.csv")
    assert r.status_code == 200
    j4 = wait_job(http, doc_id, j4["id"])
    assert j4["status"] == "done", j4
    j4_text, j4_path = download_ledger_job(http, doc_id, j4["id"], "ledger_j4_started_on_v1_then_swapped_v2.csv")
    assert not any(l.startswith("1,3,") for l in j4_text.splitlines()), "J4 must use v1 snapshot"
    print("10b. job started at v1 then grid swapped to v2: file still omits row 3 (snapshot bound at initiation)")

    # 11. Editor page and job lists render over HTTP.
    assert http.get(f"{BASE}/documents/{doc_id}").status_code == 200
    ledger_jobs = http.get(f"{BASE}/api/documents/{doc_id}/ledger-jobs").json()["jobs"]
    assert len(ledger_jobs) == 4 and all(j["status"] == "done" for j in ledger_jobs)
    print("11. editor page 200; ledger job list has", len(ledger_jobs), "done jobs")

    print("\nALL LEDGER SMOKE CHECKS PASSED")
    print("Downloaded artifacts:")
    for name in sorted(os.listdir(RUN_DIR)):
        print("  ", os.path.join(RUN_DIR, name))


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print("SMOKE FAILED:", exc)
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        print("SMOKE ERROR:", type(exc).__name__, exc)
        sys.exit(2)
