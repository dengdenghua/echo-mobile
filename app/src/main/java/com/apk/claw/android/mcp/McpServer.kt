package com.apk.claw.android.mcp

import com.apk.claw.android.server.AuthFailureLimiter
import com.apk.claw.android.server.LocalControlAccessGate
import com.google.gson.Gson
import com.google.gson.JsonObject
import fi.iki.elonen.NanoHTTPD
import java.util.concurrent.ConcurrentHashMap

/**
 * MCP Server —— 基于 NanoHTTPD 的 HTTP 传输层实现。
 *
 * 传输模式:Streamable HTTP(JSON-RPC 2.0 over HTTP POST)。
 * 这是 MCP 协议规范支持的官方传输方式之一,无需 WebSocket 即可工作。
 *
 * 端点:`POST /mcp`(默认端口 [DEFAULT_PORT]=9528)。
 *   - 每条 HTTP 请求携带一个 JSON-RPC 请求体,服务端处理后返回 JSON-RPC 响应体。
 *   - 通知(id=null):返回 HTTP 202(无 body),客户端不需等待响应。
 *   - 客户端 `Accept: application/json` → HTTP 200 + JSON body
 *   - 客户端 `Accept: text/event-stream` → HTTP 200 + 单个 SSE 事件包同一 JSON(兼容
 *     要求 SSE 的客户端)。本实现不主动推送 server→client 通知。
 *
 * 会话:每个客户端应使用独立的 sessionId,通过查询参数 `?sessionId=<uuid>` 标识。
 * 服务端用 [sessions] map 持有每个 session 的 [McpSession] 状态。
 *
 * 选型说明:为什么不使用 WebSocket?
 *  - 项目 build.gradle.kts 仅依赖 `org.nanohttpd:nanohttpd:2.3.1` core artifact,
 *    不含 `nanohttpd-websocket`(NanoWSD)。
 *  - 不能修改 build.gradle.kts 加新依赖,故选择 HTTP long-polling 模式。
 *  - HTTP 模式足以覆盖 Claude Desktop / Cursor / OpenClaw 等主流 MCP 客户端的远程连接场景。
 *
 * 安全:
 *  - 默认拒绝所有请求；[McpServerBootstrap] 启动时注入 9527/9528 共用的 Bearer token 校验。
 *  - 只接受 Authorization Header，不接受 query token，避免凭据进入 URL/代理日志。
 *  - 高危工具由 [JsonRpcDispatcher] 走 ApprovalGate 审批。
 */
