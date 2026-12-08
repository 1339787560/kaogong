# 发布包

| 版本 | 文件 | 大小 | 说明 |
|---|---|---|---|
| **v0.0.3** | `v0.0.3/kaogong-v0.0.3.apk` | 136.9 MB | **下载即用**：题库 + 图片全内置；图片包为单文件 pack（seek 取图，比 zip 快 2×，零重编码） |
| v0.0.2 | `v0.0.2/kaogong-v0.0.2.apk` | 138.4 MB | 图片包内置（zip） |
| v0.0.1 | `v0.0.1/kaogong-v0.0.1.apk` | 50.8 MB | 旧版；图片需电脑在同一局域网回源 |

- 包名 `com.hanhan.kaogong` · minSdk 24 · targetSdk 34 · **arm64-v8a**（Chaquopy 的 Python 3.12 无 32 位运行时）
- 签名：debug key（侧载自用；上架需另配 keystore）

## 首次启动会释放什么

| 内容 | 大小 | 去向 |
|---|---|---|
| 题库 `seed/kaogong.db` | 148 MB | `files/kg/kaogong.db` |
| 图片包 `images.zip` | 93 MB | `files/kg/images.zip`（**不解压**，按需从 zip 里读单张） |

首次启动约需十几秒（有进度提示），之后不再重复。总占用 ≈ APK 138MB + 数据 241MB ≈ 380MB。

## 重新打包

```powershell
# 0) 图片包（92.7MB 二进制不入库，需先准备 90-图片 再生成）
cd GongkaoNaoku
python make_images_pack.py     # → android/app/src/main/assets/images.pack

# 1) 同步源码到安卓工程
copy static\*.js ..\android\app\src\main\assets\static\
copy static\*.css ..\android\app\src\main\assets\static\
copy static\index.html ..\android\app\src\main\assets\static\
copy *.py ..\android\app\src\main\python\

# 2) 构建
$env:JAVA_HOME='D:\android-build\jdk17'; $env:ANDROID_HOME='D:\android-build\sdk'
cd ..\android
D:\android-build\gradle-8.7\bin\gradle.bat --no-daemon clean assembleRelease

# 3) 装机（adb install 在这台华为会挂，必须走 push + pm install）
D:\android-build\sdk\platform-tools\adb.exe push app\build\outputs\apk\release\app-release.apk /data/local/tmp/kg.apk
D:\android-build\sdk\platform-tools\adb.exe shell pm install -r /data/local/tmp/kg.apk
```

> 装之前**先把平板屏幕唤醒解锁**，否则会报 `INSTALL_FAILED_ABORTED: User rejected permissions`。

## 图片离线验证方法

把设置里的电脑地址改成不可达（如 `http://127.0.0.1:1`），再打开任意带图的题 ——
能正常显示就说明走的是内置图片包。