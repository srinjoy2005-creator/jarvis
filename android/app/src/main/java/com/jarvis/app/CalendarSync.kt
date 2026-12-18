package com.jarvis.app

import android.Manifest
import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CalendarContract
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import java.util.TimeZone

/** Reads the phone's calendars (Google Calendar etc.) for Jarvis, and adds Jarvis's events when asked. */
object CalendarSync {
    fun canRead(ctx: Context) = ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CALENDAR) ==
        PackageManager.PERMISSION_GRANTED

    fun canWrite(ctx: Context) = ContextCompat.checkSelfPermission(ctx, Manifest.permission.WRITE_CALENDAR) ==
        PackageManager.PERMISSION_GRANTED

    fun upcoming(ctx: Context, days: Int = 14): JSONArray {
        val out = JSONArray()
        if (!canRead(ctx)) return out
        val now = System.currentTimeMillis()
        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon().also {
            ContentUris.appendId(it, now - 86_400_000L)
            ContentUris.appendId(it, now + days * 86_400_000L)
        }.build()
        val cols = arrayOf(CalendarContract.Instances.EVENT_ID, CalendarContract.Instances.TITLE,
            CalendarContract.Instances.BEGIN, CalendarContract.Instances.END, CalendarContract.Instances.ALL_DAY,
            CalendarContract.Instances.EVENT_LOCATION)
        runCatching {
            ctx.contentResolver.query(uri, cols, null, null, "${CalendarContract.Instances.BEGIN} ASC")?.use { c ->
                while (c.moveToNext() && out.length() < 400) {
                    out.put(JSONObject().put("id", c.getLong(0)).put("title", c.getString(1) ?: "(busy)")
                        .put("start", c.getLong(2)).put("end", c.getLong(3)).put("all_day", c.getInt(4) == 1)
                        .put("location", c.getString(5) ?: ""))
                }
            }
        }
        return out
    }

    /** Insert a Jarvis event into the phone's primary calendar. Returns true on success. */
    fun insert(ctx: Context, e: JSONObject): Boolean {
        if (!canWrite(ctx)) return false
        val calId = runCatching {
            ctx.contentResolver.query(CalendarContract.Calendars.CONTENT_URI,
                arrayOf(CalendarContract.Calendars._ID, CalendarContract.Calendars.IS_PRIMARY,
                    CalendarContract.Calendars.CALENDAR_ACCESS_LEVEL), null, null, null)?.use { c ->
                var fallback = -1L
                var primary = -1L
                while (c.moveToNext()) {
                    if (c.getInt(2) < CalendarContract.Calendars.CAL_ACCESS_CONTRIBUTOR) continue
                    if (fallback < 0) fallback = c.getLong(0)
                    if (c.getInt(1) == 1) primary = c.getLong(0)
                }
                if (primary >= 0) primary else fallback
            } ?: -1L
        }.getOrDefault(-1L)
        if (calId < 0) return false
        val allDay = e.optBoolean("all_day")
        val v = ContentValues().apply {
            put(CalendarContract.Events.CALENDAR_ID, calId)
            put(CalendarContract.Events.TITLE, e.optString("title"))
            put(CalendarContract.Events.DTSTART, e.optLong("start"))
            put(CalendarContract.Events.DTEND, e.optLong("end"))
            put(CalendarContract.Events.ALL_DAY, if (allDay) 1 else 0)
            put(CalendarContract.Events.EVENT_LOCATION, e.optString("location"))
            put(CalendarContract.Events.DESCRIPTION, e.optString("notes"))
            put(CalendarContract.Events.EVENT_TIMEZONE, if (allDay) "UTC" else TimeZone.getDefault().id)
        }
        return runCatching { ctx.contentResolver.insert(CalendarContract.Events.CONTENT_URI, v) != null }.getOrDefault(false)
    }
}
