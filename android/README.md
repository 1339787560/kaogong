# 安卓平板壳（APK）

把桌面版原样搬到平板：**Chaquopy 提供 Python 运行时，App 内跑同一个 `server.py`，
WebView 只是打开 `http://127.0.0.1:8300`**。所以离线可用、行为与电脑完全一致，
不存在"两端逻辑各写一遍"的漂移。

产物：仓库根目录 `kaogong-tablet-1.0.apk`（52MB）。

---

## 一、安装与首次启动

1. 平板拷入 APK，允许"未知来源"安装。
2. 首次启动会把 **内置题库（147MB）** 释放到应用私有目录，约 10–20 秒，界面有进度。
3. 释放完自动进入主界面。**平板是单用户模式，不用登录**（服务端 `KG_SINGLE_USER=1`，
   所有请求落在 `u1`，`/api/auth/me` 直接放行）。
4. 装完即可离线刷题。配图第一次显示时会尝试从电脑拉取（见下），拉过就缓存。

## 二、同步（右上角 ⋮ 菜单）

### 从电脑同步
前提：电脑上 `python3 server.py` 正在跑，平板与电脑同一 Wi-Fi。

1. ⋮ → **从电脑同步**
2. 填电脑地址，如 `192.168.10.115:8300`（可省略 `http://`）
3. 选 **题库+进度**（整库 147MB + 学习进度）或 **只同步进度**

同步时自动挑"已学题数最多"的账号带过来。题库替换是原子的：先下到 `.tmp`、校验 SQLite
文件头、改名覆盖，失败回滚旧库。

### 从 GitHub 更新题库
⋮ → **从 GitHub 更新题库**：从
`raw.githubusercontent.com/jangviktor-web/GongkaoNaoku/master/kaogong.db.part-00..04`
拉 5 个分卷拼成整库。

- 只更新题库，**不含学习进度**（进度只有你自己的电脑有）
- **配图不在 GitHub 仓库里**，仍要靠电脑按需缓存

## 三、配图策略（按需 + 可选全量）

- 默认**按需**：WebView 请求 `/90-图片/xxx.webp`，本地没有 → 服务端从上次同步的电脑地址
  回源、落盘到 `filesDir/kg/90-图片/`，下次离线直接命中。
- 没联网且没缓存 → 显示"图片暂缺"占位，不报错不破图。
- 想一次下全：目前没有按钮，但可以在电脑上把 `90-图片` 整目录拉一次后重装；或持续刷题让缓存自然长满。
  （真要"下载全部图片"按钮，改 `MainActivity` 加一个遍历 `/api/sync/info` 的循环即可，未做。）

## 四、构建

工具链（本机已装在 `~/android-build`）：

| 组件 | 版本 / 路径 |
|---|---|
| JDK | Temurin 17 · `~/android-build/jdk-17.0.21.1+2/Contents/Home` |
| Gradle | 8.7 · `~/android-build/gradle-8.7/bin/gradle` |
| Android SDK | `~/Library/Android/sdk`（platform 34 / build-tools 35） |
| AGP / Kotlin / Chaquopy | 8.5.2 / 1.9.24 / 16.1.0 |

```bash
export JAVA_HOME="$HOME/android-build/jdk-17.0.21.1+2/Contents/Home"
export ANDROID_HOME="$HOME/Library/Android/sdk"
cd /Users/liz/codlib/hanhan/kaogong/android
~/android-build/gradle-8.7/bin/gradle assembleRelease --no-daemon
cp app/build/outputs/apk/release/app-release.apk ../kaogong-tablet-1.0.apk
```

**改了桌面端代码后必须同步进这里**（这些是拷贝，不是软链）：

```bash
cd /Users/liz/codlib/hanhan/kaogong
cp GongkaoNaoku/server.py GongkaoNaoku/sm2.py GongkaoNaoku/migrate_v2.py GongkaoNaoku/migrate_v4.py \
   android/app/src/main/python/
cp -R GongkaoNaoku/static/. android/app/src/main/assets/static/
cp GongkaoNaoku/kaogong.db android/app/src/main/assets/seed/kaogong.db   # 只有想更新内置题库时
```

> 静态资源有版本号（`index.html` 的 `kg-app-ver`），改完前端记得同时 bump，
> App 升级时按 `versionCode` 重刷 `filesDir/kg/static`。

## 五、目录与数据

```
filesDir/kg/
├── kaogong.db     题库（首启从 assets/seed 释放；同步可整库替换）
├── users.db       本机学习进度（同步可覆盖）
├── static/        前端（随 APK 版本重刷）
└── 90-图片/        配图缓存（回源自动落盘）
filesDir/chaquopy/ Python 运行时（Chaquopy 自己管）
```

**卸载 App 会连数据一起删**。要保进度：先在⋮里确认已同步回电脑，或别卸载。

## 六、已知限制

| 限制 | 说明 |
|---|---|
| 进度是**单向**的（电脑 → 平板） | 在平板刷的题不会回传电脑。回传需要再加一个上传端点，未做 |
| GitHub 同步只给题库 | 配图不在仓库；进度只在电脑 |
| 无 OCR | 拍照录题是桌面专属；平板上 `/api/ocr` 会返回 `ocr-unavailable`，不崩 |
| 包体 52MB | 内置题库压缩后约 20MB + Python 运行时（arm64 + armeabi-v7a 双架构） |

## 七、排障

| 现象 | 处理 |
|---|---|
| 卡在"启动中…" | 看 `adb logcat \| grep -i python`；多半是题库没释放完或磁盘不足 |
| 同步报 `Failed to connect` | 电脑端 `server.py` 没跑 / 平板不同网段 / 电脑防火墙拦 8300 |
| 同步后进度没变 | 电脑上要同步的是"已学题数最多"的账号；确认电脑端 `/api/sync/info` 的 `users` 列表 |
| 页面白屏 | ⋮ → 重新加载页面；仍不行则重装（会清数据，先同步回电脑） |
