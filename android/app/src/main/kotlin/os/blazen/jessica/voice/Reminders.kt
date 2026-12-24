package os.blazen.jessica.voice

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import os.blazen.jessica.JessicaApp
import os.blazen.jessica.MainActivity
import os.blazen.jessica.R
import os.blazen.jessica.brain.Reminders
import os.blazen.jessica.data.Reminder
import os.blazen.jessica.data.ReminderStore

private const val TAG = "JessicaReminders"
private const val EXTRA_ID = "id"

/** Stores reminders and arms one exact alarm for each. */
class DeviceReminders(private val context: Context, private val store: ReminderStore) : Reminders {

    private val alarms = context.getSystemService(AlarmManager::class.java)

    override fun add(text: String, due: ZonedDateTime, language: String): Boolean =
        arm(store.add(text, due.toInstant().toEpochMilli(), language))

    override fun pending(): List<Reminder> = store.pending()

    override fun cancel(id: Int): Boolean {
        val removed = store.remove(id) != null
        alarms.cancel(fire(id))
        return removed
    }

    /** Android forgets alarms at reboot and force-stop. Overdue ones fire at once. */
    fun rearm() {
        val pending = store.pending()
        pending.forEach(::arm)
        if (pending.isNotEmpty()) Log.i(TAG, "armed ${pending.size} reminders")
    }

    /** Returns false when Android only allows an inexact alarm. */
    private fun arm(reminder: Reminder): Boolean {
        val fire = fire(reminder.id)
        val exact = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || alarms.canScheduleExactAlarms()
        if (exact) {
            alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, reminder.dueMs, fire)
        } else {
            alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, reminder.dueMs, fire)
        }
        return exact
    }

    /** The same intent sets and cancels the alarm of a reminder. */
    private fun fire(id: Int): PendingIntent = PendingIntent.getBroadcast(
        context,
        id,
        Intent(context, ReminderReceiver::class.java).putExtra(EXTRA_ID, id),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
}

/** A reminder is due. */
class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as JessicaApp
        val reminder = app.reminderStore.remove(intent.getIntExtra(EXTRA_ID, -1)) ?: return
        val lateS = (System.currentTimeMillis() - reminder.dueMs) / 1000
        Log.i(TAG, "reminder ${reminder.id} fired, $lateS s after its time")
        val text = reminderText(app, reminder)
        try {
            app.startForegroundService(
                Intent(app, ReminderService::class.java)
                    .putExtra(EXTRA_ID, reminder.id)
                    .putExtra(EXTRA_TEXT, text),
            )
        } catch (e: IllegalStateException) { // ForegroundServiceStartNotAllowedException
            Log.w(TAG, "cannot speak from the background, showing a notification", e)
            ReminderNotifications.show(app, reminder.id, text, silent = false)
        }
    }

    private fun reminderText(app: JessicaApp, reminder: Reminder): String {
        val language = reminder.language
        val time = Instant.ofEpochMilli(reminder.dueMs).atZone(ZoneId.systemDefault())
        val clock = "%d:%02d".format(time.hour, time.minute)
        val late = System.currentTimeMillis() - reminder.dueMs > LATE_MS
        return when {
            reminder.text.isEmpty() && late -> app.phrases.text(R.string.reminder_alarm_late, language, clock)
            reminder.text.isEmpty() -> app.phrases.text(R.string.reminder_alarm, language, clock)
            late -> app.phrases.text(R.string.reminder_late, language, clock, reminder.text)
            else -> app.phrases.text(R.string.reminder_due, language, reminder.text)
        }
    }

    internal companion object {
        const val EXTRA_TEXT = "text"
        private const val LATE_MS = 5 * 60_000L
    }
}

/**
 * Speaks due reminders. A foreground service because the process may have been
 * started by the alarm alone; it plays audio only and never opens the microphone.
 */
class ReminderService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var speaking = 0

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent, flags: Int, startId: Int): Int {
        val app = application as JessicaApp
        val id = intent.getIntExtra(EXTRA_ID, 0)
        val text = intent.getStringExtra(ReminderReceiver.EXTRA_TEXT).orEmpty()
        startForeground(
            FOREGROUND_ID,
            ReminderNotifications.build(this, text, silent = true),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK,
        )
        speaking++
        scope.launch {
            val spoken = app.speakReminder(text)
            Log.i(TAG, "reminder $id spoken=$spoken")
            // Stays in the shade as a record; makes a sound only when speech did not.
            ReminderNotifications.show(app, id, text, silent = spoken)
            if (--speaking == 0) stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private companion object {
        const val FOREGROUND_ID = 18
    }
}

/** Re-arms the alarms. Must not touch the microphone: Android forbids it at boot. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        Log.i(TAG, "re-arming after ${intent.action}")
        (context.applicationContext as JessicaApp).reminders.rearm()
    }
}

private object ReminderNotifications {

    private const val CHANNEL = "jessica.reminders"
    private const val FIRST_ID = 1_000

    fun show(context: Context, id: Int, text: String, silent: Boolean) =
        manager(context).notify(FIRST_ID + id, build(context, text, silent))

    fun build(context: Context, text: String, silent: Boolean): Notification {
        val channel = NotificationChannel(
            CHANNEL,
            context.getString(R.string.reminder_channel),
            NotificationManager.IMPORTANCE_HIGH,
        )
        manager(context).createNotificationChannel(channel)
        val open = PendingIntent.getActivity(
            context,
            0,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_popup_reminder)
            .setContentTitle(context.getString(R.string.reminder_channel))
            .setContentText(text)
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setSilent(silent)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
    }

    private fun manager(context: Context) = context.getSystemService(NotificationManager::class.java)
}
