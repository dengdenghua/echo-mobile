import org.jetbrains.kotlin.konan.properties.hasProperty
import java.io.BufferedReader
import java.io.InputStreamReader
import java.time.Duration
import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.detekt)
    alias(libs.plugins.chaquopy)
    jacoco
}

// 静态门禁:detekt 只对「新增」问题失败。存量问题记录在 detekt-baseline.xml,
// 与 lint-baseline.xml 的棘轮策略一致 —— 见 README「构建/发布」。
detekt {
    buildUponDefaultConfig = true
    baseline = file("detekt-baseline.xml")
    parallel = true
    // 覆盖配置(合并到默认之上):豁免 @Composable 的 PascalCase 命名。
    config.setFrom(files("detekt.yml"))
    // Kotlin 源码放在 src/main/java 下(非默认 src/main/kotlin),需显式指向。
    source.setFrom(files("src/main/java", "src/test/java"))
}

// Release signing: environment variables first (the release workflow sets them), then
// local.properties (local builds). Read once; the signing config and the guard below share it.
val releaseSigningKeys = listOf("KEYSTORE_FILE", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD")
val releaseSigning: Map<String, String> = run {
    val props = Properties().apply {
        rootProject.file("local.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) }
    }
    releaseSigningKeys.associateWith { key -> System.getenv(key) ?: props.getProperty(key, "") }
}
val releaseKeystorePath = releaseSigning.getValue("KEYSTORE_FILE").trim()

// Without a keystore AGP only fails at the very end, inside packageRelease, with
// `SigningConfig "release" is missing required property "storeFile"` (an NPE, after R8 has run).
// This check runs before any release work and names what is missing.
val releaseSigningProblems: List<String> = buildList {
    val missing = releaseSigningKeys.filter { releaseSigning.getValue(it).isBlank() }
    if (missing.isNotEmpty()) add("missing: ${missing.joinToString(", ")}")
    if (releaseKeystorePath.isNotEmpty() && !file(releaseKeystorePath).isFile) {
        add("KEYSTORE_FILE points to a file that does not exist: $releaseKeystorePath")
    }
}
val checkReleaseSigning = tasks.register("checkReleaseSigning") {
    group = "verification"
    description = "Fails early, with a clear message, when release signing is not configured."
    val problems = releaseSigningProblems
    doLast {
        if (problems.isNotEmpty()) {
            throw GradleException(
                "Release signing is not configured (" + problems.joinToString("; ") + ").\n" +
                    "Set KEYSTORE_FILE, KEYSTORE_PASSWORD, KEY_ALIAS and KEY_PASSWORD as environment " +
                    "variables or in local.properties. On GitHub the release workflow builds them from " +
                    "the repository secrets KEYSTORE_BASE64, KEYSTORE_PASSWORD, KEY_ALIAS and KEY_PASSWORD."
            )
        }
    }
}
// Only tasks that sign need the key; the check must run before any other release task does work.
tasks.named { it == "packageRelease" || it == "signReleaseBundle" }.configureEach {
    dependsOn(checkReleaseSigning)
}
tasks.named { it == "preReleaseBuild" }.configureEach {
    mustRunAfter(checkReleaseSigning)
}


android {
    namespace = "com.apk.claw.android"
    compileSdk {
        version = release(36) {
            minorApiLevel = 1
        }
    }

    signingConfigs {
        create("release") {
            // 优先从环境变量读取(CI 注入),其次 local.properties(本地开发),见文件顶部 releaseSigning。
            // 这样 CI 无需把密钥写进文件,本地开发者仍可用 local.properties。
            // Only configure storeFile when a keystore path is actually provided.
            // Otherwise debug builds fail at configuration time with
            //   "Cannot convert '' to File."
            // because Gradle eagerly resolves signingConfig.storeFile.
            if (releaseKeystorePath.isNotEmpty()) {
                storeFile = file(releaseKeystorePath)
            }
            storePassword = releaseSigning.getValue("KEYSTORE_PASSWORD")
            keyAlias = releaseSigning.getValue("KEY_ALIAS")
            keyPassword = releaseSigning.getValue("KEY_PASSWORD")

            // 同时启用 v2 + v3 签名块:v2 是 API 24+ 设备与只认 v2 的第三方渠道/校验器的兼容锚点,
            // v3 在 API 28+ 原生支持并提供签名密钥轮换(proof-of-rotation)能力;v1 关闭(minSdk=28,无需 JAR 签名),
            // v4 会额外产出 .idsig,发布链路暂不需要。
            // 实测:产物 APK Signing Block 内 v2(0x7109871a) 与 v3(0xf05368c0) 两个签名块同时存在,且各自独立校验通过。
            // 注意 apksigner 默认按 APK 自身 minSdk(28) 报告 "v2 scheme: false" —— 这是 minSdk 感知行为:
            // 该 sdk 范围内 v3 已完全覆盖,v2 视为冗余;要单看 v2 块本身需显式加 --min-sdk-version 24。
            enableV2Signing = true
            enableV3Signing = true
        }
    }

    defaultConfig {
        applicationId = "com.octopus.mobile"
        minSdk = 28
        targetSdk = 36
        // versionName 是对外显示名;versionCode 是 Android 升级判据,只能单调递增。
        // 1.0.0 正式版 = versionCode 9(历史:内部 0.0.2–0.0.7 = vc2–7,首个公开 0.0.1 = vc8)。
        // vc10 = 1.0.0 换官网品牌图标重打包(内容变但对外仍 1.0.0,让已装 vc9 者可 OTA 覆盖)。
        // vc11 = 1.0.0 正式合并发布:历史/图片修复 + 玻璃移除 + TV 桌面 + 合入 main 的沙箱安全修复。
        // vc12 = 1.0.0 实时语音发布:全屏语音通话(两入口)+ 工具接管 + 语音个性化/声音克隆 + LLM 备用模型。
        // vc13 = 语音通话免提外放修复(强制 MODE_IN_COMMUNICATION + 扬声器,原走听筒声音小)。
        // vc14 = 语音↔文字记忆打通(L2):语音挂同一会话,注入历史续上下文 + 每轮转录存回 ChatStore。
        // vc15 = 1.1.0:首个经 release.yml 发布的版本(tag v1.1.0)—— ECHO 品牌、Dot 设备与跨端任务、HUB。
        //        1.0.0 已被 vc9–14 的 OTA 包占用,故不再复用这个名字。
        versionCode = 18
        versionName = "1.1.3-preview.20261101"
        buildConfigField("String", "VERSION_INFO", getVersionGit())
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        // 只保留 app 实际支持的语言资源(默认/英文 + 中文 values-zh + 日文 values-ja
        // + 韩文 values-ko + 西班牙文 values-es + 葡萄牙文 values-pt)。
        // AndroidX/Material/Compose 等库自带数十种语言的字符串,这里过滤掉未支持的语言,
        // 缩减 resources.arsc / res。注意必须含 ja/ko/es/pt,否则会误删 app 自带的对应翻译。
        // "zh" only keeps values-zh; AndroidX / Compose / Material ship their Chinese as values-zh-rCN, so
        // without "zh-rCN" their strings (sheet / drawer labels for TalkBack, pickers…) fell back to English.
        resourceConfigurations += setOf("en", "zh", "zh-rCN", "ja", "ko", "es", "pt")

        // ABI 由下方 splits 块按架构分包(每个 APK 只带自己架构);另出一个
        // universal 通用包(含所有 .so,一个包多架构都能装)。GeckoView 已移除,
        // 通用包体积可控(几十 MB),不像当年 370MB 那么夸张。
        // Chaquopy(Python 原生解释器)需要 abiFilters 显式声明支持的 ABI,以决定打包哪些
        // Python .so。此处与 splits.include 保持一致(arm64-v8a + armeabi-v7a + x86_64)。
        // x86_64 用于模拟器调试(开发期跑 llama.cpp JNI 冒烟测试),不发布给最终用户。
        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64")
        }
    }

    // Chaquopy —— Android 上的 Python 解释器(17.0.0 已完全开源免费,Maven Central)。
    // 选 Python 3.11 而非 3.12+:3.11 同时支持 32 位(armeabi-v7a)和 64 位(arm64-v8a),
    // 3.12+ 仅支持 64 位,会丢弃 armeabi-v7a 老设备。3.11 生态成熟、纯 Python 包兼容性好。
    // pip 预装 requests/numpy 需构建机有 Python 3.11;当前构建机仅 3.12,暂不预装。
    // 后续装 Python 3.11 后在 defaultConfig 里加 pip { install("requests"); install("numpy") } 即可。
    chaquopy {
        defaultConfig {
            version = "3.11"
        }
    }

    // 按 ABI 分包:arm64-v8a / armeabi-v7a / x86_64 各生成一个独立 APK,只含自身架构;另出一个
    // universal 通用包(含所有 .so,多架构都能装)。GeckoView 已移除,通用包体积可控。
    // x86_64 APK 仅用于模拟器调试(开发期跑 llama.cpp JNI 冒烟测试),不发布给最终用户。
    // ⚠️ APK 分包与 AAB 互斥(AGP 限制):同一 variant 同时开启会在 :app:buildReleasePreBundle
    // 报 "Multiple shrunk-resources files found in directory ...shrunk_resources_proto_format"。
    // 因此产 AAB 时用 -PechoBundle 显式关掉分包:
    //   ./gradlew :app:assembleRelease            → 分 ABI + universal APK(默认路径,不变)
    //   ./gradlew :app:bundleRelease -PechoBundle  → 单个 AAB
    splits {
        abi {
            isEnable = !project.hasProperty("echoBundle")
            reset()
            include("arm64-v8a", "armeabi-v7a", "x86_64")
            isUniversalApk = true
        }
    }

    buildTypes {
        getByName("debug") {
            isMinifyEnabled = false
            isShrinkResources = false
            // 启用 JaCoCo 字节码插桩,供 jacocoTestReport 生成覆盖率报告。
            // 仅 debug 开启,避免影响 release 性能/包体。
            enableUnitTestCoverage = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }

        release {
            signingConfig = signingConfigs.getByName("release")
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }

    }

    // 单元测试：让 android.* 的桩方法返回默认值（避免 android.util.Log not mocked）
    // includeAndroidResources: Robolectric 测试需要真实资源（如工具 getDisplayName 的字符串资源）
    testOptions {
        unitTests {
            isReturnDefaultValues = true
            isIncludeAndroidResources = true
        }
    }

    // Lint 基线棘轮：存量问题记录在 lint-baseline.xml，只有“新增”错误才会使构建失败。
    // 偿还存量后运行 ./gradlew updateLintBaseline 收紧基线。
    lint {
        baseline = file("lint-baseline.xml")
        abortOnError = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        buildConfig = true
        compose = true
    }

    packaging {
        resources {
            excludes += setOf(
                "META-INF/DEPENDENCIES",
                "META-INF/LICENSE",
                "META-INF/LICENSE.txt",
                "META-INF/NOTICE",
                "META-INF/NOTICE.txt",
            )
        }
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.appcompat)
    implementation(libs.material)
    implementation(libs.constraintlayout)
    implementation(libs.gson)


    implementation(libs.oapi.sdk)
    implementation(libs.dingtalk)


    // LangChain4j (exclude JDK http-client, use OkHttp adapter for Android)
    implementation(libs.langchain4j.core)
    implementation(libs.langchain4j.openai) {
        exclude(group = "dev.langchain4j", module = "langchain4j-http-client-jdk")
    }
    implementation(libs.langchain4j.anthropic) {
        exclude(group = "dev.langchain4j", module = "langchain4j-http-client-jdk")
    }
    implementation(libs.langchain4j.google.ai.gemini) {
        exclude(group = "dev.langchain4j", module = "langchain4j-http-client-jdk")
    }
    implementation(libs.okhttp)
    implementation(libs.okhttp.logging)
    // OkHttp SSE —— MCP client 的 SSE 传输层(EventSource/EventSources)。
    implementation("com.squareup.okhttp3:okhttp-sse:4.12.0")
    // androidx.webkit —— WebViewCompat.addDocumentStartJavaScript(文档开始前注入,做反检测)
    // + WebViewFeature 能力探测 + ProxyController(浏览器代理)。系统 WebView 增强能力的入口。
    implementation(libs.androidx.webkit)
    implementation(libs.retrofit)
    implementation(libs.retrofit.gson)
    implementation(libs.utilcode)
    implementation(libs.ok2curl)
    implementation(libs.lifecycle.runtime)
    implementation(libs.lifecycle.viewmodel)
    implementation(libs.mmkv)
    implementation(libs.security.crypto)
    implementation(libs.adapter)
    implementation(libs.glide)
    implementation(libs.glide.transformations)
    implementation(libs.coil.compose)
    implementation(libs.markwon.core)
    implementation(libs.markwon.image)
    implementation(libs.easyfloat)


    // ZXing 二维码/条形码扫描
    implementation(libs.zxing)

    // NanoHTTPD 嵌入式 HTTP 服务器（局域网配置服务）
    implementation(libs.nanohttpd)

    // Rhino — Mozilla 纯 Java JS 引擎，用于 run_code 沙箱（无需 Shizuku，JVM 内执行）
    implementation(libs.rhino)

    // Apache Commons Compress —— tar.gz 解压,用于 Linux 容器(LinuxSandbox)解压 Alpine minirootfs。
    // 纯 Java 实现,不依赖系统 tar 命令。同时 commons-compress 自带 Zip Slip 防护。
    implementation("org.apache.commons:commons-compress:1.26.1")

    // JSch —— 纯 Java SSH/SFTP 客户端(~280KB),用于 ssh_connect / sftp_* 工具。
    // 选型理由:Android 上最成熟的 SSH 库,无 Native 依赖,与 conscrypt 共存良好。
    // 替代方案 sshj API 更现代但社区维护弱;libssh-android 需 Native 编译,体积更大。
    implementation("com.github.mwiede:jsch:0.2.20")

    // GeckoView(Firefox 内核)已移除以瘦身 APK(约 -180MB:libxul.so 144MB + omni.ja
    // 13MB + 一众 mozilla .so)。浏览器统一用系统 WebView(SystemWebViewEngine,0 包体)。
    // 扩展能力改由自建注入式插件生态承载;反爬靠 document-start 注入 + 服务端兜底。

    // Shizuku API —— shell 级权限增强（触控注入 / 截屏 / 按键 / 系统设置）
    // 用户需安装 Shizuku App 并通过无线调试授权一次
    implementation("dev.rikka.shizuku:api:13.1.5")
    implementation("dev.rikka.shizuku:provider:13.1.5")

    // Shizuku 全自动配置(可选增强)—— 纯 Java ADB 客户端:连本机无线调试自动 pair + 跑 shell
    // 拉起 Shizuku,配合无障碍读配对码,逼近「一键」。libadb-android 实现 Android 11 无线配对
    // (SPAKE2 + TLS),conscrypt 提供 TLS,sun-security-android 提供 X509 证书生成。仅 11+ 可单机配对。
    implementation("com.github.MuntashirAkon:libadb-android:3.1.1")
    implementation("com.github.MuntashirAkon:sun-security-android:1.1")
    implementation("org.conscrypt:conscrypt-android:2.10.0")

    // App 级前后台感知(ProcessLifecycleOwner):前台抑制悬浮控制条,后台才显示。见 ClawApplication。
    implementation("androidx.lifecycle:lifecycle-process:2.6.2")

    // mpv-android-lib —— FFmpeg + libplacebo + libass 播放引擎（MIT 协议）
    // 已移除以瘦身 APK(约 -25MB):其原生库 libmpv/libav*/libplacebo/libass 占 ~25MB,
    // 而 MpvController 目前是 stub(播放未接通),这些 .so 是纯死重。
    // 视频库改为「按需」:真正接通播放时,改为进入视频库时从远端下载该 .so 集合后
    //   System.load 动态加载(需一个托管 .so 的下载地址);在那之前先不打进基础包。
    // implementation(libs.mpv.android.lib)

    // Jetpack Compose
    val composeBom = platform(libs.compose.bom)
    implementation(composeBom)
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.graphics)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    // WindowSizeClass 断点系统:大屏(TV/平板/桌面)布局自适应。版本由 composeBom 统一管理。
    implementation("androidx.compose.material3:material3-window-size-class")
    implementation(libs.compose.material.icons)
    implementation(libs.compose.navigation)
    implementation(libs.compose.activity)
    implementation(libs.compose.lifecycle)
    implementation(libs.compose.lifecycle.runtime)
    implementation(libs.compose.runtime)
    implementation(libs.compose.foundation)
    debugImplementation(libs.compose.ui.tooling)


    testImplementation(libs.junit)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.mockwebserver)
    testImplementation(libs.robolectric)
    testImplementation(libs.mockito.core)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.org.json)
    androidTestImplementation(libs.androidx.junit)
    androidTestImplementation(libs.androidx.espresso.core)
    // Agent E2E test (androidTest/.../agent/e2e): a deterministic model stub served in-process.
    androidTestImplementation(libs.mockwebserver)
}

