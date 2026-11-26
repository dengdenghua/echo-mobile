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

private fun generatedPalette(id: String): GeneratedTonePalette =
    EchoGlassIconSpec.tonePalettes.getValue(id)

/**
 * Shared 7 functional Liquid Glass palettes (generated from design-tokens/echo-icons.json).
 */
@Suppress("MagicNumber")
enum class EchoGlassTone(
    val id: String,
    val top: Color,
    val mid: Color,
    val bottom: Color,
    val shadow: Color,
) {
    BRAND("brand"),
    OCEAN("ocean"),
    LAGOON("lagoon"),
    CORAL("coral"),
    AMBER("amber"),
    VIOLET("violet"),
    GRAPHITE("graphite");

    constructor(id: String, palette: GeneratedTonePalette = generatedPalette(id)) : this(
        id = id,
        top = Color(palette.topArgb),
        mid = Color(palette.midArgb),
        bottom = Color(palette.bottomArgb),
        shadow = Color(palette.shadowArgb),
    )

    companion object {
        private val BY_ID: Map<String, EchoGlassTone> = entries.associateBy { it.id }

        fun fromId(id: String): EchoGlassTone = BY_ID[id.lowercase()] ?: VIOLET
    }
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

    private fun toSpec(kt: GeneratedKeyTone): EchoGlassSpec =
        EchoGlassSpec(
            icon = KEY_VECTORS[kt.key] ?: Icons.Rounded.Extension,
            tone = EchoGlassTone.fromId(kt.toneId),
            key = kt.key,
        )

    private fun defaultForKind(kind: EchoEntityKind): GeneratedKeyTone {
        val id = when (kind) {
            EchoEntityKind.SKILL -> "skill"
            EchoEntityKind.TOOL -> "tool"
            EchoEntityKind.APP -> "app"
            EchoEntityKind.MINIAPP -> "miniapp"
            EchoEntityKind.ENGINE -> "engine"
            EchoEntityKind.AGENT -> "agent"
            EchoEntityKind.PLUGIN -> "plugin"
            EchoEntityKind.CONNECTOR -> "connector"
            EchoEntityKind.MCP -> "mcp"
        }
        return EchoGlassIconSpec.kindDefaults[id]
            ?: EchoGlassIconSpec.kindDefaults.getValue("default")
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
        kind: EchoEntityKind = EchoEntityKind.PLUGIN,
        iconKey: String? = null,
        meta: EchoIconMetadata = EchoIconMetadata(),
    ): EchoGlassSpec {
        val exactMatch = listOf(iconKey, id)
            .asSequence()
            .mapNotNull { it?.trim()?.lowercase() }
            .filter { it.isNotEmpty() }
            .mapNotNull { EchoGlassIconSpec.exactEntityIcons[it] }
            .firstOrNull()
        val primaryMatch = exactMatch ?: firstSemanticMatch(listOf(id, name, iconKey))
        val matched = primaryMatch ?: firstSemanticMatch(listOf(meta.category) + meta.tags)
        return toSpec(matched ?: defaultForKind(kind))
    }

    private fun firstSemanticMatch(parts: List<String?>): GeneratedKeyTone? {
        val text = normalizeSearchText(parts)
        if (text.isEmpty()) return null
        return EchoGlassIconSpec.semanticRules
            .firstOrNull { (regex, _) -> regex.containsMatchIn(text) }
            ?.second
    }

    fun specForKey(key: String, tone: EchoGlassTone): EchoGlassSpec =
        toSpec(GeneratedKeyTone(key, tone.id))
}

data class EchoIconMetadata(
    val category: String? = null,
    val tags: List<String> = emptyList(),
)

private const val CENTER_X_RATIO = 0.5f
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
            kind = kind,
            iconKey = iconKey,
            meta = EchoIconMetadata(category = category, tags = tags),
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
        EchoGlassIconTileCanvas(spec = spec)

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

@Composable
private fun EchoGlassIconTileCanvas(spec: EchoGlassSpec) {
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
                center = Offset(w * CENTER_X_RATIO, h * TOP_DOME_Y_RATIO),
                radius = w * TOP_DOME_RADIUS_RATIO,
            ),
            cornerRadius = corner,
        )

        drawRoundRect(
            brush = Brush.radialGradient(
                colors = listOf(Color.White.copy(alpha = BOTTOM_BOUNCE_ALPHA), Color.Transparent),
                center = Offset(w * CENTER_X_RATIO, h * BOTTOM_BOUNCE_Y_RATIO),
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
}
