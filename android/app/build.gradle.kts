import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

fun config(name: String, default: String): String =
    providers.gradleProperty(name).orElse(providers.environmentVariable(name)).getOrElse(default)

val keystorePath = System.getenv("ANDROID_KEYSTORE_PATH").orEmpty()

android {
    namespace = "com.vortexapp.dublaj"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.vortexapp.dublaj"
        minSdk = 26
        targetSdk = 36
        versionCode = config("VERSION_CODE", "1").toInt()
        versionName = config("VERSION_NAME", "1.0.0")
        buildConfigField("String", "API_URL", "\"${config("API_URL", "https://dub-laj-api.onrender.com")}\"")
        buildConfigField("String", "SUPABASE_URL", "\"${config("SUPABASE_URL", "")}\"")
        buildConfigField("String", "SUPABASE_ANON_KEY", "\"${config("SUPABASE_ANON_KEY", "")}\"")
    }

    signingConfigs {
        if (keystorePath.isNotEmpty()) {
            create("release") {
                storeFile = file(keystorePath)
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS")
                keyPassword = System.getenv("ANDROID_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (keystorePath.isNotEmpty()) signingConfig = signingConfigs.getByName("release")
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.appcompat:appcompat:1.7.1")
    implementation("com.google.android.material:material:1.13.0")
    implementation("com.android.billingclient:billing-ktx:9.1.0")
}
