package com.example

import android.content.Context
import android.os.Bundle
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.example.ui.theme.MyApplicationTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

private val Ink = Color(0xFF07111E)
private val Panel = Color(0xFF101F30)
private val Cyan = Color(0xFF64E5D3)
private val Muted = Color(0xFF9CB0C3)

data class ChatLine(val role: String, val content: String)

class SecureCredentialStore(context: Context) {
    private val prefs = context.getSharedPreferences("omnis_secure_session", Context.MODE_PRIVATE)
    private val alias = "omnis.mobile.credential.v1"

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = store.getKey(alias, null) as? SecretKey
        if (existing != null) return existing
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(
                alias,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            ).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setRandomizedEncryptionRequired(true)
                .build()
        )
        return generator.generateKey()
    }

    fun save(token: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val encrypted = cipher.doFinal(token.toByteArray(Charsets.UTF_8))
        prefs.edit()
            .putString("credential_iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString("credential_ciphertext", Base64.encodeToString(encrypted, Base64.NO_WRAP))
            .apply()
    }

    fun load(): String? {
        return try {
            val iv = prefs.getString("credential_iv", null) ?: return null
            val payload = prefs.getString("credential_ciphertext", null) ?: return null
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
            String(cipher.doFinal(Base64.decode(payload, Base64.NO_WRAP)), Charsets.UTF_8)
        } catch (_: Exception) {
            clear()
            null
        }
    }

    fun clear() {
        prefs.edit().remove("credential_iv").remove("credential_ciphertext").apply()
    }
}

internal fun buildOmnisHttpClient(): OkHttpClient =
    OkHttpClient.Builder()
        // Tenant bearer credentials must never be replayed through HTTP redirects.
        .followRedirects(false)
        .followSslRedirects(false)
        .callTimeout(45, TimeUnit.SECONDS)
        .connectTimeout(12, TimeUnit.SECONDS)
        .build()

class OmnisApi(baseUrl: String, private val credential: String) {
    private val root = baseUrl.trimEnd('/')
    private val http = buildOmnisHttpClient()
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private suspend fun request(path: String, method: String = "GET", body: JSONObject? = null): JSONObject =
        withContext(Dispatchers.IO) {
            val builder = Request.Builder()
                .url(root + path)
                .header("Authorization", "Bearer $credential")
                .header("Accept", "application/json")
            if (body != null) {
                builder.header("Content-Type", "application/json")
                    .method(method, body.toString().toRequestBody(jsonType))
            } else {
                builder.method(method, null)
            }
            http.newCall(builder.build()).execute().use { response ->
                val raw = response.body?.string().orEmpty()
                if (!response.isSuccessful) {
                    val detail = try { JSONObject(raw).optString("detail", "HTTP ${response.code}") }
                    catch (_: Exception) { "HTTP ${response.code}" }
                    throw IllegalStateException(detail)
                }
                JSONObject(raw)
            }
        }

    suspend fun identity(): JSONObject = request("/v1/identity/me")

    suspend fun conversations(): JSONArray = request("/v1/tenant/assistant/conversations").optJSONArray("conversations") ?: JSONArray()

    suspend fun createConversation(): String {
        val result = request(
            "/v1/tenant/assistant/conversations",
            "POST",
            JSONObject().put("title", "OMNIS Mobile")
        )
        return result.getJSONObject("conversation").getString("conversation_id")
    }

    suspend fun history(id: String): List<ChatLine> {
        val result = request("/v1/tenant/assistant/conversations/$id")
        val array = result.optJSONArray("messages") ?: JSONArray()
        return (0 until array.length()).mapNotNull { index ->
            val item = array.optJSONObject(index) ?: return@mapNotNull null
            ChatLine(item.optString("role"), item.optString("content"))
        }
    }

    suspend fun send(id: String, message: String): String =
        request(
            "/v1/tenant/assistant/conversations/$id/messages",
            "POST",
            JSONObject().put("message", message)
        ).getString("reply")

    suspend fun usage(): JSONObject = request("/v1/tenant/usage")

    suspend fun fetchSource(uri: String, licence: String): JSONObject =
        request(
            "/v1/tenant/source/fetch",
            "POST",
            JSONObject().put("source_uri", uri).put("license", licence)
        )
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { MyApplicationTheme { OmnisApp() } }
    }
}

