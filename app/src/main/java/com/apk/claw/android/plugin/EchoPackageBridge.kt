package com.apk.claw.android.plugin

import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser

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
    private val gson = Gson()

    fun isSafeRelativeEntry(entry: String?): Boolean {
        val raw = entry?.trim() ?: return true
        if (raw.isEmpty()) return true
        if (raw.length > 256) return false
        if (raw.contains('\\') || raw.startsWith('/') || raw.contains("://")) return false
        val firstSegment = raw.substringBefore('/')
        if (firstSegment.contains(':')) return false
        val segments = raw.split('/')
        return segments.none { it.isEmpty() || it == "." || it == ".." }
    }

    fun tryParseCrossPlatformManifest(json: String): PluginManifest? {
        val root = runCatching { JsonParser.parseString(json) }.getOrNull()
            ?.takeIf { it.isJsonObject }
            ?.asJsonObject
            ?: return null
        return when (root.optString("schema")) {
            SCHEMA_APP_V1 -> fromEchoAppObject(root)
            SCHEMA_PACKAGE_V1 -> fromEchoPackageObject(root)
            else -> null
        }
    }

    fun fromEchoAppJson(json: String): PluginManifest? {
        val root = runCatching { JsonParser.parseString(json) }.getOrNull()
            ?.takeIf { it.isJsonObject }
            ?.asJsonObject
            ?: return null
        if (root.optString("schema") != SCHEMA_APP_V1) return null
        return fromEchoAppObject(root)
    }

    fun fromEchoPackageJson(json: String): PluginManifest? {
        val root = runCatching { JsonParser.parseString(json) }.getOrNull()
            ?.takeIf { it.isJsonObject }
            ?.asJsonObject
            ?: return null
        if (root.optString("schema") != SCHEMA_PACKAGE_V1) return null
        return fromEchoPackageObject(root)
    }

    fun toEchoAppJson(manifest: PluginManifest): String? {
        if (manifest.type != "mini-app") return null
        val id = manifest.id.trim()
        val name = manifest.name.trim()
        if (!SLUG_REGEX.matches(id) || name.isEmpty()) return null
        if (!isSafeRelativeEntry(manifest.page)) return null
        val version = manifest.version.trim().ifEmpty { "0.1.0" }
        if (!SEMVER_REGEX.matches(version)) return null

        val mappedPermissions = buildList {
            if ("app.storage" in manifest.permissions || "storage" in manifest.allowDevice) {
                add("app.storage")
            }
            if ("task.request" in manifest.permissions || "task.request" in manifest.allowTools) {
                add("task.request")
            }
        }

        val payload = linkedMapOf<String, Any>(
            "schema" to SCHEMA_APP_V1,
            "id" to id,
            "name" to name,
            "description" to manifest.description,
            "version" to version,
            "entry" to "index.html",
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

    private fun fromEchoAppObject(root: JsonObject): PluginManifest? {
        val id = root.optString("id")?.trim().orEmpty()
        val name = root.optString("name")?.trim().orEmpty()
        val version = root.optString("version")?.trim()?.ifEmpty { "0.1.0" } ?: "0.1.0"
        val entry = root.optString("entry")?.trim()?.ifEmpty { "index.html" } ?: "index.html"
        val description = root.optString("description").orEmpty()

        if (!SLUG_REGEX.matches(id) || name.isEmpty() || name.length > 120) return null
        if (!SEMVER_REGEX.matches(version)) return null
        if (!isSafeRelativeEntry(entry)) return null

        val rawPermissions = root.optStringList("permissions")
        val permissions = rawPermissions.filter { it in APP_PERMISSIONS }.distinct()
        val allowDevice = if ("app.storage" in permissions) listOf("storage") else emptyList()
        val allowTools = if ("task.request" in permissions) listOf("task.request") else emptyList()

        return PluginManifest(
            id = id,
            name = name,
            version = version,
            type = "mini-app",
            permissions = permissions,
            description = description,
            page = entry,
            allowTools = allowTools,
            allowDevice = allowDevice,
            allowPay = false,
        )
    }

    private fun fromEchoPackageObject(root: JsonObject): PluginManifest? {
        val kind = root.optString("kind")?.trim().orEmpty()
        if (kind.isNotEmpty() && kind != "app" && kind != "mini-app") {
            return null
        }
        val id = root.optString("id")?.trim().orEmpty()
        val name = root.optString("name")?.trim().orEmpty()
        val version = root.optString("version")?.trim()?.ifEmpty { "0.1.0" } ?: "0.1.0"
        val entry = root.optString("entry")?.trim()?.ifEmpty { "index.html" } ?: "index.html"
        val description = root.optString("description").orEmpty()

        if (!SLUG_REGEX.matches(id) || name.isEmpty() || name.length > 120) return null
        if (!SEMVER_REGEX.matches(version)) return null
        if (!isSafeRelativeEntry(entry)) return null

        val permissions = root.optStringList("permissions").distinct()
        val caps = root.get("capabilities")?.takeIf { it.isJsonObject }?.asJsonObject
        val allowHosts = caps?.optStringList("allow_hosts").orEmpty()
        val allowTools = buildSet {
            addAll(caps?.optStringList("allow_tools").orEmpty())
            if ("task.request" in permissions) add("task.request")
        }.toList()
        val allowDevice = buildSet {
            addAll(caps?.optStringList("allow_device").orEmpty())
            if ("app.storage" in permissions) add("storage")
        }.toList()
        val allowPay = caps?.get("allow_pay")
            ?.takeIf { it.isJsonPrimitive }
            ?.asBoolean
            ?: false

        return PluginManifest(
            id = id,
            name = name,
            version = version,
            type = "mini-app",
            permissions = permissions,
            description = description,
            page = entry,
            allowHosts = allowHosts,
            allowTools = allowTools,
            allowDevice = allowDevice,
            allowPay = allowPay,
        )
    }

    private fun JsonObject.optString(key: String): String? {
        val el: JsonElement = get(key) ?: return null
        if (el.isJsonNull || !el.isJsonPrimitive) return null
        return runCatching { el.asString }.getOrNull()
    }

    private fun JsonObject.optStringList(key: String): List<String> {
        val el = get(key) ?: return emptyList()
        if (!el.isJsonArray) return emptyList()
        return el.asJsonArray.mapNotNull { item ->
            item.takeIf { it.isJsonPrimitive }?.asString?.trim()?.takeIf { it.isNotEmpty() }
        }
    }
}
