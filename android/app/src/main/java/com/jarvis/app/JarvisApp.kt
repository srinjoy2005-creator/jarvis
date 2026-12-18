package com.jarvis.app

import android.app.Application

class JarvisApp : Application() {
    lateinit var prefs: Prefs
        private set
    val speaker by lazy { Speaker(this) }
    @Volatile var foreground = false

    override fun onCreate() {
        super.onCreate()
        instance = this
        prefs = Prefs(this)
        Hub.init(this)
        Notifications.createChannels(this)
    }

    companion object {
        lateinit var instance: JarvisApp
            private set
    }
}
