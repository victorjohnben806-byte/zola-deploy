package com.zola.assistant;

import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.view.animation.Animation;
import android.view.animation.ScaleAnimation;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.lang.ref.WeakReference;

/** The incoming-call screen, shown over the lock screen like a normal phone call. The ringtone comes from the call notification. */
public class IncomingCallActivity extends Activity {
    private static WeakReference<IncomingCallActivity> showing = new WeakReference<>(null);

    private String callId;
    private final Handler handler = new Handler(Looper.getMainLooper());

    static void closeIfShowing(String callId) {
        new Handler(Looper.getMainLooper()).post(() -> {
            IncomingCallActivity a = showing.get();
            if (a != null && !a.isFinishing() && (callId == null || callId.equals(a.callId))) a.finish();
        });
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (android.os.Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        } else {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        }
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        load(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        load(intent);
    }

    private void load(Intent intent) {
        callId = intent.getStringExtra("call");
        String reason = intent.getStringExtra("reason");
        showing = new WeakReference<>(this);
        setContentView(build(reason == null || reason.isEmpty() ? "Call" : reason));
        handler.removeCallbacksAndMessages(null);
        handler.postDelayed(this::finish, Zola.RING_MS); // missed: stop showing the call
    }

    private View build(String reason) {
        int dark = Color.parseColor("#0C1019");
        float dp = getResources().getDisplayMetrics().density;

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(dark);

        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.VERTICAL);
        top.setGravity(Gravity.CENTER_HORIZONTAL);
        top.setPadding(0, (int) (96 * dp), 0, 0);

        ImageView face = new ImageView(this);
        face.setImageResource(R.mipmap.ic_launcher);
        face.setClipToOutline(true);
        GradientDrawable round = new GradientDrawable();
        round.setShape(GradientDrawable.OVAL);
        round.setColor(dark);
        face.setBackground(round);
        int faceSize = (int) (112 * dp);
        top.addView(face, new LinearLayout.LayoutParams(faceSize, faceSize));
        ScaleAnimation pulse = new ScaleAnimation(1f, 1.08f, 1f, 1.08f, Animation.RELATIVE_TO_SELF, .5f, Animation.RELATIVE_TO_SELF, .5f);
        pulse.setDuration(900);
        pulse.setRepeatMode(Animation.REVERSE);
        pulse.setRepeatCount(Animation.INFINITE);
        face.startAnimation(pulse);

        TextView name = text("Zola", 34, Color.WHITE, true);
        name.setPadding(0, (int) (24 * dp), 0, 0);
        top.addView(name);
        top.addView(text("is calling you", 16, Color.parseColor("#AEB6C6"), false));
        TextView why = text(reason, 18, Color.WHITE, false);
        why.setPadding((int) (32 * dp), (int) (20 * dp), (int) (32 * dp), 0);
        top.addView(why);
        root.addView(top, new FrameLayout.LayoutParams(-1, -2, Gravity.TOP));

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setGravity(Gravity.CENTER);
        buttons.addView(button("Decline", Color.parseColor("#E5484D"), android.R.drawable.ic_menu_close_clear_cancel, v -> decline()),
                new LinearLayout.LayoutParams(0, -2, 1));
        buttons.addView(button("Answer", Color.parseColor("#30A46C"), android.R.drawable.ic_menu_call, v -> answer()),
                new LinearLayout.LayoutParams(0, -2, 1));
        FrameLayout.LayoutParams bp = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM);
        bp.bottomMargin = (int) (72 * dp);
        root.addView(buttons, bp);
        return root;
    }

    private TextView text(String s, int sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        t.setGravity(Gravity.CENTER);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }

    private View button(String label, int color, int icon, View.OnClickListener click) {
        float dp = getResources().getDisplayMetrics().density;
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER_HORIZONTAL);

        ImageView circle = new ImageView(this);
        GradientDrawable bg = new GradientDrawable();
        bg.setShape(GradientDrawable.OVAL);
        bg.setColor(color);
        circle.setBackground(bg);
        circle.setImageResource(icon);
        circle.setColorFilter(Color.WHITE);
        int pad = (int) (20 * dp);
        circle.setPadding(pad, pad, pad, pad);
        circle.setContentDescription(label);
        circle.setOnClickListener(click);
        int size = (int) (76 * dp);
        box.addView(circle, new LinearLayout.LayoutParams(size, size));

        TextView t = text(label, 15, Color.WHITE, false);
        t.setPadding(0, (int) (10 * dp), 0, 0);
        box.addView(t);
        return box;
    }

    private void answer() {
        CallNotifier.silence(this, callId);
        final Intent open = CallNotifier.answerIntent(this, callId);
        KeyguardManager km = getSystemService(KeyguardManager.class);
        if (km != null && km.isKeyguardLocked()) {
            // Ask for the PIN / fingerprint first, then open Zola (like answering a call and then opening an app)
            km.requestDismissKeyguard(this, new KeyguardManager.KeyguardDismissCallback() {
                @Override public void onDismissSucceeded() { startActivity(open); finish(); }
                @Override public void onDismissCancelled() { startActivity(open); finish(); }
                @Override public void onDismissError() { startActivity(open); finish(); }
            });
        } else {
            startActivity(open);
            finish();
        }
    }

    private void decline() {
        CallNotifier.stop(this, callId);
        finish();
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        if (showing.get() == this) showing = new WeakReference<>(null);
        super.onDestroy();
    }
}
