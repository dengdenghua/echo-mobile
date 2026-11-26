package com.apk.claw.android.ui.featurescreens

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AutoAwesome
import androidx.compose.material.icons.outlined.Extension
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material3.Icon
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.apk.claw.android.R
import com.apk.claw.android.octopus_mobile.skill.PromptSkillStore
import com.apk.claw.android.tool.ToolRegistry
import com.apk.claw.android.ui.compose.component.EchoGlassIconTile
import com.apk.claw.android.ui.compose.component.EchoGlassSpec
import com.apk.claw.android.ui.compose.component.ToolIcons
import com.apk.claw.android.utils.KVUtils

/**
 * 技能 / 能力 —— 本地管理 Agent 可调用的工具:列出全部,按需启停。
 * 核心控制/感知工具(点击/滑动/截屏/看屏…)锁定不可关,以免关掉就没法自动化。
 * 停用通过 [KVUtils] 持久化,Agent 的工具规格在 LangChain4jToolBridge 据此过滤。
 */
class SkillsActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setFeatureContent { SkillsScreen(onBack = { finish() }) }
    }
}

/** 核心工具:Agent 自动化的地基,不允许停用。 */
private val CORE = setOf(
    "tap", "long_press", "swipe", "input_text", "find_node_info",
    "scroll_to_find", "open_app", "take_screenshot", "get_screen_info", "system_key",
    "look_at_screen", "wait", "finish", "finish_task",
)

private val TILE_SIZE = 44.dp

@Composable
private fun SkillSwitch(checked: Boolean, onToggle: (Boolean) -> Unit) {
    Switch(
        checked = checked,
        onCheckedChange = onToggle,
        colors = SwitchDefaults.colors(
            checkedThumbColor = FOnPrimary,
            checkedTrackColor = FPrimary,
            uncheckedThumbColor = Color.White,
            uncheckedTrackColor = FMuted.copy(alpha = 0.35f),
            uncheckedBorderColor = Color.Transparent,
        ),
    )
}

@Composable
private fun SkillGroupHeader(icon: ImageVector, title: String, count: Int, subtitle: String) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(start = 18.dp, end = 18.dp, top = 18.dp, bottom = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, contentDescription = null, tint = FSub, modifier = Modifier.size(18.dp))
        Spacer(Modifier.width(7.dp))
        Text(title, color = FText, fontSize = 15.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.width(8.dp))
        FPill(count.toString(), FPrimary)
    }
    Text(
        subtitle,
        color = FMuted, fontSize = 12.sp,
        modifier = Modifier.padding(start = 18.dp, end = 18.dp, bottom = 2.dp),
    )
}

@Composable
private fun SkillsScreen(onBack: () -> Unit) {
    FeatureScaffold(title = stringResource(R.string.skills_screen_title), onBack = onBack) {
        SkillsContent()
    }
}

/** 技能列表(提示词技能 + 可调用工具)。独立页和 Hub 的「技能」标签共用。 */
@Composable
internal fun ColumnScope.SkillsContent() {
    val tools = remember {
        ToolRegistry.getInstance().getAllTools().sortedWith(
            compareBy({ it.getName() !in CORE }, { it.getName() })   // 核心在前
        )
    }
    var rev by remember { mutableStateOf(0) }

    // 提示词技能(generate_skill / import_skill 产物):可开关、可删。
    var skillRev by remember { mutableStateOf(0) }
    val promptSkills = remember(skillRev) { PromptSkillStore.all() }

    LazyColumn(modifier = Modifier.weight(1f), contentPadding = PaddingValues(bottom = 12.dp)) {
        if (promptSkills.isNotEmpty()) {
            item(key = "__skills_header__") {
                SkillGroupHeader(
                    Icons.Outlined.AutoAwesome, stringResource(R.string.skills_group_prompt), promptSkills.size,
                    stringResource(R.string.skills_group_prompt_desc),
                )
            }
            itemsIndexed(promptSkills, key = { _, sk -> sk.id }) { _, s ->
                val (displayName, displayDesc) = localizedBuiltinSkill(s)
                PromptSkillCard(
                    spec = ToolIcons.specForSkill(displayName, displayDesc),
                    name = displayName,
                    desc = displayDesc,
                    enabled = s.enabled,
                    onToggle = { PromptSkillStore.setEnabled(s.id, it); skillRev++ },
                    onDelete = { PromptSkillStore.delete(s.id); skillRev++ },
                )
            }
        }
        item(key = "__tools_header__") {
            SkillGroupHeader(
                Icons.Outlined.Extension, stringResource(R.string.skills_group_tools), tools.size,
                stringResource(R.string.skills_group_tools_desc),
            )
        }
        itemsIndexed(tools, key = { _, tl -> tl.getName() }) { _, t ->
            val name = t.getName()
            val core = name in CORE
            val enabled = remember(rev, name) { ToolRegistry.getInstance().isToolEnabled(name) }
            ToolCard(
                spec = ToolIcons.specForTool(name),
                display = runCatching { t.getDisplayName() }.getOrDefault(name),
                rawName = name,
                desc = runCatching { t.getDescription() }.getOrDefault(""),
                core = core,
                enabled = enabled,
                onToggle = { KVUtils.setToolDisabled(name, !it); rev++ },
            )
        }
    }
}

