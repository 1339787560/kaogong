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
        versionCode = 1
        versionName = "1.0"
        // 平板基本只有 arm64；同时留 armeabi-v7a 兜底老平板
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a") }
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
        // 用本机 python3 的版本（3.9）产出 Android 端解释器
        buildPython("/usr/bin/python3")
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
