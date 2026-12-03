package dev.hive.remote;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Map;
import java.util.Set;

/**
 * Watches Hive while the phone is in a pocket: one small request every
 * 15 seconds, a notification when a turn needs a yes (with Allow and Deny
 * buttons) and when a turn finishes. Runs only while "alerts" is on.
 */
public class WatchService extends Service {
    static final String CHANNEL_STATUS = "watch";
    static final String CHANNEL_ALERTS = "alerts";
    private static final int ONGOING_ID = 1;
    private static final long PERIOD_MS = 15000;

    private volatile boolean running;
    private Thread worker;
    private final Set<String> announced = new HashSet<>();
    private final Map<String, String> runningTitles = new HashMap<>();
    private boolean first = true;

    @Override
    public void onCreate() {
        super.onCreate();
        channels(this);
    }

    static void channels(Context context) {
        NotificationManager nm = context.getSystemService(NotificationManager.class);
        NotificationChannel status = new NotificationChannel(CHANNEL_STATUS, "Watching Hive", NotificationManager.IMPORTANCE_MIN);
        status.setShowBadge(false);
        nm.createNotificationChannel(status);
        NotificationChannel alerts = new NotificationChannel(CHANNEL_ALERTS, "Hive needs you", NotificationManager.IMPORTANCE_HIGH);
        nm.createNotificationChannel(alerts);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Notification ongoing = new Notification.Builder(this, CHANNEL_STATUS)
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle("Watching Hive")
                .setContentText("You get a notification when Hive needs a yes or finishes.")
                .setContentIntent(openApp(this, ""))
                .setOngoing(true)
                .build();
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(ONGOING_ID, ongoing, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(ONGOING_ID, ongoing);
        }
        if (!running) {
            running = true;
            worker = new Thread(this::loop, "hive-watch");
            worker.start();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void loop() {
        while (running) {
            if (!Hive.watching(this) || Hive.token(this).isEmpty()) {
                stopSelf();
                return;
            }
            try {
                Hive.Response response = Hive.call(this, "GET", "/api/remote/activity", null);
                if (response.status == 401) {
                    alert("pair", "Hive Remote was unpaired", "Open the app and pair again with a new code.", "", null);
                    Hive.prefs(this).edit().putBoolean("watch", false).apply();
                    stopSelf();
                    return;
                }
                if (response.status == 200) check(new JSONObject(response.body));
            } catch (Exception ignored) {
                // The computer is asleep or off the network. Try again next round.
            }
            try {
                Thread.sleep(PERIOD_MS);
            } catch (InterruptedException stop) {
                return;
            }
        }
    }

    private void check(JSONObject data) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        JSONArray runningJobs = data.optJSONArray("running");
        Set<String> stillRunning = new HashSet<>();
        if (runningJobs != null) {
            for (int i = 0; i < runningJobs.length(); i++) {
                JSONObject run = runningJobs.optJSONObject(i);
                if (run == null) continue;
                String job = run.optString("job");
                stillRunning.add(job);
                runningTitles.put(job, run.optString("title"));
                JSONObject approval = run.optJSONObject("approval");
                String key = "approval:" + job + ":" + (approval == null ? "" : approval.optString("name") + approval.optJSONObject("args"));
                if (approval != null && announced.add(key)) {
                    StringBuilder detail = new StringBuilder();
                    JSONObject args = approval.optJSONObject("args");
                    if (args != null) {
                        Iterator<String> keys = args.keys();
                        while (keys.hasNext() && detail.length() < 300) {
                            String name = keys.next();
                            detail.append(name).append(": ").append(args.optString(name)).append('\n');
                        }
                    }
                    alert(job, "Hive wants to run " + approval.optString("name"),
                            run.optString("title") + "\n" + detail.toString().trim(),
                            run.optString("session"), job);
                }
            }
        }
        // A job we saw running that is gone now has finished.
        JSONArray finished = data.optJSONArray("finished");
        if (finished != null && !first) {
            for (int i = 0; i < finished.length(); i++) {
                JSONObject done = finished.optJSONObject(i);
                if (done == null) continue;
                String job = done.optString("job");
                if (runningTitles.containsKey(job) && !stillRunning.contains(job) && announced.add("done:" + job)) {
                    nm.cancel(job.hashCode());
                    boolean ok = "done".equals(done.optString("status"));
                    String text = ok ? done.optString("reply") : done.optString("error", "The turn did not finish.");
                    alert("done:" + job, (ok ? "Hive finished: " : "Hive stopped: ") + done.optString("title"),
                            text, done.optString("session"), null);
                    runningTitles.remove(job);
                }
            }
        }
        runningTitles.keySet().retainAll(merge(stillRunning, finished));
        first = false;
    }

    private static Set<String> merge(Set<String> running, JSONArray finished) {
        Set<String> keep = new HashSet<>(running);
        if (finished != null) {
            for (int i = 0; i < finished.length(); i++) {
                JSONObject done = finished.optJSONObject(i);
                if (done != null) keep.add(done.optString("job"));
            }
        }
        return keep;
    }

    private void alert(String key, String title, String text, String session, String approvalJob) {
        Notification.Builder builder = new Notification.Builder(this, CHANNEL_ALERTS)
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(openApp(this, session))
                .setAutoCancel(true)
                .setColor(0xFFF0B172);
        if (approvalJob != null) {
            builder.addAction(new Notification.Action.Builder(null, "Allow once", decide(approvalJob, "yes")).build());
            builder.addAction(new Notification.Action.Builder(null, "Deny", decide(approvalJob, "no")).build());
        }
        getSystemService(NotificationManager.class).notify(approvalJob != null ? approvalJob.hashCode() : key.hashCode(), builder.build());
    }

    private PendingIntent decide(String job, String decision) {
        Intent intent = new Intent(this, ActionReceiver.class)
                .putExtra("job", job)
                .putExtra("decision", decision);
        int code = (job + decision).hashCode();
        return PendingIntent.getBroadcast(this, code, intent, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    static PendingIntent openApp(Context context, String session) {
        Intent intent = new Intent(context, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra("session", session == null ? "" : session);
        int code = session == null ? 0 : session.hashCode();
        return PendingIntent.getActivity(context, code, intent, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }
}
