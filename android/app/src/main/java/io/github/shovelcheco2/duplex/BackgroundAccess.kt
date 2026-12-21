package io.github.shovelcheco2.duplex

import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings

/** System screens that keep battery savers from closing the app; the app can only check the first one. */
object BackgroundAccess {
    fun unrestricted(context: Context): Boolean =
        context.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(context.packageName)

    val isXiaomi: Boolean get() = Build.MANUFACTURER.equals("xiaomi", ignoreCase = true)

    fun openBattery(context: Context) = open(
        context,
        Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${context.packageName}")),
    )

    // MIUI and HyperOS keep autostart in their own security app, with no public intent or way to read it.
    fun openAutostart(context: Context) = open(
        context,
        Intent().setComponent(
            ComponentName("com.miui.securitycenter", "com.miui.permcenter.autostart.AutoStartManagementActivity"),
        ),
    )

    fun openAppDetails(context: Context) = open(context, null)

    private fun open(context: Context, intent: Intent?) {
        val details = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${context.packageName}"))
        try {
            context.startActivity(intent ?: details)
        } catch (e: ActivityNotFoundException) {
            context.startActivity(details)
        } catch (e: SecurityException) {
            context.startActivity(details)
        }
    }
}
