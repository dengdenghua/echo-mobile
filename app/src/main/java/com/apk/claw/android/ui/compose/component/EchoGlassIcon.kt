package com.apk.claw.android.ui.compose.component

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.Bolt
import androidx.compose.material.icons.rounded.ChatBubble
import androidx.compose.material.icons.rounded.Checklist
import androidx.compose.material.icons.rounded.Cloud
import androidx.compose.material.icons.rounded.Computer
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.Email
import androidx.compose.material.icons.rounded.Extension
import androidx.compose.material.icons.rounded.Folder
import androidx.compose.material.icons.rounded.GridView
import androidx.compose.material.icons.rounded.Groups
import androidx.compose.material.icons.rounded.Image
import androidx.compose.material.icons.rounded.LocalFlorist
import androidx.compose.material.icons.rounded.MenuBook
import androidx.compose.material.icons.rounded.Movie
import androidx.compose.material.icons.rounded.Palette
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Psychology
import androidx.compose.material.icons.rounded.Public
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.ShoppingBag
import androidx.compose.material.icons.rounded.ShowChart
import androidx.compose.material.icons.rounded.Smartphone
import androidx.compose.material.icons.rounded.Speaker
import androidx.compose.material.icons.rounded.Storage
import androidx.compose.material.icons.rounded.Sync
import androidx.compose.material.icons.rounded.Terminal
import androidx.compose.material.icons.rounded.TrendingUp
import androidx.compose.material.icons.rounded.VerifiedUser
import androidx.compose.material.icons.rounded.ViewKanban
import androidx.compose.material3.Icon
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/**
 * Shared 7 functional Liquid Glass palettes (1:1 aligned with OS & AI Web).
 */
@Suppress("MagicNumber")
enum class EchoGlassTone(
    val top: Color,
    val mid: Color,
    val bottom: Color,
    val shadow: Color,
) {
    BRAND(Color(0xFF5AE6FF), Color(0xFF1898D6), Color(0xFF0C5696), Color(0xFF072B54)),
    OCEAN(Color(0xFF4CB4FF), Color(0xFF1B72E8), Color(0xFF0E41A6), Color(0xFF07225A)),
    LAGOON(Color(0xFF4AE2C8), Color(0xFF13A69E), Color(0xFF0A626D), Color(0xFF06343B)),
    CORAL(Color(0xFFFF8E72), Color(0xFFEC4A5E), Color(0xFFB51D44), Color(0xFF5A0B21)),
    AMBER(Color(0xFFFFD166), Color(0xFFF58F29), Color(0xFFC45312), Color(0xFF5C2406)),
    VIOLET(Color(0xFFB58BFF), Color(0xFF764AE6), Color(0xFF4622A8), Color(0xFF220E59)),
    GRAPHITE(Color(0xFF68778C), Color(0xFF3A4454), Color(0xFF1E242E), Color(0xFF0C0F14)),
}

enum class EchoEntityKind {
    APP,
    PLUGIN,
    CONNECTOR,
    MCP,
    SKILL,
    TOOL,
    ENGINE,
    AGENT,
    MINIAPP,
}

data class EchoGlassSpec(
    val icon: ImageVector,
    val tone: EchoGlassTone,
    val key: String,
)

private data class KeyTone(
    val key: String,
    val tone: EchoGlassTone,
)

private val CAMEL_SPLIT_REGEX = Regex("([a-z])([A-Z])")
private val SEPARATOR_REGEX = Regex("[_-]+")

object EchoEntityIconResolver {

