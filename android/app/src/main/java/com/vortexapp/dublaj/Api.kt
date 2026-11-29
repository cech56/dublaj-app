package com.vortexapp.dublaj

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

class ApiException(val code: Int, message: String) : IOException(message)

/** Supabase login + DUB LAJ API calls. All functions block; call them off the main thread. */
class Api(private val context: Context) {
    private val prefs = context.getSharedPreferences("session", Context.MODE_PRIVATE)
    private val apiUrl = BuildConfig.API_URL.trimEnd('/')
    private val supabaseUrl = BuildConfig.SUPABASE_URL.trimEnd('/')
    private val anonKey = BuildConfig.SUPABASE_ANON_KEY

    val isConfigured get() = supabaseUrl.isNotEmpty() && anonKey.isNotEmpty()
    val isLoggedIn get() = prefs.getString("access_token", null) != null
    val email get() = prefs.getString("email", "") ?: ""
    val userId get() = prefs.getString("user_id", "") ?: ""

    /** Same value the server expects in obfuscatedExternalAccountId. */
    val accountHash: String
        get() = MessageDigest.getInstance("SHA-256").digest(userId.toByteArray())
            .joinToString("") { "%02x".format(it) }

    fun login(email: String, password: String) {
        val body = JSONObject().put("email", email).put("password", password)
        saveSession(supabase("token?grant_type=password", body), email)
    }

    /** Returns true when the account is ready, false when e-mail confirmation is needed. */
    fun signUp(email: String, password: String): Boolean {
        val body = JSONObject().put("email", email).put("password", password)
        val result = supabase("signup", body)
        if (!result.has("access_token")) return false
        saveSession(result, email)
        return true
    }

    fun logout() = prefs.edit().clear().apply()

    fun wallet(): JSONObject = authed("GET", "/api/wallet")

    fun verifyPurchase(productId: String, token: String): JSONObject =
        authed("POST", "/api/billing/google-play/verify",
            JSONObject().put("product_id", productId).put("purchase_token", token))

    fun job(jobId: String): JSONObject = request("GET", "$apiUrl/api/jobs/$jobId", null, null)

    fun downloadUrl(path: String) = if (path.startsWith("http")) path else apiUrl + path

    fun uploadVideo(uri: Uri): JSONObject = withRefresh { token -> upload(uri, token) }

    private fun upload(uri: Uri, token: String): JSONObject {
        val name = fileName(uri)
        val boundary = "----dublaj" + System.nanoTime()
        val connection = (URL("$apiUrl/api/jobs/auto").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            doOutput = true
            connectTimeout = 30_000
            readTimeout = 600_000
            setChunkedStreamingMode(1024 * 1024)
            setRequestProperty("Authorization", "Bearer $token")
            setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
        }
        connection.outputStream.use { out ->
            out.write(("--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"$name\"\r\n" +
                "Content-Type: application/octet-stream\r\n\r\n").toByteArray())
            context.contentResolver.openInputStream(uri)?.use { it.copyTo(out, 1024 * 1024) }
                ?: throw IOException("Video açılamadı.")
            out.write("\r\n--$boundary--\r\n".toByteArray())
        }
        return read(connection)
    }

    private fun fileName(uri: Uri): String {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) {
                val name = it.getString(0)
                if (!name.isNullOrBlank()) return name.replace("\"", "")
            }
        }
        return "video.mp4"
    }

    private fun authed(method: String, path: String, body: JSONObject? = null): JSONObject =
        withRefresh { token -> request(method, apiUrl + path, body, mapOf("Authorization" to "Bearer $token")) }

    private fun withRefresh(call: (String) -> JSONObject): JSONObject {
        val token = prefs.getString("access_token", null) ?: throw ApiException(401, "Önce giriş yap.")
        return try {
            call(token)
        } catch (e: ApiException) {
            if (e.code != 401) throw e
            refresh()
            call(prefs.getString("access_token", null)!!)
        }
    }

    private fun refresh() {
        val refreshToken = prefs.getString("refresh_token", null) ?: throw ApiException(401, "Oturum süresi doldu, tekrar giriş yap.")
        try {
            saveSession(supabase("token?grant_type=refresh_token", JSONObject().put("refresh_token", refreshToken)), email)
        } catch (e: ApiException) {
            logout()
            throw ApiException(401, "Oturum süresi doldu, tekrar giriş yap.")
        }
    }

    private fun saveSession(result: JSONObject, email: String) {
        prefs.edit()
            .putString("access_token", result.getString("access_token"))
            .putString("refresh_token", result.optString("refresh_token"))
            .putString("user_id", result.getJSONObject("user").getString("id"))
            .putString("email", email)
            .apply()
    }

    private fun supabase(path: String, body: JSONObject): JSONObject {
        if (!isConfigured) throw ApiException(0, "Uygulama ayarları eksik (Supabase).")
        return request("POST", "$supabaseUrl/auth/v1/$path", body, mapOf("apikey" to anonKey))
    }

    private fun request(method: String, url: String, body: JSONObject?, headers: Map<String, String>?): JSONObject {
        val connection = (URL(url).openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = 30_000
            readTimeout = 60_000
            setRequestProperty("Accept", "application/json")
            headers?.forEach { (k, v) -> setRequestProperty(k, v) }
        }
        if (body != null) {
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json")
            connection.outputStream.use { it.write(body.toString().toByteArray()) }
        }
        return read(connection)
    }

    private fun read(connection: HttpURLConnection): JSONObject {
        val code = connection.responseCode
        val stream = if (code in 200..299) connection.inputStream else connection.errorStream
        val text = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
        connection.disconnect()
        val json = runCatching { JSONObject(text) }.getOrDefault(JSONObject())
        if (code !in 200..299) {
            val detail = json.opt("detail")
            val message = when (detail) {
                is String -> detail
                is JSONObject -> detail.optString("message")
                else -> json.optString("error_description", json.optString("msg", ""))
            }.ifBlank { "Sunucu hatası ($code)." }
            throw ApiException(code, message)
        }
        return json
    }
}
