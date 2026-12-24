// :app — the actual Android binary.

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// The intent catalogue has one source of truth: configs/intents/system.yaml.
val intentAssets = layout.buildDirectory.dir("generated/intents")
val copyIntents by tasks.registering(Copy::class) {
    from(rootDir.resolve("../configs/intents/system.yaml"))
    into(intentAssets)
    rename { "intents-system.yaml" }
}
tasks.named("preBuild") { dependsOn(copyIntents) }

android {
    namespace = "os.blazen.jessica"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "os.blazen.jessica"
        minSdk = 30       // Android 11 — modern fg service rules + Compose 1.7
        targetSdk = 35
        versionCode = 2
        versionName = "0.1.0"

        // PL is the development default; EN ships day-1.
        resourceConfigurations += listOf("pl", "en")

        vectorDrawables.useSupportLibrary = true

        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    buildTypes {
        debug {
            isDebuggable = true
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
        freeCompilerArgs += listOf(
            "-opt-in=androidx.compose.material3.ExperimentalMaterial3Api",
        )
    }

    buildFeatures {
        compose = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true // android.util.Log
        unitTests.all { it.useJUnitPlatform() }
    }

    sourceSets {
        named("main") {
            kotlin.srcDirs("src/main/kotlin")
            assets.srcDir(intentAssets)
        }
    }

    packaging {
        // The Rust wake engine opens libonnxruntime.so by path, so it must exist as a file.
        jniLibs.useLegacyPackaging = true
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
    }
}

dependencies {
    implementation(project(":core"))

    // Compose BOM keeps every compose-* artifact on the same version.
    val composeBom = platform("androidx.compose:compose-bom:2024.10.00")
    implementation(composeBom)
    androidTestImplementation(composeBom)

    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    debugImplementation("androidx.compose.ui:ui-tooling")

    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.6")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.6")
    implementation("androidx.core:core-ktx:1.13.1")

    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")

    // Only its libonnxruntime.so is used, by domains/jessica-wake.
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.22.0")

    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.8.1")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
    testImplementation("org.junit.jupiter:junit-jupiter:5.10.2")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher:1.10.2")
}
