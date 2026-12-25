plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
}

android {
    namespace = "io.github.shovelcheco2.duplex"
    compileSdk {
        version = release(37) { minorApiLevel = 2 }
    }

    defaultConfig {
        applicationId = "io.github.shovelcheco2.duplex"
        minSdk = 34
        targetSdk = 36
        versionCode = 12
        versionName = "0.10.2"
    }

    // Release key lives outside the repo (~/.gradle/gradle.properties); without it the debug key is used.
    val duplexStore = providers.gradleProperty("DUPLEX_STORE_FILE").orNull
    signingConfigs {
        if (duplexStore != null) {
            create("duplex") {
                storeFile = file(duplexStore)
                storePassword = providers.gradleProperty("DUPLEX_STORE_PASSWORD").get()
                keyAlias = providers.gradleProperty("DUPLEX_KEY_ALIAS").get()
                keyPassword = providers.gradleProperty("DUPLEX_KEY_PASSWORD").get()
            }
        }
    }

    buildTypes {
        debug {
            applicationIdSuffix = ".debug"
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("duplex") ?: signingConfigs.getByName("debug")
        }
    }

    buildFeatures {
        compose = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions {
        unitTests.all {
            val fixtures = rootProject.file("../protocol/fixtures")
            it.inputs.dir(fixtures)
            it.systemProperty("duplex.fixtures", fixtures.absolutePath)
            for (name in listOf("DUPLEX_PAIR_URI", "DUPLEX_ROOT", "DUPLEX_DATA", "DUPLEX_DOWNLOADS", "DBUS_SESSION_BUS_ADDRESS")) {
                System.getenv(name)?.let { value -> it.environment(name, value) }
            }
        }
    }
}

dependencies {
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.material3)
    implementation(libs.compose.ui.tooling.preview)
    debugImplementation(libs.compose.ui.tooling)
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.coroutines.android)
    implementation(libs.okhttp)
    implementation(libs.code.scanner)

    testImplementation(libs.junit4)
    testImplementation(libs.json)
    testImplementation(libs.coroutines.test)
}