class McpServer(
    private val serverName: String = "octopus-mobile-mcp",
    private val serverVersion: String = "0.1.0",
    port: Int = DEFAULT_PORT,
    hostname: String? = null,
    limiter: AuthFailureLimiter = AuthFailureLimiter(),
    private val clock: () -> Long = System::currentTimeMillis,
) : NanoHTTPD(hostname, port) {

    companion object {
        private const val TAG = "McpServer"
        const val DEFAULT_PORT = 9528
        const val MCP_PATH = "/mcp"
        private const val MS_PER_SECOND = 1000L
        private const val MIME_JSON = "application/json"
        private const val MIME_SSE = "text/event-stream"
        const val MAX_SESSIONS = 64
        const val SESSION_TTL_MS = 30L * 60L * 1000L
    }

    private val gson = Gson()

    @Volatile
    private var provider: McpToolRegistryProvider = NoopMcpToolRegistryProvider()

    @Volatile
    private var approvalGate: McpApprovalGate = AutoDenyApprovalGate()

    /** 默认拒绝；Bootstrap 必须注入 Bearer Header 校验器后 server 才可访问。 */
    @Volatile
    private var authorizationValidator: (String?) -> Boolean = { false }

    /** 校验器经 [authorizationValidator] 间接取值，setAuthorizationValidator 后立即生效。 */
    private val accessGate = LocalControlAccessGate(limiter) { authorizationValidator(it) }

    /** 会话表:按 TTL + 最大容量淘汰，防内存泄漏。 */
    private val sessionStore = McpSessionStore(MAX_SESSIONS, SESSION_TTL_MS)

    // ── 公开 API ────────────────────────────────────────────

    /** 注入工具后端。未注入前调用 tools/list 返回空,tools/call 返回 "no provider"。 */
    fun setProvider(provider: McpToolRegistryProvider) {
        this.provider = provider
    }

    /** 注入审批闸门。默认为 [AutoDenyApprovalGate](拒绝所有高危工具)。 */
    fun setApprovalGate(gate: McpApprovalGate) {
        this.approvalGate = gate
    }

    /** 注入 Bearer Header 校验器；未注入时 fail-closed。 */
    fun setAuthorizationValidator(validator: (String?) -> Boolean) {
        this.authorizationValidator = validator
    }

    // ── NanoHTTPD 入口 ──────────────────────────────────────

    override fun serve(session: IHTTPSession): Response {
        val origin = session.headers["origin"]?.trim()?.takeIf { it.isNotEmpty() }
        // CORS 预检
        if (session.method == Method.OPTIONS) {
            return corsResponse(newFixedLengthResponse(Response.Status.OK, MIME_PLAINTEXT, ""), origin)
        }

        // Bearer 鉴权失败时不得进入 initialize / tools/list / tools/call。
        // 与 9527 共用失败锁定：同一来源 IP 错误 token 过多 → 429（锁定期内正确 token 也拒绝）。
        val nowMs = clock()
        val decision = accessGate.decide(
            uri = session.uri,
            isGet = false, // /mcp 无公开路径
            authorizationHeader = session.headers["authorization"],
            clientKey = session.remoteIpAddress?.takeIf { it.isNotBlank() } ?: "unknown",
            nowMs = nowMs,
        )
        if (decision == LocalControlAccessGate.Decision.LOCKED_OUT) {
            val locked = newFixedLengthResponse(
                Response.Status.TOO_MANY_REQUESTS,
                MIME_JSON,
                """{"jsonrpc":"2.0","id":null,"error":{"code":-32002,"message":"Too many failed attempts"}}""",
            )
            locked.addHeader("Retry-After", (AuthFailureLimiter.DEFAULT_LOCKOUT_MS / MS_PER_SECOND).toString())
            // The rejected POST body remains unread. Do not let its bytes
            // become the next request on a persistent HTTP connection.
            locked.closeConnection(true)
            return corsResponse(locked, origin)
        }
        if (decision != LocalControlAccessGate.Decision.ALLOW_AUTHENTICATED) {
            val denied = newFixedLengthResponse(
                Response.Status.UNAUTHORIZED,
                MIME_JSON,
                """{"jsonrpc":"2.0","id":null,"error":{"code":-32001,"message":"Unauthorized"}}""",
            )
            denied.addHeader("WWW-Authenticate", "Bearer realm=\"octopus-mcp\"")
            denied.closeConnection(true)
            return corsResponse(denied, origin)
        }

        val uri = session.uri
        if (uri != MCP_PATH) {
            return corsResponse(
                newFixedLengthResponse(
                    Response.Status.NOT_FOUND, MIME_JSON,
                    """{"jsonrpc":"2.0","error":{"code":-32600,"message":"Not found: $uri"}}""",
                ),
                origin,
            )
        }

        // GET /mcp:服务端不主动推送通知,告知客户端走 POST
        if (session.method == Method.GET) {
            return corsResponse(
                newFixedLengthResponse(
                    Response.Status.METHOD_NOT_ALLOWED, MIME_JSON,
                    """{"jsonrpc":"2.0","error":{"code":-32600,"message":"Use POST for JSON-RPC requests"}}""",
                ),
                origin,
            )
        }

        if (session.method != Method.POST) {
            return corsResponse(
                newFixedLengthResponse(
                    Response.Status.METHOD_NOT_ALLOWED, MIME_JSON,
                    """{"jsonrpc":"2.0","error":{"code":-32600,"message":"Method not allowed: ${session.method}"}}""",
                ),
                origin,
            )
        }

        val sessionId = McpCorsPolicy.resolveSessionId(session)

        // 读取 body
        val body = try {
            readBody(session)
        } catch (e: Exception) {
            return jsonTextResponse(
                Response.Status.BAD_REQUEST,
                parseErrorJson("Parse error: ${e.message}"),
                origin,
                sessionId,
            )
        }

        if (body.isBlank()) {
            return jsonTextResponse(
                Response.Status.BAD_REQUEST,
                parseErrorJson("Parse error: empty body"),
                origin,
                sessionId,
            )
        }

        val mcpSession = sessionStore.getOrCreate(sessionId, nowMs)

        // 构造 dispatcher(每次请求重新构造,因为 provider / gate 可能被外部更新)
        val dispatcher = JsonRpcDispatcher(
            provider = provider,
            approvalGate = approvalGate,
            serverName = serverName,
            serverVersion = serverVersion,
        )

        // 处理消息
        val responseText: String? = try {
            mcpSession.handleMessage(body, dispatcher)
        } catch (e: Exception) {
            return jsonTextResponse(
                Response.Status.INTERNAL_ERROR,
                gson.toJson(
                    JsonObject().apply {
                        addProperty("jsonrpc", "2.0")
                        add("id", com.google.gson.JsonNull.INSTANCE)
                        add("error", JsonObject().apply {
                            addProperty("code", -32603)
                            addProperty("message", "Internal error: ${e.message}")
                        })
                    },
                ),
                origin,
                sessionId,
            )
        }

        // 通知(id=null):无响应体,回 HTTP 202
        if (responseText == null) {
            return corsResponse(
                newFixedLengthResponse(Response.Status.ACCEPTED, MIME_JSON, ""),
                origin,
            )
        }

        // 检查 Accept 头决定用 JSON 还是 SSE 包裹
        val accept = session.headers["accept"] ?: "application/json"
        val payload = if (accept.contains(MIME_SSE)) {
            // 单事件 SSE 流(立即关闭,不做长连接)
            "event: message\ndata: $responseText\n\n"
        } else {
            responseText
        }

        val mime = if (accept.contains(MIME_SSE)) MIME_SSE else MIME_JSON
        return jsonTextResponse(Response.Status.OK, payload, origin, sessionId, mime)
    }

    // ── 辅助 ────────────────────────────────────────────────

    internal fun activeSessionCount(): Int = sessionStore.size()

    /** 读取 POST 请求体。NanoHTTPD 要求先 parseBody,files 里的 postData 才是 JSON。 */
    private fun readBody(session: IHTTPSession): String {
        val contentLength = session.headers["content-length"]?.toIntOrNull() ?: 0
        if (contentLength <= 0) return ""
        // 必须 parseBody,否则 files 为空
        val files = HashMap<String, String>()
        session.parseBody(files)
        return files["postData"] ?: ""
    }

    private fun jsonTextResponse(
        status: Response.Status,
        body: String,
        origin: String?,
        sessionId: String,
        mime: String = MIME_JSON,
    ): Response {
        val r = newFixedLengthResponse(status, mime, body)
        r.addHeader("Mcp-Session-Id", sessionId)
        return corsResponse(r, origin)
    }

    private fun corsResponse(response: Response, origin: String?): Response {
        val allowed = McpCorsPolicy.allowedOrigin(origin)
        if (allowed != null) {
            response.addHeader("Access-Control-Allow-Origin", allowed)
            response.addHeader("Vary", "Origin")
        }
        response.addHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        response.addHeader("Access-Control-Allow-Headers", "Content-Type, Accept, Authorization, Mcp-Session-Id")
        response.addHeader("Access-Control-Expose-Headers", "Mcp-Session-Id")
        // 隐藏 NanoHTTPD 默认 Server 头(含版本信息)
        response.addHeader("Server", "octopus-mcp")
        return response
    }

    private fun parseErrorJson(message: String): String {
        val envelope = JsonObject().apply {
            addProperty("jsonrpc", "2.0")
            add("id", com.google.gson.JsonNull.INSTANCE)
            add("error", JsonObject().apply {
                addProperty("code", -32700)
                addProperty("message", message)
            })
        }
        return gson.toJson(envelope)
    }
}

