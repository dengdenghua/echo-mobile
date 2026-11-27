package com.apk.claw.android.registry

import android.content.Context
import com.google.gson.Gson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.util.zip.ZipInputStream

/**
 * Registry 下载插件的本地落地层。
 *
 * 插件体 = base64 ZIP(browser-script/tool 可仅含 manifest.json;mini-app 含 HTML 等资产)。
 * 安装后目录:filesDir/plugins/<slug>/manifest.json + 其他资产。
 * [PluginManager.discoverFilesPlugins] 在下次 loadAll() 时自动拾取该目录。
 *
 * 安全:sha256 校验在写盘前做(与 RegistrySkillStore 相同原则)。
 * 沙箱:只写 filesDir,不碰 assets(assets 才是 fail-closed 的内置面)。
 */
@Suppress("TooManyFunctions")
internal object PluginRegistryStore {

    private val gson = Gson()
    private val SLUG_RE = Regex("^[a-z0-9][a-z0-9_-]{0,63}$")
    internal const val MAX_EXTRACTED_ZIP_BYTES = 32L * 1024L * 1024L
    private const val MAX_ZIP_ENTRIES = 512
    private const val ZIP_BUFFER_BYTES = 8 * 1024
    private const val ZIP_MAGIC_0 = 0x50
    private const val ZIP_MAGIC_1 = 0x4B
    private const val MIN_ZIP_HEADER_BYTES = 4

    internal fun isValidSlug(slug: String): Boolean = SLUG_RE.matches(slug)

    data class InstalledPlugin(
        val id: String,
        val slug: String,
        val version: String,
        val name: String,
        val description: String,
        val kind: String,
        val checksum: String,
        val installedAt: Long,
        val enabled: Boolean = true,
    )

    private data class InstalledPluginManifest(val plugins: MutableList<InstalledPlugin> = mutableListOf())

    private fun pluginsDir(context: Context): File =
        File(context.filesDir, "plugins").apply { mkdirs() }

    private fun manifestFile(context: Context): File =
        File(context.filesDir, "registry/plugins/.manifest.json")

    private fun readManifest(context: Context): InstalledPluginManifest {
        val f = manifestFile(context)
        if (!f.isFile) return InstalledPluginManifest()
        return runCatching { gson.fromJson(f.readText(), InstalledPluginManifest::class.java) }
            .getOrNull() ?: InstalledPluginManifest()
    }

    private fun writeManifest(context: Context, m: InstalledPluginManifest) {
        manifestFile(context).also { it.parentFile?.mkdirs() }
            .writeText(gson.toJson(m))
    }

    fun installed(context: Context): List<InstalledPlugin> = readManifest(context).plugins.toList()

    fun isInstalled(context: Context, slug: String): Boolean =
        readManifest(context).plugins.any { it.slug == slug }

    /**
     * 记入安装清单,但不做任何落地(供 [CommunityMiniAppInstaller] 使用 —— 社区小程序 body 是
     * 原始 HTML 字符串而非 base64 ZIP,不走本类 [install] 的 base64/ZIP-嗅探流程,自己按
     * mini-app 的目录布局写盘后,复用这里把 slug 记进 `registry/plugins/.manifest.json`,
     * 这样 [com.apk.claw.android.plugin.PluginManager.loadNonDexPlugins] 的 files-信任闸门
     * (`installedSlugs`)才会放行)。覆盖同 slug 旧记录。
     */
    fun recordInstalled(context: Context, plugin: InstalledPlugin) {
        val m = readManifest(context)
        m.plugins.removeAll { it.slug == plugin.slug }
        m.plugins.add(plugin)
        writeManifest(context, m)
    }

