package os.blazen.jessica.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import os.blazen.jessica.R
import os.blazen.jessica.voice.JessicaState
import os.blazen.jessica.voice.Turn
import os.blazen.jessica.voice.WakeStatus

/**
 * Visual contract:
 *   - One large mic button. Tap to start a turn, tap again to interrupt.
 *   - State badge above it (Idle / Listening / Thinking / Speaking / Error).
 *   - Last interaction below it (transcript + reply).
 *   - Wake-word indicator under the greeting.
 *   - Language toggle (PL / EN) and settings at the bottom.
 */
@Composable
fun HomeScreen(
    state: JessicaState,
    wakeStatus: WakeStatus,
    hasWakeModels: Boolean,
    language: String,
    isPinned: Boolean,
    lastTurn: Turn?,
    intentCount: Long,
    onTap: () -> Unit,
    onPinLanguage: (String) -> Unit,
    onUnpinLanguage: () -> Unit,
    onOpenSettings: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(
            text = stringResource(R.string.home_greeting),
            style = MaterialTheme.typography.titleLarge,
        )
        Text(
            text = stringResource(R.string.home_status_intents, intentCount),
            style = MaterialTheme.typography.bodyMedium,
        )
        WakeIndicator(wakeStatus, hasWakeModels)
        Spacer(Modifier.height(12.dp))
        StateBadge(state = state)
        MicButton(state = state, onTap = onTap)
        Spacer(Modifier.height(8.dp))
        LastTurnPanel(
            lastTurn = lastTurn,
            wakeWorks = wakeStatus == WakeStatus.LISTENING || wakeStatus == WakeStatus.PAUSED,
        )
        Spacer(Modifier.weight(1f))
        LanguageToggle(
            language = language,
            isPinned = isPinned,
            onPinLanguage = onPinLanguage,
            onUnpinLanguage = onUnpinLanguage,
        )
        TextButton(onClick = onOpenSettings) {
            Text(stringResource(R.string.settings_open))
        }
    }
}

/** Says whether the wake word works right now, and if not, why. */
@Composable
internal fun WakeIndicator(status: WakeStatus, hasModels: Boolean) {
    val text = when {
        !hasModels -> stringResource(R.string.wake_unavailable, stringResource(R.string.wake_no_models))
        status == WakeStatus.NO_ENGINE ->
            stringResource(R.string.wake_unavailable, stringResource(R.string.wake_no_engine))
        status == WakeStatus.NO_MICROPHONE ->
            stringResource(R.string.wake_unavailable, stringResource(R.string.wake_no_mic))
        status == WakeStatus.LISTENING -> stringResource(R.string.wake_listening)
        status == WakeStatus.PAUSED -> stringResource(R.string.wake_paused)
        else -> stringResource(R.string.wake_off)
    }
    val active = status == WakeStatus.LISTENING
    Text(
        text = (if (active) "● " else "○ ") + text,
        style = MaterialTheme.typography.titleSmall,
        color = if (active) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun StateBadge(state: JessicaState) {
    val (key, tone) = when (state) {
        JessicaState.Idle -> R.string.state_idle to MaterialTheme.colorScheme.onSurfaceVariant
        is JessicaState.Listening -> R.string.state_listening to MaterialTheme.colorScheme.primary
        is JessicaState.Thinking -> R.string.state_thinking to MaterialTheme.colorScheme.tertiary
        is JessicaState.Speaking -> R.string.state_speaking to MaterialTheme.colorScheme.primary
        is JessicaState.FollowUp -> R.string.state_follow_up to MaterialTheme.colorScheme.primary
        is JessicaState.Error -> R.string.state_error to MaterialTheme.colorScheme.error
    }
    Text(
        text = stringResource(key),
        color = tone,
        style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.SemiBold,
    )
    val partial = when (state) {
        is JessicaState.Listening -> state.partial
        is JessicaState.FollowUp -> state.partial
        else -> ""
    }
    if (partial.isNotBlank()) {
        Text(
            text = partial,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    } else if (state is JessicaState.Error) {
        Text(
            text = state.reason,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
    }
}

@Composable
private fun MicButton(state: JessicaState, onTap: () -> Unit) {
    val labelRes = when (state) {
        JessicaState.Idle -> R.string.button_listen
        is JessicaState.Listening, is JessicaState.FollowUp, is JessicaState.Thinking -> R.string.button_cancel
        is JessicaState.Speaking -> R.string.button_interrupt
        is JessicaState.Error -> R.string.button_busy
    }
    val container = when (state) {
        is JessicaState.Listening, is JessicaState.FollowUp -> MaterialTheme.colorScheme.primary
        is JessicaState.Speaking -> MaterialTheme.colorScheme.secondary
        else -> MaterialTheme.colorScheme.primaryContainer
    }
    Surface(
        shape = CircleShape,
        color = container,
        modifier = Modifier.size(160.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Button(
                onClick = onTap,
                shape = CircleShape,
                colors = ButtonDefaults.buttonColors(containerColor = container),
                modifier = Modifier.size(160.dp),
            ) {
                Text(stringResource(labelRes))
            }
        }
    }
}

@Composable
private fun LastTurnPanel(lastTurn: Turn?, wakeWorks: Boolean) {
    if (lastTurn == null) {
        Text(
            text = stringResource(if (wakeWorks) R.string.home_listen_hint else R.string.home_tap_hint),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium,
        )
        return
    }
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(
            text = stringResource(R.string.last_turn_you, lastTurn.transcript),
            style = MaterialTheme.typography.bodyMedium,
        )
        Text(
            text = stringResource(R.string.last_turn_jessica, lastTurn.reply),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.primary,
        )
    }
}

@Composable
private fun LanguageToggle(
    language: String,
    isPinned: Boolean,
    onPinLanguage: (String) -> Unit,
    onUnpinLanguage: () -> Unit,
) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        Text(
            text = stringResource(
                if (isPinned) R.string.language_pinned else R.string.language_auto,
                language.uppercase(),
            ),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            TextButton(onClick = { onPinLanguage("pl") }) {
                Text(stringResource(R.string.language_pl))
            }
            TextButton(onClick = { onPinLanguage("en") }) {
                Text(stringResource(R.string.language_en))
            }
            TextButton(onClick = onUnpinLanguage) {
                Text(stringResource(R.string.language_auto_button))
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Previews
// ---------------------------------------------------------------------------

@Preview(showBackground = true, locale = "pl")
@Composable
private fun HomeScreenPreviewPlIdle() {
    HomeScreen(
        state = JessicaState.Idle,
        wakeStatus = WakeStatus.LISTENING,
        hasWakeModels = true,
        language = "pl",
        isPinned = false,
        lastTurn = null,
        intentCount = 8,
        onTap = {},
        onPinLanguage = {},
        onUnpinLanguage = {},
        onOpenSettings = {},
    )
}

@Preview(showBackground = true, locale = "en")
@Composable
private fun HomeScreenPreviewEnTurn() {
    HomeScreen(
        state = JessicaState.Idle,
        wakeStatus = WakeStatus.LISTENING,
        hasWakeModels = true,
        language = "en",
        isPinned = true,
        lastTurn = Turn("what time is it", "It's 2:05 PM.", "en"),
        intentCount = 8,
        onTap = {},
        onPinLanguage = {},
        onUnpinLanguage = {},
        onOpenSettings = {},
    )
}
