package com.zola.assistant;

import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.webkit.CookieManager;

import com.google.firebase.FirebaseApp;
import com.google.firebase.FirebaseOptions;
import com.google.firebase.messaging.FirebaseMessaging;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Shared bits: the server address, notification channels, Firebase set-up and small web requests. */
final class Zola {
    static final String TAG = "Zola";
    static final String BASE = BuildConfig.BASE_URL;
    static final String HOST = Uri.parse(BASE).getHost();

    // Channel ids carry a version: Android never lets an app change a channel's sound after it is made.
    static final String CH_CALLS = "zola_calls_v1";
    static final String CH_ALERTS = "zola_alerts_v1";
    static final String CH_QUIET = "zola_quiet_v1";

    static final long RING_MS = 45_000;

    private Zola() {}

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("zola", Context.MODE_PRIVATE);
    }

    static void createChannels(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null) return;

        NotificationChannel calls = new NotificationChannel(CH_CALLS, "Calls from Zola", NotificationManager.IMPORTANCE_HIGH);
        calls.setDescription("Rings with your phone's ringtone, like a normal call");
        AudioAttributes ring = new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build();
        // The phone's own ringtone (follows whatever is picked in Settings > Sound)
        calls.setSound(RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE), ring);
        calls.enableVibration(true);
        calls.setVibrationPattern(new long[]{0, 1000, 1000, 1000, 1000});
        calls.setLockscreenVisibility(android.app.Notification.VISIBILITY_PUBLIC);
        nm.createNotificationChannel(calls);

        NotificationChannel alerts = new NotificationChannel(CH_ALERTS, "Alerts", NotificationManager.IMPORTANCE_HIGH);
        alerts.setDescription("Reminders, emails and other things Zola tells you about");
        nm.createNotificationChannel(alerts);

        NotificationChannel quiet = new NotificationChannel(CH_QUIET, "Quiet alerts", NotificationManager.IMPORTANCE_LOW);
        quiet.setDescription("Alerts that arrive without a sound (when only calls should make a sound)");
        nm.createNotificationChannel(quiet);
    }

    // ------------------------------------------------------------ Firebase
    // The Firebase settings come from Zola's server (/app/config), so the app needs no rebuild when they change.

    /** Start Firebase from the settings saved last time. True when it is running. */
    static boolean startFirebase(Context c) {
        try {
            if (!FirebaseApp.getApps(c).isEmpty()) return true;
        } catch (Throwable ignored) { }
        SharedPreferences p = prefs(c);
        String appId = p.getString("fb_app_id", ""), apiKey = p.getString("fb_api_key", ""),
                project = p.getString("fb_project_id", ""), sender = p.getString("fb_sender_id", "");
        if (appId.isEmpty() || apiKey.isEmpty() || project.isEmpty()) return false;
        try {
            FirebaseOptions o = new FirebaseOptions.Builder()
                    .setApplicationId(appId)
                    .setApiKey(apiKey)
                    .setProjectId(project)
                    .setGcmSenderId(sender)
                    .build();
            FirebaseApp.initializeApp(c.getApplicationContext(), o);
            return true;
        } catch (Throwable e) {
            Log.w(TAG, "Firebase didn't start", e);
            return false;
        }
    }

    /** Fetch the Firebase settings, start Firebase, then get this phone's push token and hand it to Zola. */
    static void setUpCallsAsync(Context ctx) {
        final Context c = ctx.getApplicationContext();
        new Thread(() -> {
            try {
                String raw = request("GET", "/app/config", null, null);
                JSONObject fb = raw == null ? null : new JSONObject(raw).optJSONObject("firebase");
                if (fb != null) {
                    SharedPreferences p = prefs(c);
                    boolean changed = !fb.optString("app_id").equals(p.getString("fb_app_id", ""));
                    p.edit().putString("fb_app_id", fb.optString("app_id"))
                            .putString("fb_api_key", fb.optString("api_key"))
                            .putString("fb_project_id", fb.optString("project_id"))
                            .putString("fb_sender_id", fb.optString("sender_id"))
                            .apply();
                    if (changed && !FirebaseApp.getApps(c).isEmpty()) {
                        Log.i(TAG, "Firebase settings changed; they apply after the app restarts");
                    }
                }
            } catch (Throwable e) {
                Log.w(TAG, "Couldn't read Zola's app settings", e);
            }
            new Handler(Looper.getMainLooper()).post(() -> {
                if (!startFirebase(c)) return;
                try {
                    FirebaseMessaging.getInstance().getToken().addOnCompleteListener(t -> {
                        if (t.isSuccessful() && t.getResult() != null) {
                            saveToken(c, t.getResult());
                            registerTokenAsync(c);
                        } else {
                            Log.w(TAG, "No push token", t.getException());
                        }
                    });
                } catch (Throwable e) {
                    Log.w(TAG, "Push token failed", e);
                }
            });
        }).start();
    }

    static void saveToken(Context c, String token) {
        SharedPreferences p = prefs(c);
        if (!token.equals(p.getString("token", ""))) {
            p.edit().putString("token", token).putString("token_sent_for", "").apply();
        }
    }

    /** Tell Zola this phone's push token (needs the signed-in session, so it waits until there is one). */
    static void registerTokenAsync(Context ctx) {
        final Context c = ctx.getApplicationContext();
        final SharedPreferences p = prefs(c);
        final String token = p.getString("token", "");
        final String cookie = cookie();
        if (token.isEmpty() || cookie == null || cookie.isEmpty()) return;
        final String key = Integer.toHexString((token + "|" + cookie).hashCode());
        if (key.equals(p.getString("token_sent_for", ""))) return;
        new Thread(() -> {
            try {
                JSONObject body = new JSONObject().put("token", token).put("platform", "android")
                        .put("model", Build.MANUFACTURER + " " + Build.MODEL);
                if (request("POST", "/api/devices", body.toString(), cookie) != null) {
                    p.edit().putString("token_sent_for", key).apply();
                }
            } catch (Throwable e) {
                Log.w(TAG, "Couldn't register push token", e);
            }
        }).start();
    }

    static String cookie() {
        try {
            return CookieManager.getInstance().getCookie(BASE);
        } catch (Throwable e) {
            return null;
        }
    }

    /** A small request to Zola, signed in with the given cookie (null: not signed in).
     *  Returns the body on success, null on failure. Call off the main thread; read the cookie on the main thread. */
    static String request(String method, String path, String json, String signedInCookie) {
        HttpURLConnection con = null;
        try {
            con = (HttpURLConnection) new URL(BASE + path).openConnection();
            con.setRequestMethod(method);
            con.setConnectTimeout(15_000);
            con.setReadTimeout(30_000);
            con.setRequestProperty("Accept", "application/json");
            con.setRequestProperty("X-Requested-With", "zola");
            if (signedInCookie != null) {
                if (signedInCookie.isEmpty()) return null;
                con.setRequestProperty("Cookie", signedInCookie);
            }
            if (json != null) {
                con.setDoOutput(true);
                con.setRequestProperty("Content-Type", "application/json");
                try (OutputStream os = con.getOutputStream()) {
                    os.write(json.getBytes(StandardCharsets.UTF_8));
                }
            }
            int code = con.getResponseCode();
            InputStream in = code < 400 ? con.getInputStream() : con.getErrorStream();
            String body = read(in);
            if (code >= 400) {
                Log.w(TAG, method + " " + path + " -> " + code);
                return null;
            }
            return body;
        } catch (Throwable e) {
            Log.w(TAG, method + " " + path + " failed", e);
            return null;
        } finally {
            if (con != null) con.disconnect();
        }
    }

    /** Like request(), but returns Zola's message (or a short failure note) for showing to the user. */
    static String requestMessage(String method, String path, String json, String cookie) {
        if (cookie == null || cookie.isEmpty()) return "Open Zola and sign in, then try again.";
        String body = request(method, path, json, cookie);
        if (body == null) return "Couldn't reach Zola. Open Zola and try again.";
        try {
            String m = new JSONObject(body).optString("message", "");
            return m.isEmpty() ? "Done." : m;
        } catch (Throwable e) {
            return "Done.";
        }
    }

    private static String read(InputStream in) throws java.io.IOException {
        if (in == null) return "";
        try (InputStream s = in; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = s.read(buf)) > 0) out.write(buf, 0, n);
            return out.toString("UTF-8");
        }
    }

    // ------------------------------------------------------------ loudspeaker
    /** During live voice, send Zola's voice to the loudspeaker (or the earpiece), as she picked. */
    static void applySpeaker(Context c) {
        boolean on = prefs(c).getBoolean("speaker", true);
        AudioManager am = c.getSystemService(AudioManager.class);
        if (am == null) return;
        try {
            if (Build.VERSION.SDK_INT >= 31) {
                if (on) {
                    for (AudioDeviceInfo d : am.getAvailableCommunicationDevices()) {
                        if (d.getType() == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER) {
                            am.setCommunicationDevice(d);
                            break;
                        }
                    }
                } else {
                    am.clearCommunicationDevice();
                }
            } else {
                am.setSpeakerphoneOn(on);
            }
        } catch (Throwable e) {
            Log.w(TAG, "Speaker switch failed", e);
        }
    }
}
