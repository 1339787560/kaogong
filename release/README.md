# 发布包

| 版本 | 文件 | 说明 |
|---|---|---|
| v0.0.1 | `v0.0.1/kaogong-v0.0.1.apk` | 首个可用版本：题库/进度/设置/做题四页、六套主题、前端热更、导入题目 |

APK 不入 git（`*.apk` 已忽略）。重新打包：

```powershell
$env:JAVA_HOME='D:\android-build\jdk17'; $env:ANDROID_HOME='D:\android-build\sdk'
cd android
D:\android-build\gradle-8.7\bin\gradle.bat --no-daemon clean assembleRelease
# 产物：android\app\build\outputs\apk\release\app-release.apk
# 装机：D:\android-build\sdk\platform-tools\adb.exe push <apk> /data/local/tmp/kg.apk
#       adb shell pm install -r /data/local/tmp/kg.apk   （adb install 在这台华为会挂，见 SDD 坑点 31）
```