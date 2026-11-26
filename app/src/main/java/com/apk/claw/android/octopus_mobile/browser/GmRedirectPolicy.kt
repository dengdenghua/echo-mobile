package com.apk.claw.android.octopus_mobile.browser

import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.io.IOException
import java.net.InetAddress

private const val IPV6_BYTE_LEN = 16
private const val IPV4_BYTE_LEN = 4
private const val IPV6_ULA_MASK = 0xFE
private const val IPV6_ULA_PREFIX = 0xFC
private const val CGNAT_FIRST_OCTET = 100
private const val CGNAT_SECOND_MASK = 0xC0
private const val CGNAT_SECOND_PREFIX = 64
private const val MAX_REDIRECT_HOPS = 5
private const val HTTP_MOVED_PERMANENTLY = 301
private const val HTTP_FOUND = 302
private const val HTTP_SEE_OTHER = 303
private const val HTTP_TEMP_REDIRECT = 307
private const val HTTP_PERM_REDIRECT = 308

private val REDIRECT_CODES = setOf(
    HTTP_MOVED_PERMANENTLY,
    HTTP_FOUND,
    HTTP_SEE_OTHER,
    HTTP_TEMP_REDIRECT,
    HTTP_PERM_REDIRECT,
)
private val POST_TO_GET_CODES = setOf(HTTP_MOVED_PERMANENTLY, HTTP_FOUND)

internal fun isReservedInetAddress(addr: InetAddress): Boolean {
    val standardReserved = addr.isAnyLocalAddress ||
        addr.isLoopbackAddress ||
        addr.isLinkLocalAddress ||
        addr.isSiteLocalAddress ||
        addr.isMulticastAddress
    val bytes = addr.address
    val isIpv6Ula =
        bytes.size == IPV6_BYTE_LEN && (bytes[0].toInt() and IPV6_ULA_MASK) == IPV6_ULA_PREFIX
    val isCgnat = bytes.size == IPV4_BYTE_LEN &&
        bytes[0].toInt() == CGNAT_FIRST_OCTET &&
        (bytes[1].toInt() and CGNAT_SECOND_MASK) == CGNAT_SECOND_PREFIX
    return standardReserved || isIpv6Ula || isCgnat
}

internal data class GmRedirectSpec(
    val initialUrl: String,
    val initialMethod: String,
    val initialData: String?,
    val hop: Int = 0,
)

private fun nextRedirectSpec(spec: GmRedirectSpec, code: Int, loc: String?): GmRedirectSpec {
    if (loc.isNullOrBlank() || spec.hop >= MAX_REDIRECT_HOPS) {
        throw IOException("Too many or empty redirects")
    }
    val nextUrl = spec.initialUrl.toHttpUrl().resolve(loc)?.toString()
        ?: throw IOException("Invalid redirect target")
    val downgradePost = spec.initialMethod == "POST" && code in POST_TO_GET_CODES
    val resetToGet = code == HTTP_SEE_OTHER || downgradePost
    return GmRedirectSpec(
        initialUrl = nextUrl,
        initialMethod = if (resetToGet) "GET" else spec.initialMethod,
        initialData = if (resetToGet) null else spec.initialData,
        hop = spec.hop + 1,
    )
}

internal fun executeWithValidatedRedirects(
    http: OkHttpClient,
    spec: GmRedirectSpec,
    isUrlAllowed: (String) -> Boolean,
    buildReq: (String, String, String?) -> Request,
    onBlocked: () -> Unit,
): Response? {
    var current = spec
    while (true) {
        val resp = http.newCall(buildReq(current.initialUrl, current.initialMethod, current.initialData)).execute()
        val code = resp.code
        if (code !in REDIRECT_CODES) {
            return resp
        }
        val loc = resp.header("Location")
        resp.close()
        val next = nextRedirectSpec(current, code, loc)
        if (!isUrlAllowed(next.initialUrl)) {
            onBlocked()
            return null
        }
        current = next
    }
}
