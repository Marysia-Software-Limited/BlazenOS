package os.blazen.jessica.debug

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import os.blazen.jessica.JessicaApp

/** `make provision`: extras `url` and `token`. The token is never logged. */
class ProvisionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val settings = (context.applicationContext as JessicaApp).settings
        intent.getStringExtra("url")?.takeIf { it.isNotBlank() }?.let { url -> settings.update { it.copy(paulUrl = url) } }
        intent.getStringExtra("token")?.let { settings.token = it }
        Log.i("JessicaDebug", "provisioned: url=${settings.current.paulUrl}, token stored=${settings.current.hasToken}")
    }
}

/** `make say TEXT="…"`: runs a conversation as if the extra `text` had been heard; without it, as if woken. */
class TurnReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val orchestrator = (context.applicationContext as JessicaApp).orchestrator
        val text = intent.getStringExtra("text")
        Log.i("JessicaDebug", if (text == null) "simulated wake" else "injected transcript")
        if (text == null) orchestrator.onWake() else orchestrator.inject(text)
    }
}
