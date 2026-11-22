// AUTO-GENERATED FILE - DO NOT EDIT BY HAND. Run: uv run python scripts/sync_echo_icons.py --generate
package com.apk.claw.android.ui.compose.component

internal data class GeneratedTonePalette(
    val topArgb: Long,
    val midArgb: Long,
    val bottomArgb: Long,
    val shadowArgb: Long,
)

internal data class GeneratedKeyTone(
    val key: String,
    val toneId: String,
)

internal object EchoGlassIconSpec {
    val tonePalettes: Map<String, GeneratedTonePalette> = mapOf(
        "brand" to GeneratedTonePalette(0xFF5AE6FF, 0xFF1898D6, 0xFF0C5696, 0xFF072B54),
        "ocean" to GeneratedTonePalette(0xFF4CB4FF, 0xFF1B72E8, 0xFF0E41A6, 0xFF07225A),
        "lagoon" to GeneratedTonePalette(0xFF4AE2C8, 0xFF13A69E, 0xFF0A626D, 0xFF06343B),
        "coral" to GeneratedTonePalette(0xFFFF8E72, 0xFFEC4A5E, 0xFFB51D44, 0xFF5A0B21),
        "amber" to GeneratedTonePalette(0xFFFFD166, 0xFFF58F29, 0xFFC45312, 0xFF5C2406),
        "violet" to GeneratedTonePalette(0xFFB58BFF, 0xFF764AE6, 0xFF4622A8, 0xFF220E59),
        "graphite" to GeneratedTonePalette(0xFF68778C, 0xFF3A4454, 0xFF1E242E, 0xFF0C0F14),
    )

    val exactEntityIcons: Map<String, GeneratedKeyTone> = mapOf(
        "local-database" to GeneratedKeyTone("database", "lagoon"),
        "database" to GeneratedKeyTone("database", "lagoon"),
        "mail" to GeneratedKeyTone("mail", "ocean"),
        "projects" to GeneratedKeyTone("kanban", "violet"),
        "paper-trading" to GeneratedKeyTone("chart", "lagoon"),
        "paper_trading" to GeneratedKeyTone("chart", "lagoon"),
        "paper_trading_replica" to GeneratedKeyTone("chart", "lagoon"),
        "trading" to GeneratedKeyTone("chart", "lagoon"),
        "design" to GeneratedKeyTone("pen", "coral"),
        "narrative" to GeneratedKeyTone("quill", "amber"),
        "narrative_studio" to GeneratedKeyTone("quill", "amber"),
        "evolution" to GeneratedKeyTone("helix", "brand"),
        "self_evolution" to GeneratedKeyTone("helix", "brand"),
        "intelligence" to GeneratedKeyTone("bolt", "amber"),
        "community" to GeneratedKeyTone("people", "ocean"),
        "knowledge_storage" to GeneratedKeyTone("database", "lagoon"),
        "knowledge" to GeneratedKeyTone("database", "lagoon"),
        "clip_studio" to GeneratedKeyTone("play-file", "coral"),
        "director_stage" to GeneratedKeyTone("play", "coral"),
        "comfyui_bridge" to GeneratedKeyTone("bolt", "violet"),
        "mx2025_viewer" to GeneratedKeyTone("chat", "ocean"),
        "whale_eye" to GeneratedKeyTone("search", "lagoon"),
        "github" to GeneratedKeyTone("terminal", "graphite"),
        "project_wiki" to GeneratedKeyTone("book", "lagoon"),
        "photos" to GeneratedKeyTone("flower", "amber"),
        "media" to GeneratedKeyTone("play", "coral"),
        "sync" to GeneratedKeyTone("link", "lagoon"),
        "home" to GeneratedKeyTone("bolt", "amber"),
        "download" to GeneratedKeyTone("downloads", "ocean"),
        "downloads" to GeneratedKeyTone("downloads", "ocean"),
        "cloud" to GeneratedKeyTone("drive", "ocean"),
        "documents" to GeneratedKeyTone("book", "lagoon"),
        "ai" to GeneratedKeyTone("echo-brand", "brand"),
    )