// ── 单元测试类路径修正:Robolectric 必须用桌面版 conscrypt ──────────────────────
// Robolectric 在桌面 JVM 上模拟 Android 时,会在 setUpApplicationState 阶段把 Conscrypt
// 注册为 JCE provider。这一步必须由 Robolectric 传递依赖带来的 openjdk 版
// (conscrypt-openjdk-uber:内含 Windows/Linux/macOS 原生库,由 NativeLibraryLoader 释放)生效。
// 若生产依赖中的 Android AAR 版(conscrypt-android:只含 Android .so)排在类路径前面,
// NativeCryptoJni.init() 会走 System.loadLibrary("conscrypt_jni") 并抛 UnsatisfiedLinkError,
// 导致全部 Robolectric 用例(数百个)在本地与 CI 一起失败。
// 只从单测运行时类路径排除该 artifact,APK 打包与生产代码不受影响。
configurations.matching { it.name.endsWith("UnitTestRuntimeClasspath") }.configureEach {
    exclude(group = "org.conscrypt", module = "conscrypt-android")

    // Guava 32.0.0-jre 的 TempFileCreator.createTempDir() 无条件传 posix 权限属性,
    // 在 Windows 上必抛 UnsupportedOperationException("'posix:permissions' not supported
    // as initial attribute"),使任何走 Robolectric 临时目录的用例失败(本机 122 个)。
    // 33.3.1-jre 不再无条件传该属性。该版本由 com.larksuite.oapi:oapi-sdk 拉入,
    // 这里只收紧单测运行时类路径,不影响 APK 打包与生产依赖图。
    resolutionStrategy.force("com.google.guava:guava:33.3.1-jre")
}

