package com.apk.claw.android.tentacle

import com.google.gson.JsonArray
import com.google.gson.JsonObject

/**
 * Cross-device Continuity & Approval/Progress Relay model (`echo.continuity.v1`)
 * consumed by `DeviceTasksActivity` over the paired Tentacle RPC (`taskWorkspace`).
 */
data class ContinuityItem(
    val itemId: String,
    val kind: String,
    val runId: String,
    val title: String,
    val phase: String = "",
    val summary: String = "",
    val status: String = "",
    val sourceDevice: String = "",
    val targetDevices: List<String> = emptyList(),
    val riskLevel: String = "low",
    val approvalId: String = "",
    val route: String = "",
    val stalledSeconds: Double = 0.0,
)

data class ContinuitySnapshot(
    val schema: String = SCHEMA,
    val pendingApprovals: List<ContinuityItem> = emptyList(),
    val activeTasks: List<ContinuityItem> = emptyList(),
    val stallAlerts: List<ContinuityItem> = emptyList(),
    val handoffs: List<ContinuityItem> = emptyList(),
) {
    val hasActionableItems: Boolean
        get() = pendingApprovals.isNotEmpty() ||
            stallAlerts.isNotEmpty() ||
            handoffs.isNotEmpty() ||
            activeTasks.isNotEmpty()

    companion object {
        const val SCHEMA = "echo.continuity.v1"
        val EMPTY = ContinuitySnapshot()
    }
}

object ContinuityRelay {

    fun parseSnapshot(json: JsonObject?): ContinuitySnapshot {
        if (json == null) return ContinuitySnapshot.EMPTY
        val schema = json.optString("schema").ifBlank { ContinuitySnapshot.SCHEMA }
        return ContinuitySnapshot(
            schema = schema,
            pendingApprovals = json.optObjectList("pending_approvals"),
            activeTasks = json.optObjectList("active_tasks"),
            stallAlerts = json.optObjectList("stall_alerts"),
            handoffs = json.optObjectList("handoffs"),
        )
    }

    fun buildDecisionArgs(
        approvalId: String,
        approved: Boolean,
        reason: String = "",
    ): Map<String, Any?> = buildMap {
        put("approval_id", approvalId.trim())
        put("approved", approved)
        val trimmed = reason.trim()
        if (trimmed.isNotEmpty()) {
            put("reason", trimmed)
        }
    }

    fun buildHandoffArgs(
        runId: String,
        title: String,
        targetDevice: String,
        summary: String = "",
        route: String = "",
    ): Map<String, Any?> = buildMap {
        put("run_id", runId.trim())
        put("title", title.trim())
        put("target_device", targetDevice.trim())
        if (summary.isNotBlank()) put("summary", summary.trim())
        if (route.isNotBlank()) put("route", route.trim())
    }

    private fun parseItem(obj: JsonObject): ContinuityItem = ContinuityItem(
        itemId = obj.optString("item_id"),
        kind = obj.optString("kind"),
        runId = obj.optString("run_id"),
        title = obj.optString("title"),
        phase = obj.optString("phase"),
        summary = obj.optString("summary"),
        status = obj.optString("status"),
        sourceDevice = obj.optString("source_device"),
        targetDevices = obj.optStringList("target_devices"),
        riskLevel = obj.optString("risk_level").ifBlank { "low" },
        approvalId = obj.optString("approval_id"),
        route = obj.optString("route"),
        stalledSeconds = obj.get("stalled_seconds")
            ?.takeIf { it.isJsonPrimitive }
            ?.let { runCatching { it.asDouble }.getOrNull() }
            ?: 0.0,
    )

    private fun JsonObject.optObjectList(key: String): List<ContinuityItem> {
        val arr: JsonArray = get(key)?.takeIf { it.isJsonArray }?.asJsonArray ?: return emptyList()
        return arr.mapNotNull { el ->
            el.takeIf { it.isJsonObject }?.asJsonObject?.let(::parseItem)
        }
    }

    private fun JsonObject.optString(key: String): String =
        get(key)
            ?.takeIf { !it.isJsonNull && it.isJsonPrimitive }
            ?.let { el -> runCatching { el.asString }.getOrElse { "" } }
            .orEmpty()

    private fun JsonObject.optStringList(key: String): List<String> {
        val arr = get(key)?.takeIf { it.isJsonArray }?.asJsonArray ?: return emptyList()
        return arr.mapNotNull { el ->
            el.takeIf { it.isJsonPrimitive }?.let { runCatching { it.asString }.getOrNull() }
        }
    }
}
