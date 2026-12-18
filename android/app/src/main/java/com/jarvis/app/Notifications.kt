package com.jarvis.app

import android.annotation.SuppressLint
import android.app.Notification
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationChannelCompat
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat

object Notifications {
    const val CH_STATUS = "status"
    const val CH_MSG = "messages"
    const val CH_APPROVAL = "approvals"
    const val STATUS_ID = 1
    const val ACTION_APPROVE = "com.jarvis.app.APPROVE"
    const val ACTION_DENY = "com.jarvis.app.DENY"

    fun createChannels(ctx: Context) {
        NotificationManagerCompat.from(ctx).createNotificationChannelsCompat(
            listOf(
                NotificationChannelCompat.Builder(CH_STATUS, NotificationManagerCompat.IMPORTANCE_LOW)
                    .setName("Connection status").build(),
                NotificationChannelCompat.Builder(CH_MSG, NotificationManagerCompat.IMPORTANCE_DEFAULT)
                    .setName("Messages and reminders").build(),
                NotificationChannelCompat.Builder(CH_APPROVAL, NotificationManagerCompat.IMPORTANCE_HIGH)
                    .setName("Approvals").build(),
            )
        )
    }

    private fun openApp(ctx: Context): PendingIntent = PendingIntent.getActivity(
        ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
    )

    fun status(ctx: Context, text: String): Notification =
        NotificationCompat.Builder(ctx, CH_STATUS)
            .setSmallIcon(R.drawable.ic_stat_jarvis)
            .setContentTitle("Jarvis")
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(openApp(ctx))
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()

    fun updateStatus(ctx: Context, text: String) = post(ctx, STATUS_ID, status(ctx, text))

    fun message(ctx: Context, title: String, text: String) = post(
        ctx, 100 + (System.currentTimeMillis() % 10_000).toInt(),
        NotificationCompat.Builder(ctx, CH_MSG)
            .setSmallIcon(R.drawable.ic_stat_jarvis)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(openApp(ctx))
            .build()
    )

    fun confirmId(id: String) = 5000 + (id.hashCode() and 0xFFF)

    fun confirm(ctx: Context, id: String, question: String, timeoutSec: Long) {
        fun action(act: String, req: Int) = PendingIntent.getBroadcast(
            ctx, req, Intent(ctx, ActionReceiver::class.java).setAction(act).putExtra("id", id),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val base = confirmId(id) * 2
        val n = NotificationCompat.Builder(ctx, CH_APPROVAL)
            .setSmallIcon(R.drawable.ic_stat_jarvis)
            .setContentTitle("Jarvis needs your approval")
            .setContentText("May I $question?")
            .setStyle(NotificationCompat.BigTextStyle().bigText("May I $question?"))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setContentIntent(openApp(ctx))
            .setTimeoutAfter(timeoutSec * 1000 + 2000)
            .addAction(0, "Approve", action(ACTION_APPROVE, base))
            .addAction(0, "Deny", action(ACTION_DENY, base + 1))
            .setAutoCancel(true)
            .build()
        post(ctx, confirmId(id), n)
    }

    fun cancelConfirm(ctx: Context, id: String) = NotificationManagerCompat.from(ctx).cancel(confirmId(id))

    @SuppressLint("MissingPermission")
    private fun post(ctx: Context, id: Int, n: Notification) {
        val nm = NotificationManagerCompat.from(ctx)
        if (nm.areNotificationsEnabled()) runCatching { nm.notify(id, n) }
    }
}
