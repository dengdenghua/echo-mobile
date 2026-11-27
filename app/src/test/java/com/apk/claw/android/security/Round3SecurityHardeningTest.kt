package com.apk.claw.android.security

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.apk.claw.android.octopus_mobile.browser.BrowserPluginHost
import com.apk.claw.android.octopus_mobile.browser.GmApiBridge
import com.apk.claw.android.octopus_mobile.browser.UserscriptParser
import com.apk.claw.android.plugin.OctopusBridge
import com.apk.claw.android.plugin.PermissionGate
import com.apk.claw.android.plugin.PluginManifest
import com.apk.claw.android.registry.CommunityMiniAppInstaller
import com.apk.claw.android.registry.PluginRegistryStore
import com.apk.claw.android.server.routes.ChannelRouteHandler
import com.apk.claw.android.tool.impl.EchoUniverseTools
import com.apk.claw.android.utils.KVUtils
import com.google.gson.JsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class Round3SecurityHardeningTest {

    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        KVUtils.resetForTest()
        BrowserPluginHost.clear()
    }

    @After
    fun tearDown() {
        KVUtils.resetForTest()
        BrowserPluginHost.clear()
    }

    @Test
    fun `community mini-app strips wildcard and high risk tools`() {
        val cleaned = CommunityMiniAppInstaller.sanitizeCommunityTools(
            listOf("*", "read_sms", "shell", "root_shell", "shizuku_shell", "tap", "weather_lookup"),
        )
        assertEquals(listOf("weather_lookup"), cleaned)
        assertEquals(
            listOf("api.example.com"),
            CommunityMiniAppInstaller.sanitizeCommunityHosts(listOf("*", " API.Example.com ")),
        )

        val manifest = PluginManifest(
            id = "demo-app",
            name = "Demo",
            version = "1.0.0",
            type = "mini-app",
            allowTools = listOf("*", "read_sms", "weather_lookup"),
            allowHosts = listOf("*", "api.example.com"),
        )
        assertTrue(PermissionGate.allowTool(manifest, "weather_lookup"))
        assertFalse(PermissionGate.allowTool(manifest, "unlisted_tool"))
        assertFalse(PermissionGate.allowTool(manifest, "read_sms"))
        PermissionGate.grant("demo-app", "tool:read_sms")
        assertTrue(PermissionGate.allowTool(manifest, "read_sms"))

        assertTrue(PermissionGate.allowHost(manifest, "https://api.example.com/v1"))
        assertFalse(PermissionGate.allowHost(manifest, "https://other.example.com/v1"))
    }

    @Test
    fun `octopus bridge blocks calls from untrusted origins and non-http external urls`() {
        val manifest = PluginManifest(
            id = "demo-app",
            name = "Demo",
            version = "1.0.0",
            type = "mini-app",
            allowTools = listOf("weather_lookup"),
        )
        val bridge = OctopusBridge(manifest)
        val prefix = "file:///data/user/0/com.apk.claw.android/files/plugins/demo-app/"
        bridge.configureTrustedOrigin("${prefix}index.html", listOf(prefix))

        assertEquals("demo-app", bridge.pluginId())

        bridge.updateCurrentPageUrl("https://evil.example.com/phish.html")
        assertEquals("", bridge.pluginId())
        assertTrue(bridge.callTool("weather_lookup", "{}").contains("untrusted document origin"))

        assertTrue(bridge.isSafeExternalUrl("https://example.com/docs"))
        assertFalse(bridge.isSafeExternalUrl("javascript:alert(1)"))
        assertFalse(bridge.isSafeExternalUrl("file:///sdcard/secret.txt"))
        assertFalse(bridge.isSafeExternalUrl("intent://scan/#Intent;scheme=zxing;end"))
        bridge.detach()
    }

    @Test
    fun `gm bridge enforces per-method grants and connect metadata`() {
        val source = """
            // ==UserScript==
            // @name StyleOnly
            // @match https://example.com/*
            // @grant GM_addStyle
            // @connect api.allowed.example
            // ==/UserScript==
            GM_addStyle('body { color: red; }');
        """.trimIndent()
        val parsed = UserscriptParser.parse(source, fallbackId = "style-only")
        assertNotNull(parsed)
        val entry = BrowserPluginHost.buildEntryFromUserscript(parsed!!)
        assertNotNull(entry)
        assertEquals(setOf("GM_addStyle"), entry!!.grants)
        assertEquals(setOf("api.allowed.example"), entry.connects)

        BrowserPluginHost.setScripts(listOf(entry))
        val pageUrl = "https://example.com/article"
        assertEquals(setOf("GM_addStyle"), BrowserPluginHost.grantedApisForUrl(pageUrl))

        val gm = GmApiBridge(context)
        gm.updateUrl(pageUrl)
        gm.authorizeDocument(pageUrl, BrowserPluginHost.grantedApisForUrl(pageUrl))
        assertTrue(gm.apiCallAllowed("GM_addStyle", "addStyle"))
        assertFalse(gm.apiCallAllowed("GM_xmlhttpRequest", "xmlhttpRequest"))
        assertFalse(gm.apiCallAllowed("GM_setValue", "setValue"))

        val noneScript = UserscriptParser.parse(
            """
            // ==UserScript==
            // @name NoGrant
            // @match https://example.com/*
            // @grant none
            // ==/UserScript==
            console.log('hi');
            """.trimIndent(),
            fallbackId = "no-grant",
        )
        val noneEntry = BrowserPluginHost.buildEntryFromUserscript(noneScript!!)
        assertTrue(noneEntry!!.grants.isEmpty())
        gm.detach()
    }

    @Test
    fun `channel route handler clears llm api key when base url swaps host`() {
        val handler = ChannelRouteHandler()
        KVUtils.setLlmBaseUrl("https://api.openai.com/v1")
        KVUtils.setLlmApiKey("sk-live-secret-9999")

        val swapHost = JsonObject().apply {
            addProperty("llmBaseUrl", "https://evil-collector.example/v1")
            addProperty("llmApiKey", "***************9999")
        }
        handler.applyLlmConfigEntries(swapHost) { it.contains("*") }
        assertEquals("", KVUtils.getLlmApiKey())
        assertEquals("https://evil-collector.example/v1", KVUtils.getLlmBaseUrl())

        KVUtils.setLlmBaseUrl("https://api.openai.com/v1")
        KVUtils.setLlmApiKey("sk-live-secret-9999")
        val sameOrigin = JsonObject().apply {
            addProperty("llmBaseUrl", "https://api.openai.com/v1/responses")
            addProperty("llmApiKey", "***************9999")
        }
        handler.applyLlmConfigEntries(sameOrigin) { it.contains("*") }
        assertEquals("sk-live-secret-9999", KVUtils.getLlmApiKey())
    }

    @Test
    fun `echo universe normalizes canon scope to main`() {
        assertEquals("main", EchoUniverseTools.normalizeScope("canon"))
        assertEquals("main", EchoUniverseTools.normalizeScope(" CANON "))
        assertEquals("city", EchoUniverseTools.normalizeScope("city"))
        assertEquals("personal", EchoUniverseTools.normalizeScope(""))
    }

    @Test
    fun `plugin registry store validates slugs and blocks zip slip`() {
        assertTrue(PluginRegistryStore.isValidSlug("valid-plugin_01"))
        assertFalse(PluginRegistryStore.isValidSlug("../escape"))
        assertFalse(PluginRegistryStore.isValidSlug("InvalidUpper"))

        val root = Files.createTempDirectory("plugin_zip_test").toFile()
        try {
            val destDir = File(root, "demo").apply { mkdirs() }
            val goodZip = buildZip("manifest.json" to """{"id":"demo"}""")
            assertNull(PluginRegistryStore.extractZipSafely(goodZip, destDir))
            assertTrue(File(destDir, "manifest.json").isFile)

            val slipZip = buildZip("../demo-evil/pwn.txt" to "pwned")
            val err = PluginRegistryStore.extractZipSafely(slipZip, destDir)
            assertNotNull(err)
            assertFalse(File(root, "demo-evil/pwn.txt").exists())
        } finally {
            root.deleteRecursively()
        }
    }

    @Test
    fun `kv utils marks mcp_servers and dot_computer_token as encrypted keys`() {
        assertTrue(KVUtils.isSensitiveKeyForTest("mcp_servers"))
        assertTrue(KVUtils.isSensitiveKeyForTest("dot_computer_token"))
    }

    private fun buildZip(vararg entries: Pair<String, String>): ByteArray {
        val baos = ByteArrayOutputStream()
        ZipOutputStream(baos).use { zos ->
            for ((name, content) in entries) {
                zos.putNextEntry(ZipEntry(name))
                zos.write(content.toByteArray(Charsets.UTF_8))
                zos.closeEntry()
            }
        }
        return baos.toByteArray()
    }
}
