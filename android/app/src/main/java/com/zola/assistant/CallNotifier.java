package com.zola.assistant;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;

import androidx.core.app.NotificationCompat;
import androidx.core.app.Person;

/**
 * A call from Zola, shown the way Android shows a phone call: a full-screen incoming-call screen (even on the lock
 * screen) with Answer and Decline, and the phone's ringtone playing over and over until she answers, declines,
 * or it times out.
 */
final class CallNotifier {
    private CallNotifier() {}

    static int notificationId(String callId) {
        return ("call:" + callId).hashCode();
    }

    /** Returns true when the call is ringing. */
    static boolean ring(Context c, String callId, String reason) {
        if (callId == null || !callId.matches("a[a-f0-9]{8,32}")) return false;
        if (reason == null || reason.isEmpty()) reason = "Call";
        int nid = notificationId(callId);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;

        PendingIntent answer = PendingIntent.getActivity(c, nid, answerIntent(c, callId), flags);

        Intent decline = new Intent(c, ActionReceiver.class)
                .setAction(ActionReceiver.DECLINE + callId)
                .putExtra("call", callId);
        PendingIntent declinePi = PendingIntent.getBroadcast(c, nid, decline, flags);

        Intent full = new Intent(c, IncomingCallActivity.class)
                .setAction("com.zola.assistant.RING." + callId)
                .putExtra("call", callId)
                .putExtra("reason", reason)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_NO_USER_ACTION);
        PendingIntent fullPi = PendingIntent.getActivity(c, nid + 1, full, flags);

        Person zola = new Person.Builder().setName("Zola").setImportant(true).build();
        NotificationCompat.Builder b = new NotificationCompat.Builder(c, Zola.CH_CALLS)
                .setSmallIcon(R.drawable.ic_stat_zola)
                .setContentTitle("Zola is calling")
                .setContentText(reason)
                .setCategory(NotificationCompat.CATEGORY_CALL)
                .setPriority(NotificationCompat.PRIORITY_MAX)
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .setOngoing(true)
                .setAutoCancel(false)
                .setContentIntent(fullPi)
                .setFullScreenIntent(fullPi, true)
                .setTimeoutAfter(Zola.RING_MS)
                .setStyle(NotificationCompat.CallStyle.forIncomingCall(zola, declinePi, answer));
        Notification n = b.build();
        n.flags |= Notification.FLAG_INSISTENT; // keep ringing until answered, declined or timed out

        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null || !nm.areNotificationsEnabled()) return false;
        try {
            nm.notify(nid, n);
            // Some phones (Itel, Tecno, Infinix...) show a full-screen call as a plain notification. With
            // "Display over other apps" allowed, open the call screen ourselves, like WhatsApp does.
            if (android.provider.Settings.canDrawOverlays(c)) {
                try {
                    c.startActivity(full);
                } catch (Exception e) {
                    android.util.Log.w(Zola.TAG, "Couldn't open the call screen", e);
                }
            }
            return true;
        } catch (SecurityException e) {
            android.util.Log.w(Zola.TAG, "Notifications are off for Zola", e);
            return false;
        }
    }

    /** Opens Zola straight into the call: she hears Zola's message and can talk back. */
    static Intent answerIntent(Context c, String callId) {
        return new Intent(c, MainActivity.class)
                .setAction("com.zola.assistant.ANSWER." + callId)
                .putExtra("url", "/?call=" + callId + "&answer=1")
                .putExtra("stop_call", callId)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
    }

    /** Stop the ringtone (removes the call notification) but leave the call screen alone. */
    static void silence(Context c, String callId) {
        if (callId == null) return;
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm != null) nm.cancel(notificationId(callId));
    }

    /** Stop ringing and close the call screen (answered, declined, or answered on another device). */
    static void stop(Context c, String callId) {
        if (callId == null) return;
        silence(c, callId);
        IncomingCallActivity.closeIfShowing(callId);
    }
}