private class McpSessionStore(
    private val maxSessions: Int,
    private val ttlMs: Long,
) {
    private data class Entry(
        val session: McpSession,
        @Volatile var lastAccessMs: Long,
    )

    private val entries = ConcurrentHashMap<String, Entry>()

    fun size(): Int = entries.size

    fun getOrCreate(sessionId: String, nowMs: Long): McpSession {
        evictExpired(nowMs)
        val existing = entries[sessionId]
        if (existing != null) {
            existing.lastAccessMs = nowMs
            return existing.session
        }
        return synchronized(entries) {
            evictExpired(nowMs)
            entries[sessionId]?.also { it.lastAccessMs = nowMs }?.session ?: run {
                while (entries.size >= maxSessions) {
                    val oldestKey = entries.entries.minByOrNull { it.value.lastAccessMs }?.key ?: break
                    entries.remove(oldestKey)
                }
                val created = Entry(McpSession(), nowMs)
                entries[sessionId] = created
                created.session
            }
        }
    }

    private fun evictExpired(nowMs: Long) {
        val iterator = entries.entries.iterator()
        while (iterator.hasNext()) {
            val entry = iterator.next()
            if (nowMs - entry.value.lastAccessMs > ttlMs) {
                iterator.remove()
            }
        }
    }
}

private object McpCorsPolicy {
    private const val IPV4_OCTETS = 4
    private const val RFC1918_10 = 10
    private const val RFC1918_172 = 172
    private const val RFC1918_172_MIN = 16
    private const val RFC1918_172_MAX = 31
    private const val RFC1918_192 = 192
    private const val RFC1918_168 = 168

    fun resolveSessionId(session: NanoHTTPD.IHTTPSession): String =
        session.headers["mcp-session-id"]?.trim()?.takeIf { it.isNotEmpty() }
            ?: session.parameters["sessionId"]?.firstOrNull()?.takeIf { it.isNotBlank() }
            ?: session.parameters["session_id"]?.firstOrNull()?.takeIf { it.isNotBlank() }
            ?: java.util.UUID.randomUUID().toString()

    fun allowedOrigin(origin: String?): String? {
        val raw = origin?.takeIf { it.isNotBlank() }
        val cleanHost = raw?.let(::parseHost)
        val isAllowed = cleanHost != null &&
            (cleanHost in setOf("localhost", "::1", "127.0.0.1") || isPrivateIpv4(cleanHost))
        return if (isAllowed) raw else null
    }

    private fun parseHost(origin: String): String? =
        try {
            java.net.URI(origin).host?.lowercase()?.trim('[', ']')
        } catch (_: java.net.URISyntaxException) {
            null
        }

    private fun isPrivateIpv4(host: String): Boolean {
        val parts = host.split(".")
        var allowed = false
        if (parts.size == IPV4_OCTETS) {
            val a = parts[0].toIntOrNull()
            val b = parts[1].toIntOrNull()
            allowed = a != null && b != null && (
                a == RFC1918_10 ||
                    (a == RFC1918_192 && b == RFC1918_168) ||
                    (a == RFC1918_172 && b in RFC1918_172_MIN..RFC1918_172_MAX)
                )
        }
        return allowed
    }
}
