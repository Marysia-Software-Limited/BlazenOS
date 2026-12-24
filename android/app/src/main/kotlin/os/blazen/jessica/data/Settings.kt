package os.blazen.jessica.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.util.Log
import java.security.GeneralSecurityException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

data class Settings(
    val paulUrl: String = "http://192.168.50.102:18100",
    val hasToken: Boolean = false,
    val wakeEnabled: Boolean = true,
    val wakeThreshold: Float = 0.4f,
    val stopByVoice: Boolean = true,
    val freeConversation: Boolean = false,
    val voicePl: String = "",
    val voiceEn: String = "",
    val speechRate: Float = 1f,
    val pitch: Float = 1f,
    val ownerName: String = "",
) {
    fun voiceFor(language: String) = if (language == "en") voiceEn else voicePl
}

/** Settings in SharedPreferences; paul's token is encrypted with a Keystore key. */
class SettingsStore(context: Context) {

    private val prefs = context.getSharedPreferences("jessica", Context.MODE_PRIVATE)

    private val _settings = MutableStateFlow(load())
    val settings: StateFlow<Settings> = _settings.asStateFlow()
    val current: Settings get() = _settings.value

    fun update(change: (Settings) -> Settings) {
        val s = change(current)
        prefs.edit()
            .putString("paul_url", s.paulUrl)
            .putBoolean("wake_enabled", s.wakeEnabled)
            .putFloat("wake_threshold", s.wakeThreshold)
            .putBoolean("stop_by_voice", s.stopByVoice)
            .putBoolean("free_conversation", s.freeConversation)
            .putString("voice_pl", s.voicePl)
            .putString("voice_en", s.voiceEn)
            .putFloat("speech_rate", s.speechRate)
            .putFloat("pitch", s.pitch)
            .putString("owner_name", s.ownerName)
            .apply()
        _settings.value = s
    }

    var token: String?
        get() = prefs.getString(TOKEN, null)?.let(::decrypt)
        set(value) {
            val clean = value?.trim().orEmpty()
            prefs.edit().apply { if (clean.isEmpty()) remove(TOKEN) else putString(TOKEN, encrypt(clean)) }.apply()
            _settings.value = current.copy(hasToken = clean.isNotEmpty())
        }

    private fun load(): Settings {
        val d = Settings()
        return Settings(
            paulUrl = prefs.getString("paul_url", null) ?: d.paulUrl,
            hasToken = prefs.contains(TOKEN),
            wakeEnabled = prefs.getBoolean("wake_enabled", d.wakeEnabled),
            wakeThreshold = prefs.getFloat("wake_threshold", d.wakeThreshold),
            stopByVoice = prefs.getBoolean("stop_by_voice", d.stopByVoice),
            freeConversation = prefs.getBoolean("free_conversation", d.freeConversation),
            voicePl = prefs.getString("voice_pl", null) ?: d.voicePl,
            voiceEn = prefs.getString("voice_en", null) ?: d.voiceEn,
            speechRate = prefs.getFloat("speech_rate", d.speechRate),
            pitch = prefs.getFloat("pitch", d.pitch),
            ownerName = prefs.getString("owner_name", null) ?: d.ownerName,
        )
    }

    private fun encrypt(plain: String): String {
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key()) }
        return Base64.encodeToString(cipher.iv + cipher.doFinal(plain.toByteArray()), Base64.NO_WRAP)
    }

    private fun decrypt(stored: String): String? = try {
        val bytes = Base64.decode(stored, Base64.NO_WRAP)
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes, 0, IV_BYTES))
        String(cipher.doFinal(bytes, IV_BYTES, bytes.size - IV_BYTES))
    } catch (e: GeneralSecurityException) {
        Log.e("JessicaSettings", "stored token cannot be read: ${e.javaClass.simpleName}")
        null
    }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
            init(
                KeyGenParameterSpec.Builder(
                    KEY_ALIAS,
                    KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                )
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build(),
            )
            generateKey()
        }
    }

    private companion object {
        const val TOKEN = "paul_token"
        const val KEYSTORE = "AndroidKeyStore"
        const val KEY_ALIAS = "jessica-paul-token"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
    }
}
