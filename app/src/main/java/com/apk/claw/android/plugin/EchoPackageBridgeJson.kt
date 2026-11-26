package com.apk.claw.android.plugin

import com.google.gson.JsonObject

internal fun JsonObject.optString(key: String): String? =
    get(key)
        ?.takeIf { !it.isJsonNull && it.isJsonPrimitive }
        ?.let { el -> runCatching { el.asString }.getOrNull() }

internal fun JsonObject.optStringList(key: String): List<String> =
    get(key)
        ?.takeIf { it.isJsonArray }
        ?.asJsonArray
        ?.mapNotNull { item ->
            item.takeIf { it.isJsonPrimitive }?.asString?.trim()?.takeIf { it.isNotEmpty() }
        }
        .orEmpty()

internal fun JsonObject.optBoolean(key: String): Boolean =
    get(key)
        ?.takeIf { it.isJsonPrimitive }
        ?.let { el -> runCatching { el.asBoolean }.getOrDefault(false) }
        ?: false

internal fun extractBridgeCapabilities(
    root: JsonObject,
    isPackage: Boolean,
    permissions: List<String>,
): BridgeCapabilities {
    val caps = if (isPackage) {
        root.get("capabilities")?.takeIf { it.isJsonObject }?.asJsonObject
    } else {
        null
    }
    val allowHosts = caps?.optStringList("allow_hosts").orEmpty()
    val allowTools = buildSet {
        addAll(caps?.optStringList("allow_tools").orEmpty())
        if ("task.request" in permissions) add("task.request")
    }.toList()
    val allowDevice = buildSet {
        addAll(caps?.optStringList("allow_device").orEmpty())
        if ("app.storage" in permissions) add("storage")
    }.toList()
    return BridgeCapabilities(
        allowHosts = allowHosts,
        allowTools = allowTools,
        allowDevice = allowDevice,
        allowPay = caps?.optBoolean("allow_pay") ?: false,
    )
}
