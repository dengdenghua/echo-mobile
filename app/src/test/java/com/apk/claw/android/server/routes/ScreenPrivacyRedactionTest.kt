package com.apk.claw.android.server.routes

import android.content.Context
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ApplicationProvider
import com.apk.claw.android.TestClawApplication
import com.apk.claw.android.service.ClawAccessibilityService
import com.apk.claw.android.utils.SecretRedactor
import com.google.gson.Gson
import fi.iki.elonen.NanoHTTPD
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.mockito.Mockito.mock
import org.mockito.Mockito.`when`
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(application = TestClawApplication::class, sdk = [34])
class ScreenPrivacyRedactionTest {

    @Test
    fun `ClawAccessibilityService redacts password node text in compact and full trees`() {
        val node = mock(AccessibilityNodeInfo::class.java)
        `when`(node.isVisibleToUser).thenReturn(true)
        `when`(node.isPassword).thenReturn(true)
        `when`(node.isEditable).thenReturn(true)
        `when`(node.text).thenReturn("SuperSecretPass123!")
        `when`(node.className).thenReturn("android.widget.EditText")
        `when`(node.childCount).thenReturn(0)

        val svc = ClawAccessibilityService()
        val compact = svc.formatNodeTree(node, full = false)
        val full = svc.formatNodeTree(node, full = true)

        assertFalse("Compact tree must not expose password", compact.contains("SuperSecretPass123!"))
        assertTrue(compact.contains("[REDACTED_PASSWORD]"))
        assertFalse("Full tree must not expose password", full.contains("SuperSecretPass123!"))
        assertTrue(full.contains("[REDACTED_PASSWORD]"))
    }

    @Test
    fun `SecretRedactor strips inline API tokens from screen tree`() {
        val raw = """[TextView] text="token=sk-abc1234567890abcdefghijklmnop" [clickable]"""
        val redacted = SecretRedactor.redact(raw) ?: ""
        assertFalse(redacted.contains("sk-abc1234567890abcdefghijklmnop"))
    }

    @Test
    fun `RouteContext and ScreenHandler instantiate cleanly`() {
        val context: Context = ApplicationProvider.getApplicationContext()
        val ctx = RouteContext(context, Gson())
        val handler = ScreenHandler()
        assertTrue(handler.canHandle("/api/screen/tree", NanoHTTPD.Method.GET))
        val corsHeaders = ctx.corsResponse(NanoHTTPD.newFixedLengthResponse("ok"))
            .getHeader("access-control-allow-methods")
        assertTrue(corsHeaders != null)
    }
}
