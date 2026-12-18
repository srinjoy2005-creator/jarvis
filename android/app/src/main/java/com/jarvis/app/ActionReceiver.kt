package com.jarvis.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Approve / Deny buttons on approval notifications. */
class ActionReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        val id = intent.getStringExtra("id") ?: return
        when (intent.action) {
            Notifications.ACTION_APPROVE -> Hub.answer(id, true)
            Notifications.ACTION_DENY -> Hub.answer(id, false)
        }
        Notifications.cancelConfirm(ctx, id)
    }
}
