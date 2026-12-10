// 根工程:只声明 Android Gradle 插件版本,模块逻辑都在 app/build.gradle.kts。
plugins {
    id("com.android.application") version "8.5.2" apply false
}

// Gradle 的编译缓存和产物放到 LioVault 同级的本机 build/ 目录。
val workspaceBuildRoot = layout.projectDirectory.dir("../../build/android")
layout.buildDirectory.set(workspaceBuildRoot.dir("root"))

subprojects {
    layout.buildDirectory.set(workspaceBuildRoot.dir(project.name))
}
