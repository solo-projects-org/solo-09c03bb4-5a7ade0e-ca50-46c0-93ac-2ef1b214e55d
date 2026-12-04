/* Redaction editor: draw/delete markers on a page and preview the effective
 * coverage the server computes (manual marker + whole overlapping word boxes,
 * expanded transitively). Coordinates sent to the API are always image
 * pixels; the overlay scales with the rendered image size.
 */
(function () {
  "use strict";

  const docId = window.DOC_ID;
  const pages = window.INITIAL_PAGES.slice().sort((a, b) => a - b);

  const el = {
    image: document.getElementById("page-image"),
    overlay: document.getElementById("overlay"),
    wrap: document.getElementById("canvas-wrap"),
    pageNo: document.getElementById("page-no"),
    prev: document.getElementById("prev-page"),
    next: document.getElementById("next-page"),
    previewSolid: document.getElementById("preview-solid"),
    showWords: document.getElementById("show-words"),
    showGrid: document.getElementById("show-grid"),
    rectList: document.getElementById("rect-list"),
    exportBtn: document.getElementById("export-btn"),
    jobList: document.getElementById("job-list"),
    gridForm: document.getElementById("grid-form"),
    gridFile: document.getElementById("grid-file"),
    gridUploadBtn: document.getElementById("grid-upload-btn"),
    gridStatus: document.getElementById("grid-status"),
    gridError: document.getElementById("grid-error"),
    gridSummary: document.getElementById("grid-summary"),
    gridClearBtn: document.getElementById("grid-clear-btn"),
    gridBanner: document.getElementById("grid-banner"),
    ledgerPanel: document.getElementById("ledger-panel"),
    crossWordList: document.getElementById("cross-word-list"),
    ledgerHead: document.getElementById("ledger-rows-head"),
    ledgerBody: document.getElementById("ledger-rows-body"),
    ledgerExportBtn: document.getElementById("ledger-export-btn"),
    ledgerDirectLink: document.getElementById("ledger-direct-link"),
    ledgerJobList: document.getElementById("ledger-job-list"),
  };

  const state = {
    pageNo: (window.INITIAL_PAGE && pages.indexOf(window.INITIAL_PAGE) >= 0)
      ? window.INITIAL_PAGE
      : pages[0],
    page: null,            // server page state
    drawing: false,
    start: null,           // pixel coords where the drag started
    draft: null,           // in-progress rect in pixel coords
    pollTimer: null,
    ledgerPollTimer: null,
  };

  const api = {
    async get(url, opts) {
      const res = await fetch(url, opts);
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.status);
      return res.json();
    },
    page(n) { return this.get(`/api/documents/${docId}/pages/${n}`); },
    addRect(n, rect) {
      return this.get(`/api/documents/${docId}/pages/${n}/rects`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(rect),
      });
    },
    deleteRect(id) {
      return this.get(`/api/documents/${docId}/rects/${id}`, { method: "DELETE" });
    },
    jobs() { return this.get(`/api/documents/${docId}/jobs`); },
    createExport() {
      return this.get(`/api/documents/${docId}/exports`, { method: "POST" });
    },
    uploadGrid(n, file) {
      const fd = new FormData();
      fd.append("grid_csv", file);
      return this.get(`/api/documents/${docId}/pages/${n}/grid`, {
        method: "POST",
        body: fd,
      });
    },
    deleteGrid(n) {
      return this.get(`/api/documents/${docId}/pages/${n}/grid`, { method: "DELETE" });
    },
    ledgerJobs() { return this.get(`/api/documents/${docId}/ledger-jobs`); },
    createLedgerExport() {
      return this.get(`/api/documents/${docId}/ledger-exports`, { method: "POST" });
    },
  };

  // --- coordinate mapping ------------------------------------------------
  function displayScale() {
    // naturalWidth may be 0 before load; fall back to state dimensions.
    const w = el.image.naturalWidth || (state.page && state.page.width) || 1;
    return el.image.clientWidth / w;
  }

  function eventToPixel(ev) {
    const box = el.image.getBoundingClientRect();
    const scale = displayScale();
    const x = Math.min(Math.max(ev.clientX - box.left, 0), box.width) / scale;
    const y = Math.min(Math.max(ev.clientY - box.top, 0), box.height) / scale;
    return { x, y };
  }

  function px(v) { return (v * displayScale()).toFixed(2) + "px"; }

  // --- rendering ----------------------------------------------------------
  function clearOverlay() { el.overlay.innerHTML = ""; }

  function addBox(rect, cls, title, dataId, label) {
    const div = document.createElement("div");
    div.className = "box " + cls;
    div.style.left = px(rect.x0);
    div.style.top = px(rect.y0);
    div.style.width = px(rect.x1 - rect.x0);
    div.style.height = px(rect.y1 - rect.y0);
    if (title) div.title = title;
    if (dataId) div.dataset.id = dataId;
    if (label) {
      const tag = document.createElement("span");
      tag.className = "box-label";
      tag.textContent = label;
      div.appendChild(tag);
    }
    el.overlay.appendChild(div);
    return div;
  }

  function render() {
    clearOverlay();
    const page = state.page;
    if (!page) return;
    const solid = el.previewSolid.checked;
    const grid = page.grid || null;
    const ambiguousIds = new Set((grid ? grid.ambiguous_words : []).map((w) => w.word_id));
    const assignedCell = new Map();
    if (grid) {
      for (const [wordId, cellId] of Object.entries(grid.assignment)) {
        assignedCell.set(wordId, cellId);
      }
    }
    const cellById = new Map((grid ? grid.cells : []).map((c) => [c.id, c]));

    if (el.showWords.checked) {
      const covered = new Set(page.covered_word_ids);
      for (const w of page.words) {
        let cls = "word-box";
        let title = `${w.id}: ${w.text}`;
        if (covered.has(w.id)) cls += " covered";
        if (ambiguousIds.has(w.id)) {
          cls += " cross-word";
          const amb = grid.ambiguous_words.find((a) => a.word_id === w.id);
          title = `跨格词「${w.text}」与 ${amb.columns.join(" / ")} 等 ${amb.cell_ids.length} 格正面积重叠，暂不归格`;
        } else if (assignedCell.has(w.id)) {
          cls += " grid-word";
          const cell = cellById.get(assignedCell.get(w.id));
          if (cell) title += ` → 归入列「${cell.column}」行 ${cell.row_start}${cell.row_end > cell.row_start ? "–" + cell.row_end : ""}`;
        }
        addBox(w.rect, cls, title);
      }
    }

    if (grid && el.showGrid.checked) {
      for (const c of grid.cells) {
        const label = `${c.column} [${c.row_start}${c.row_end > c.row_start ? "–" + c.row_end : ""}]`;
        addBox(
          c.rect,
          c.merged ? "grid-cell merged" : "grid-cell",
          `格 ${c.id}：列「${c.column}」，行 ${c.row_start}${c.row_end > c.row_start ? "–" + c.row_end : ""}，值「${c.text}」`,
          c.id,
          label,
        );
      }
    }

    for (const entry of page.effective_rects) {
      const isManual = entry.source === "manual";
      const cls = isManual
        ? (solid ? "manual solid" : "manual")
        : (solid ? "auto solid" : "auto");
      addBox(entry.rect, cls, isManual ? "手动遮盖框" : `自动扩展：整词 ${entry.word_id}`);
    }

    if (state.draft) addBox(state.draft, "draft", "正在绘制");
    renderRectList();
    renderGridPanel(page);
  }

  function renderRectList() {
    const page = state.page;
    el.rectList.innerHTML = "";
    if (!page) return;

    const covered = new Set(page.covered_word_ids);
    const manualSection = document.createElement("div");
    manualSection.innerHTML = `<h3>手动框（${page.manual_rects.length}）</h3>`;
    if (!page.manual_rects.length) {
      manualSection.insertAdjacentHTML("beforeend", '<p class="hint">暂无，在左侧页图拖拽绘制。</p>');
    }
    for (const r of page.manual_rects) {
      const row = document.createElement("div");
      row.className = "rect-row";
      const label = `(${Math.round(r.rect.x0)}, ${Math.round(r.rect.y0)}) – ` +
        `(${Math.round(r.rect.x1)}, ${Math.round(r.rect.y1)})`;
      row.innerHTML = `<span title="${label}">▰ ${label}</span>`;
      const btn = document.createElement("button");
      btn.textContent = "删除";
      btn.addEventListener("click", () => removeRect(r.id));
      row.appendChild(btn);
      manualSection.appendChild(row);
    }
    el.rectList.appendChild(manualSection);

    const autoWords = page.words.filter((w) => covered.has(w.id));
    const autoSection = document.createElement("div");
    autoSection.innerHTML = `<h3>联动整词遮盖（${autoWords.length} / ${page.words.length} 词）</h3>`;
    for (const w of autoWords) {
      const row = document.createElement("div");
      row.className = "rect-row word";
      row.innerHTML = `<span title="${w.id}">🔒 ${escapeHtml(w.text)}</span>`;
      autoSection.appendChild(row);
    }
    el.rectList.appendChild(autoSection);
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // --- grid table panel ---------------------------------------------------
  function renderGridPanel(page) {
    const grid = page.grid;
    // Sidebar status / summary always reflects the active grid.
    if (!grid) {
      el.gridStatus.innerHTML = '<span class="hint">本页尚未上传格表。上传后即可核查词框归属并下载整册台账 CSV。</span>';
      el.gridSummary.innerHTML = "";
      el.gridClearBtn.hidden = true;
      el.ledgerPanel.hidden = true;
      el.ledgerDirectLink.href = `/api/documents/${docId}/ledger.csv`;
      return;
    }

    const when = grid.source_name ? escapeHtml(grid.source_name) : "格表";
    el.gridStatus.innerHTML =
      `<div class="grid-active">当前格表：<b title="${when}">${when}</b>` +
      ` · ${grid.cell_count} 格 · 覆盖 ${grid.covered_rows.length} 行</div>`;
    el.gridClearBtn.hidden = false;
    el.gridError.textContent = "";

    const chips = [
      ["格", grid.cell_count],
      ["覆盖行", grid.covered_rows.length],
      ["可收录行", grid.included_rows.length],
      ["跨格词", grid.cross_word_count],
      ["未入格词", grid.unassigned_word_ids.length],
    ];
    el.gridSummary.innerHTML = chips
      .map(([k, v]) => `<span class="chip ${k === "跨格词" && v ? "bad" : k === "可收录行" ? "ok" : ""}">${k} <b>${v}</b></span>`)
      .join("");

    el.ledgerPanel.hidden = false;

    // Cross-cell words list.
    if (grid.ambiguous_words.length) {
      el.crossWordList.innerHTML =
        `<h3>跨格词（${grid.ambiguous_words.length}，先不归格）</h3>` +
        grid.ambiguous_words.map((a) => {
          const cols = a.columns.map((c) => `<code>${escapeHtml(c)}</code>`).join("、");
          return `<div class="cross-row">
            <span class="cross-word-text">${escapeHtml(a.text)}</span>
            <span class="hint">与 ${cols} 的 ${a.cell_ids.length} 个格正面积重叠；波及行 ${a.rows.join(", ")}</span>
          </div>`;
        }).join("");
    } else {
      el.crossWordList.innerHTML = '<p class="hint">没有跨格词：所有与格框相交的 OCR 词都只落入唯一一格。</p>';
    }

    // Rows table: one row per covered ledger row; columns are this page's
    // grid columns in first-seen order.
    const columns = [];
    const seenCols = new Set();
    for (const c of grid.cells) {
      const key = c.column;
      if (!seenCols.has(key)) { seenCols.add(key); columns.push(c.column); }
    }
    el.ledgerHead.innerHTML =
      "<tr><th>原行号</th><th>核查</th>" +
      columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("") + "</tr>";

    const cellAt = (row, col) => grid.cells.find(
      (c) => c.column === col && c.row_start <= row && row <= c.row_end,
    );

    el.ledgerBody.innerHTML = grid.row_status.map((rs) => {
      const cls = rs.included ? "ledger-row included" : "ledger-row excluded";
      const badge = rs.included
        ? '<span class="badge ok">收录</span>'
        : `<span class="badge skip">排除</span>`;
      let reason = "";
      if (!rs.included) {
        const words = rs.cross_word_ids
          .map((id) => (grid.ambiguous_words.find((a) => a.word_id === id) || {}).text || id)
          .map(escapeHtml)
          .join("、");
        reason = `<div class="row-reason">受跨格词影响：${words}</div>`;
      }
      const cells = columns.map((col) => {
        const c = cellAt(rs.row, col);
        if (!c) return '<td class="cell-empty"></td>';
        const merged = c.row_end > c.row_start ? ' class="cell-merged"' : "";
        return `<td${merged} title="${c.row_start !== c.row_end ? `合并格覆盖行 ${c.row_start}–${c.row_end}，值填入每一行` : ""}">${escapeHtml(c.text)}</td>`;
      }).join("");
      return `<tr class="${cls}"><td class="row-num">${rs.row}</td><td>${badge}${reason}</td>${cells}</tr>`;
    }).join("");

    el.ledgerDirectLink.href = `/api/documents/${docId}/ledger.csv`;
  }

  async function uploadGrid(file) {
    el.gridError.textContent = "";
    el.gridUploadBtn.disabled = true;
    el.gridUploadBtn.textContent = "上传中…";
    try {
      const data = await api.uploadGrid(state.pageNo, file);
      state.page = data;
      el.gridFile.value = "";
      render();
      showBanner(`格表已上传并生效：${data.grid ? data.grid.cell_count : 0} 个格；换表只影响本页，其他页格表不变。`, "ok");
      refreshLedgerJobs().catch(() => {});
    } catch (e) {
      el.gridError.textContent = "格表上传被退回，本页继续沿用上一份格表：" + e.message;
      showBanner("格表上传被退回，已保留上一份格表：" + e.message, "error");
    } finally {
      el.gridUploadBtn.disabled = false;
      el.gridUploadBtn.textContent = "上传 / 换表";
    }
  }

  function showBanner(message, kind) {
    el.gridBanner.textContent = message;
    el.gridBanner.className = "grid-banner " + (kind === "ok" ? "ok" : "error");
    el.gridBanner.hidden = false;
    clearTimeout(showBanner._t);
    showBanner._t = setTimeout(() => { el.gridBanner.hidden = true; }, 8000);
  }

  el.gridForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const file = el.gridFile.files && el.gridFile.files[0];
    if (!file) {
      el.gridError.textContent = "请先选择格表 CSV 文件。";
      return;
    }
    uploadGrid(file);
  });

  el.gridClearBtn.addEventListener("click", async () => {
    if (!confirm("清除本页当前格表？其他页的格表不受影响。")) return;
    try {
      state.page = await api.deleteGrid(state.pageNo);
      render();
    } catch (e) {
      alert("清除格表失败：" + e.message);
    }
  });

  el.showGrid.addEventListener("change", render);

  // --- ledger CSV jobs ------------------------------------------------------
  function ledgerJobBadge(job) {
    const map = { pending: "等待中", running: "生成中…", done: "完成", error: "失败" };
    return map[job.status] || job.status;
  }

  async function refreshLedgerJobs() {
    const data = await api.ledgerJobs();
    el.ledgerJobList.innerHTML = "";
    if (!data.jobs.length) {
      el.ledgerJobList.innerHTML = '<p class="hint">尚无台账导出任务。</p>';
    }
    for (const job of data.jobs) {
      const row = document.createElement("div");
      row.className = "job-row " + job.status;
      const t = new Date(job.created_at * 1000).toLocaleTimeString();
      let html = `<div><b>${ledgerJobBadge(job)}</b> <span class="hint">${t}</span></div>`;
      if (job.status === "error") html += `<div class="job-error">${escapeHtml(job.error || "")}</div>`;
      if (job.status === "done") {
        html += `<a class="button small" href="/api/documents/${docId}/ledger-jobs/${job.id}/download">下载台账 CSV</a>`;
      }
      if (job.snapshot_summary) {
        const s = job.snapshot_summary;
        html += `<div class="hint">发起时快照：${s.grid_page_total} 页有格表，` +
          `${s.cell_total} 格，覆盖 ${s.covered_row_total} 行，收录 ${s.included_row_total} 行，` +
          `跨格词 ${s.cross_word_total} 个</div>`;
      }
      row.innerHTML = html;
      el.ledgerJobList.appendChild(row);
    }
    const active = data.jobs.some((j) => j.status === "pending" || j.status === "running");
    el.ledgerExportBtn.disabled = active;
    el.ledgerExportBtn.textContent = active ? "台账生成中…" : "生成并下载整册台账 CSV";
    if (active && !state.ledgerPollTimer) {
      state.ledgerPollTimer = setInterval(async () => {
        await refreshLedgerJobs().catch(() => {});
        if (!document.querySelector("#ledger-job-list .job-row.running, #ledger-job-list .job-row.pending")) {
          clearInterval(state.ledgerPollTimer);
          state.ledgerPollTimer = null;
        }
      }, 700);
    }
  }

  el.ledgerExportBtn.addEventListener("click", async () => {
    try {
      await api.createLedgerExport();
      await refreshLedgerJobs();
    } catch (e) {
      alert("台账导出启动失败：" + e.message);
    }
  });

  // Surface query-param feedback from the no-JS form-post route.
  if (window.GRID_ERROR) {
    el.gridError.textContent = "格表上传被退回，本页继续沿用上一份格表：" + window.GRID_ERROR;
    showBanner(window.GRID_ERROR, "error");
  } else if (window.GRID_OK) {
    showBanner("格表上传成功，已生效。", "ok");
  }

  // --- server actions -----------------------------------------------------
  async function loadPage(n) {
    state.pageNo = n;
    el.pageNo.textContent = n;
    state.page = await api.page(n);
    el.image.src = `/api/documents/${docId}/pages/${n}/image?ts=${Date.now()}`;
    el.prev.disabled = pages.indexOf(n) === 0;
    el.next.disabled = pages.indexOf(n) === pages.length - 1;
    await new Promise((resolve) => { el.image.onload = resolve; el.image.onerror = resolve; });
    render();
  }

  async function drawRect(rect) {
    try {
      state.page = await api.addRect(state.pageNo, rect);
      render();
    } catch (e) {
      alert("画框失败：" + e.message);
    }
  }

  async function removeRect(id) {
    try {
      state.page = await api.deleteRect(id);
      render();
    } catch (e) {
      alert("删除失败：" + e.message);
    }
  }

  // --- pointer interaction ------------------------------------------------
  el.overlay.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    el.overlay.setPointerCapture(ev.pointerId);
    state.drawing = true;
    state.start = eventToPixel(ev);
    state.draft = null;
  });

  el.overlay.addEventListener("pointermove", (ev) => {
    if (!state.drawing) return;
    const p = eventToPixel(ev);
    state.draft = {
      x0: Math.min(state.start.x, p.x),
      y0: Math.min(state.start.y, p.y),
      x1: Math.max(state.start.x, p.x),
      y1: Math.max(state.start.y, p.y),
    };
    render();
  });

  el.overlay.addEventListener("pointerup", (ev) => {
    if (!state.drawing) return;
    state.drawing = false;
    el.overlay.releasePointerCapture(ev.pointerId);
    const rect = state.draft;
    state.draft = null;
    if (!rect || rect.x1 - rect.x0 < 3 || rect.y1 - rect.y0 < 3) {
      render();
      return; // ignore accidental clicks
    }
    drawRect(rect);
  });

  el.overlay.addEventListener("pointercancel", () => {
    state.drawing = false;
    state.draft = null;
    render();
  });

  // --- page switching & view toggles -------------------------------------
  el.prev.addEventListener("click", () => {
    const i = pages.indexOf(state.pageNo);
    if (i > 0) loadPage(pages[i - 1]);
  });
  el.next.addEventListener("click", () => {
    const i = pages.indexOf(state.pageNo);
    if (i < pages.length - 1) loadPage(pages[i + 1]);
  });
  el.previewSolid.addEventListener("change", render);
  el.showWords.addEventListener("change", render);
  window.addEventListener("resize", render);

  // --- exports ------------------------------------------------------------
  function jobBadge(job) {
    const map = { pending: "等待中", running: "导出中…", done: "完成", error: "失败" };
    return map[job.status] || job.status;
  }

  async function refreshJobs() {
    const data = await api.jobs();
    el.jobList.innerHTML = "";
    if (!data.jobs.length) {
      el.jobList.innerHTML = '<p class="hint">尚无导出任务。</p>';
      return;
    }
    for (const job of data.jobs) {
      const row = document.createElement("div");
      row.className = "job-row " + job.status;
      const t = new Date(job.created_at * 1000).toLocaleTimeString();
      let html = `<div><b>${jobBadge(job)}</b> <span class="hint">${t}</span></div>`;
      if (job.status === "error") html += `<div class="job-error">${escapeHtml(job.error || "")}</div>`;
      if (job.status === "done") {
        html += `<a class="button small" href="/api/documents/${docId}/jobs/${job.id}/download">下载 PDF</a>`;
      }
      if (job.snapshot_summary) {
        html += `<div class="hint">快照：${job.snapshot_summary.pages.length} 页，` +
          `${job.snapshot_summary.manual_rect_total} 个手动框，` +
          `${job.snapshot_summary.word_total} 个 OCR 词</div>`;
      }
      row.innerHTML = html;
      el.jobList.appendChild(row);
    }
    const active = data.jobs.some((j) => j.status === "pending" || j.status === "running");
    el.exportBtn.disabled = active;
    el.exportBtn.textContent = active ? "有导出任务进行中…" : "开始导出可检索 PDF";
    if (active && !state.pollTimer) {
      state.pollTimer = setInterval(async () => {
        await refreshJobs().catch(() => {});
        if (!document.querySelector(".job-row.running, .job-row.pending")) {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
        }
      }, 700);
    }
  }

  el.exportBtn.addEventListener("click", async () => {
    try {
      await api.createExport();
      await refreshJobs();
    } catch (e) {
      alert("导出启动失败：" + e.message);
    }
  });

  // --- boot ---------------------------------------------------------------
  loadPage(state.pageNo).catch((e) => alert("页面加载失败：" + e.message));
  refreshJobs().catch(() => {});
  refreshLedgerJobs().catch(() => {});
})();
