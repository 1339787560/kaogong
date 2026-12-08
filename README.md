# 考公题库 · 间隔重复刷题

27,506 道行测真题 + SM-2 记忆曲线 + 安卓平板离线 APK。

> 本项目是 [GongkaoNaoku](https://github.com/jangviktor-web/GongkaoNaoku)（Apache-2.0）的本地改造版：
> 在原有题库/SM-2/模考之上，增加了**分栏刷题、题目管理、解析多版本、拍照 OCR、打乱选项、平板 APK**。
> 原题库与蒸馏方法来自开源项目 [ERRRC/xingcezhenti](https://github.com/ERRRC/xingcezhenti)。

## 目录

```
kaogong/
├── GongkaoNaoku/            桌面版（Python 标准库 + SQLite + 原生 JS SPA，零第三方依赖）
│   ├── server.py            本地 Web 服务 + JSON API
│   ├── sm2.py               SM-2 间隔重复算法
│   ├── parse.py             原始 vault → SQLite 导入器
│   ├── migrate_v2/v4.py     迁移（多用户 / 解析多版本）
│   ├── ocr.swift            macOS Vision OCR 源码（配合 build_ocr.sh）
│   ├── import_ai.py         AI 解析批量导入 / 导出
│   ├── kaogong.db.part-*    题库分卷（30MB × 5，合并后 147MB）
│   └── static/              前端
├── android/                 安卓平板壳（Chaquopy + WebView，内跑同一个 server.py）
├── kaogong-tablet-1.0.apk   成品 APK（52MB，内置题库，可直接安装）
├── images.z01 + images.zip  配图分卷（分 2 卷 zip；解出 90-图片/，实测 87MB）
├── LOCAL-CHANGES.md         相对上游的改动清单
└── LICENSE                  Apache-2.0（随上游）
```

## 桌面版启动

**macOS / Linux**

```bash
cd GongkaoNaoku
cat kaogong.db.part-* > kaogong.db        # 合并题库（只需一次）
python3 server.py                         # 打开 http://127.0.0.1:8300
```

**Windows（cmd / PowerShell）**

```bat
cd GongkaoNaoku
python assemble_db.py                     # 合并题库（等价 cat 分卷，可重复执行）
python server.py                          # 打开 http://127.0.0.1:8300
```

⚠ `server.py` **不接受 `--port` 参数**，端口只认环境变量：

| 环境变量 | 作用 |
|---|---|
| `PORT` / `KAOGONG_PORT` | 监听端口，缺省 `8300` |
| `KG_BIND` | 绑定地址，缺省 `0.0.0.0` |
| `KG_DATA_DIR` | 数据目录（`kaogong.db` / `users.db`），缺省脚本同级 |
| `KG_STATIC` | 前端静态目录，缺省 `static/` |
| `KG_SINGLE_USER=1` | 单用户免登录，请求全落 `u1`（平板用） |
| `KG_REMOTE_BASE` | 缺图时回源的电脑地址（平板用） |

首次进入可选「游客模式」免注册，或注册账号。账号与学习进度存在 `users.db`（不入库）。

## 配图（可选，不装则显示占位）

`images.z01` + `images.zip` 是**分 2 卷的 zip**（`zip -s 90m` 规则：中间卷 `.z01`、**最后一卷仍是 `.zip`**，没有 `.z02`）：

```bash
unzip images.zip -d GongkaoNaoku        # macOS / Linux（unzip 会自动续读 .z01）
# Windows：用 7-Zip / WinRAR 打开 images.zip，解压到 GongkaoNaoku/
```

- 解出后**必须重启 `server.py`**：`IMG_ROOT` 在模块导入时按目录存在与否定死，不重启则题图一直回占位图。
- 实测 **39,692 张 webp / 87.0 MB**（`du -sh` 会因小文件块开销高估到 ~198MB，别拿它当依据）。
- 分卷是 split zip：没有 7-Zip 时**不能**直接 `zipfile.ZipFile("images.zip").read()`（报 `Bad magic number`），
  要按顺序扫描 local header 解包，且条目名需 `cp437 -> utf-8` 还原（否则是 `90-鍥剧墖/` 乱码目录）。


## 安卓平板

直接用 `kaogong-tablet-1.0.apk`：安装后首次启动释放内置题库，**免登录**，离线可用。

同步（右上角 ⋮）：

- **从电脑同步** —— 填电脑地址（如 `192.168.10.115:8300`），可拉题库 + 学习进度
- **从 GitHub 更新题库** —— 拉本仓 `kaogong.db.part-*` 重组

构建方法见 [android/README.md](android/README.md)。

## 相对上游改了什么

见 [LOCAL-CHANGES.md](LOCAL-CHANGES.md)。要点：

| 功能 | 说明 |
|---|---|
| 分栏刷题 | 左栏题号（对/错/未做三色）点击跳题，右栏独立滚动，支持整组限时 |
| 题目管理 | 新建（自动 `M000001` 起编号）/ 编辑 / 删除；题库原题只可改不可删 |
| 解析多版本 | 一题可挂多份解析（官方/AI/手写），可设主版本并覆盖答案 |
| 拍照 OCR | 手机拍照 → macOS Vision 识别 → 自动拆题干/选项/答案草稿 |
| 打乱选项 | 按题缓存顺序，作答前后不跳，判分仍按选项 key |
| 平板同步 | `/api/sync/{info,bank,state}`，题库整库下发 + 进度导入 |

## 许可与来源

- 代码：Apache-2.0（见 [LICENSE](LICENSE)），沿用上游。
- 题库：来自 [ERRRC/xingcezhenti](https://github.com/ERRRC/xingcezhenti) 整理的公开真题，经上游逐题去重为 27,506 道。
  真题版权归各考试主办方，本项目**仅供个人学习**，请勿商用。