    private fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }

    /**
     * 安装一个插件:
     * 1. base64 解码 body → 校验 sha256
     * 2. 按内容类型解包:纯 manifest(无 ZIP magic bytes)直接写 manifest.json;否则 ZipInputStream 展开
     * 3. 更新 registry/plugins/.manifest.json
     *
     * 返回 null = 成功;非 null = 错误信息。
     */
    @Suppress("ReturnCount")
    suspend fun install(context: Context, asset: RegistryAsset, data: RegistryDownloadData): String? {
        if (!isValidSlug(asset.slug)) return "非法插件标识: ${asset.slug}"
        if (data.body.isBlank()) return "插件 body 为空,无法安装"
        return withContext(Dispatchers.IO) {
            runCatching {
                val rawBytes = android.util.Base64.decode(data.body, android.util.Base64.DEFAULT)

                // sha256 校验(fail-closed:checksum 缺失即拒绝,防服务端被攻破后下发无校验恶意插件)
                val expectedCs = (data.content?.checksum ?: asset.content?.checksum)?.removePrefix("sha256:")
                if (expectedCs.isNullOrBlank()) {
                    return@withContext "校验失败:服务端未提供 checksum,已拒绝安装"
                }
                val actual = sha256Hex(rawBytes)
                if (!actual.equals(expectedCs, ignoreCase = true)) {
                    return@withContext "校验失败:checksum 不符,已拒绝安装"
                }

                val baseDir = pluginsDir(context)
                val baseCanon = baseDir.canonicalPath
                val destDir = File(baseDir, asset.slug)
                val destCanon = destDir.canonicalPath
                if (!destCanon.startsWith(baseCanon + File.separator)) {
                    return@withContext "非法插件目录: ${asset.slug}"
                }
                destDir.mkdirs()

                val isZip = rawBytes.size >= MIN_ZIP_HEADER_BYTES &&
                    rawBytes[0] == ZIP_MAGIC_0.toByte() &&
                    rawBytes[1] == ZIP_MAGIC_1.toByte()
                if (isZip) {
                    val zipErr = extractZipSafely(rawBytes, destDir)
                    if (zipErr != null) {
                        destDir.deleteRecursively()
                        return@withContext zipErr
                    }
                } else {
                    if (rawBytes.size.toLong() > MAX_EXTRACTED_ZIP_BYTES) {
                        destDir.deleteRecursively()
                        return@withContext "插件体积超限,已拒绝安装"
                    }
                    File(destDir, "manifest.json").writeBytes(rawBytes)
                }

                // 更新安装清单
                val m = readManifest(context)
                m.plugins.removeAll { it.slug == asset.slug }
                m.plugins.add(
                    InstalledPlugin(
                        id = asset.id, slug = asset.slug,
                        version = data.version.ifBlank { asset.version },
                        name = asset.name.ifBlank { data.name },
                        description = asset.description.ifBlank { data.description },
                        kind = asset.kind,
                        checksum = data.content?.checksum ?: asset.content?.checksum.orEmpty(),
                        installedAt = System.currentTimeMillis(),
                    )
                )
                writeManifest(context, m)
                null
            }.getOrElse { "安装失败:${it.message}" }
        }
    }

    @Suppress("ReturnCount", "NestedBlockDepth", "CyclomaticComplexMethod")
    internal fun extractZipSafely(rawBytes: ByteArray, destDir: File): String? {
        val destCanon = destDir.canonicalPath
        val destPrefix = destCanon + File.separator
        var totalBytes = 0L
        var entryCount = 0
        ZipInputStream(rawBytes.inputStream()).use { zip ->
            var entry = zip.nextEntry
            val buffer = ByteArray(ZIP_BUFFER_BYTES)
            while (entry != null) {
                if (++entryCount > MAX_ZIP_ENTRIES) return "压缩包文件数量超限,已拒绝安装"
                val rawName = entry.name
                val name = rawName.trimStart('/', '\\')
                if (name.isBlank() || rawName.contains("..") || name.contains('\\')) {
                    return "非法路径: $rawName"
                }
                val target = File(destDir, name)
                val targetCanon = target.canonicalPath
                if (entry.isDirectory) {
                    if (targetCanon != destCanon && !targetCanon.startsWith(destPrefix)) {
                        return "非法路径: $rawName"
                    }
                    target.mkdirs()
                } else {
                    if (!targetCanon.startsWith(destPrefix)) {
                        return "非法路径: $rawName"
                    }
                    target.parentFile?.mkdirs()
                    FileOutputStream(target).use { out ->
                        while (true) {
                            val read = zip.read(buffer)
                            if (read <= 0) break
                            totalBytes += read
                            if (totalBytes > MAX_EXTRACTED_ZIP_BYTES) {
                                return "插件解压体积超限(>32MB),已拒绝安装"
                            }
                            out.write(buffer, 0, read)
                        }
                    }
                }
                zip.closeEntry()
                entry = zip.nextEntry
            }
        }
        return null
    }

    /** 卸载:删目录 + 移出清单。重启后 PluginManager 不再加载。 */
    fun uninstall(context: Context, slug: String) {
        if (!isValidSlug(slug)) return
        runCatching {
            val baseDir = pluginsDir(context)
            val baseCanon = baseDir.canonicalPath
            val target = File(baseDir, slug)
            if (target.canonicalPath.startsWith(baseCanon + File.separator)) {
                target.deleteRecursively()
            }
        }
        val m = readManifest(context)
        m.plugins.removeAll { it.slug == slug }
        writeManifest(context, m)
    }
}
