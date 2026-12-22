package com.zola.assistant;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.app.NotificationManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** Zola itself: the website, inside an app that can ring like a phone. */
public class MainActivity extends Activity {
    private static final int REQ_FILE = 11, REQ_MEDIA = 12, REQ_NOTIFY = 13;

    private WebView web;
    private boolean pageReady;
    private ValueCallback<Uri[]> fileCallback;
    private PermissionRequest pendingMedia;
    private final Handler handler = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.parseColor("#0C1019"));

        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#0C1019"));
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false); // Zola can speak on a call without a tap first
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true);
        s.setUserAgentString(s.getUserAgentString() + " ZolaAndroid/" + BuildConfig.VERSION_NAME);

        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);

        web.addJavascriptInterface(new Bridge(), "ZolaApp");
        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.setDownloadListener((url, userAgent, contentDisposition, mimeType, length) -> download(url, userAgent, contentDisposition, mimeType));

        boolean handled = handle(getIntent());
        if (!handled) {
            if (savedInstanceState != null) web.restoreState(savedInstanceState);
            else web.loadUrl(Zola.BASE + "/");
        }

        askForNotifications();
        Zola.setUpCallsAsync(this);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handle(intent);
    }

    /** Links into the app: sign-in hand-back, answering a call, tapping an alert. */
    private boolean handle(Intent intent) {
        if (intent == null) return false;
        String stop = intent.getStringExtra("stop_call");
        if (stop != null) CallNotifier.stop(this, stop);

        Uri data = intent.getData();
        if (data != null && "zola".equals(data.getScheme()) && "signin".equals(data.getHost())) {
            String code = data.getQueryParameter("code");
            if (code != null && code.matches("[A-Za-z0-9_\\-]{20,100}")) {
                web.loadUrl(Zola.BASE + "/app/claim?code=" + Uri.encode(code));
                return true;
            }
        }
        String url = intent.getStringExtra("url");
        if (url != null && url.startsWith("/")) {
            intent.removeExtra("url"); // don't reopen it on rotation
            open(url);
            return true;
        }
        return false;
    }

    /** Go to a Zola link. If Zola is already open, it switches there without reloading the page. */
    private void open(String path) {
        if (!pageReady) {
            web.loadUrl(Zola.BASE + path);
            return;
        }
        String js = "(function(){if(window.zolaOpen){zolaOpen(" + JSONObject.quote(path) + ");return 'ok'}return 'no'})()";
        web.evaluateJavascript(js, v -> {
            if (!"\"ok\"".equals(v)) web.loadUrl(Zola.BASE + path);
        });
    }

    private void openOutside(Uri uri) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "No app can open that link.", Toast.LENGTH_SHORT).show();
        }
    }

    /** Google doesn't allow signing in inside apps like this, so sign-in happens in the browser and comes back. */
    private void signInOutside() {
        openOutside(Uri.parse(Zola.BASE + "/app/link"));
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
            Uri u = req.getUrl();
            String scheme = u.getScheme() == null ? "" : u.getScheme();
            if (scheme.equals("https") || scheme.equals("http")) {
                String host = u.getHost() == null ? "" : u.getHost();
                if (host.equals(Zola.HOST)) {
                    if ("/login".equals(u.getPath())) {
                        signInOutside();
                        return true;
                    }
                    return false; // Zola's own pages stay in the app
                }
                if (host.equals("accounts.google.com")) {
                    signInOutside();
                    return true;
                }
                openOutside(u);
                return true;
            }
            try {
                if (scheme.equals("intent")) {
                    Intent i = Intent.parseUri(u.toString(), Intent.URI_INTENT_SCHEME);
                    i.addCategory(Intent.CATEGORY_BROWSABLE);
                    i.setComponent(null);
                    i.setSelector(null);
                    startActivity(i);
                } else {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                }
            } catch (Exception e) {
                Log.w(Zola.TAG, "Couldn't open " + scheme + " link", e);
            }
            return true;
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            Uri u = Uri.parse(url);
            pageReady = Zola.HOST.equals(u.getHost());
            CookieManager.getInstance().flush();
            Zola.registerTokenAsync(MainActivity.this);
            if (pageReady && !askToRunInBackground()) askForCallScreen();
        }
    }

    private class Chrome extends WebChromeClient {
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            runOnUiThread(() -> {
                Uri origin = request.getOrigin();
                if (origin == null || !Zola.HOST.equals(origin.getHost())) {
                    request.deny();
                    return;
                }
                List<String> need = new ArrayList<>();
                for (String r : request.getResources()) {
                    if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r) && !has(Manifest.permission.RECORD_AUDIO))
                        need.add(Manifest.permission.RECORD_AUDIO);
                    if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(r) && !has(Manifest.permission.CAMERA))
                        need.add(Manifest.permission.CAMERA);
                }
                if (need.isEmpty()) {
                    grant(request);
                } else {
                    if (pendingMedia != null) pendingMedia.deny();
                    pendingMedia = request;
                    requestPermissions(need.toArray(new String[0]), REQ_MEDIA);
                }
            });
        }

        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (fileCallback != null) fileCallback.onReceiveValue(null);
            fileCallback = callback;
            try {
                Intent pick = params.createIntent();
                if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) pick.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                startActivityForResult(pick, REQ_FILE);
            } catch (ActivityNotFoundException e) {
                fileCallback = null;
                return false;
            }
            return true;
        }
    }

    private boolean has(String permission) {
        return checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    private void grant(PermissionRequest request) {
        List<String> ok = new ArrayList<>();
        boolean audio = false;
        for (String r : request.getResources()) {
            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r) && has(Manifest.permission.RECORD_AUDIO)) {
                ok.add(r);
                audio = true;
            } else if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(r) && has(Manifest.permission.CAMERA)) {
                ok.add(r);
            }
        }
        if (ok.isEmpty()) {
            request.deny();
            return;
        }
        request.grant(ok.toArray(new String[0]));
        if (audio) {
            // The microphone turns on "call mode", which uses the earpiece; switch to the loudspeaker if she wants it
            handler.postDelayed(() -> Zola.applySpeaker(this), 300);
            handler.postDelayed(() -> Zola.applySpeaker(this), 1500);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == REQ_MEDIA && pendingMedia != null) {
            PermissionRequest r = pendingMedia;
            pendingMedia = null;
            grant(r);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_FILE || fileCallback == null) return;
        Uri[] result = null;
        if (resultCode == RESULT_OK && data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                result = new Uri[clip.getItemCount()];
                for (int i = 0; i < clip.getItemCount(); i++) result[i] = clip.getItemAt(i).getUri();
            } else if (data.getData() != null) {
                result = new Uri[]{data.getData()};
            }
        }
        fileCallback.onReceiveValue(result);
        fileCallback = null;
    }

    private void download(String url, String userAgent, String disposition, String mime) {
        try {
            String name = URLUtil.guessFileName(url, disposition, mime);
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url))
                    .setMimeType(mime)
                    .addRequestHeader("User-Agent", userAgent)
                    .setTitle(name)
                    .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null) r.addRequestHeader("Cookie", cookie);
            DownloadManager dm = getSystemService(DownloadManager.class);
            if (dm != null) {
                dm.enqueue(r);
                Toast.makeText(this, "Downloading " + name, Toast.LENGTH_SHORT).show();
            }
        } catch (Exception e) {
            openOutside(Uri.parse(url));
        }
    }

    /** Phones (Itel especially) stop apps that run in the background, and then Zola's calls can't ring.
     *  Once signed in, explain that and open the setting. Asks again after each update while it's still off. */
    private boolean askToRunInBackground() {
        String cookie = Zola.cookie();
        if (cookie == null || cookie.isEmpty()) return true; // not signed in yet: ask nothing
        PowerManager pm = getSystemService(PowerManager.class);
        if (pm == null || pm.isIgnoringBatteryOptimizations(getPackageName())) return false;
        String asked = "asked_battery_" + BuildConfig.VERSION_CODE;
        if (Zola.prefs(this).getBoolean(asked, false)) return false;
        Zola.prefs(this).edit().putBoolean(asked, true).apply();
        new android.app.AlertDialog.Builder(this)
                .setTitle("Let Zola ring when your phone is asleep")
                .setMessage("Your phone stops apps running in the background to save battery, and then Zola's calls "
                        + "can't ring. On the next screen, tap Allow.\n\nIf your phone has an Auto-start or "
                        + "Phone Master setting, turn on Auto-start for Zola there too.")
                .setPositiveButton("Continue", (d, w) -> {
                    try {
                        startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                Uri.parse("package:" + getPackageName())));
                    } catch (Exception e) {
                        try {
                            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                    Uri.parse("package:" + getPackageName())));
                        } catch (Exception ignored) { }
                    }
                })
                .setNegativeButton("Not now", null)
                .show();
        return true;
    }

    /** Itel and similar phones show a full-screen call as a plain notification unless Zola may "display over
     *  other apps". Explain once per version, then open that setting. */
    private void askForCallScreen() {
        if (Settings.canDrawOverlays(this)) return;
        String asked = "asked_overlay_" + BuildConfig.VERSION_CODE;
        if (Zola.prefs(this).getBoolean(asked, false)) return;
        Zola.prefs(this).edit().putBoolean(asked, true).apply();
        new android.app.AlertDialog.Builder(this)
                .setTitle("Show Zola's calls full screen")
                .setMessage("Your phone shows Zola's calls as a plain notification. To get the full call screen with "
                        + "Answer and Decline, turn on \"Display over other apps\" (sometimes called \"Appear on top\") "
                        + "for Zola on the next screen.")
                .setPositiveButton("Continue", (d, w) -> {
                    try {
                        startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName())));
                    } catch (Exception e) {
                        try {
                            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName())));
                        } catch (Exception ignored) { }
                    }
                })
                .setNegativeButton("Not now", null)
                .show();
    }

    private void askForNotifications() {
        if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS)) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFY);
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        super.onDestroy();
    }

    // ------------------------------------------------------------ what Zola's page can ask the app
    private class Bridge {
        @JavascriptInterface
        public String version() {
            return BuildConfig.VERSION_NAME;
        }

        /** What's set up for calls on this phone, for Settings > Calls. */
        @JavascriptInterface
        public String status() {
            Context c = MainActivity.this;
            JSONObject o = new JSONObject();
            try {
                NotificationManager nm = c.getSystemService(NotificationManager.class);
                PowerManager pm = c.getSystemService(PowerManager.class);
                o.put("version", BuildConfig.VERSION_NAME);
                o.put("notifications", nm != null && nm.areNotificationsEnabled());
                o.put("full_screen", Build.VERSION.SDK_INT < 34 || (nm != null && nm.canUseFullScreenIntent()));
                o.put("battery", pm != null && pm.isIgnoringBatteryOptimizations(c.getPackageName()));
                o.put("overlay", Settings.canDrawOverlays(c));
                o.put("push", !Zola.prefs(c).getString("token", "").isEmpty());
            } catch (Exception ignored) { }
            return o.toString();
        }

        /** Open the phone setting that fixes something: notifications, full_screen, battery, or sound. */
        @JavascriptInterface
        public void openSetting(String which) {
            runOnUiThread(() -> {
                String pkg = getPackageName();
                Intent i;
                if ("battery".equals(which)) {
                    i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + pkg));
                } else if ("full_screen".equals(which) && Build.VERSION.SDK_INT >= 34) {
                    i = new Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, Uri.parse("package:" + pkg));
                } else if ("overlay".equals(which)) {
                    i = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + pkg));
                } else if ("sound".equals(which)) {
                    i = new Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, pkg).putExtra(Settings.EXTRA_CHANNEL_ID, Zola.CH_CALLS);
                } else if ("app".equals(which)) {
                    i = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + pkg));
                } else {
                    i = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, pkg);
                }
                try {
                    startActivity(i);
                } catch (Exception e) {
                    try {
                        startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + pkg)));
                    } catch (Exception ignored) { }
                }
            });
        }

        /** Loudspeaker or earpiece for Zola's voice during live voice. */
        @JavascriptInterface
        public void setSpeaker(boolean on) {
            Zola.prefs(MainActivity.this).edit().putBoolean("speaker", on).apply();
            runOnUiThread(() -> Zola.applySpeaker(MainActivity.this));
        }
    }
}