androidComponents {
    onVariants { variant ->
        variant.outputs.forEach { output ->
            if (output is com.android.build.api.variant.impl.VariantOutputImpl) {
                val versionName = android.defaultConfig.versionName ?: "0.0.0"
                val versionCode = android.defaultConfig.versionCode ?: 0
                // ABI 分包后每个 output 带不同架构 → 文件名必须含 ABI,否则同名冲突打包失败
                val abi = output.variantOutputConfiguration.filters
                    .find { it.filterType == com.android.build.api.variant.FilterConfiguration.FilterType.ABI }
                    ?.identifier
                // 分包带具体 ABI;universal 通用包无 ABI 过滤 → 标成 _universal 以区分
                val abiTag = if (abi != null) "_$abi" else "_universal"
                // 文件名必须可复现:只含版本号、versionCode 与 ABI,不含构建时间戳。
                val fileName = "OctopusMobile_v${versionName}_vc${versionCode}${abiTag}.apk"
                println("output file name: $fileName")
                output.outputFileName.set(fileName)
            }
        }
    }
}

fun getVersionGit(): String {
    return try {
        val process1 = Runtime.getRuntime().exec("git rev-parse --abbrev-ref HEAD")
        val reader1 = BufferedReader(InputStreamReader(process1.inputStream))
        val branch = reader1.readLine()?.trim()
        reader1.close()
        process1.waitFor()

        val process2 = Runtime.getRuntime().exec("git rev-parse HEAD")
        val reader2 = BufferedReader(InputStreamReader(process2.inputStream))
        val sha1 = reader2.readLine()?.trim()
        reader2.close()
        process2.waitFor()

        "\"${branch ?: "unknown"}_${sha1 ?: "unknown"}\""
    } catch (e: Exception) {
        "\"unknown_unknown\""
    }
}

