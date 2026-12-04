# 公文遮盖、可检索 PDF 导出与移交清册台账录入系统

面向档案馆扫描公文 / 移交清册的网页工具：

1. **像素遮盖 + 可检索 PDF 导出**：上传按页编号的 PNG 页图与 OCR 词框 CSV，
   在浏览器里画 / 删遮盖框并预览实际涂黑范围，最后导出**像素已遮盖、但仍可按
   未遮盖词检索**的 PDF。
2. **移交清册格表录入**：在编辑页选定某一页上传「格表 CSV」（每格含列名、
   起止行号与像素框）。OCR 词只与唯一一格正面积重叠时归入该格并按 OCR 原顺序
   拼接；合并格的值填入它覆盖的每一行；与多格正面积重叠的跨格词暂不归格，
   受其影响的行不进入整册台账 CSV。可随时换表并下载整册 CSV，文件按下载发起
   时各页的格表出数。

## 遮盖规则（核心）

1. 在页图上画的每个矩形是一个手动遮盖标记。
2. 只要当前已覆盖区域与某个 OCR 词框存在**正面积重叠**（仅共边 / 共角不算），
   该词的**整个词框**都进入覆盖范围。
3. 新并入的整词框可能再压到别的词框，因此规则反复迭代，直到没有新词被覆盖
   （闭包 / 不动点）。
4. 删除手动框后，按剩余手动框从零重算闭包；自动扩展出的整词框不单独存在，
   不能直接删，只能通过删掉带动它们的手动框来解除。
5. 导出 PDF 时：
   - 覆盖区域通过 PyMuPDF redaction 写进页图**像素**（原像素被抹除并涂黑）；
   - 文字层只写入**未遮盖**的词，且使用 render mode 3（隐形文本，可搜索、
     不可见、不影响画面）；被遮盖词无法被搜索或复制。

## 快速启动（Docker Compose）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

上传 `sample/` 目录中的 `page_1.png`、`page_2.png` 和 `ocr.csv` 即可体验遮盖：
样例第 1 页第 2 行的 `CLASSIFIED / INTERNAL / EYES` 词框刻意做紧，在
`CLASSIFIED` 与 `INTERNAL` 的缝隙处画一个小框，会连带把三个整词全部盖住。

移交清册台账样例在 `sample/qingce/`（含两页清册图、OCR CSV、两版格表与两份
无效格表），完整试跑步骤见下文「移交清册格表录入」。

本地无 Docker 时：

```bash
python -m venv .venv && . .venv/bin/activate   # 个别 Debian 缺 ensurepip 时可用 get-pip.py 引导
pip install -r requirements.txt
DATA_DIR=./data python -m app.wsgi   # http://0.0.0.0:8000
# 或与容器完全相同的启动方式：
DATA_DIR=./data gunicorn --bind 0.0.0.0:8000 --workers 1 --threads 8 --timeout 300 app.wsgi:app
```

重新生成样例（需要 DejaVu 字体）：

```bash
python scripts/generate_sample.py            # 输出到 sample/
python scripts/generate_sample.py /tmp/demo  # 自定义目录

# 移交清册样例（两页清册图 + OCR + 格表 v1/v2 + 无效格表 + 说明）
python scripts/generate_qingce_sample.py                 # 输出到 sample/qingce/
python scripts/generate_qingce_sample.py /tmp/qingce     # 自定义目录
```

## 移交清册格表录入（台账）

档案员把扫描的移交清册逐页录入台账的流程：在编辑页顶部切换到目标页，在右侧
「本页格表」上传该页的**格表 CSV**；页面叠加格框与词框，下方「格表核查」表
列出每个被格覆盖的行及其收录 / 排除状态；最后在右侧「整册台账 CSV」生成并
下载全册结果。原有的遮盖框与可检索 PDF 导出功能完全不变。

### 格表 CSV 格式

每行一个格，7 列（无表头时按此固定顺序）：

```
列名,起始行号,结束行号,x0,y0,x1,y1
序号,1,1,60,150,120,210
题名,1,1,300,150,660,210
备注,4,5,860,330,1040,450      # 合并格：覆盖台账第 4、5 行
```

- 有表头时识别中文别名（`列名/列/字段`、`起始行/开始行/row_start`、
  `结束行/终止行/row_end`、`行范围/rows` 支持 `3-5`、`3~5`、`第3行至第5行`
  等写法）与英文别名（`column/col/name`、`RowStart/RStart`、
  `RowEnd/REnd`）；坐标支持 `x0,y0,x1,y1` 或 `x,y,width,height`。