@Composable
fun OmnisApp() {
    val context = LocalContext.current
    val store = remember { SecureCredentialStore(context) }
    val prefs = remember { context.getSharedPreferences("omnis_mobile", Context.MODE_PRIVATE) }
    val scope = rememberCoroutineScope()

    var baseUrl by remember { mutableStateOf(prefs.getString("base_url", "") ?: "") }
    var credential by remember { mutableStateOf(store.load().orEmpty()) }
    var api by remember { mutableStateOf<OmnisApi?>(null) }
    var identity by remember { mutableStateOf<JSONObject?>(null) }
    var conversationId by remember { mutableStateOf<String?>(null) }
    val messages = remember { mutableStateListOf<ChatLine>() }
    var draft by remember { mutableStateOf("") }
    var sourceUrl by remember { mutableStateOf("") }
    var sourceLicence by remember { mutableStateOf("unspecified") }
    var sourceResult by remember { mutableStateOf("") }
    var usageResult by remember { mutableStateOf("") }
    var notice by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var tab by remember { mutableStateOf("Home") }

    fun disconnect() {
        store.clear()
        prefs.edit().remove("base_url").apply()
        credential = ""
        api = null
        identity = null
        conversationId = null
        messages.clear()
        draft = ""
        sourceUrl = ""
        sourceResult = ""
        usageResult = ""
        sourceLicence = "unspecified"
        tab = "Home"
        notice = "Session disconnected."
    }

    fun connect() {
        scope.launch {
            busy = true
            notice = "Connecting to OMNIS…"
            try {
                val normalized = baseUrl.trim().trimEnd('/')
                val parsed = android.net.Uri.parse(normalized)
                require(parsed.scheme == "https" && !parsed.host.isNullOrBlank() && parsed.userInfo == null && parsed.query == null && parsed.fragment == null) {
                    "Use a valid HTTPS server URL. Plain HTTP is disabled."
                }
                require(credential.isNotBlank()) { "Enter your tenant API credential." }
                val candidate = OmnisApi(normalized, credential.trim())
                val me = candidate.identity()
                val existing = candidate.conversations()
                val id = if (existing.length() > 0) {
                    existing.getJSONObject(0).getString("conversation_id")
                } else {
                    candidate.createConversation()
                }
                val history = candidate.history(id)
                store.save(credential.trim())
                prefs.edit().putString("base_url", normalized).apply()
                api = candidate
                identity = me
                conversationId = id
                messages.clear()
                messages.addAll(history)
                notice = "Secure tenant session established."
                try { usageResult = candidate.usage().toString(2) } catch (_: Exception) { usageResult = "Usage information unavailable." }
            } catch (error: Exception) {
                // A failed replacement login must not leave an older tenant credential
                // or tenant-specific screen data available for the next app launch.
                store.clear()
                prefs.edit().remove("base_url").apply()
                credential = ""
                api = null
                identity = null
                conversationId = null
                messages.clear()
                draft = ""
                sourceUrl = ""
                sourceLicence = "unspecified"
                sourceResult = ""
                usageResult = ""
                tab = "Home"
                notice = error.message ?: "Connection failed."
            } finally {
                busy = false
            }
        }
    }

    fun sendMessage() {
        val client = api ?: return
        val id = conversationId ?: return
        val text = draft.trim()
        if (text.isEmpty() || busy) return
        draft = ""
        scope.launch {
            busy = true
            try {
                val reply = client.send(id, text)
                messages.add(ChatLine("user", text))
                messages.add(ChatLine("assistant", reply))
            } catch (error: Exception) {
                draft = text
                notice = error.message ?: "Message could not be sent."
            } finally {
                busy = false
            }
        }
    }

    fun fetchSource() {
        val client = api ?: return
        scope.launch {
            busy = true
            sourceResult = "Fetching and recording source…"
            try {
                sourceResult = client.fetchSource(sourceUrl.trim(), sourceLicence.trim()).toString(2)
            } catch (error: Exception) {
                sourceResult = error.message ?: "Source acquisition failed."
            } finally {
                busy = false
            }
        }
    }

    Surface(modifier = Modifier.fillMaxSize(), color = Ink) {
        Column(modifier = Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding().padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
                Column {
                    Text("OMNIS", color = Color.White, fontSize = 26.sp, fontWeight = FontWeight.Black, letterSpacing = 3.sp)
                    Text("SOVEREIGN INTELLIGENCE PLATFORM", color = Muted, fontSize = 9.sp, letterSpacing = 1.5.sp)
                }
                if (identity != null) {
                    TextButton(onClick = { disconnect() }) { Text("DISCONNECT", color = Cyan, fontSize = 10.sp) }
                }
            }
            Spacer(Modifier.height(14.dp))

            if (identity == null) {
                Column(
                    modifier = Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState())
                        .background(Panel, RoundedCornerShape(22.dp)).padding(20.dp),
                    verticalArrangement = Arrangement.Center
                ) {
                    Text("Connect your workspace", color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.height(8.dp))
                    Text("Use your OMNIS server URL and a tenant-scoped credential issued by your workspace administrator. The app never asks for a shared server administrator token.", color = Muted, fontSize = 13.sp)
                    Spacer(Modifier.height(20.dp))
                    OutlinedTextField(value = baseUrl, onValueChange = { baseUrl = it }, label = { Text("OMNIS HTTPS server URL") }, placeholder = { Text("https://omnis.example.com") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(value = credential, onValueChange = { credential = it }, label = { Text("Tenant API credential") }, visualTransformation = PasswordVisualTransformation(), singleLine = true, modifier = Modifier.fillMaxWidth())
                    Spacer(Modifier.height(18.dp))
                    Button(onClick = { connect() }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                        Text(if (busy) "CONNECTING…" else "CONNECT SECURELY")
                    }
                    Text("Credentials are encrypted with Android Keystore after successful authentication.", color = Muted, fontSize = 11.sp, modifier = Modifier.padding(top = 14.dp))
                }
            } else {
                Card(colors = CardDefaults.cardColors(containerColor = Panel), modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(14.dp)) {
                        Text("CONNECTED WORKSPACE", color = Cyan, fontSize = 10.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.5.sp)
                        Text(identity?.optString("display_name", "OMNIS member") ?: "OMNIS member", color = Color.White, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
                        Text("${identity?.optString("email", "")} · ${identity?.optString("role", "")}", color = Muted, fontSize = 11.sp)
                    }
                }
                Spacer(Modifier.height(12.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                    listOf("Home", "Assistant", "Research").forEach { item ->
                        FilterChip(selected = tab == item, onClick = { tab = item }, label = { Text(item) })
                    }
                }
                Spacer(Modifier.height(8.dp))
                when (tab) {
                    "Home" -> Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).background(Panel, RoundedCornerShape(18.dp)).padding(16.dp)) {
                        Text("LIVE TENANT USAGE", color = Cyan, fontWeight = FontWeight.Bold, fontSize = 11.sp)
                        Text(usageResult.ifBlank { "Usage data has not been retrieved." }, color = Color.White, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                        Spacer(Modifier.height(16.dp))
                        Text("IDENTITY & PERMISSIONS", color = Cyan, fontWeight = FontWeight.Bold, fontSize = 11.sp)
                        Text(identity?.toString(2) ?: "", color = Color.White, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                    }
                    "Assistant" -> Column(Modifier.weight(1f).fillMaxWidth()) {
                        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).background(Panel, RoundedCornerShape(18.dp)).padding(12.dp)) {
                            if (messages.isEmpty()) Text("Start a conversation with the governed OMNIS assistant. Responses use the server's configured self-hosted free model.", color = Muted, fontSize = 13.sp)
                            messages.forEach { line ->
                                val mine = line.role == "user"
                                Card(
                                    colors = CardDefaults.cardColors(containerColor = if (mine) Color(0xFF173B47) else Color(0xFF17283A)),
                                    modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)
                                ) {
                                    Column(Modifier.padding(12.dp)) {
                                        Text(if (mine) "YOU" else "OMNIS", color = Cyan, fontSize = 9.sp, fontWeight = FontWeight.Bold)
                                        Text(line.content, color = Color.White, fontSize = 14.sp)
                                    }
                                }
                            }
                        }
                        Spacer(Modifier.height(8.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            OutlinedTextField(value = draft, onValueChange = { draft = it }, modifier = Modifier.weight(1f), placeholder = { Text("Message OMNIS…") }, maxLines = 4)
                            Spacer(Modifier.width(8.dp))
                            Button(onClick = { sendMessage() }, enabled = !busy && draft.isNotBlank()) { Text("SEND") }
                        }
                    }
                    else -> Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).background(Panel, RoundedCornerShape(18.dp)).padding(16.dp)) {
                        Text("CONTROLLED INTERNET RESEARCH", color = Cyan, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                        Spacer(Modifier.height(8.dp))
                        Text("Fetch an allowlisted HTTPS source and record a signed acquisition observation in the tenant evidence ledger. This records what OMNIS retrieved; it does not certify publisher claims.", color = Muted, fontSize = 12.sp)
                        Spacer(Modifier.height(14.dp))
                        OutlinedTextField(value = sourceUrl, onValueChange = { sourceUrl = it }, label = { Text("HTTPS source URL") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(value = sourceLicence, onValueChange = { sourceLicence = it }, label = { Text("Declared licence / terms") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        Spacer(Modifier.height(12.dp))
                        Button(onClick = { fetchSource() }, enabled = !busy && sourceUrl.startsWith("https://") && sourceLicence.isNotBlank(), modifier = Modifier.fillMaxWidth()) { Text("FETCH & ATTEST SOURCE") }
                        Spacer(Modifier.height(12.dp))
                        if (sourceResult.isNotBlank()) Text(sourceResult, color = Color.White, fontFamily = FontFamily.Monospace, fontSize = 10.sp)
                    }
                }
            }
            if (notice.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                Text(notice, color = if (notice.contains("failed", true) || notice.contains("unavailable", true)) Color(0xFFFF9D9D) else Cyan, fontSize = 11.sp)
            }
            if (busy) LinearProgressIndicator(modifier = Modifier.fillMaxWidth(), color = Cyan)
        }
    }
}