fun getParameter(key: String, defaultValue: String): String {
    var value = defaultValue
    val hasProperty = project.hasProperty(key)
    if (hasProperty) {
        val property = project.properties[key] as String?
        if (!property.isNullOrEmpty()) {
            value = property
            println("get property[$key]from project:$value")
            return value
        }
    }
    val localPropertiesFile = project.rootProject.file("local.properties")
    val localProperties = Properties()
    if (localPropertiesFile.exists()) {
        localProperties.load(localPropertiesFile.inputStream())
        val hasLocalProperty = localProperties.hasProperty(key)
        if (hasLocalProperty) {
            val property = localProperties[key] as String?
            if (!property.isNullOrEmpty()) {
                value = property
                println("get property[$key]from local:$value")
                return value
            }
        }
    }
    println("get property[$key] from default:$value")
    return value
}

// ── JaCoCo 覆盖率报告 ──────────────────────────────────────────────
// 用法:./gradlew :app:jacocoTestReport
// 报告:app/build/reports/jacoco/jacocoTestReport/html/index.html
// 排除:生成的 BuildConfig、R 类、Compose UI、Activity 等(无 JVM 单测价值)
val jacocoExcludes = listOf(
    "**/BuildConfig.*",
    "**/R.class",
    "**/R\$*",
    "**/*\$Companion*",
    "**/*\$Lambda*",
    "**/com/apk/claw/android/ui/compose/**",  // Compose UI 无 JVM 单测
    "**/*Activity*",                            // Activity 需 instrumentation
    "**/*Application*",                         // Application 启动需 Android 环境
)