    private val KEY_VECTORS: Map<String, ImageVector> = mapOf(
        "echo-brand" to Icons.Rounded.AutoAwesome,
        "play" to Icons.Rounded.PlayArrow,
        "play-file" to Icons.Rounded.Movie,
        "book" to Icons.Rounded.MenuBook,
        "grid" to Icons.Rounded.GridView,
        "monitor" to Icons.Rounded.Computer,
        "gear" to Icons.Rounded.Settings,
        "search" to Icons.Rounded.Search,
        "picture" to Icons.Rounded.Image,
        "speaker" to Icons.Rounded.Speaker,
        "folder" to Icons.Rounded.Folder,
        "puzzle" to Icons.Rounded.Extension,
        "bag" to Icons.Rounded.ShoppingBag,
        "globe" to Icons.Rounded.Public,
        "flower" to Icons.Rounded.LocalFlorist,
        "phone" to Icons.Rounded.Smartphone,
        "database" to Icons.Rounded.Storage,
        "checklist" to Icons.Rounded.Checklist,
        "shield" to Icons.Rounded.VerifiedUser,
        "pulse" to Icons.Rounded.ShowChart,
        "chat" to Icons.Rounded.ChatBubble,
        "drive" to Icons.Rounded.Cloud,
        "link" to Icons.Rounded.Sync,
        "terminal" to Icons.Rounded.Terminal,
        "kanban" to Icons.Rounded.ViewKanban,
        "chart" to Icons.Rounded.TrendingUp,
        "pen" to Icons.Rounded.Palette,
        "quill" to Icons.Rounded.Edit,
        "helix" to Icons.Rounded.Psychology,
        "bolt" to Icons.Rounded.Bolt,
        "people" to Icons.Rounded.Groups,
        "mail" to Icons.Rounded.Email,
        "downloads" to Icons.Rounded.Download,
    )

    private val EXACT_ENTITY_MAP: Map<String, KeyTone> = mapOf(
        // Workbench built-ins
        "local-database" to KeyTone("database", EchoGlassTone.LAGOON),
        "database" to KeyTone("database", EchoGlassTone.LAGOON),
        "mail" to KeyTone("mail", EchoGlassTone.OCEAN),
        "projects" to KeyTone("kanban", EchoGlassTone.VIOLET),
        "paper-trading" to KeyTone("chart", EchoGlassTone.LAGOON),
        "paper_trading" to KeyTone("chart", EchoGlassTone.LAGOON),
        "paper_trading_replica" to KeyTone("chart", EchoGlassTone.LAGOON),
        "trading" to KeyTone("chart", EchoGlassTone.LAGOON),
        "design" to KeyTone("pen", EchoGlassTone.CORAL),
        "narrative" to KeyTone("quill", EchoGlassTone.AMBER),
        "narrative_studio" to KeyTone("quill", EchoGlassTone.AMBER),
        "evolution" to KeyTone("helix", EchoGlassTone.BRAND),
        "self_evolution" to KeyTone("helix", EchoGlassTone.BRAND),
        "intelligence" to KeyTone("bolt", EchoGlassTone.AMBER),
        "community" to KeyTone("people", EchoGlassTone.OCEAN),

        // Core / bundled plugins & Hub iconKeys
        "knowledge_storage" to KeyTone("database", EchoGlassTone.LAGOON),
        "knowledge" to KeyTone("database", EchoGlassTone.LAGOON),
        "clip_studio" to KeyTone("play-file", EchoGlassTone.CORAL),
        "director_stage" to KeyTone("play", EchoGlassTone.CORAL),
        "comfyui_bridge" to KeyTone("bolt", EchoGlassTone.VIOLET),
        "mx2025_viewer" to KeyTone("chat", EchoGlassTone.OCEAN),
        "whale_eye" to KeyTone("search", EchoGlassTone.LAGOON),
        "github" to KeyTone("terminal", EchoGlassTone.GRAPHITE),
        "project_wiki" to KeyTone("book", EchoGlassTone.LAGOON),
        "photos" to KeyTone("flower", EchoGlassTone.AMBER),
        "media" to KeyTone("play", EchoGlassTone.CORAL),
        "sync" to KeyTone("link", EchoGlassTone.LAGOON),
        "home" to KeyTone("bolt", EchoGlassTone.AMBER),
        "download" to KeyTone("downloads", EchoGlassTone.OCEAN),
        "downloads" to KeyTone("downloads", EchoGlassTone.OCEAN),
        "cloud" to KeyTone("drive", EchoGlassTone.OCEAN),
        "documents" to KeyTone("book", EchoGlassTone.LAGOON),
        "ai" to KeyTone("echo-brand", EchoGlassTone.BRAND),
    )

