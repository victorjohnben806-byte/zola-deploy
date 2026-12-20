package com.zola.assistant;

import androidx.annotation.NonNull;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

import java.util.Map;

/** Pushes from Zola's server: "call" rings like a phone call, "call_end" stops it, "alert" is a normal notification. */
public class ZolaMessagingService extends FirebaseMessagingService {

    @Override
    public void onNewToken(@NonNull String token) {
        Zola.saveToken(this, token);
        Zola.registerTokenAsync(this);
    }

    @Override
    public void onMessageReceived(@NonNull RemoteMessage message) {
        Map<String, String> d = message.getData();
        String type = d.get("type");
        if ("call".equals(type)) {
            CallNotifier.ring(this, d.get("call"), d.get("reason"));
        } else if ("call_end".equals(type)) {
            CallNotifier.stop(this, d.get("call"));
        } else if ("alert".equals(type)) {
            Alerts.show(this, d);
        }
    }
}
