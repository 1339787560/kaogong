plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.hanhan.kaogong"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.hanhan.kaogong"
        minSdk = 24
        targetSdk = 34
        // ⚠ 每次改 assets/static（前端）都必须 bump versionCode！
        //   MainActivity.copyStatic() 只在 versionCode 变化时才重新释放前端资源；
        //   只 bump index.html 的 kg-app-ver 而不 bump 这里，装了新 APK 设备里仍是旧前端。
        versionCode = 12
        versionName = "0.0.2"
        // Chaquopy 16.1 的 Python 3.12 只提供 arm64-v8a / x86_64，没有 32 位 armeabi-v7a 运行时
        // （mac 侧当年 buildPython 是 3.9，那时 32 位可用）。现代平板都是 arm64，故只打 arm64；
        // 若真要兜 32 位老设备，把 version 改回 "3.11" 并恢复 armeabi-v7a。
        ndk { abiFilters += listOf("arm64-v8a") }
    }

    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            // 自用 sideload：直接用 debug 签名，省一套 keystore
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }

}

chaquopy {
    defaultConfig {
        // 宿主机 Python（用来跑 Chaquopy 构建脚本）与 App 内 Python 版本都钉 3.12：
        // macOS 侧原来是 /usr/bin/python3（3.9）；Windows 侧本机是 D:\Compiler\python（3.12.3）。
        // Chaquopy 16.1.0 支持 3.8–3.12，故 3.12 可用。
        version = "3.12"
        buildPython("D:/Compiler/python/python.exe")
    }
    sourceSets {
        getByName("main") {
            srcDir("src/main/python")
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
}
