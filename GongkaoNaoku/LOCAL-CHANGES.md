# 本地改动清单（相对上游 GongkaoNaoku）

> 本仓是上游 `github.com/jangviktor-web/GongkaoNaoku` 的浅克隆，以下改动**仅存在于本机**。
> 上游更新时先看这份清单；新增功能全部是**增量**，未改动原有练习/复习/模考/统计逻辑。

最后更新：2026-12-07

---

## 一、功能一览（新增）

| 功能 | 入口 | 说明 |
|---|---|---|
| 分栏刷题 | 侧栏「分栏刷题」 | 左栏题号格（未做/对/错 三色）+ 右栏独立滚动；点题号跳题；可整组限时；答对答错自动记账 |
| 题目管理 | 侧栏「题目管理」 | 搜索 / 按来源筛选 / 只看缺 AI 解析；新建、编辑、删除（仅自建题） |
| 解析多版本 | 题目管理 → 编辑 | 一题可挂多份解析（官方 / AI / 手写），可带**答案覆盖**，可设⭐主版本 |
| 拍照上传 + OCR | 编辑页「拍题」 | 手机直接调相机 → 上传 → macOS Vision 识别 → 自动拆成题干/选项/答案草稿 |
| 打乱选项 | 分栏刷题 / 练习页 | 全局开关（localStorage `kg_shuffle`），作答前后顺序稳定，判分仍按 key |
| AI 解析流水线 | CLI / HTTP | 导出待生成清单 → 外部 agent 跑 → 导入为 `kind='ai'` 版本 |

## 二、改动的文件

### 新增

| 文件 | 作用 |
|---|---|
| `migrate_v4.py` | 迁移：`qdb.questions` 加 `origin/created_at/updated_at`；`users.db` 建 `analysis_versions`。幂等 |
| `ocr.swift` + `build_ocr.sh` + `ocrbin` | macOS Vision OCR，`swiftc -O` 编译，约 1 秒识别一页 |
| `import_ai.py` | AI 解析 CLI：`--export N` 导出待生成清单，给文件即导入 |
| `test_manage.py` | 自检：OCR 草稿拆分 / 迁移幂等 / 导入幂等 |

### 修改

| 文件 | 改动 |
|---|---|
| `server.py` | 引 `migrate_v4`；`ensure_tables` 挂迁移；`clean_card` 应用主版本答案覆盖并附带 `versions`；新增 12 个端点（见下） |
| `static/app.js` | 新增分栏刷题 / 题目管理两个视图；`renderOptions` 走 `orderOptions`（打乱）；路由加两条；版本号 bump |
| `static/index.html` | 侧栏两条新入口；版本号 bump |
| `static/style.css` | 分栏布局、题号格、解析版本、上传预览、textarea 样式 |
| `parse.py` | `--fresh` 重导入前备份 `origin='mine'` 行，导入后还原（自建题不会被冲掉） |

### 端点

```
GET  /api/manage/list?token&q&origin&missing_ai&page&size   题目管理列表
GET  /api/manage/get?token&id                                单题 + 解析版本
POST /api/manage/save       {id?, module,…, options[], answer, analysis}  新建/修改
POST /api/manage/delete     {id}                             仅删 origin='mine'
POST /api/analysis/save     {qid, kind, title, content, imgs, answer, set_primary, vid?}
POST /api/analysis/delete   {vid}
POST /api/analysis/primary  {vid}
POST /api/upload?name=…     body = 图片原始字节（≤20MB，png/jpg/webp/gif）
POST /api/ocr               {path:"/90-图片/…"}              返回 text + draft{stem,options,answer}
GET  /api/ai/export?limit&offset&module&qid                   仅本机；给 agent 的清单
POST /api/ai/import         {rows:[{qid,content,title?,answer?,imgs?}]}   仅本机
```

## 三、数据模型

```sql
-- 题库库（kaogong.db），只加列，不动既有字段
ALTER TABLE questions ADD COLUMN origin TEXT DEFAULT 'bank';   -- bank | mine
ALTER TABLE questions ADD COLUMN created_at TEXT;
ALTER TABLE questions ADD COLUMN updated_at TEXT;

-- 用户库（users.db）：解析版本。放主库是因为题库库会被 parse.py --fresh 重导入
CREATE TABLE analysis_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  qid TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'manual',   -- official | ai | manual
  title TEXT NOT NULL DEFAULT '',
  content TEXT DEFAULT '',
  imgs TEXT DEFAULT '',                  -- 逗号分隔 /90-图片/…
  answer TEXT DEFAULT '',                -- 非空 = 覆盖判分答案
  source TEXT DEFAULT '',
  created_at TEXT, updated_at TEXT,
  is_primary INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX ux_av ON analysis_versions(qid, kind, title);
```

