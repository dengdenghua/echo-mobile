package com.apk.claw.android.plugin

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EchoPackageBridgeTest {

    @Test
    fun parsesEchoAppV1IntoMobileMiniAppAndRoundTrips() {
        val echoAppJson = """
            {
              "schema": "echo.app.v1",
              "id": "focus-timer",
              "name": "Focus Timer",
              "description": "Synced focus session tracker",
              "version": "1.2.0",
              "entry": "index.html",
              "permissions": ["app.storage", "task.request"]
            }
        """.trimIndent()

        val manifest = EchoPackageBridge.fromEchoAppJson(echoAppJson)
        assertNotNull(manifest)
        requireNotNull(manifest)
        assertEquals("mini-app", manifest.type)
        assertEquals("focus-timer", manifest.id)
        assertEquals("Focus Timer", manifest.name)
        assertEquals("index.html", manifest.page)
        assertEquals(listOf("task.request"), manifest.allowTools)
        assertEquals(listOf("storage"), manifest.allowDevice)
        assertFalse(manifest.allowPay)

        val autoParsed = PluginManifest.fromJson(echoAppJson)
        assertEquals(manifest, autoParsed)

        val exportedAppJson = EchoPackageBridge.toEchoAppJson(manifest)
        assertNotNull(exportedAppJson)
        val roundTripped = EchoPackageBridge.fromEchoAppJson(exportedAppJson!!)
        assertEquals(manifest, roundTripped)
    }

    @Test
    fun exportsAndParsesEchoPackageV1() {
        val manifest = PluginManifest(
            id = "team-board",
            name = "Team Board",
            version = "0.3.1",
            type = "mini-app",
            description = "Cross-device board",
            page = "index.html",
            permissions = listOf("app.storage"),
            allowTools = listOf("task.request"),
            allowDevice = listOf("storage"),
        )

        val packageJson = EchoPackageBridge.toEchoPackageJson(manifest)
        assertTrue(packageJson.contains("\"schema\":\"echo.package.v1\""))

        val parsedFromPackage = PluginManifest.fromJson(packageJson)
        assertNotNull(parsedFromPackage)
        requireNotNull(parsedFromPackage)
        assertEquals("team-board", parsedFromPackage.id)
        assertEquals("mini-app", parsedFromPackage.type)
        assertTrue("storage" in parsedFromPackage.allowDevice)
        assertTrue("task.request" in parsedFromPackage.allowTools)
    }

    @Test
    fun rejectsTraversalEntriesInvalidSlugsAndNonMiniAppExports() {
        val traversalApp = """
            {
              "schema": "echo.app.v1",
              "id": "safe-slug",
              "name": "Bad Entry",
              "version": "1.0.0",
              "entry": "../evil.html"
            }
        """.trimIndent()
        assertNull(EchoPackageBridge.fromEchoAppJson(traversalApp))

        val badSlugApp = """
            {
              "schema": "echo.app.v1",
              "id": "BadSlug!",
              "name": "Invalid",
              "version": "1.0.0",
              "entry": "index.html"
            }
        """.trimIndent()
        assertNull(EchoPackageBridge.fromEchoAppJson(badSlugApp))

        val dexManifest = PluginManifest(
            id = "dex-tool",
            name = "Native Tool",
            version = "1.0.0",
            type = "dex",
        )
        assertNull(EchoPackageBridge.toEchoAppJson(dexManifest))
    }
}
