package com.apk.claw.android.ui.compose.component

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Apps
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.HourglassEmpty
import androidx.compose.material.icons.outlined.Keyboard
import androidx.compose.material.icons.outlined.Screenshot
import androidx.compose.material.icons.outlined.TouchApp
import androidx.compose.material.icons.outlined.Tune
import androidx.compose.material.icons.outlined.Visibility
import androidx.compose.ui.graphics.vector.ImageVector

/**
 * Resolves unified Echo Liquid Glass icon + tone specs for agent tools and prompt skills,
 * preserving precise gesture/device glyphs for native Android automation primitives.
 */
object ToolIcons {

    fun specForTool(name: String): EchoGlassSpec = when (name) {
        "tap", "long_press", "swipe", "scroll_to_find" -> EchoGlassSpec(
            icon = Icons.Outlined.TouchApp,
            tone = EchoGlassTone.BRAND,
            key = "tool:$name",
        )
        "input_text" -> EchoGlassSpec(
            icon = Icons.Outlined.Keyboard,
            tone = EchoGlassTone.GRAPHITE,
            key = "tool:$name",
        )
        "take_screenshot", "look_at_screen" -> EchoGlassSpec(
            icon = Icons.Outlined.Screenshot,
            tone = EchoGlassTone.LAGOON,
            key = "tool:$name",
        )
        "get_screen_info", "find_node_info" -> EchoGlassSpec(
            icon = Icons.Outlined.Visibility,
            tone = EchoGlassTone.LAGOON,
            key = "tool:$name",
        )
        "open_app" -> EchoGlassSpec(
            icon = Icons.Outlined.Apps,
            tone = EchoGlassTone.OCEAN,
            key = "tool:$name",
        )
        "system_key" -> EchoGlassSpec(
            icon = Icons.Outlined.Tune,
            tone = EchoGlassTone.GRAPHITE,
            key = "tool:$name",
        )
        "wait" -> EchoGlassSpec(
            icon = Icons.Outlined.HourglassEmpty,
            tone = EchoGlassTone.AMBER,
            key = "tool:$name",
        )
        "finish", "finish_task" -> EchoGlassSpec(
            icon = Icons.Outlined.CheckCircle,
            tone = EchoGlassTone.AMBER,
            key = "tool:$name",
        )
        else -> EchoEntityIconResolver.resolve(
            id = name,
            name = name,
            kind = EchoEntityKind.TOOL,
        )
    }

    fun specForSkill(name: String, desc: String): EchoGlassSpec =
        EchoEntityIconResolver.resolve(
            id = name,
            name = name,
            kind = EchoEntityKind.SKILL,
            meta = EchoIconMetadata(tags = if (desc.isNotBlank()) listOf(desc) else emptyList()),
        )

    /** The icon for a tool, by its registry name. */
    fun forTool(name: String): ImageVector = specForTool(name).icon

    /** The icon for a prompt skill, guessed from its name and description. */
    fun forSkill(name: String, desc: String): ImageVector = specForSkill(name, desc).icon
}
