package com.zola.assistant;

import android.app.NotificationManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;

import org.json.JSONObject;

/** Decline on a call, and the buttons on alerts (Done, Snooze, Urgent...). */
public class ActionReceiver extends BroadcastReceiver {
    static final String DECLINE = "com.zola.assistant.DECLINE.";
    static final String ACT = "com.zola.assistant.ACT.";

    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent.getAction();
        if (action == null) return;
        final Context c = context.getApplicationContext();

        if (action.startsWith(DECLINE)) {
            CallNotifier.stop(c, intent.getStringExtra("call"));
            return;
        }

        if (action.startsWith(ACT)) {
            NotificationManager nm = c.getSystemService(NotificationManager.class);
            if (nm != null) nm.cancel(intent.getIntExtra("nid", 0));
            final String act = intent.getStringExtra("act"), choice = intent.getStringExtra("choice");
            final String cookie = Zola.cookie(); // read here, on the main thread
            final PendingResult pending = goAsync();
            new Thread(() -> {
                try {
                    Alerts.note(c, run(act, choice, cookie));
                } finally {
                    pending.finish();
                }
            }).start();
        }
    }

    /** Same requests the website's notification buttons make. */
    private static String run(String actJson, String choice, String cookie) {
        try {
            JSONObject act = new JSONObject(actJson);
            String type = act.optString("type");
            if ("todo".equals(type)) {
                return Zola.requestMessage("POST", "/api/todo/" + Uri.encode(act.optString("kind")) + "/"
                        + Uri.encode(act.optString("id")) + "/" + Uri.encode(choice), null, cookie);
            }
            if ("action".equals(type)) {
                return Zola.requestMessage("POST", "/api/actions/" + Uri.encode(act.optString("id")),
                        new JSONObject().put("decision", choice).toString(), cookie);
            }
        } catch (Throwable ignored) { }
        return "Open Zola to do that.";
    }
}
