package com.apk.claw.android.ui.compose.component

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class EchoGlassIconResolverTest {

    @Test
    fun resolvesAllWorkbenchBuiltinsMatchingCrossPlatformSpec() {
        assertEquals("database" to EchoGlassTone.LAGOON, resolvePair(id = "local-database", kind = EchoEntityKind.APP))
        assertEquals("mail" to EchoGlassTone.OCEAN, resolvePair(id = "mail", kind = EchoEntityKind.APP))
        assertEquals("kanban" to EchoGlassTone.VIOLET, resolvePair(id = "projects", kind = EchoEntityKind.APP))
        assertEquals("chart" to EchoGlassTone.LAGOON, resolvePair(id = "paper-trading", kind = EchoEntityKind.APP))
        assertEquals("pen" to EchoGlassTone.CORAL, resolvePair(id = "design", kind = EchoEntityKind.APP))
        assertEquals("quill" to EchoGlassTone.AMBER, resolvePair(id = "narrative", kind = EchoEntityKind.APP))
        assertEquals("helix" to EchoGlassTone.BRAND, resolvePair(id = "evolution", kind = EchoEntityKind.APP))
        assertEquals("bolt" to EchoGlassTone.AMBER, resolvePair(id = "intelligence", kind = EchoEntityKind.APP))
        assertEquals("people" to EchoGlassTone.OCEAN, resolvePair(id = "community", kind = EchoEntityKind.APP))
    }

    @Test
    fun resolvesAllFourteenSemanticCategoriesAcrossEnglishAndChinese() {
        val cases = listOf(
            resolvePair(name = "企业邮箱助手") to ("mail" to EchoGlassTone.OCEAN),
            resolvePair(name = "Contract Security Audit") to ("shield" to EchoGlassTone.AMBER),
            resolvePair(name = "短剧剪辑配音") to ("play" to EchoGlassTone.CORAL),
            resolvePair(name = "Seedream 海报生成") to ("picture" to EchoGlassTone.AMBER),
            resolvePair(name = "SQLite 数据库备份") to ("database" to EchoGlassTone.LAGOON),
            resolvePair(name = "Westock 股票财务分析") to ("chart" to EchoGlassTone.LAGOON),
            resolvePair(name = "Playwright 网页爬虫") to ("globe" to EchoGlassTone.LAGOON),
            resolvePair(name = "Academic Paper Writer") to ("book" to EchoGlassTone.LAGOON),
            resolvePair(name = "Figma 视觉设计") to ("pen" to EchoGlassTone.CORAL),
            resolvePair(name = "Sprint Kanban Planner") to ("kanban" to EchoGlassTone.VIOLET),
            resolvePair(name = "n8n 自动化工作流") to ("bolt" to EchoGlassTone.AMBER),
            resolvePair(name = "Docker DevOps Terminal") to ("terminal" to EchoGlassTone.GRAPHITE),
            resolvePair(name = "Feishu Team Messaging") to ("people" to EchoGlassTone.OCEAN),
            resolvePair(name = "Multi-Agent Swarm") to ("echo-brand" to EchoGlassTone.BRAND),
        )
        cases.forEach { (actual, expected) ->
            assertEquals(expected, actual)
        }
    }

    @Test
    fun resolvesDistinctKindDefaultsAndValidTonePalettes() {
        assertEquals("puzzle" to EchoGlassTone.VIOLET, resolvePair(name = "xyz", kind = EchoEntityKind.PLUGIN))
        assertEquals("bolt" to EchoGlassTone.BRAND, resolvePair(name = "xyz", kind = EchoEntityKind.SKILL))
        assertEquals("grid" to EchoGlassTone.OCEAN, resolvePair(name = "xyz", kind = EchoEntityKind.APP))
        assertEquals("terminal" to EchoGlassTone.GRAPHITE, resolvePair(name = "xyz", kind = EchoEntityKind.ENGINE))
        assertEquals("echo-brand" to EchoGlassTone.BRAND, resolvePair(name = "xyz", kind = EchoEntityKind.AGENT))

        EchoGlassTone.entries.forEach { tone ->
            assertNotEquals(tone.top, tone.bottom)
            assertTrue(tone.shadow.alpha == 1f)
        }
    }

    private fun resolvePair(
        id: String? = null,
        name: String? = null,
        category: String? = null,
        tags: List<String> = emptyList(),
        kind: EchoEntityKind = EchoEntityKind.PLUGIN,
        iconKey: String? = null,
    ): Pair<String, EchoGlassTone> {
        val spec = EchoEntityIconResolver.resolve(
            id = id,
            name = name,
            category = category,
            tags = tags,
            kind = kind,
            iconKey = iconKey,
        )
        return spec.key to spec.tone
    }
}