- 坐标为该页像素、左上角原点；`起始行 == 结束行` 为普通格，跨度大于 1 为
  **合并格**。
- **整次上传校验、全部通过才替换当前格表**。以下情况退回本次上传，本页继续
  沿用上一份格表（接口返回 400 与中文原因）：
  - 格框越出页图边界（或零面积、坐标不可解析、行号非法）；
  - **同列两个格的行区间占用了同一行**（如同一列的 `2-3` 与 `3-3`）。
- 格表按页保存：给第 2 页上传 / 换表不会重算或改动第 1 页等其他已处理页。

### 词归属与整册 CSV 规则

1. 对页内每个 OCR 词（按 OCR CSV 原顺序），计算它与所有格框的正面积重叠
   （仅共边 / 共角不算）：
   - 恰好与 **1 个格**正面积重叠 → 归入该格；格内词按 OCR 原顺序以空格
     拼接（如 `SURVEY RECORDS NORTH DISTRICT`）。
   - 与 **≥2 个格**正面积重叠 → 判为**跨格词**，先不归格，页面红色高亮并
     列出它重叠的列与波及行。
   - 与 0 个格重叠 → 不属于任何格（如表头、页标题），不影响出数。
2. 合并格的值在整册 CSV 中填入它覆盖的**每一行**。
3. 整册 CSV（`page,row,<各列名...>`，列按各页格表首次出现顺序排列）只收：
   - **已划格**的行（出现在某个格的行跨度并集中）；且
   - **不受跨格词影响**的行——跨格词重叠到的每个格所覆盖的全部行（含合并
     跨度内的行）都排除，并在核查表中标注原因与跨格词。
   - `page` / `row` 保留原始页号与台账行号；按页号、行号升序输出；没有格表
     的页跳过。
4. **下载快照语义**：台账 CSV 与 PDF 一样走后台任务，任务在发起瞬间于文档
   锁内深拷贝各页格表与词；渲染 / 下载期间照常换表，已发起的文件仍按发起时
   各页格表出数。另有同步接口 `GET /api/documents/<id>/ledger.csv` 取当前
   状态（同样在请求开始时取快照），便于脚本核查。

### 清册样例试跑（`sample/qingce/`）

1. 首页上传 `sample/qingce/page_1.png`、`page_2.png` 与 `ocr.csv`，进入
   编辑页。
2. 第 1 页上传 `grid_v1.csv`：35 格；第 3 行的 `DISTRICT` 词框刻意放宽到
   x=676，同时压到「题名」格（x1=660）与「页数」格（x0=660）→ 跨格词，
   第 3 行排除；「备注」第 4–5 行是合并格 `TRANSFER IN PERSON`。
3. 分别试传 `grid_bad_bounds.csv`（格框越界）与 `grid_bad_conflict.csv`
   （同列行重叠）：均被 400 退回，页面仍显示 `grid_v1.csv`。
4. 切到第 2 页上传 `grid_page2.csv`（行 7–10，备注 9–10 合并）；回到
   第 1 页确认格表仍是 v1。
5. 下载台账 CSV（任务或同步接口）：v1 共 9 行，第 1 页缺第 3 行，第 4/5 行
   备注均为 `TRANSFER IN PERSON`，第 2 页 4 行齐全。
6. 第 1 页改传 `grid_v2.csv`（仅把第 3 行「页数」格左缘 660→678）：
   `DISTRICT` 只与「题名」格重叠，第 3 行恢复收录，题名为完整的
   `SURVEY RECORDS NORTH DISTRICT`，整册变为 10 行。

可直接运行真实服务器试跑脚本（先按上面的 gunicorn 命令启动网页）：

```bash
.venv/bin/python tests/smoke_ledger.py     # 换表前后核查 + 两份下载 + 快照换表竞态
.venv/bin/python tests/smoke_http.py       # 原有遮盖 / PDF 全流程回归
```

## 输入格式

- 页图：仅支持 PNG，文件名中需含页号整数（`page_1.png`、`002.png` 均可），
  页号不可重复。
- OCR CSV：
  - 无表头时每行固定 6 列：`page,word,x0,y0,x1,y1`；
  - 有表头时识别 `page/page_no/page_number`、`word/text/token`，坐标支持
    `x0,y0,x1,y1` 或 `x,y,width,height`；
  - 坐标为像素、左上角原点；词框越界、零面积、引用了不存在的页都会拒绝整次
    上传（校验全部通过后才写盘，不留半成品）。

