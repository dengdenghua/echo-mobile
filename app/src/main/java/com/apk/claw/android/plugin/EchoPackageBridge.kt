package com.apk.claw.android.plugin

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser

internal data class BridgeCapabilities(
    val allowHosts: List<String>,
    val allowTools: List<String>,
    val allowDevice: List<String>,
    val allowPay: Boolean,
)

/**
 * Bidirectional adapter between Desktop/Web `echo.app.v1`, canonical `echo.package.v1`,
 * and Android `PluginManifest` (`type = "mini-app"`).
 */
object EchoPackageBridge {

    const val SCHEMA_APP_V1 = "echo.app.v1"
    const val SCHEMA_PACKAGE_V1 = "echo.package.v1"

    private val APP_PERMISSIONS = setOf("app.storage", "task.request")
    private val SLUG_REGEX = Regex("^[a-z][a-z0-9_-]{0,63}$")
    private val SEMVER_REGEX = Regex("^\\d+\\.\\d+\\.\\d+$")
    private const val MAX_ENTRY_LENGTH = 256
    private const val MAX_DISPLAY_NAME_LENGTH = 120
    private const val MAX_DESCRIPTION_LENGTH = 1000
    private val gson = Gson()

    fun isSafeRelativeEntry(entry: String?): Boolean {
        val raw = entry?.trim()
        val firstSegment = raw?.substringBefore('/') ?: ""
        return when {
            raw.isNullOrEmpty() -> true
            raw.length > MAX_ENTRY_LENGTH -> false
            raw.contains('\\') || raw.startsWith('/') || raw.contains("://") -> false
            firstSegment.contains(':') -> false
            else -> raw.split('/').none { it.isEmpty() || it == "." || it == ".." }
        }
    }

    fun tryParseCrossPlatformManifest(json: String): PluginManifest? = decodeJson(json, expectedSchema = null)

    fun fromEchoAppJson(json: String): PluginManifest? = decodeJson(json, expectedSchema = SCHEMA_APP_V1)

    fun fromEchoPackageJson(json: String): PluginManifest? = decodeJson(json, expectedSchema = SCHEMA_PACKAGE_V1)

    private fun decodeJson(json: String, expectedSchema: String?): PluginManifest? {
        val root = runCatching { JsonParser.parseString(json) }.getOrNull()
            ?.takeIf { it.isJsonObject }
            ?.asJsonObject
        val schema = root?.optString("schema")
        val matches = schema != null && (
            (expectedSchema == null && (schema == SCHEMA_APP_V1 || schema == SCHEMA_PACKAGE_V1)) ||
                schema == expectedSchema
            )
        return root?.takeIf { matches }?.let {
            decodeManifestObject(it, isPackage = schema == SCHEMA_PACKAGE_V1)
        }
    }

    fun toEchoAppJson(manifest: PluginManifest): String? {
        val id = manifest.id.trim()
        val name = manifest.name.trim()
        val version = manifest.version.trim().ifEmpty { "0.1.0" }
        val valid = manifest.type == "mini-app" &&
            SLUG_REGEX.matches(id) &&
            name.isNotEmpty() &&
            isSafeRelativeEntry(manifest.page) &&
            SEMVER_REGEX.matches(version)
        if (!valid) return null

        val mappedPermissions = buildList {
            if ("app.storage" in manifest.permissions || "storage" in manifest.allowDevice) {
                add("app.storage")
            }
            if ("task.request" in manifest.permissions || "task.request" in manifest.allowTools) {
                add("task.request")
            }
        }

        val entry = manifest.page.trim().ifEmpty { "index.html" }
        val payload = linkedMapOf<String, Any>(
            "schema" to SCHEMA_APP_V1,
            "id" to id,
            "name" to name,
            "description" to manifest.description,
            "version" to version,
            "entry" to entry,
            "permissions" to mappedPermissions,
        )
        return gson.toJson(payload)
    }

    fun toEchoPackageJson(manifest: PluginManifest): String {
        val kind = if (manifest.type == "mini-app") "mini-app" else "plugin"
        val platforms = if (manifest.type == "mini-app") {
            listOf("mobile", "desktop", "web")
        } else {
            listOf("mobile")
        }
        val entry = manifest.page.trim().takeIf { it.isNotEmpty() && isSafeRelativeEntry(it) }
            ?: "index.html"
        val version = manifest.version.trim().ifEmpty { "0.1.0" }
        val payload = linkedMapOf<String, Any>(
            "schema" to SCHEMA_PACKAGE_V1,
            "source_schema" to "echo.mobile.plugin.${manifest.type}.v1",
            "id" to manifest.id.trim(),
            "name" to manifest.name.trim(),
            "version" to version,
            "description" to manifest.description,
            "kind" to kind,
            "platforms" to platforms,
            "entry" to entry,
            "permissions" to manifest.permissions,
            "capabilities" to mapOf(
                "allow_hosts" to manifest.allowHosts,
                "allow_tools" to manifest.allowTools,
                "allow_device" to manifest.allowDevice,
                "allow_pay" to manifest.allowPay,
            ),
        )
        return gson.toJson(payload)
    }

    private fun decodeManifestObject(root: JsonObject, isPackage: Boolean): PluginManifest? {
        val id = root.optString("id")?.trim().orEmpty()
        val name = root.optString("name")?.trim().orEmpty()
        val version = root.optString("version")?.trim().orEmpty().ifEmpty { "0.1.0" }
        val entry = root.optString("entry")?.trim().orEmpty().ifEmpty { "index.html" }
        val description = root.optString("description").orEmpty()
        val kind = root.optString("kind")?.trim().orEmpty()
        val validKind = !isPackage || kind.isEmpty() || kind == "app" || kind == "mini-app"
        val validMeta = validKind &&
            SLUG_REGEX.matches(id) &&
            name.length in 1..MAX_DISPLAY_NAME_LENGTH &&
            description.length <= MAX_DESCRIPTION_LENGTH &&
            SEMVER_REGEX.matches(version) &&
            isSafeRelativeEntry(entry)
        if (!validMeta) return null

        val rawPermissions = root.optStringList("permissions").distinct()
        val permissions = if (isPackage) rawPermissions else rawPermissions.filter { it in APP_PERMISSIONS }
        val caps = extractBridgeCapabilities(root, isPackage, permissions)

        return PluginManifest(
            id = id,
            name = name,
            version = version,
            type = "mini-app",
            permissions = permissions,
            description = description,
            page = entry,
            allowHosts = caps.allowHosts,
            allowTools = caps.allowTools,
            allowDevice = caps.allowDevice,
            allowPay = caps.allowPay,
        )
    }
}
