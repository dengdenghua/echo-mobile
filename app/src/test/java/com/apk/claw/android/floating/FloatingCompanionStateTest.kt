package com.apk.claw.android.floating

import org.junit.Assert.assertEquals
import org.junit.Test

class FloatingCompanionStateTest {

    @Test
    fun `accessibility disabled takes precedence over pending approvals`() {
        val snap = FloatingCompanionProjector.project(
            a11yRunning = false,
            personaName = "研发工程师",
            engineId = "dsh",
            pendingApprovalCount = 2,
            firstApprovalTitle = "需要确认删除旧备份",
        )
        assertEquals(FloatingRingTone.OFFLINE, snap.ringTone)
        assertEquals("待确认(2) · 需要确认删除旧备份", snap.statusBadge)
    }

    @Test
    fun `pending approvals highlight attention ring when accessibility is active`() {
        val snap = FloatingCompanionProjector.project(
            a11yRunning = true,
            personaName = "研发工程师",
            engineId = "gemini",
            pendingApprovalCount = 1,
            firstApprovalTitle = "桌面端授权部署",
        )
        assertEquals(FloatingRingTone.ATTENTION, snap.ringTone)
        assertEquals("待确认(1) · 桌面端授权部署", snap.statusBadge)
    }

    @Test
    fun `ready state formats role and execution engine labels uniformly`() {
        val withEngine = FloatingCompanionProjector.project(
            a11yRunning = true,
            personaName = "研发工程师",
            engineId = "dsh",
            pendingApprovalCount = 0,
        )
        assertEquals(FloatingRingTone.READY, withEngine.ringTone)
        assertEquals("研发工程师 · DSH", withEngine.statusBadge)

        val geminiOnly = FloatingCompanionProjector.project(
            a11yRunning = true,
            personaName = "",
            engineId = "gemini",
            pendingApprovalCount = 0,
        )
        assertEquals("Gemini", geminiOnly.statusBadge)

        val blankFallback = FloatingCompanionProjector.project(
            a11yRunning = true,
            personaName = "",
            engineId = "",
            pendingApprovalCount = 0,
        )
        assertEquals("Echo 就绪", blankFallback.statusBadge)
    }
}
