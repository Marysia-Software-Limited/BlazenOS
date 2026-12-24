package os.blazen.jessica.voice

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import os.blazen.jessica.JessicaApp
import os.blazen.jessica.MainActivity
import os.blazen.jessica.R

/**
 * Keeps the wake-word listener running while the app is not on screen.
 *
 * Android allows a microphone service to start only while the app is
 * visible, so [MainActivity] starts it and it is not restarted by the
 * system (START_NOT_STICKY).
 */
class JessicaForegroundService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var statusJob: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureChannel()
        try {
            startForeground(NOTIFICATION_ID, buildNotification(WakeStatus.OFF), ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } catch (e: RuntimeException) { // SecurityException / ForegroundServiceStartNotAllowedException
            Log.e(TAG, "microphone service refused", e)
            stopSelf()
            return START_NOT_STICKY
        }
        Log.i(TAG, "service started")
        val listener = (application as JessicaApp).wakeListener
        listener.enable()
        if (statusJob == null) {
            statusJob = scope.launch {
                listener.status.collect {
                    getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, buildNotification(it))
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        scope.cancel() // first, so that disabling does not repost the notification
        (application as JessicaApp).wakeListener.disable()
        Log.i(TAG, "service stopped")
        super.onDestroy()
    }

    /** Claims to be listening only while that is true. */
    private fun buildNotification(status: WakeStatus): Notification {
        val (title, text) = when (status) {
            WakeStatus.LISTENING, WakeStatus.PAUSED -> R.string.service_listening_title to R.string.service_listening_text
            WakeStatus.OFF -> R.string.service_starting_title to R.string.service_tap_text
            WakeStatus.NO_ENGINE, WakeStatus.NO_MICROPHONE -> R.string.service_tap_title to R.string.service_tap_text
        }
        val openApp = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle(getString(title))
            .setContentText(getString(text))
            .setContentIntent(openApp)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    private fun ensureChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.service_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        )
        channel.description = getString(R.string.service_channel_description)
        getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
    }

    companion object {
        private const val TAG = "JessicaService"
        private const val CHANNEL_ID = "jessica.listening"
        private const val NOTIFICATION_ID = 17

        /** Start or stop the service to match the settings. Call while the app is visible. */
        fun sync(context: Context) {
            val app = context.applicationContext as JessicaApp
            val intent = Intent(app, JessicaForegroundService::class.java)
            val micGranted = ContextCompat.checkSelfPermission(app, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
            if (app.settings.current.wakeEnabled && micGranted && WakeModels.packaged(app)) {
                app.startForegroundService(intent)
            } else {
                app.stopService(intent)
            }
        }
    }
}
