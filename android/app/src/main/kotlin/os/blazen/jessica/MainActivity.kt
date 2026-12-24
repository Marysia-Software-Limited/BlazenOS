package os.blazen.jessica

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import os.blazen.jessica.ui.HomeScreen
import os.blazen.jessica.ui.PermissionGate
import os.blazen.jessica.ui.SettingsScreen
import os.blazen.jessica.ui.theme.JessicaTheme
import os.blazen.jessica.voice.JessicaForegroundService
import os.blazen.jessica.voice.WakeModels

class MainActivity : ComponentActivity() {

    private val app get() = application as JessicaApp

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val orchestrator = app.orchestrator
        app.reminders.rearm() // a force-stop clears alarms
        val hasWakeModels = WakeModels.packaged(this)

        setContent {
            JessicaTheme {
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background,
                ) {
                    PermissionGate(modifier = Modifier.safeDrawingPadding()) {
                        LaunchedEffect(Unit) { JessicaForegroundService.sync(this@MainActivity) }
                        var showSettings by rememberSaveable { mutableStateOf(false) }
                        val wakeStatus by app.wakeListener.status.collectAsState()
                        if (showSettings) {
                            BackHandler { showSettings = false }
                            SettingsScreen(
                                app = app,
                                wakeStatus = wakeStatus,
                                hasWakeModels = hasWakeModels,
                                onBack = { showSettings = false },
                            )
                        } else {
                            val state by orchestrator.state.collectAsState()
                            val language by orchestrator.language.collectAsState()
                            val pinned by orchestrator.isLanguagePinned.collectAsState()
                            val lastTurn by orchestrator.lastTurn.collectAsState()
                            HomeScreen(
                                state = state,
                                wakeStatus = wakeStatus,
                                hasWakeModels = hasWakeModels,
                                language = language,
                                isPinned = pinned,
                                lastTurn = lastTurn,
                                intentCount = app.core.intentCount(),
                                onTap = orchestrator::tap,
                                onPinLanguage = orchestrator::pinLanguage,
                                onUnpinLanguage = orchestrator::unpinLanguage,
                                onOpenSettings = { showSettings = true },
                            )
                        }
                    }
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        JessicaForegroundService.sync(this)
    }

    override fun onStop() {
        // Without the wake service nobody can hear her in the background: free the mic and speaker.
        if (!app.settings.current.wakeEnabled || !WakeModels.packaged(this)) app.orchestrator.interrupt()
        super.onStop()
    }
}