    private val SEMANTIC_RULES: List<Pair<Regex, KeyTone>> = listOf(
        Regex("email|imap|smtp|\\bmail|gmail|outlook|邮件|邮箱") to KeyTone("mail", EchoGlassTone.OCEAN),
        Regex("security|safety|vuln|\\bo?auth\\b|authentication|authorization|legal|contract|privacy|trust|shield|安全|隐私|法律|合同|权限") to
            KeyTone("shield", EchoGlassTone.AMBER),
        Regex("video|film|cinema|media|movie|music|audio|voice|speech|\\btts\\b|podcast|\\bclip|director|dubbing|剪辑|影视|动画|视频|影音|音频|音乐|配音") to
            KeyTone("play", EchoGlassTone.CORAL),
        Regex("image|photo|picture|gallery|poster|pixel|wallpaper|seedream|inpaint|图片|相册|照片|海报|壁纸") to
            KeyTone("picture", EchoGlassTone.AMBER),
        Regex("database|\\bsql\\b|storage|\\bdrive\\b|\\bnas\\b|backup|\\bsync\\b|cloud|\\bfiles?\\b|folder|数据库|存储|云盘|备份|同步|文件") to
            KeyTone("database", EchoGlassTone.LAGOON),
        Regex("\\bdata\\b|chart|\\bstats?\\b|statistics|finance|financial|equity|stock|trading|quant|\\bdcf\\b|valuation|metric|dashboard|分析|统计|金融|股票|交易|数据") to
            KeyTone("chart", EchoGlassTone.LAGOON),
        Regex("browser|browse|scrap|crawl|playwright|\\bseo\\b|\\bweb\\b|http|\\burl\\b|search|\\bfetch\\b|浏览|爬虫|网页|搜索") to
            KeyTone("globe", EchoGlassTone.LAGOON),
        Regex("research|paper|wiki|knowledge|science|\\bdocs?\\b|\\bpdf\\b|\\bdocx\\b|\\bxlsx\\b|\\bpptx\\b|report|writing|writer|\\bnotes?\\b|notion|education|course|tutor|学术|论文|研究|知识|文档|写作|报告|教育|课程") to
            KeyTone("book", EchoGlassTone.LAGOON),
        Regex("design|figma|canva|visual|brand|palette|creative|canvas|sketch|illustration|uiux|设计|视觉|创意|画布") to
            KeyTone("pen", EchoGlassTone.CORAL),
        Regex("project|kanban|sprint|\\bokr\\b|\\btasks?\\b|\\btodos?\\b|planner|\\bjira\\b|linear|calendar|meeting|项目|任务|计划|日程|会议") to
            KeyTone("kanban", EchoGlassTone.VIOLET),
        Regex("workflow|pipeline|automation|routine|trigger|\\bcron\\b|\\bn8n\\b|zapier|homeassistant|工作流|自动化|定时|编排") to
            KeyTone("bolt", EchoGlassTone.AMBER),
        Regex("\\bcode\\b|coding|\\bgit\\b|github|gitlab|devops|\\bk8s\\b|docker|\\bcli\\b|terminal|shell|\\bssh\\b|\\bapis?\\b|frontend|backend|typescript|python|\\btests?\\b|debug|shizuku|\\badb\\b|编程|开发|代码|终端|部署|运维|调试") to
            KeyTone("terminal", EchoGlassTone.GRAPHITE),
        Regex("\\bchat\\b|message|slack|discord|telegram|feishu|lark|dingtalk|wechat|community|social|\\bteam\\b|marketing|\\bcopy\\b|copywrit|社区|广场|聊天|协作|团队|营销") to
            KeyTone("people", EchoGlassTone.OCEAN),
        Regex("agent|\\bbot\\b|swarm|\\bllm\\b|model|openai|gemini|claude|codex|opencode|evolution|\\bai\\b|智能体|模型|进化") to
            KeyTone("echo-brand", EchoGlassTone.BRAND),
    )