@Composable
private fun localizedBuiltinSkill(skill: PromptSkillStore.PromptSkill): Pair<String, String> =
    when (skill.id) {
        "builtin-shizuku-autosetup" ->
            stringResource(R.string.skill_builtin_shizuku_name) to stringResource(R.string.skill_builtin_shizuku_desc)
        "builtin_design_workflow" ->
            stringResource(R.string.skill_builtin_design_name) to stringResource(R.string.skill_builtin_design_desc)
        "builtin_mobile_automation" ->
            stringResource(R.string.skill_builtin_mobile_name) to stringResource(R.string.skill_builtin_mobile_desc)
        "builtin_design_styles" ->
            stringResource(R.string.skill_builtin_style_name) to stringResource(R.string.skill_builtin_style_desc)
        "builtin_web_scrape" ->
            stringResource(R.string.skill_builtin_scrape_name) to stringResource(R.string.skill_builtin_scrape_desc)
        else -> skill.name to skill.description
    }

@Composable
private fun PromptSkillCard(
    spec: EchoGlassSpec,
    name: String,
    desc: String,
    enabled: Boolean,
    onToggle: (Boolean) -> Unit,
    onDelete: () -> Unit,
) {
    FCard {
        Row(verticalAlignment = Alignment.CenterVertically) {
            EchoGlassIconTile(spec = spec, size = TILE_SIZE)
            Spacer(Modifier.width(12.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(name, color = FText, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
                if (desc.isNotBlank()) {
                    Spacer(Modifier.height(2.dp))
                    Text(
                        desc, color = FSub, fontSize = 12.sp, lineHeight = 16.sp,
                        maxLines = 2, overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            SkillSwitch(enabled, onToggle)
        }
        Row(modifier = Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.End) {
            Text(
                stringResource(R.string.common_delete),
                color = FError, fontSize = 12.sp, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.clickable(onClick = onDelete).padding(horizontal = 10.dp, vertical = 4.dp),
            )
        }
    }
}

@Composable
private fun ToolCard(
    spec: EchoGlassSpec,
    display: String,
    rawName: String,
    desc: String,
    core: Boolean,
    enabled: Boolean,
    onToggle: (Boolean) -> Unit,
) {
    FCard {
        Row(verticalAlignment = Alignment.CenterVertically) {
            EchoGlassIconTile(spec = spec, size = TILE_SIZE)
            Spacer(Modifier.width(12.dp))
            Column(modifier = Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(display, color = FText, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
                    Spacer(Modifier.width(6.dp))
                    Text(rawName, color = FMuted, fontSize = 12.sp)
                }
                if (desc.isNotBlank()) {
                    Spacer(Modifier.height(2.dp))
                    Text(
                        desc, color = FSub, fontSize = 12.sp, lineHeight = 16.sp,
                        maxLines = 2, overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Spacer(Modifier.width(8.dp))
            if (core) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Outlined.Lock, contentDescription = null, tint = FMuted, modifier = Modifier.size(14.dp))
                    Spacer(Modifier.width(4.dp))
                    FPill(stringResource(R.string.skills_badge_core), FMuted)
                }
            } else {
                SkillSwitch(enabled, onToggle)
            }
        }
    }
}
