plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.peakcut.app"
    compileSdk = 34

    val ciVersionCode = (project.findProperty("ciVersionCode") as String?)?.toIntOrNull()
    val ciBuildDate = (project.findProperty("ciBuildDate") as String?)?.trim().orEmpty()
    val arm32Build = (project.findProperty("arm32Build") as String?)?.equals("true", ignoreCase = true) == true

    defaultConfig {
        applicationId = "com.peakcut.app"
        minSdk = 26
        targetSdk = 34
        versionCode = ciVersionCode ?: 5
        versionName = "1.2.10"
        resValue("string", "build_date", ciBuildDate.ifEmpty { "local" })

        ndk {
            abiFilters += if (arm32Build) listOf("armeabi-v7a") else listOf("arm64-v8a")
        }
    }

    signingConfigs {
        create("release") {
            val ksPath = System.getenv("KEYSTORE_FILE")
            if (!ksPath.isNullOrBlank()) {
                storeFile = file(ksPath)
                storePassword = System.getenv("KEYSTORE_PASSWORD")
                keyAlias = System.getenv("KEY_ALIAS")
                keyPassword = System.getenv("KEY_PASSWORD")
                enableV1Signing = true
                enableV2Signing = true
                enableV3Signing = true
            }
        }
    }

    buildTypes {
        release {
            val ksPath = System.getenv("KEYSTORE_FILE")
            if (!ksPath.isNullOrBlank()) {
                signingConfig = signingConfigs.getByName("release")
            }
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        pip {
            install("fastapi==0.99.1")
            install("pydantic==1.10.17")
            install("uvicorn==0.30.6")
            install("httpx==0.28.1")
            install("yt-dlp==2026.12.12")
            install("yt-dlp-ejs==0.9.0")
            install("pillow")
            install("sqlalchemy")
            install("python-multipart==0.0.12")
            install("tzdata")
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.webkit:webkit:1.11.0")
    val arm32BuildDep = (project.findProperty("arm32Build") as String?)?.equals("true", ignoreCase = true) == true
    val arm32FfmpegAar = file("libs/ffmpeg-kit-full-gpl-armeabi-v7a.aar")
    val localFfmpegAar = file("libs/ffmpeg-kit-full-gpl-8.1.9.aar")
    if (arm32BuildDep && arm32FfmpegAar.exists()) {
        implementation(files("libs/ffmpeg-kit-full-gpl-armeabi-v7a.aar"))
        implementation("com.arthenica:smart-exception-java:0.2.1")
    } else if (localFfmpegAar.exists()) {
        implementation(files("libs/ffmpeg-kit-full-gpl-8.1.9.aar"))
        implementation("com.arthenica:smart-exception-java:0.2.1")
    } else {
        implementation("dev.ffmpegkit-maintained:ffmpeg-kit-full-gpl:8.1.9")
    }
}