    private fun toSpec(kt: KeyTone): EchoGlassSpec =
        EchoGlassSpec(
            icon = KEY_VECTORS[kt.key] ?: Icons.Rounded.Extension,
            tone = kt.tone,
            key = kt.key,
        )

    private fun defaultForKind(kind: EchoEntityKind): KeyTone = when (kind) {
        EchoEntityKind.SKILL, EchoEntityKind.TOOL -> KeyTone("bolt", EchoGlassTone.BRAND)
        EchoEntityKind.APP, EchoEntityKind.MINIAPP -> KeyTone("grid", EchoGlassTone.OCEAN)
        EchoEntityKind.ENGINE -> KeyTone("terminal", EchoGlassTone.GRAPHITE)
        EchoEntityKind.AGENT -> KeyTone("echo-brand", EchoGlassTone.BRAND)
        EchoEntityKind.PLUGIN, EchoEntityKind.CONNECTOR, EchoEntityKind.MCP ->
            KeyTone("puzzle", EchoGlassTone.VIOLET)
    }

    private fun normalizeSearchText(parts: List<String?>): String =
        parts.asSequence()
            .filterNotNull()
            .filter { it.isNotBlank() }
            .joinToString(" ")
            .replace(CAMEL_SPLIT_REGEX, "$1 $2")
            .replace(SEPARATOR_REGEX, " ")
            .lowercase()

    fun resolve(
        id: String? = null,
        name: String? = null,
        category: String? = null,
        tags: List<String> = emptyList(),
        kind: EchoEntityKind = EchoEntityKind.PLUGIN,
        iconKey: String? = null,
    ): EchoGlassSpec {
        for (candidate in listOf(iconKey, id)) {
            val exactKey = candidate?.trim()?.lowercase()
            if (!exactKey.isNullOrEmpty()) {
                EXACT_ENTITY_MAP[exactKey]?.let { return toSpec(it) }
            }
        }

        val primaryText = normalizeSearchText(listOf(id, name, iconKey))
        if (primaryText.isNotEmpty()) {
            SEMANTIC_RULES.firstOrNull { (regex, _) -> regex.containsMatchIn(primaryText) }
                ?.let { (_, kt) -> return toSpec(kt) }
        }

        val secondaryText = normalizeSearchText(listOf(category) + tags)
        if (secondaryText.isNotEmpty()) {
            SEMANTIC_RULES.firstOrNull { (regex, _) -> regex.containsMatchIn(secondaryText) }
                ?.let { (_, kt) -> return toSpec(kt) }
        }

        return toSpec(defaultForKind(kind))
    }

    fun specForKey(key: String, tone: EchoGlassTone): EchoGlassSpec =
        toSpec(KeyTone(key, tone))
}

private const val SQUIRCLE_RADIUS_PERCENT = 23
private const val SQUIRCLE_CORNER_RATIO = 0.225f
private const val TOP_DOME_ALPHA = 0.36f
private const val TOP_DOME_Y_RATIO = 0.14f
private const val TOP_DOME_RADIUS_RATIO = 0.68f
private const val BOTTOM_BOUNCE_ALPHA = 0.16f
private const val BOTTOM_BOUNCE_Y_RATIO = 0.98f
private const val BOTTOM_BOUNCE_RADIUS_RATIO = 0.58f
private const val RIM_TOP_ALPHA = 0.48f
private const val RIM_BOTTOM_ALPHA = 0.08f
private const val GLYPH_SHADOW_ALPHA = 0.28f
private const val GLYPH_SIZE_RATIO = 0.54f
private val DEFAULT_TILE_SIZE = 40.dp
private val PEARL_GLYPH_WHITE = Color(0xFFF7FAFF)

