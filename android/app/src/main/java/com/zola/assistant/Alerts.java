package com.zola.assistant;

import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;

import androidx.core.app.NotificationCompat;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Map;

/** Ordinary alerts from Zola (reminders, emails, to-dos), with their Done / Snooze style buttons. */
final class Alerts {
    private Alerts() {}

    static void show(Context c, Map<String, String> d) {
        String title = d.get("title"), body = d.get("body"), url = d.get("url"), tag = d.get("tag");
        if (title == null || title.isEmpty()) title = "Zola";
        if (body == null) body = "";
        if (url == null || !url.startsWith("/")) url = "/";
        if (tag == null || tag.isEmpty()) tag = String.valueOf(System.currentTimeMillis());
        boolean silent = "1".equals(d.get("silent"));
        int nid = ("alert:" + tag).hashCode();
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;

        Intent open = new Intent(c, MainActivity.class)
                .setAction("com.zola.assistant.OPEN." + tag)
                .putExtra("url", url)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);

        NotificationCompat.Builder b = new NotificationCompat.Builder(c, silent ? Zola.CH_QUIET : Zola.CH_ALERTS)
                .setSmallIcon(R.drawable.ic_stat_zola)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
                .setAutoCancel(true)
                .setPriority(silent ? NotificationCompat.PRIORITY_LOW : NotificationCompat.PRIORITY_HIGH)
                .setContentIntent(PendingIntent.getActivity(c, nid, open, flags));

        // Buttons work without opening Zola, like on the website's notifications
        String act = d.get("act"), actions = d.get("actions");
        if (act != null && actions != null) {
            try {
                JSONArray list = new JSONArray(actions);
                for (int i = 0; i < Math.min(2, list.length()); i++) {
                    JSONObject a = list.getJSONObject(i);
                    String choice = a.optString("action"), label = a.optString("title", choice);
                    if (choice.isEmpty()) continue;
                    Intent press = new Intent(c, ActionReceiver.class)
                            .setAction(ActionReceiver.ACT + tag + "." + choice)
                            .putExtra("act", act)
                            .putExtra("choice", choice)
                            .putExtra("nid", nid);
                    b.addAction(0, label, PendingIntent.getBroadcast(c, nid + 1 + i, press, flags));
                }
            } catch (Throwable ignored) { }
        }

        post(c, nid, b);
    }

    static void note(Context c, String text) {
        NotificationCompat.Builder b = new NotificationCompat.Builder(c, Zola.CH_QUIET)
                .setSmallIcon(R.drawable.ic_stat_zola)
                .setContentTitle("Zola")
                .setContentText(text)
                .setAutoCancel(true)
                .setTimeoutAfter(15_000);
        post(c, "zola-ack".hashCode(), b);
    }

    private static void post(Context c, int nid, NotificationCompat.Builder b) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null) return;
        try {
            nm.notify(nid, b.build());
        } catch (SecurityException e) {
            android.util.Log.w(Zola.TAG, "Notifications are off for Zola", e);
        }
    }
}
