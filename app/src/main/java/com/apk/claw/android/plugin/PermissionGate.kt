package com.apk.claw.android.plugin

import android.net.Uri
import com.apk.claw.android.utils.KVUtils

/**
 * 插件权限网关 —— 运行时按 manifest 声明 + 用户授予,门控每一次能力调用。**默认拒绝。**
 *
 * 设计(对接安全审计定位):
 *  - 普通能力(访问声明域名 / 调声明工具):manifest 声明即可,静默放行。
 *  - 敏感能力(`device.*` 自动化 / `pay` 计费):**必须 manifest 声明 + 用户显式授予**(存 KVUtils)。
 *  - 授予以 CSV 存 `PLUGIN_GRANTS_<id>`(与 KVUtils.getDisabledTools 的存法一致)。
 *
 * 注:browser-script 注入的"敏感域 denylist(银行/支付/验证码禁注)"由注入侧落实,
 *     此网关只管 tool/桥 调用的域名 + 工具 + 敏感能力。
 */
object PermissionGate {

    /** 高危/敏感工具：严禁通过普通 allow_tools 静默授予给小程序，必须显式单授 `tool:<name>`。 */
    val RESTRICTED_MINIAPP_TOOLS: Set<String> = setOf(
        "read_sms",
        "send_sms",
        "shell",
        "root_shell",
        "shizuku_shell",
        "import_skill",
        "write_file",
        "delete_file",
        "edit_file",
        "file_write",
        "ssh_exec",
        "tap",
        "swipe",
        "long_press",
        "input_text",
        "system_key",
    )

    private val ALLOWED_HOST_SCHEMES = setOf("http", "https")

    private fun key(id: String) = "PLUGIN_GRANTS_$id"

    fun grantedCaps(id: String): Set<String> =
        KVUtils.getString(key(id), "").split(",").filter { it.isNotBlank() }.toSet()

    fun grant(id: String, cap: String) {
        val s = grantedCaps(id).toMutableSet().apply { add(cap) }
        KVUtils.putString(key(id), s.joinToString(","))
    }

    fun revoke(id: String, cap: String) {
        val s = grantedCaps(id).toMutableSet().apply { remove(cap) }
        KVUtils.putString(key(id), s.joinToString(","))
    }

    /** 该 URL 的 host 是否在插件声明的 allowHosts 内(默认 deny;通配符 "*" 需用户显式授予 "host:*")。 */
    @Suppress("ReturnCount")
    fun allowHost(m: PluginManifest, url: String?): Boolean {
        if (url.isNullOrBlank() || m.allowHosts.isEmpty()) return false
        val parsed = runCatching { Uri.parse(url) }.getOrNull() ?: return false
        val scheme = parsed.scheme?.lowercase()
        val host = parsed.host?.lowercase()?.takeIf { it.isNotBlank() }
        if (scheme !in ALLOWED_HOST_SCHEMES || host == null) return false
        val wildcardGranted = m.allowHosts.any { it == "*" } && "host:*" in grantedCaps(m.id)
        return wildcardGranted || m.allowHosts.any { entry ->
            val allowed = entry.trim().lowercase()
            allowed.isNotEmpty() && allowed != "*" && (host == allowed || host.endsWith(".$allowed"))
        }
    }

    /** 该工具名是否在插件声明的 allowTools 内(禁用通配符 "*" 静默授权;高危工具需用户显式授予)。 */
    fun allowTool(m: PluginManifest, tool: String): Boolean {
        val normalized = tool.trim()
        return when {
            normalized.isEmpty() || normalized == "*" -> false
            normalized in RESTRICTED_MINIAPP_TOOLS ->
                normalized in m.allowTools && "tool:$normalized" in grantedCaps(m.id)
            else -> m.allowTools.any { it.trim() == normalized }
        }
    }

    /** 敏感设备能力:manifest 声明 + 用户已授予,两者皆需。 */
    fun allowDevice(m: PluginManifest, cap: String): Boolean =
        cap in m.allowDevice && cap in grantedCaps(m.id)

    /** 计费:manifest 声明 + 用户已授予 "pay"。 */
    fun allowPay(m: PluginManifest): Boolean =
        m.allowPay && "pay" in grantedCaps(m.id)
}