## HTTP 接口摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/documents` | multipart 上传页图 + OCR CSV，创建文档 |
| GET | `/documents/<id>?page=<n>&grid_error=...` | 编辑页（支持表单回跳后的页定位与错误提示） |
| GET | `/api/documents/<id>/pages/<n>` | 页面状态（词框、手动框、闭包结果、格表核查） |
| POST | `/api/documents/<id>/pages/<n>/rects` | 新增手动遮盖框（像素坐标） |
| DELETE | `/api/documents/<id>/rects/<rect_id>` | 删除手动框并按剩余标记重算 |
| POST | `/api/documents/<id>/pages/<n>/grid` | multipart 上传该页格表 CSV；校验失败 400 且旧格表保留 |
| DELETE | `/api/documents/<id>/pages/<n>/grid` | 清除该页格表（不影响其他页） |
| POST | `/documents/<id>/pages/<n>/grid` | 格表表单上传的无 JS 回跳版本（302 带 `grid_ok/grid_error`） |
| GET | `/api/documents/<id>/ledger.csv` | 同步下载当前整册台账 CSV（请求开始时取快照） |
| POST | `/api/documents/<id>/ledger-exports` | 启动后台台账 CSV 任务（发起时快照），返回任务 |
| GET | `/api/documents/<id>/ledger-jobs` | 台账任务列表 |
| GET | `/api/documents/<id>/ledger-jobs/<job_id>` | 查询台账任务状态与快照摘要 |
| GET | `/api/documents/<id>/ledger-jobs/<job_id>/download` | 仅在台账任务成功时提供 CSV |
| POST | `/api/documents/<id>/exports` | 启动后台 PDF 导出，立即返回任务 |
| GET | `/api/documents/<id>/jobs/<job_id>` | 查询 PDF 任务状态与快照摘要 |
| GET | `/api/documents/<id>/jobs/<job_id>/download` | 仅在任务成功时提供 PDF（按任务 kind 分流） |

## 并发与一致性

- PDF 与台账 CSV 都在后台线程执行，期间网页可继续画框 / 删框 / 上传或更换格表。
- 每个任务在启动时于文档锁内取一份**深拷贝快照**：PDF 的图像与标记、台账 CSV
  的各页格表与词都来自同一份、同一时刻的状态；之后的编辑 / 换表只影响后续任务。
- 渲染先写 `<job>.<ext>.tmp`，成功后原子 `os.replace` 为正式文件；失败则删除
  临时文件、任务标记为 `error`，下载路径永远不会出现半份文件，内存中的编辑
  结果不受影响。
- 格表上传先完成全部解析与校验，再在文档锁内整体替换 `page.grid`；校验失败时
  不触碰旧格表。格表按页存储，上传一页不会重算其他页。

## 测试

```bash
python tests/test_redaction.py      # 闭包算法（含链式扩展、共边不算、删框重算）
python tests/test_parsing.py        # CSV / 上传校验
python tests/test_ledger.py         # 格表解析 / 归属规则 / 合并格 / 行过滤 / 快照换表 / HTTP
python tests/test_integration.py   # Flask 全流程 + PyMuPDF 像素与文字层校验
pytest tests/                       # 以上全部（35 项）
```

`tests/test_ledger.py` 覆盖：中英文与无表头 / 范围列格式、越界与同列行重叠
整次退回且旧格表保留、唯一格归属与 OCR 顺序、跨格词扣留、共边不算、合并格
逐行填充、整册 CSV 的页 / 行保留与跨格行剔除、多页列合并、格表任务在渲染
中途换表仍按发起快照出数、表单回跳路由与编辑页引导脚本。

集成测试会实际打开生成的 PDF 断言：被遮词不在文字层、未遮词可搜索、遮盖区域
像素为纯黑、导出快照不受后续编辑影响、失败任务无文件可下载且编辑保留。

对运行中的服务器做真实 HTTP 试跑：`python tests/smoke_http.py`（遮盖 / PDF）
与 `python tests/smoke_ledger.py`（清册换表前后核查与下载、无效格表退回、
快照换表）。

## 已知限制

- 状态存于单进程内存（图片 / PDF 落盘到 `DATA_DIR`），容器重启后文档与任务
  列表丢失；因此 Compose 固定 **1 个 gunicorn worker + 多线程**，不要水平扩容。
- 隐形文字层使用 PDF 内置 Helvetica，按 OCR 框放置，未做复杂换行 / 字体匹配；
  目的是可检索，不追求视觉对齐。
- 没有鉴权，默认假设部署在内网可信环境。
