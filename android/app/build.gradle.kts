import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "com.daju.inventory"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.daju.inventory"
        minSdk = 24
        targetSdk = 35
        versionCode = 2
        versionName = "1.0.1"
        val serverUrl = (project.findProperty("DAJU_SERVER_URL") as String?) ?: "https://inventory.example.com"
        buildConfigField("String", "DEFAULT_SERVER_URL", "\"$serverUrl\"")
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    val keystoreFile = rootProject.file("keystore/daju-release.jks")
    val ksProps = Properties().apply {
        val f = rootProject.file("keystore/keystore.properties")
        if (f.exists()) f.inputStream().use { load(it) }
    }
    signingConfigs {
        if (keystoreFile.exists()) {
            create("release") {
                storeFile = keystoreFile
                storePassword = (project.findProperty("DAJU_KEYSTORE_PASSWORD") as String?)
                    ?: System.getenv("DAJU_KEYSTORE_PASSWORD") ?: ksProps.getProperty("storePassword", "")
                keyAlias = (project.findProperty("DAJU_KEY_ALIAS") as String?)
                    ?: System.getenv("DAJU_KEY_ALIAS") ?: ksProps.getProperty("keyAlias", "daju")
                keyPassword = (project.findProperty("DAJU_KEY_PASSWORD") as String?)
                    ?: System.getenv("DAJU_KEY_PASSWORD") ?: ksProps.getProperty("keyPassword", "")
            }
        }
    }

    buildTypes {
        debug {
        }
        release {
            isMinifyEnabled = false
            if (keystoreFile.exists()) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.camera:camera-core:1.4.1")
    implementation("androidx.camera:camera-camera2:1.4.1")
    implementation("androidx.camera:camera-lifecycle:1.4.1")
    implementation("androidx.camera:camera-view:1.4.1")
    implementation("com.google.zxing:core:3.5.3")
}
