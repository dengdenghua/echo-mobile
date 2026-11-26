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
    private const val MAX_STYLE_HINT_LENGTH = 240

    fun parseEngineCatalog(json: JsonObject?): Pair<String, List<SyncedEngine>> {
        val revision = json?.optStr("revision").orEmpty()
        val arr = json?.get("engines")?.takeIf { it.isJsonArray }?.asJsonArray
        val items = arr?.mapNotNull { el ->
            el.takeIf { it.isJsonObject }?.asJsonObject?.toSyncedEngine()
        }.orEmpty()
        return revision to items
    }

    private fun JsonObject.toSyncedEngine(): SyncedEngine? {
        val id = optStr("id")
        return if (id.isBlank()) {
            null
        } else {
            SyncedEngine(
                id = id,
                displayName = optStr("display_name").ifBlank { id },
                available = get("available")?.takeIf { it.isJsonPrimitive }?.asBoolean == true,
                reasonCode = optStr("reason_code"),
                reason = optStr("reason"),
                models = optStrList("models"),
                defaultModel = optStr("default_model"),
                profile = optStr("profile"),
            )
        }
    }

    fun parseRoleCatalog(json: JsonObject?): Pair<String, List<SyncedRole>> {
        val revision = json?.optStr("revision").orEmpty()
        val arr = json?.get("roles")?.takeIf { it.isJsonArray }?.asJsonArray
        val items = arr?.mapNotNull { el ->
            el.takeIf { it.isJsonObject }?.asJsonObject?.toSyncedRole()
        }.orEmpty()
        return revision to items
    }

    private fun JsonObject.toSyncedRole(): SyncedRole? {
        val id = optStr("id").ifBlank { optStr("name") }
        if (id.isBlank()) return null
        val card = get("persona_card")?.takeIf { it.isJsonObject }?.asJsonObject
        val desc = optStr("description")
        val fallbackHint = desc.take(MAX_STYLE_HINT_LENGTH)
        return SyncedRole(
            id = id,
            name = optStr("name").ifBlank { id },
            displayName = optStr("display_name").ifBlank { id },
            description = desc,
            icon = optStr("icon"),
            avatarUrl = optStr("avatar_url"),
            model = optStr("model"),
            defaultEngine = optStr("default_engine").ifBlank { "auto" },
            toolGroups = optStrList("tool_groups"),
            systemPrompt = card?.optStr("system_prompt")?.ifBlank { desc } ?: desc,
            greeting = card?.optStr("greeting").orEmpty(),
            styleHint = card?.optStr("style_hint")?.ifBlank { fallbackHint } ?: fallbackHint,
        )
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

    private fun JsonObject.optStr(key: String): String =
        get(key)
            ?.takeIf { !it.isJsonNull && it.isJsonPrimitive }
            ?.let { el -> runCatching { el.asString }.getOrElse { "" } }
            .orEmpty()

    private fun JsonObject.optStrList(key: String): List<String> {
        val arr: JsonArray = get(key)?.takeIf { it.isJsonArray }?.asJsonArray ?: return emptyList()
        return arr.mapNotNull { el ->
            el.takeIf { it.isJsonPrimitive }
                ?.let { runCatching { it.asString }.getOrNull() }
                ?.takeIf { it.isNotBlank() }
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
