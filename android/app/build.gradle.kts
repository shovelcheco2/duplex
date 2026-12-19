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
        versionCode = 1
        versionName = "0.0.1"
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
