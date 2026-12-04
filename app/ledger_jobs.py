"""Background whole-book ledger CSV export.

Mirrors the PDF export job: the snapshot (including every page's active grid
table) is taken under the document lock when the job starts; the CSV is built
from that deep-copied snapshot in a worker thread. Uploading or replacing a
grid table while the download is being prepared therefore never changes the
file -- each ledger file is produced from the grids present at download
initiation. The CSV is written to a ``.tmp`` file and atomically renamed on
success; a failure removes the temp file and marks the job ``error``.
"""

from __future__ import annotations

import os
import threading
import time
import traceback
import uuid
from typing import Any, Dict, List

from .grid import build_ledger_csv, ledger_snapshot_summary
from .storage import Document, ExportJob, Store


def start_ledger_job(store: Store, doc: Document) -> ExportJob:
    """Register a ledger-CSV job from the current grids and spawn its thread."""
    job = ExportJob(id=uuid.uuid4().hex, doc_id=doc.id, kind="ledger")
    with doc.lock:
        snapshot = doc.snapshot()
        job.snapshot_summary = ledger_snapshot_summary(snapshot)
        store.add_job(doc, job)

    thread = threading.Thread(
        target=_run,
        name=f"ledger-{doc.id[:8]}-{job.id[:8]}",
        args=(store, doc, job, snapshot),
        daemon=True,
    )
    thread.start()
    return job


def _run(
    store: Store,
    doc: Document,
    job: ExportJob,
    snapshot: List[Dict[str, Any]],
) -> None:
    job.status = "running"
    job.started_at = time.time()
    tmp_path = store.temp_ledger_csv_path(doc.id, job.id)
    out_path = store.ledger_csv_path(doc.id, job.id)
    try:
        csv_text = build_ledger_csv(snapshot)
        # newline="" lets csv own line endings; we emit LF explicitly.
        with open(tmp_path, "w", encoding="utf-8", newline="") as fh:
            fh.write(csv_text)
        os.replace(tmp_path, out_path)
        with doc.lock:
            job.status = "done"
            job.file_name = f"{doc.title or doc.id}-ledger.csv"
    except Exception as exc:  # noqa: BLE001 - surfaced through job state
        traceback.print_exc()
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        with doc.lock:
            job.status = "error"
            job.error = f"{type(exc).__name__}: {exc}"
    finally:
        job.finished_at = time.time()