@Composable
fun EchoGlassIconTile(
    id: String? = null,
    name: String? = null,
    category: String? = null,
    tags: List<String> = emptyList(),
    kind: EchoEntityKind = EchoEntityKind.PLUGIN,
    iconKey: String? = null,
    size: Dp = DEFAULT_TILE_SIZE,
    modifier: Modifier = Modifier,
) {
    val spec = remember(id, name, category, tags, kind, iconKey) {
        EchoEntityIconResolver.resolve(
            id = id,
            name = name,
            category = category,
            tags = tags,
            kind = kind,
            iconKey = iconKey,
        )
    }
    EchoGlassIconTile(spec = spec, size = size, modifier = modifier)
}

@Composable
fun EchoGlassIconTile(
    icon: ImageVector,
    tone: EchoGlassTone,
    key: String = "custom",
    size: Dp = DEFAULT_TILE_SIZE,
    modifier: Modifier = Modifier,
) {
    val spec = remember(icon, tone, key) { EchoGlassSpec(icon = icon, tone = tone, key = key) }
    EchoGlassIconTile(spec = spec, size = size, modifier = modifier)
}

@Composable
fun EchoGlassIconTile(
    spec: EchoGlassSpec,
    size: Dp = DEFAULT_TILE_SIZE,
    modifier: Modifier = Modifier,
) {
    val shape = remember { RoundedCornerShape(percent = SQUIRCLE_RADIUS_PERCENT) }
    val glyphSize = size * GLYPH_SIZE_RATIO
    Box(
        modifier = modifier
            .size(size)
            .clip(shape),
        contentAlignment = Alignment.Center,
    ) {
        Canvas(modifier = Modifier.fillMaxSize()) {
            val w = this.size.width
            val h = this.size.height
            val cornerPx = minOf(w, h) * SQUIRCLE_CORNER_RATIO
            val corner = CornerRadius(cornerPx, cornerPx)

            drawRoundRect(
                brush = Brush.linearGradient(
                    colors = listOf(spec.tone.top, spec.tone.mid, spec.tone.bottom),
                    start = Offset.Zero,
                    end = Offset(w, h),
                ),
                cornerRadius = corner,
            )

            drawRoundRect(
                brush = Brush.radialGradient(
                    colors = listOf(Color.White.copy(alpha = TOP_DOME_ALPHA), Color.Transparent),
                    center = Offset(w * 0.5f, h * TOP_DOME_Y_RATIO),
                    radius = w * TOP_DOME_RADIUS_RATIO,
                ),
                cornerRadius = corner,
            )

            drawRoundRect(
                brush = Brush.radialGradient(
                    colors = listOf(Color.White.copy(alpha = BOTTOM_BOUNCE_ALPHA), Color.Transparent),
                    center = Offset(w * 0.5f, h * BOTTOM_BOUNCE_Y_RATIO),
                    radius = w * BOTTOM_BOUNCE_RADIUS_RATIO,
                ),
                cornerRadius = corner,
            )

            drawRoundRect(
                brush = Brush.verticalGradient(
                    colors = listOf(
                        Color.White.copy(alpha = RIM_TOP_ALPHA),
                        Color.White.copy(alpha = RIM_BOTTOM_ALPHA),
                    ),
                ),
                cornerRadius = corner,
                style = Stroke(width = 1.dp.toPx()),
            )
        }

        Icon(
            imageVector = spec.icon,
            contentDescription = null,
            tint = spec.tone.shadow.copy(alpha = GLYPH_SHADOW_ALPHA),
            modifier = Modifier
                .size(glyphSize)
                .offset(y = 1.dp),
        )
        Icon(
            imageVector = spec.icon,
            contentDescription = null,
            tint = PEARL_GLYPH_WHITE,
            modifier = Modifier.size(glyphSize),
        )
    }
}
