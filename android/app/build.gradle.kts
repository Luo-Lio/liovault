import org.gradle.api.tasks.Copy

plugins {
    id("com.android.application")
}

android {
    namespace = "com.dmm.storyvault.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.dmm.storyvault.app"
        minSdk = 24
        targetSdk = 34
        versionCode = 1
        versionName = "0.1.0"
    }

    // 观看层源码不复制进本工程:assets 直接指到发布目录的 viewer/ 目录。
    // 本机 vendor 位于发布目录同级,通过生成 assets 目录补入 APK。
    sourceSets {
        getByName("main") {
            assets.srcDir(file("../../viewer"))
            assets.srcDir(layout.buildDirectory.dir("generated/assets/vendor"))
        }
    }

    tasks.register<Copy>("copyLocalVendor") {
        from(file("../../../vendor"))
        into(layout.buildDirectory.dir("generated/assets/vendor/vendor"))
    }

    tasks.named("preBuild") {
        dependsOn("copyLocalVendor")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    // 工程不用 XML 布局(界面全部 Kotlin 代码搭建),保留 res 里的清单资源即可。
}

dependencies {
    // 刻意零第三方依赖:framework API + kotlinx 无关纯 Kotlin。
    // JVM 单元测试走标准 JUnit4(Android Gradle Plugin 自带接入)。
    testImplementation("junit:junit:4.13.2")
}
