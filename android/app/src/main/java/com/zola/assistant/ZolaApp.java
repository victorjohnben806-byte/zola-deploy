package com.zola.assistant;

import android.app.Application;

public class ZolaApp extends Application {
    @Override
    public void onCreate() {
        super.onCreate();
        Zola.createChannels(this);
        // Before any push arrives: a call can wake the app from nothing, and Firebase must already be running
        Zola.startFirebase(this);
    }
}
