package os.blazen.jessica.ui

import android.annotation.SuppressLint
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import os.blazen.jessica.JessicaApp
import os.blazen.jessica.R
import os.blazen.jessica.brain.BrainException
import os.blazen.jessica.data.Settings
import os.blazen.jessica.voice.JessicaForegroundService
import os.blazen.jessica.voice.RecogniserKind
import os.blazen.jessica.voice.VoiceOption
import os.blazen.jessica.voice.WakeStatus

/** Paul's address and token, wake word, recogniser in use, voice, and the two test buttons. */
@Composable
fun SettingsScreen(app: JessicaApp, wakeStatus: WakeStatus, hasWakeModels: Boolean, onBack: () -> Unit) {
    val settings by app.settings.settings.collectAsState()
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        TextButton(onClick = onBack) { Text(stringResource(R.string.settings_back)) }
        Text(stringResource(R.string.settings_title), style = MaterialTheme.typography.titleLarge)
        PaulSection(app, settings)
        HorizontalDivider()
        WakeSection(app, settings, wakeStatus, hasWakeModels)
        HorizontalDivider()
        SpeechSection(app, settings)
    }
}

@Composable
private fun PaulSection(app: JessicaApp, settings: Settings) {
    val scope = rememberCoroutineScope()
    var url by remember(settings.paulUrl) { mutableStateOf(settings.paulUrl) }
    var token by remember { mutableStateOf("") }
    var status by remember { mutableStateOf<Int?>(null) }

    fun save() {
        app.settings.update { it.copy(paulUrl = url.trim()) }
        if (token.isNotBlank()) app.settings.token = token
        token = ""
    }

    OutlinedTextField(
        value = url,
        onValueChange = { url = it },
        label = { Text(stringResource(R.string.settings_paul_url)) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
        modifier = Modifier.fillMaxWidth(),
    )
    OutlinedTextField(
        value = token,
        onValueChange = { token = it },
        label = { Text(stringResource(R.string.settings_paul_token)) },
        supportingText = {
            Text(stringResource(if (settings.hasToken) R.string.settings_token_saved else R.string.settings_token_missing))
        },
        singleLine = true,
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
        modifier = Modifier.fillMaxWidth(),
    )
    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Button(onClick = ::save) { Text(stringResource(R.string.settings_save)) }
        OutlinedButton(
            onClick = {
                save()
                status = R.string.paul_checking
                scope.launch { status = paulStatus(app.paul.check()) }
            },
        ) { Text(stringResource(R.string.settings_test_paul)) }
    }
    status?.let { Text(stringResource(it)) }
}

@StringRes
private fun paulStatus(problem: BrainException.Reason?): Int = when (problem) {
    null -> R.string.paul_ok
    BrainException.Reason.UNREACHABLE, BrainException.Reason.TIMEOUT -> R.string.paul_unreachable
    BrainException.Reason.UNAUTHORIZED -> R.string.paul_unauthorized
    BrainException.Reason.SERVER -> R.string.paul_error
}

@Composable
private fun WakeSection(app: JessicaApp, settings: Settings, status: WakeStatus, hasModels: Boolean) {
    WakeIndicator(status, hasModels)
    LabelledSwitch(R.string.settings_wake, settings.wakeEnabled) { on ->
        app.settings.update { it.copy(wakeEnabled = on) }
        JessicaForegroundService.sync(app)
    }
    SettingSlider(R.string.settings_wake_threshold, settings.wakeThreshold, 0.2f..0.95f) { value ->
        app.settings.update { it.copy(wakeThreshold = value) }
        app.wakeListener.restart()
    }
    LabelledSwitch(R.string.settings_voice_stop, settings.stopByVoice) { on ->
        app.settings.update { it.copy(stopByVoice = on) }
    }
    LabelledSwitch(R.string.settings_free_conversation, settings.freeConversation) { on ->
        app.settings.update { it.copy(freeConversation = on) }
    }
    BatteryRow()
}

/** Samsung and stock Android put apps to sleep; the system dialog opens only when the user taps. */
@SuppressLint("BatteryLife") // an always-listening assistant is what the exemption is for
@Composable
private fun BatteryRow() {
    val context = LocalContext.current
    val power = remember { context.getSystemService(PowerManager::class.java) }
    var exempt by remember { mutableStateOf(power.isIgnoringBatteryOptimizations(context.packageName)) }
    val systemScreen = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        exempt = power.isIgnoringBatteryOptimizations(context.packageName)
    }
    Text(stringResource(if (exempt) R.string.settings_battery_exempt else R.string.settings_battery_limited))
    if (!exempt) {
        OutlinedButton(
            onClick = {
                systemScreen.launch(
                    Intent(
                        android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:${context.packageName}"),
                    ),
                )
            },
        ) { Text(stringResource(R.string.settings_battery_open)) }
    }
}

@Composable
private fun SpeechSection(app: JessicaApp, settings: Settings) {
    val kind by app.asr.kind.collectAsState()
    val language by app.orchestrator.language.collectAsState()
    val voiceInUse by app.tts.voice.collectAsState()
    var voices by remember { mutableStateOf(emptyList<VoiceOption>()) }
    LaunchedEffect(language) { voices = app.tts.voices(language) }
    var menuOpen by remember { mutableStateOf(false) }

    val kindText = when (kind) {
        RecogniserKind.UNKNOWN -> R.string.recogniser_unknown
        RecogniserKind.ON_DEVICE -> R.string.recogniser_on_device
        RecogniserKind.DEFAULT -> R.string.recogniser_default
        RecogniserKind.UNAVAILABLE -> R.string.recogniser_unavailable
    }
    Text(stringResource(R.string.settings_recogniser, stringResource(kindText)))

    val auto = stringResource(R.string.settings_voice_auto)
    val chosen = settings.voiceFor(language).ifEmpty { voiceInUse?.let { "$auto ($it)" } ?: auto }
    OutlinedButton(onClick = { menuOpen = true }) { Text(stringResource(R.string.settings_voice, chosen)) }
    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
        for (name in listOf("") + voices.map { it.name }) {
            DropdownMenuItem(
                text = { Text(name.ifEmpty { auto }) },
                onClick = {
                    menuOpen = false
                    app.settings.update { if (language == "en") it.copy(voiceEn = name) else it.copy(voicePl = name) }
                },
            )
        }
    }
    SettingSlider(R.string.settings_rate, settings.speechRate, 0.5f..2f) { value ->
        app.settings.update { it.copy(speechRate = value) }
    }
    SettingSlider(R.string.settings_pitch, settings.pitch, 0.5f..1.5f) { value ->
        app.settings.update { it.copy(pitch = value) }
    }
    Button(
        onClick = { app.orchestrator.announce(app.phrases.text(R.string.reply_test_voice, language)) },
    ) { Text(stringResource(R.string.settings_test_voice)) }
}

@Composable
private fun LabelledSwitch(@StringRes label: Int, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .toggleable(value = checked, role = Role.Switch, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(stringResource(label), modifier = Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = null)
    }
}

/** Saves only when the finger is lifted. */
@Composable
private fun SettingSlider(
    @StringRes label: Int,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    onChange: (Float) -> Unit,
) {
    var shown by remember(value) { mutableFloatStateOf(value) }
    Column {
        Text(stringResource(label, shown))
        Slider(
            value = shown,
            onValueChange = { shown = it },
            onValueChangeFinished = { onChange(shown) },
            valueRange = range,
        )
    }
}
