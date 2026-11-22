package com.apk.claw.android.tentacle

import com.apk.claw.android.utils.KVUtils
import com.google.gson.JsonArray
import com.google.gson.JsonObject

/**
 * Cross-platform Execution Engine & Role Sync Catalog
 * (``echo.ecosystem_catalog.v1``, ``echo.role_catalog.v1``, ``echo.sync_bootstrap.v1``).
 */
data class SyncedEngine(
    val id: String,
    val displayName: String,
    val available: Boolean,
    val reasonCode: String = "",
    val reason: String = "",
    val models: List<String> = emptyList(),
    val defaultModel: String = "",
    val profile: String = "",
)

data class SyncedRole(
    val id: String,
    val name: String,
    val displayName: String,
    val description: String = "",
    val icon: String = "",
    val avatarUrl: String = "",
    val model: String = "",
    val defaultEngine: String = "auto",
    val toolGroups: List<String> = emptyList(),
    val systemPrompt: String = "",
    val greeting: String = "",
    val styleHint: String = "",
)

data class EcosystemSyncSnapshot(
    val hostId: String = "",
    val engineRevision: String = "",
    val roleRevision: String = "",
    val engines: List<SyncedEngine> = emptyList(),
    val roles: List<SyncedRole> = emptyList(),
)

object EcosystemSyncCatalog {
    const val SCHEMA_ECOSYSTEM_CATALOG = "echo.ecosystem_catalog.v1"
    const val SCHEMA_ROLE_CATALOG = "echo.role_catalog.v1"
    const val SCHEMA_SYNC_BOOTSTRAP = "echo.sync_bootstrap.v1"

    fun parseEngineCatalog(json: JsonObject?): Pair<String, List<SyncedEngine>> {
        if (json == null) return "" to emptyList()
        val revision = json.optStr("revision")
        val arr = json.get("engines")?.takeIf { it.isJsonArray }?.asJsonArray ?: return revision to emptyList()
        val items = arr.mapNotNull { el ->
            el.takeIf { it.isJsonObject }?.asJsonObject?.let { obj ->
                val id = obj.optStr("id")
                if (id.isBlank()) return@let null
                SyncedEngine(
                    id = id,
                    displayName = obj.optStr("display_name").ifBlank { id },
                    available = obj.get("available")?.takeIf { it.isJsonPrimitive }?.asBoolean == true,
                    reasonCode = obj.optStr("reason_code"),
                    reason = obj.optStr("reason"),
                    models = obj.optStrList("models"),
                    defaultModel = obj.optStr("default_model"),
                    profile = obj.optStr("profile"),
                )
            }
        }
        return revision to items
    }

    fun parseRoleCatalog(json: JsonObject?): Pair<String, List<SyncedRole>> {
        if (json == null) return "" to emptyList()
        val revision = json.optStr("revision")
        val arr = json.get("roles")?.takeIf { it.isJsonArray }?.asJsonArray ?: return revision to emptyList()
        val items = arr.mapNotNull { el ->
            el.takeIf { it.isJsonObject }?.asJsonObject?.let { obj ->
                val id = obj.optStr("id").ifBlank { obj.optStr("name") }
                if (id.isBlank()) return@let null
                val card = obj.get("persona_card")?.takeIf { it.isJsonObject }?.asJsonObject
                val desc = obj.optStr("description")
                SyncedRole(
                    id = id,
                    name = obj.optStr("name").ifBlank { id },
                    displayName = obj.optStr("display_name").ifBlank { id },
                    description = desc,
                    icon = obj.optStr("icon"),
                    avatarUrl = obj.optStr("avatar_url"),
                    model = obj.optStr("model"),
                    defaultEngine = obj.optStr("default_engine").ifBlank { "auto" },
                    toolGroups = obj.optStrList("tool_groups"),
                    systemPrompt = card?.optStr("system_prompt")?.ifBlank { desc } ?: desc,
                    greeting = card?.optStr("greeting").orEmpty(),
                    styleHint = card?.optStr("style_hint")?.ifBlank { desc.take(240) } ?: desc.take(240),
                )
            }
        }
        return revision to items
    }

    fun parseBootstrap(json: JsonObject?, hostId: String = ""): EcosystemSyncSnapshot {
        if (json == null) return EcosystemSyncSnapshot(hostId = hostId)
        val enginesObj = json.get("engines")?.takeIf { it.isJsonObject }?.asJsonObject
        val rolesObj = json.get("roles")?.takeIf { it.isJsonObject }?.asJsonObject
        val (engRev, engines) = parseEngineCatalog(enginesObj)
        val (roleRev, roles) = parseRoleCatalog(rolesObj)
        return EcosystemSyncSnapshot(
            hostId = hostId,
            engineRevision = engRev,
            roleRevision = roleRev,
            engines = engines,
            roles = roles,
        )
    }

    private fun JsonObject.optStr(key: String): String {
        val el = get(key) ?: return ""
        if (el.isJsonNull || !el.isJsonPrimitive) return ""
        return runCatching { el.asString }.getOrElse { "" }
    }

    private fun JsonObject.optStrList(key: String): List<String> {
        val arr: JsonArray = get(key)?.takeIf { it.isJsonArray }?.asJsonArray ?: return emptyList()
        return arr.mapNotNull { el ->
            el.takeIf { it.isJsonPrimitive }?.let { runCatching { it.asString }.getOrNull() }?.takeIf { it.isNotBlank() }
        }
    }
}

object EcosystemSyncStore {
    private const val KEY_SELECTED_ENGINE_PREFIX = "ecosystem_selected_engine_v1_"
    private const val KEY_ENGINES_REV_PREFIX = "ecosystem_engines_rev_v1_"
    private const val KEY_ROLES_REV_PREFIX = "ecosystem_roles_rev_v1_"
    private const val KEY_ENGINES_JSON_PREFIX = "ecosystem_engines_json_v1_"

    fun saveSnapshot(hostId: String, rawBootstrapJson: String, snapshot: EcosystemSyncSnapshot) {
        KVUtils.putString(KEY_ENGINES_REV_PREFIX + hostId, snapshot.engineRevision)
        KVUtils.putString(KEY_ROLES_REV_PREFIX + hostId, snapshot.roleRevision)
        if (rawBootstrapJson.isNotBlank()) {
            KVUtils.putString(KEY_ENGINES_JSON_PREFIX + hostId, rawBootstrapJson)
        }
    }

    fun engineRevision(hostId: String): String =
        KVUtils.getString(KEY_ENGINES_REV_PREFIX + hostId, "").orEmpty()

    fun roleRevision(hostId: String): String =
        KVUtils.getString(KEY_ROLES_REV_PREFIX + hostId, "").orEmpty()

    fun selectedEngine(hostId: String): String =
        KVUtils.getString(KEY_SELECTED_ENGINE_PREFIX + hostId, "").orEmpty()

    fun setSelectedEngine(hostId: String, engineId: String) {
        KVUtils.putString(KEY_SELECTED_ENGINE_PREFIX + hostId, engineId.trim())
    }
}
