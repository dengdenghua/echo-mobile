package com.apk.claw.android.floating

import java.util.Locale

enum class FloatingRingTone {
    READY,
    ATTENTION,
    OFFLINE,
}

data class FloatingCompanionSnapshot(
    val personaName: String,
    val engineId: String,
    val pendingApprovalCount: Int,
    val ringTone: FloatingRingTone,
    val statusBadge: String,
)

object FloatingCompanionProjector {

    private const val MAX_ENGINE_LABEL_LENGTH = 20
    private const val MAX_ROLE_LABEL_LENGTH = 32
    private const val MAX_APPROVAL_DETAIL_LENGTH = 48

    fun formatEngineLabel(engineId: String): String {
        val key = engineId.trim().lowercase(Locale.ROOT)
        return when (key) {
            "dsh" -> "DSH"
            "codex" -> "Codex"
            "claude_code" -> "Claude"
            "opencode" -> "OpenCode"
            "codebuddy" -> "CodeBuddy"
            "gemini" -> "Gemini"
            "echo", "echo_native" -> "Echo"
            "auto" -> "Auto"
            else -> engineId.trim().take(MAX_ENGINE_LABEL_LENGTH)
        }
    }

    fun project(
        a11yRunning: Boolean,
        personaName: String,
        engineId: String,
        pendingApprovalCount: Int,
        firstApprovalTitle: String = "",
    ): FloatingCompanionSnapshot {
        val roleLabel = personaName.trim().take(MAX_ROLE_LABEL_LENGTH)
        val normalizedEngine = engineId.trim()
        val engineLabel = formatEngineLabel(normalizedEngine)
        val count = pendingApprovalCount.coerceAtLeast(0)
        val roleEngine = listOf(roleLabel, engineLabel).filter { it.isNotBlank() }.joinToString(" · ")

        val ringTone = when {
            !a11yRunning -> FloatingRingTone.OFFLINE
            count > 0 -> FloatingRingTone.ATTENTION
            else -> FloatingRingTone.READY
        }

        val statusBadge = when {
            count > 0 -> {
                val head = "待确认($count)"
                val detail = firstApprovalTitle.trim().take(MAX_APPROVAL_DETAIL_LENGTH)
                if (detail.isNotBlank()) "$head · $detail" else head
            }
            !a11yRunning -> if (roleEngine.isNotBlank()) "未开启无障碍 · $roleEngine" else "未开启无障碍"
            else -> roleEngine.ifBlank { "Echo 就绪" }
        }

        return FloatingCompanionSnapshot(
            personaName = roleLabel,
            engineId = normalizedEngine,
            pendingApprovalCount = count,
            ringTone = ringTone,
            statusBadge = statusBadge,
        )
    }
}
