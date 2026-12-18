package com.jarvis.app

import android.app.Notification
import android.content.ComponentName
import android.content.Context
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import org.json.JSONObject

/**
 * Forwards your phone's notifications (WhatsApp, SMS, calls, Gmail…) to Jarvis on the PC, which sorts
 * them by importance. One-time codes and silent/ongoing notifications are never sent.
 */
class PhoneNotifications : NotificationListenerService() {
    private val secret = Regex(
        "\\b(otp|one[- ]time|verification code|security code|passcode|login code|\\d{4,8} is your)\\b",
        RegexOption.IGNORE_CASE
    )
    private val skipPackages = setOf("android", "com.android.systemui", "com.jarvis.app",
        "com.google.android.apps.wellbeing", "com.android.providers.downloads")

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val prefs = JarvisApp.instance.prefs
        if (!prefs.forwardNotifications || !prefs.paired) return
        val n = sbn.notification ?: return
        if (sbn.packageName in skipPackages || sbn.isOngoing) return
        if (n.flags and Notification.FLAG_GROUP_SUMMARY != 0) return
        val extras = n.extras ?: return
        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
        val text = (extras.getCharSequence(Notification.EXTRA_BIG_TEXT)
            ?: extras.getCharSequence(Notification.EXTRA_TEXT))?.toString().orEmpty()
        if (title.isBlank() && text.isBlank()) return
        if (secret.containsMatchIn("$title $text")) return
        val label = runCatching {
            packageManager.getApplicationLabel(packageManager.getApplicationInfo(sbn.packageName, 0)).toString()
        }.getOrDefault(sbn.packageName)
        Hub.sendPhoneNotification(
            JSONObject().put("app", label).put("package", sbn.packageName).put("title", title.take(200))
                .put("text", text.take(1500)).put("ts", sbn.postTime)
        )
    }

    companion object {
        fun hasAccess(ctx: Context): Boolean {
            val flat = Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners") ?: return false
            val me = ComponentName(ctx, PhoneNotifications::class.java).flattenToString()
            return flat.split(":").any { it == me }
        }
    }
}
