package dev.hive.remote;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Hive Remote. The screens live on the computer (Hive serves them), so this
 * activity is a connect screen, a WebView, and a small bridge that hands the
 * device token to the background watcher.
 */
public class MainActivity extends Activity {
    private static final int BG = Color.parseColor("#0c0b0a");
    private static final int TEXT = Color.parseColor("#e9e2d6");
    private static final int DIM = Color.parseColor("#a2978a");
    private static final int AMBER = Color.parseColor("#f0b172");
    private static final int LINE = Color.parseColor("#2a2520");

    private WebView web;
    private String pendingSession = "";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        pendingSession = sessionFrom(getIntent());
        if (Hive.server(this).isEmpty()) showConnect("");
        else showWeb();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String session = sessionFrom(intent);
        if (!session.isEmpty() && web != null) {
            web.evaluateJavascript("location.hash = " + jsString("#s/" + session), null);
        }
    }

    private static String sessionFrom(Intent intent) {
        String session = intent == null ? null : intent.getStringExtra("session");
        return session == null ? "" : session.replaceAll("[^A-Za-z0-9_-]", "");
    }

    private static String jsString(String value) {
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'";
    }

    // -- connect screen --------------------------------------------------

    private void showConnect(String message) {
        if (web != null) {
            web.destroy();
            web = null;
        }
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        box.setBackgroundColor(BG);
        int pad = dp(28);
        box.setPadding(pad, dp(90), pad, pad);

        TextView title = new TextView(this);
        title.setText("H I V E");
        title.setTextColor(AMBER);
        title.setTextSize(30);
        title.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        title.setGravity(Gravity.CENTER);
        box.addView(title);

        TextView hint = new TextView(this);
        hint.setText(message.isEmpty()
                ? "On your computer, open Hive, then Settings, Phone, and turn the phone app on. Type the address it shows."
                : message);
        hint.setTextColor(DIM);
        hint.setTextSize(15);
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(0, dp(18), 0, dp(22));
        box.addView(hint);

        final EditText address = new EditText(this);
        address.setHint("192.168.1.20:8778");
        address.setHintTextColor(Color.parseColor("#6c6257"));
        address.setTextColor(TEXT);
        address.setSingleLine(true);
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setImeOptions(EditorInfo.IME_ACTION_GO);
        address.setGravity(Gravity.CENTER);
        address.setTypeface(Typeface.MONOSPACE);
        address.setBackground(rounded(Color.parseColor("#12100d"), LINE));
        address.setPadding(dp(14), dp(14), dp(14), dp(14));
        String previous = Hive.prefs(this).getString("last_server", "");
        if (!previous.isEmpty()) address.setText(previous.replace("http://", ""));
        box.addView(address, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        Button go = new Button(this);
        go.setText("Connect");
        go.setAllCaps(false);
        go.setTextColor(AMBER);
        go.setTextSize(16);
        go.setBackground(rounded(Color.parseColor("#2a1f14"), Color.parseColor("#c98d55")));
        LinearLayout.LayoutParams goParams = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(52));
        goParams.topMargin = dp(14);
        box.addView(go, goParams);

        View.OnClickListener connect = v -> {
            String server = Hive.normalize(address.getText().toString());
            if (server.isEmpty()) return;
            Hive.prefs(this).edit().putString("server", server).putString("last_server", server).apply();
            showWeb();
        };
        go.setOnClickListener(connect);
        address.setOnEditorActionListener((v, action, event) -> {
            connect.onClick(v);
            return true;
        });
        setContentView(box);
    }

    // -- the Hive page ---------------------------------------------------

    private void showWeb() {
        final String server = Hive.server(this);
        web = new WebView(this);
        web.setBackgroundColor(BG);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        web.addJavascriptInterface(new Bridge(), "HiveApp");
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                if (url.toString().startsWith(server)) return false;
                // Links in replies open in the real browser, never inside the bridge.
                startActivity(new Intent(Intent.ACTION_VIEW, url));
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showConnect("Could not reach Hive at " + server.replace("http://", "")
                            + ". Is the computer on, Hive running, and the phone app turned on in Settings, Phone?");
                }
            }
        });
        String url = server + "/";
        if (!pendingSession.isEmpty()) {
            url += "#s/" + pendingSession;
            pendingSession = "";
        }
        web.loadUrl(url);
        setContentView(web);
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) {
            web.onResume();
            web.evaluateJavascript("window.hiveResume && window.hiveResume()", null);
        }
    }

    @Override
    protected void onPause() {
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (web != null) web.destroy();
        super.onDestroy();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable rounded(int fill, int stroke) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(fill);
        shape.setStroke(dp(1), stroke);
        shape.setCornerRadius(dp(10));
        return shape;
    }

    /** What the page may ask of the phone. Nothing here reads phone data. */
    private final class Bridge {
        @JavascriptInterface
        public void setAuth(String origin, String token) {
            // Only accept a token for the computer this app connected to.
            if (origin == null || !origin.equals(Hive.server(MainActivity.this))) return;
            Hive.prefs(MainActivity.this).edit().putString("token", token == null ? "" : token).apply();
            if (token == null || token.isEmpty()) setWatch(false);
        }

        @JavascriptInterface
        public boolean isWatching() {
            return Hive.watching(MainActivity.this);
        }

        @JavascriptInterface
        public void setWatch(boolean on) {
            Hive.prefs(MainActivity.this).edit().putBoolean("watch", on).apply();
            runOnUiThread(() -> {
                if (on && Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
                }
                Intent service = new Intent(MainActivity.this, WatchService.class);
                if (on) startForegroundService(service);
                else stopService(service);
            });
        }

        @JavascriptInterface
        public void changeServer() {
            runOnUiThread(() -> {
                setWatch(false);
                Hive.prefs(MainActivity.this).edit().remove("server").remove("token").apply();
                showConnect("");
            });
        }
    }
}