    val semanticRules: List<Pair<Regex, GeneratedKeyTone>> = listOf(
        Regex("email|imap|smtp|\\bmail|gmail|outlook|邮件|邮箱", RegexOption.IGNORE_CASE) to GeneratedKeyTone("mail", "ocean"),
        Regex("security|safety|vuln|\\bo?auth\\b|authentication|authorization|legal|contract|privacy|trust|shield|安全|隐私|法律|合同|权限", RegexOption.IGNORE_CASE) to GeneratedKeyTone("shield", "amber"),
        Regex("video|film|cinema|media|movie|music|audio|voice|speech|\\btts\\b|podcast|\\bclip|director|dubbing|剪辑|影视|动画|视频|影音|音频|音乐|配音", RegexOption.IGNORE_CASE) to GeneratedKeyTone("play", "coral"),
        Regex("image|photo|picture|gallery|poster|pixel|wallpaper|seedream|inpaint|图片|相册|照片|海报|壁纸", RegexOption.IGNORE_CASE) to GeneratedKeyTone("picture", "amber"),
        Regex("database|\\bsql\\b|storage|\\bdrive\\b|\\bnas\\b|backup|\\bsync\\b|cloud|\\bfiles?\\b|folder|数据库|存储|云盘|备份|同步|文件", RegexOption.IGNORE_CASE) to GeneratedKeyTone("database", "lagoon"),
        Regex("\\bdata\\b|chart|\\bstats?\\b|statistics|finance|financial|equity|stock|trading|quant|\\bdcf\\b|valuation|metric|dashboard|分析|统计|金融|股票|交易|数据", RegexOption.IGNORE_CASE) to GeneratedKeyTone("chart", "lagoon"),
        Regex("browser|browse|scrap|crawl|playwright|\\bseo\\b|\\bweb\\b|http|\\burl\\b|search|\\bfetch\\b|浏览|爬虫|网页|搜索", RegexOption.IGNORE_CASE) to GeneratedKeyTone("globe", "lagoon"),
        Regex("research|paper|wiki|knowledge|science|\\bdocs?\\b|\\bpdf\\b|\\bdocx\\b|\\bxlsx\\b|\\bpptx\\b|report|writing|writer|\\bnotes?\\b|notion|education|course|tutor|学术|论文|研究|知识|文档|写作|报告|教育|课程", RegexOption.IGNORE_CASE) to GeneratedKeyTone("book", "lagoon"),
        Regex("design|figma|canva|visual|brand|palette|creative|canvas|sketch|illustration|uiux|设计|视觉|创意|画布", RegexOption.IGNORE_CASE) to GeneratedKeyTone("pen", "coral"),
        Regex("project|kanban|sprint|\\bokr\\b|\\btasks?\\b|\\btodos?\\b|planner|\\bjira\\b|linear|calendar|meeting|项目|任务|计划|日程|会议", RegexOption.IGNORE_CASE) to GeneratedKeyTone("kanban", "violet"),
        Regex("workflow|pipeline|automation|routine|trigger|\\bcron\\b|\\bn8n\\b|zapier|homeassistant|工作流|自动化|定时|编排", RegexOption.IGNORE_CASE) to GeneratedKeyTone("bolt", "amber"),
        Regex("\\bcode\\b|coding|\\bgit\\b|github|gitlab|devops|\\bk8s\\b|docker|\\bcli\\b|terminal|shell|\\bssh\\b|\\bapis?\\b|frontend|backend|typescript|python|\\btests?\\b|debug|shizuku|\\badb\\b|编程|开发|代码|终端|部署|运维|调试", RegexOption.IGNORE_CASE) to GeneratedKeyTone("terminal", "graphite"),
        Regex("\\bchat\\b|message|slack|discord|telegram|feishu|lark|dingtalk|wechat|community|social|\\bteam\\b|marketing|\\bcopy\\b|copywrit|社区|广场|聊天|协作|团队|营销", RegexOption.IGNORE_CASE) to GeneratedKeyTone("people", "ocean"),
        Regex("agent|\\bbot\\b|swarm|\\bllm\\b|model|openai|gemini|claude|codex|opencode|evolution|\\bai\\b|智能体|模型|进化", RegexOption.IGNORE_CASE) to GeneratedKeyTone("echo-brand", "brand"),
    )

    val kindDefaults: Map<String, GeneratedKeyTone> = mapOf(
        "skill" to GeneratedKeyTone("bolt", "brand"),
        "tool" to GeneratedKeyTone("bolt", "brand"),
        "app" to GeneratedKeyTone("grid", "ocean"),
        "miniapp" to GeneratedKeyTone("grid", "ocean"),
        "personal-app" to GeneratedKeyTone("grid", "ocean"),
        "engine" to GeneratedKeyTone("terminal", "graphite"),
        "agent" to GeneratedKeyTone("echo-brand", "brand"),
        "plugin" to GeneratedKeyTone("puzzle", "violet"),
        "connector" to GeneratedKeyTone("puzzle", "violet"),
        "mcp" to GeneratedKeyTone("puzzle", "violet"),
        "extension" to GeneratedKeyTone("puzzle", "violet"),
        "default" to GeneratedKeyTone("puzzle", "violet"),
    )
}