**答案优先级**：`is_primary=1` 版本的 `answer` → 否则 `questions.answer`。
原答案始终保留在 `card.answer_official`，前端会提示「已被主版本覆盖」。

## 四、AI 解析流水线

```bash
# 1. 导出还没 AI 解析的题（JSONL，一行一题）
python3 import_ai.py --export 50 > pending.jsonl
python3 import_ai.py --export 50 --module 判断推理 > pending.jsonl

# 2. 把 pending.jsonl 交给 agent，产出每行：
#    {"qid":"10204454","content":"解析正文…","answer":"C","source":"deepseek","title":"AI 解析"}

# 3. 导入（同 (qid,'ai',title) 覆盖，可反复跑）
python3 import_ai.py ai.jsonl
python3 import_ai.py ai.jsonl --dry-run
```

也可以走 HTTP（仅本机回环可调）：
`curl "http://127.0.0.1:8300/api/ai/export?limit=50"` / `curl -XPOST .../api/ai/import -d @batch.json`

## 五、OCR 准备

```bash
cd GongkaoNaoku
bash build_ocr.sh          # 首次或换机器时跑一次，产出 ./ocrbin
```

- 依赖 macOS 自带 Vision + `swiftc`（Xcode 命令行工具）；**不装任何 Python 依赖**。
- `ocrbin` 缺失时上传与手输仍可用，OCR 按钮会提示「OCR 未编译」，不报错阻断。
- 实测：一页 1900×1200 截图约 1.1 秒，中文识别准确；识别结果是**草稿**，必须人工校对。

## 六、验收命令

```bash
python3 test_manage.py                                  # 三个自检
python3 migrate_v4.py                                    # 幂等，重跑无变化
python3 server.py                                        # http://127.0.0.1:8300
# 手工：分栏刷题 → 点题号跳题 → 作答 → 限时 1 分钟看倒计时
# 手工：题目管理 → 新建题目（拍照/OCR）→ 存 → 回列表能找到 M000001
```

已验证（2026-12-07，隔离实例 + 真实浏览器）：
- 上传 / OCR / 新建 / 编辑 / 删除 / 版本增删改 / 设主版本 / 答案覆盖 / AI 导入导出 全通
- 分栏页 20 题渲染、题号跳转（点 7 → 第 7 题）、作答判色、限时倒计时 0:58、打乱选项顺序一致
- 离开分栏页再回来 → 恢复原进度与题号

## 七、与上游同步

1. `git stash` 或先备份本清单里列出的 6 个改动文件。
2. 上游若改了 `server.py` / `app.js` 的相邻代码，冲突集中在：
   - `server.py`：`ensure_tables`、`clean_card` 的 reveal 分支、`do_POST` 路由表、`api()` 的 GET 分支
   - `app.js`：`renderOptions` 第一行、`route()` 前两行、文件末尾新增块（`v4` 注释段）
3. 迁移是幂等的，新建 `users.db` 场景无需手工介入（`ensure_tables` 自动建）。

---

## 八、v5：平板（Android）支持

为让同一个 `server.py` 能跑在 Android 上，加了三个**向后兼容**的开关与一组同步端点。
桌面端不设环境变量时行为完全不变。

### 环境变量（全部可选）

| 变量 | 作用 | 桌面缺省 |
|---|---|---|
| `KG_DATA_DIR` | 数据目录（db / users.db / 图片） | 脚本所在目录 |
| `KG_STATIC` | 前端静态目录 | `<脚本目录>/static` |
| `KG_BIND` | 监听地址 | `0.0.0.0` |
| `KG_SINGLE_USER` | `1` = 跳过登录，全部请求落 u1 | 关闭 |
| `KG_REMOTE_BASE` | 本机缺图时回源的电脑地址 | 空（不回源） |

### 新增端点

```
GET /api/sync/info                        题库大小/题数/账号列表（无 token）
GET /api/sync/bank                        整库流式下发（147MB，无 token）
GET /api/sync/state?uid=<id> | ?token=    某账号全部学习数据
                                          （局域网内可用 uid；跨网段必须 token）
```

### 其它

- `_prepare()` / `start_in_thread()` / `shutdown_server()`：把启动逻辑从 `main()` 里拆出来，
  供 Android 非阻塞起服务、换题库时先停服。桌面 `main()` 行为不变。
- 图片路由：本地缺图且 `KG_REMOTE_BASE` 已设 → 回源下载并落盘，失败仍返回占位图。
- 新增 `_is_private()`：判定 192.168/10./172.16-31/回环，用于局域网免 token 取状态。

### 平板工程

见 `../android/README.md`（Chaquopy + WebView，产物 `../kaogong-tablet-1.0.apk`）。
