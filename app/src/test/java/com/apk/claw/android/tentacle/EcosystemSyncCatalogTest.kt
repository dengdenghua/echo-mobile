package com.apk.claw.android.tentacle

import com.apk.claw.android.octopus_mobile.persona.Persona
import com.apk.claw.android.octopus_mobile.persona.PersonaStore
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class EcosystemSyncCatalogTest {

    @Test
    fun `parses sync bootstrap with all engines and roles`() {
        val raw = """
            {
              "schema": "echo.sync_bootstrap.v1",
              "engines": {
                "schema": "echo.ecosystem_catalog.v1",
                "revision": "abc123def456",
                "engines": [
                  {
                    "id": "codex",
                    "display_name": "Codex",
                    "available": true,
                    "models": []
                  },
                  {
                    "id": "dsh",
                    "display_name": "DeepSeek DSH",
                    "available": true,
                    "models": ["deepseek-chat", "deepseek-reasoner"],
                    "default_model": "deepseek-chat",
                    "profile": "strict"
                  },
                  {
                    "id": "gemini",
                    "display_name": "Google Gemini",
                    "available": false,
                    "reason_code": "not_installed",
                    "reason": "Install Gemini CLI"
                  }
                ]
              },
              "roles": {
                "schema": "echo.role_catalog.v1",
                "revision": "v3:feedbeef01",
                "count": 1,
                "roles": [
                  {
                    "id": "coder",
                    "name": "coder",
                    "display_name": "研发工程师",
                    "description": "结构清晰、先读后改",
                    "default_engine": "dsh",
                    "tool_groups": ["fs", "git"],
                    "persona_card": {
                      "system_prompt": "你是研发工程师",
                      "greeting": "你好，今天要改哪个模块？",
                      "style_hint": "简洁直接"
                    }
                  }
                ]
              }
            }
        """.trimIndent()

        val snapshot = EcosystemSyncCatalog.parseBootstrap(JsonParser.parseString(raw).asJsonObject, hostId = "desktop-1")
        assertEquals("desktop-1", snapshot.hostId)
        assertEquals("abc123def456", snapshot.engineRevision)
        assertEquals("v3:feedbeef01", snapshot.roleRevision)
        assertEquals(3, snapshot.engines.size)
        assertEquals("dsh", snapshot.engines[1].id)
        assertEquals(listOf("deepseek-chat", "deepseek-reasoner"), snapshot.engines[1].models)
        assertEquals("strict", snapshot.engines[1].profile)
        assertFalse(snapshot.engines[2].available)
        assertEquals(1, snapshot.roles.size)
        assertEquals("coder", snapshot.roles[0].id)
        assertEquals("dsh", snapshot.roles[0].defaultEngine)
        assertEquals("你是研发工程师", snapshot.roles[0].systemPrompt)
    }

    @Test
    fun `mergeHostRoles preserves local cards and replaces stale host roles`() {
        val localCard = Persona(
            id = "local-1",
            name = "My Local Card",
            avatar = "M",
            systemPrompt = "Local prompt",
            greeting = "",
            styleHint = "",
            isBuiltin = false,
            createdAt = 100L,
        )
        val staleHostCard = Persona(
            id = "host:hub:old-agent",
            name = "Old Agent",
            avatar = "",
            systemPrompt = "Old",
            greeting = "",
            styleHint = "",
            isBuiltin = false,
            createdAt = 120L,
            source = "host:hub",
            remoteAgentId = "old-agent",
            defaultEngine = "codex",
        )
        val updated = PersonaStore.mergeHostRoles(
            existing = listOf(localCard, staleHostCard),
            hostId = "hub",
            roles = listOf(
                SyncedRole(
                    id = "coder",
                    name = "coder",
                    displayName = "Coder",
                    description = "Engineer",
                    defaultEngine = "dsh",
                    systemPrompt = "You are Coder",
                    styleHint = "Concise",
                )
            ),
            nowMs = 500L,
        )

        assertEquals(2, updated.size)
        assertTrue(updated.any { it.id == "local-1" && !it.isHostSynced })
        val synced = updated.first { it.id == "host:hub:coder" }
        assertTrue(synced.isHostSynced)
        assertEquals("coder", synced.remoteAgentId)
        assertEquals("dsh", synced.defaultEngine)
        assertEquals("You are Coder", synced.systemPrompt)

        val roundTrip = Persona.fromJson(synced.toJson())
        assertEquals("host:hub", roundTrip.source)
        assertEquals("coder", roundTrip.remoteAgentId)
        assertEquals("dsh", roundTrip.defaultEngine)
    }
}
