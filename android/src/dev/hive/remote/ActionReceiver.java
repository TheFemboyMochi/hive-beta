package dev.hive.remote;

import android.app.Notification;
import android.app.NotificationManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

import org.json.JSONObject;

/** "Allow once" and "Deny" on an approval notification, answered without opening the app. */
public class ActionReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        final String job = intent.getStringExtra("job");
        final String decision = intent.getStringExtra("decision");
        if (job == null || decision == null) return;
        final PendingResult pending = goAsync();
        new Thread(() -> {
            String message;
            try {
                String body = new JSONObject().put("decision", decision).toString();
                Hive.Response response = Hive.call(context, "POST", "/api/jobs/" + job.replaceAll("[^A-Za-z0-9_-]", "") + "/approval", body);
                if (response.status == 200) message = "yes".equals(decision) ? "Allowed." : "Denied.";
                else message = "Hive said: " + new JSONObject(response.body).optString("error", "HTTP " + response.status);
            } catch (Exception error) {
                message = "Could not reach Hive.";
            }
            NotificationManager nm = context.getSystemService(NotificationManager.class);
            nm.notify(job.hashCode(), new Notification.Builder(context, WatchService.CHANNEL_ALERTS)
                    .setSmallIcon(R.drawable.ic_stat)
                    .setContentTitle("Hive Remote")
                    .setContentText(message)
                    .setTimeoutAfter(6000)
                    .setAutoCancel(true)
                    .build());
            pending.finish();
        }).start();
    }
}