tasks.register<JacocoReport>("jacocoTestReport") {
    group = "verification"
    description = "Generates JaCoCo coverage report for debug unit tests"
    dependsOn("testDebugUnitTest")

    reports {
        xml.required.set(true)
        html.required.set(true)
        csv.required.set(false)
    }

    sourceDirectories.setFrom(files("${project.projectDir}/src/main/java"))

    classDirectories.setFrom(
        fileTree("${project.layout.buildDirectory.get()}/intermediates/built_in_kotlinc/debug/compileDebugKotlin/classes") {
            exclude(jacocoExcludes)
        }
    )

    executionData.setFrom(
        fileTree("${project.layout.buildDirectory.get()}/outputs/unit_test_code_coverage").include("**/*.exec")
    )
}

// Unit tests: the CI job sat in testDebugUnitTest for 6 hours on every push from 2026-10-08 on,
// with nothing in the log to say which test hung (it passes in ~3 minutes on Windows). Cap the task
// so CI fails fast, and on CI print each test as it starts so the last STARTED line names the culprit.
tasks.withType<Test>().configureEach {
    maxParallelForks = 1
    maxHeapSize = "1536m"
    jvmArgs("-XX:MaxMetaspaceSize=512m")
    timeout.set(Duration.ofMinutes(20))
    testLogging {
        if (System.getenv("CI") != null) events("started", "skipped", "failed") else events("failed")
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
