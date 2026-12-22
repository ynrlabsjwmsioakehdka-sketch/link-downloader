import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

// 桌面、Android 和发布校验共用产品版本及仓库。
val brand = rootProject.file("../app/__init__.py").readLines()
fun brandValue(key: String) = brand.single { it.startsWith("$key = '") }.substringAfter("'").substringBefore("'")

android {
    namespace = "com.videodl.app"
    compileSdk = 37

    defaultConfig {
        applicationId = "io.github.ynrlabsjwmsioakehdka.wanxiang"
        manifestPlaceholders["appLabel"] = "万象下载器"
        minSdk = 29                 // Android 10+：可以免权限写入「下载」文件夹
        targetSdk = 36
        versionCode = 26
        versionName = brandValue("APP_VERSION")
        buildConfigField("String", "GITHUB_URL", "\"https://github.com/" + brandValue("REPO") + "\"")
        ndk {
            abiFilters += listOf("arm64-v8a")     // 手机基本都是 arm64，只打这一种，安装包小一半
        }
    }

    // Debug and unsigned CI builds do not read release signing credentials.
    // For local signed builds, copy signing.properties.example outside source control.
    val externalProps = providers.environmentVariable("WANXIANG_ANDROID_KEYSTORE_PROPERTIES")
        .orNull?.trim()?.takeIf { it.isNotEmpty() }
    val keyProps = externalProps?.let { rootProject.file(it) } ?: rootProject.file("../签名密钥/keystore.properties")
    val wantsRelease = gradle.startParameter.taskNames.any {
        val task = it.substringAfterLast(':')
        task.contains("release", ignoreCase = true) || task in listOf("assemble", "build", "bundle")
    }
    signingConfigs {
        if (wantsRelease && externalProps != null) {
            require(keyProps.isFile) { "WANXIANG_ANDROID_KEYSTORE_PROPERTIES 指定的配置文件不存在" }
        }
        if (wantsRelease && keyProps.isFile) {
            create("release") {
                val p = Properties().apply {
                    if (externalProps != null) keyProps.reader(Charsets.UTF_8).use { load(it) }
                    else keyProps.inputStream().use { load(it) }
                }
                fun property(name: String) = requireNotNull(p.getProperty(name)?.takeIf { it.isNotBlank() }) {
                    "正式签名配置缺少 $name"
                }
                storeFile = keyProps.parentFile.resolve(property("storeFile")).also {
                    require(it.isFile) { "正式签名配置指定的 keystore 不存在" }
                }
                storePassword = property("storePassword")
                keyAlias = property("keyAlias")
                keyPassword = property("keyPassword")
                // minSdk >= 24 时 Gradle 默认只签 v2；vivo、OPPO 等的安装器会检查 v1（JAR）证书，没有就报
                //「缺少开发者证书 / 安装包无效」装不上。v1、v2 都签
                enableV1Signing = true
                enableV2Signing = true
            }
        }
    }

    buildTypes {
        debug {
            applicationIdSuffix = ".debug"
            manifestPlaceholders["appLabel"] = "万象下载器 · 测试"
        }
        release {
            isMinifyEnabled = false      // Python 端按名字回调 Kotlin 方法，混淆会改名导致下载失败
            signingConfig = signingConfigs.findByName("release")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    // 网盘引擎是一个可执行文件（libpanengine.so）：安装时要解压到 nativeLibraryDir 才能运行
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }
    sourceSets {
        getByName("main") {
            jniLibs.srcDir(layout.buildDirectory.dir("panlib").get().asFile)
        }
    }
}

// 网盘下载引擎（Go，源码在项目根目录的 pan/，和电脑版同一份）：用 NDK 编译成安卓可执行文件。
// 文件名必须是 lib*.so，安装时才会放进 App 可以执行的目录。需要 Go 1.26+ 和 Android NDK。
val panSdk = Properties().apply {
    rootProject.file("local.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) }
}.getProperty("sdk.dir") ?: System.getenv("ANDROID_HOME") ?: "${System.getenv("LOCALAPPDATA")}/Android/Sdk"
val pinnedNdk = providers.environmentVariable("WANXIANG_NDK_VERSION").orNull?.trim()?.takeIf { it.isNotEmpty() }
val panNdk = pinnedNdk?.let { version ->
    require(Regex("""\d+(\.\d+)+""").matches(version)) { "WANXIANG_NDK_VERSION 格式应为 x.y.z" }
    File(panSdk, "ndk/$version").also { require(it.isDirectory) { "找不到 Android NDK $version，请先安装" } }
} ?: File(panSdk, "ndk").listFiles()?.filter { it.isDirectory }?.maxByOrNull { it.name }
val buildPanEngine = tasks.register<Exec>("buildPanEngine") {
    val panDir = rootProject.file("../pan")
    val out = layout.buildDirectory.file("panlib/arm64-v8a/libpanengine.so")
    inputs.dir(panDir.resolve("internal"))
    inputs.dir(panDir.resolve("cmd/pan-engine"))
    inputs.file(panDir.resolve("go.mod"))
    outputs.file(out)
    val ndk = checkNotNull(panNdk) { "构建网盘引擎需要 Android NDK" }
    inputs.property("ndkVersion", ndk.name)
    val windows = System.getProperty("os.name").lowercase().contains("windows")
    val host = if (windows) "windows-x86_64" else if (System.getProperty("os.name").lowercase().contains("mac")) "darwin-x86_64" else "linux-x86_64"
    val clang = File(ndk, "toolchains/llvm/prebuilt/$host/bin/aarch64-linux-android29-clang" + if (windows) ".cmd" else "")
    workingDir = panDir
    environment("GOOS", "android")
    environment("GOARCH", "arm64")
    environment("CGO_ENABLED", "1")          // 用 Android 自己的 DNS 解析（纯 Go 在安卓上找不到 DNS 服务器）
    environment("CC", clang.absolutePath)
    // 国内直连 proxy.golang.org 会超时，默认走镜像
    if (System.getenv("GOPROXY") == null) environment("GOPROXY", "https://goproxy.cn,https://goproxy.io,direct")
    if (System.getenv("GOSUMDB") == null) environment("GOSUMDB", "sum.golang.google.cn")
    commandLine("go", "build", "-tags", "nowebtorrent,purego_utp", "-trimpath", "-ldflags", "-s -w", "-o", out.get().asFile.absolutePath, "./cmd/pan-engine")
}
if (panNdk != null) {
    tasks.named("preBuild") { dependsOn(buildPanEngine) }
} else {
    logger.lifecycle("[pan] 未安装 Android NDK，跳过网盘引擎（libpanengine.so）")
}

// 内置的解析内核版本：和电脑版一致；yt-dlp-ejs（YouTube 验证脚本）必须和 yt-dlp 配套，升级时两个一起改
val ytDlpVersion = "2026.12.6"
val ytDlpEjsVersion = "0.9.0"

val syncPythonCore = tasks.register<Sync>("syncPythonCore") {
    from(rootProject.file("../app")) {
        include("__init__.py", "core.py", "extractors.py", "collection.py", "bilibili.py", "danmaku.py", "config.py",
            "history.py", "library_query.py", "fastdl.py", "fastfd.py", "bili_lists.py", "core_update.py", "app_update.py", "gdrive.py", "cloud_guide.py", "secure_store.py", "runtime_update.py",
            "page_sniff.py", "sniffer.py", "browser.py", "comments.py", "comment_page.py",
            "material_studio/**/*.py",
            "fonts/VDSans-Regular.ttf", "fonts/VDSans-SemiBold.ttf", "fonts/VDSerif-Regular.ttf", "fonts/VDSerif-SemiBold.ttf",
            "fonts/OFL.txt")
    }
    from(rootProject.file("..")) { include("LICENSE", "THIRD_PARTY_NOTICES.md") }
    into(layout.buildDirectory.dir("pycore/app"))
    inputs.property("ytDlpVersion", ytDlpVersion)
    inputs.property("ytDlpEjsVersion", ytDlpEjsVersion)
    doLast {
        layout.buildDirectory.file("pycore/app/_bundled.py").get().asFile.writeText(
            "# 构建时生成，不要手改\nYTDLP = '$ytDlpVersion'\nYTDLP_EJS = '$ytDlpEjsVersion'\n")
    }
}

// 万象素材台：六大平台适配器（ms_vendor）与电脑端共用同一份源码
val syncMaterialVendor = tasks.register<Sync>("syncMaterialVendor") {
    from(rootProject.file("../ms_vendor")) { include("**/*.py") }
    into(layout.buildDirectory.dir("pycore/ms_vendor"))
}

tasks.named("preBuild") { dependsOn(syncPythonCore, syncMaterialVendor) }
tasks.matching { it.name.endsWith("PythonSources") }.configureEach { dependsOn(syncPythonCore, syncMaterialVendor) }

// 构建时用的 Python 3.13（只在打包时用来装 pip 依赖）：按顺序找
//   local.properties 里的 chaquopy.buildPython=… → 环境变量 CHAQUOPY_BUILD_PYTHON → 都没有就让 Chaquopy 自己找（py -3.13 / python3.13）
// 换电脑构建不用改这个文件（local.properties 不进 Git）
val buildPythonPath: String? = run {
    val local = rootProject.file("local.properties")
    val fromLocal = if (local.exists()) Properties().apply { local.inputStream().use { load(it) } }.getProperty("chaquopy.buildPython") else null
    (fromLocal ?: System.getenv("CHAQUOPY_BUILD_PYTHON"))?.trim()?.takeIf { it.isNotEmpty() }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPythonPath?.let { buildPython(it) }
        pip {
            install("yt-dlp==$ytDlpVersion")
            install("yt-dlp-ejs==$ytDlpEjsVersion")
            install("requests")
            install("segno")
            // 万象素材台：公众号正文解析（纯 Python 包，Chaquopy 可直接装）
            install("beautifulsoup4")
            install("markdownify")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir("src/main/python")
            srcDir(layout.buildDirectory.dir("pycore").get().asFile)
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.09.00")
    implementation(composeBom)
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material:material-icons-core")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.0")
    implementation("androidx.core:core-ktx:1.19.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    implementation("io.coil-kt.coil3:coil-compose:3.6.3")
    implementation("io.coil-kt.coil3:coil-network-okhttp:3.6.3")
    // 弹幕版：用手机硬件编码器把弹幕画进视频（谷歌官方 Media3）
    val media3 = "1.11.1"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-transformer:$media3")
    implementation("androidx.media3:media3-effect:$media3")
    implementation("androidx.media3:media3-common:$media3")
    // YouTube 的 JS 验证：借用系统 WebView 的 V8 引擎（手机上没有 Node.js）
    implementation("androidx.javascriptengine:javascriptengine:1.1.1")
}

// 只导出已配置正式签名的 release APK，CI 和本机使用同一命名。
val requireReleaseSigning = tasks.register("requireReleaseSigning") {
    val hasReleaseKey = android.signingConfigs.findByName("release") != null
    doLast {
        check(hasReleaseKey) { "未配置正式签名，不能导出 APK" }
    }
}
tasks.register<Copy>("exportReleaseApk") {
    dependsOn(requireReleaseSigning, "assembleRelease")
    from(layout.buildDirectory.dir("outputs/apk/release")) {
        include("app-release.apk")
        rename { brandValue("PRODUCT") + "-" + brandValue("APP_VERSION") + "-android.apk" }
    }
    into(rootProject.file("../dist/installer"))
    doLast {
        check(destinationDir.resolve(brandValue("PRODUCT") + "-" + brandValue("APP_VERSION") + "-android.apk").isFile) {
            "没有找到正式 APK"
        }
    }
}
