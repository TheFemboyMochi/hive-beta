package dev.hive.remote;

import android.content.Context;
import android.content.SharedPreferences;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Shared settings and a tiny HTTP client for talking to Hive. */
final class Hive {
    static final String PREFS = "hive";
    static final String DEFAULT_PORT = "8778";

    private Hive() {}

    static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static String server(Context context) {
        return prefs(context).getString("server", "");
    }

    static String token(Context context) {
        return prefs(context).getString("token", "");
    }

    static boolean watching(Context context) {
        return prefs(context).getBoolean("watch", false);
    }

    /** "192.168.1.5" or "my-pc:8778" or a full URL, as http://host:port with no slash. */
    static String normalize(String raw) {
        String text = raw == null ? "" : raw.trim();
        if (text.isEmpty()) return "";
        if (!text.startsWith("http://") && !text.startsWith("https://")) text = "http://" + text;
        while (text.endsWith("/")) text = text.substring(0, text.length() - 1);
        String rest = text.substring(text.indexOf("://") + 3);
        if (!rest.contains(":") || rest.startsWith("[") && !rest.contains("]:")) {
            text = text + ":" + DEFAULT_PORT;
        }
        return text;
    }

    static final class Response {
        final int status;
        final String body;

        Response(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }

    /** One blocking request with the device token. Call it off the main thread. */
    static Response call(Context context, String method, String path, String json) throws IOException {
        URL url = new URL(server(context) + path);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(30000);
        conn.setRequestMethod(method);
        conn.setRequestProperty("Accept", "application/json");
        String token = token(context);
        if (!token.isEmpty()) conn.setRequestProperty("Authorization", "Bearer " + token);
        if (json != null) {
            byte[] bytes = json.getBytes(StandardCharsets.UTF_8);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setFixedLengthStreamingMode(bytes.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(bytes);
            }
        }
        int status = conn.getResponseCode();
        InputStream in = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
        String body = "";
        if (in != null) {
            try (InputStream stream = in) {
                ByteArrayOutputStream buffer = new ByteArrayOutputStream();
                byte[] chunk = new byte[8192];
                int read;
                while ((read = stream.read(chunk)) != -1) buffer.write(chunk, 0, read);
                body = buffer.toString("UTF-8");
            }
        }
        conn.disconnect();
        return new Response(status, body);
    }
}
