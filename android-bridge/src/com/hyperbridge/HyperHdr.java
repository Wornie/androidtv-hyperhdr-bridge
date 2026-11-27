package com.hyperbridge;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;

/** HyperHDR access: discovery, JSON-RPC control (HTTP) and the flatbuffers image stream. */
final class HyperHdr {
    private final Config cfg;
    private volatile String host;            // resolved HyperHDR address
    private Socket flat;                      // flatbuffers stream socket (capture thread only)
    private OutputStream flatOut;
    private long lastDiscovery;
    /** False while the tvled arbiter wants no TV picture stream (Alexa off / colour while the TV is on). */
    volatile boolean streamAllowed = true;

    HyperHdr(Config cfg) { this.cfg = cfg; }

    String host() { return host; }

    // ---------------------------------------------------------------- discovery

    /** Returns a working HyperHDR host, discovering it if needed. Null if none found. */
    synchronized String ensureHost() {
        if (host != null) return host;
        long now = System.currentTimeMillis();
        if (now - lastDiscovery < 30_000) return null;          // rate-limit rescans
        lastDiscovery = now;
        host = discover();
        if (host != null) { Log.i("HyperHDR at " + host); cfg.writeCache(host); }
        else Log.w("HyperHDR not found");
        return host;
    }

    /** Forget the current host (after a failure) so the next call rediscovers. */
    synchronized void invalidate() { host = null; }

    synchronized void forceRediscover() { host = null; lastDiscovery = 0; }

    private String discover() {
        // 1. explicit host from config
        if (!"auto".equalsIgnoreCase(cfg.host)) {
            for (String h : cfg.host.split(",")) if (isHyperHdr(h.trim())) return h.trim();
            Log.w("configured host(s) " + cfg.host + " not answering; falling back to auto");
        }
        // 2. last known good address
        String cached = cfg.readCache();
        if (cached != null && isHyperHdr(cached)) return cached;
        // 3. scan the local /24 for the flatbuffers port, then confirm via JSON-RPC
        for (String prefix : localPrefixes()) {
            String found = scan(prefix);
            if (found != null) return found;
        }
        return null;
    }

    private static List<String> localPrefixes() {
        List<String> out = new ArrayList<>();
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp() || ni.isLoopback()) continue;
                for (InetAddress a : Collections.list(ni.getInetAddresses())) {
                    if (a instanceof Inet4Address && !a.isLoopbackAddress()) {
                        String ip = a.getHostAddress();
                        String p = ip.substring(0, ip.lastIndexOf('.') + 1);
                        if (!out.contains(p)) out.add(p);
                    }
                }
            }
        } catch (Exception e) { Log.w("interfaces: " + e); }
        return out;
    }

    private String scan(String prefix) {
        ExecutorService pool = Executors.newFixedThreadPool(32);
        try {
            List<Future<String>> fs = new ArrayList<>();
            for (int i = 1; i < 255; i++) {
                final String ip = prefix + i;
                fs.add(pool.submit(() -> portOpen(ip, cfg.flatPort, 400) ? ip : null));
            }
            for (Future<String> f : fs) {
                String ip = f.get();
                if (ip != null && isHyperHdr(ip)) return ip;
            }
        } catch (Exception e) { Log.w("scan: " + e); }
        finally { pool.shutdownNow(); }
        return null;
    }

    private static boolean portOpen(String ip, int port, int timeoutMs) {
        try (Socket s = new Socket()) { s.connect(new InetSocketAddress(ip, port), timeoutMs); return true; }
        catch (Exception e) { return false; }
    }

    private boolean isHyperHdr(String h) {
        String r = json(h, "{\"command\":\"sysinfo\"}", 1500);
        return r != null && r.contains("\"hyperhdr\"");
    }

    // ---------------------------------------------------------------- JSON-RPC control

    /**
     * Current enabled state of a HyperHDR component from serverinfo, or null if unknown.
     * Used so the bridge only sends componentstate when something actually differs: re-sending
     * LEDDEVICE=true makes HyperHDR re-initialise the LED driver even when it is already on.
     */
    Boolean componentEnabled(String name) {
        String h = ensureHost();
        if (h == null) return null;
        String r = json(h, "{\"command\":\"serverinfo\"}", 2000);
        if (r == null) { invalidate(); return null; }
        java.util.regex.Matcher m = java.util.regex.Pattern
                .compile("\\{\"enabled\":(true|false),\"name\":\"" + name + "\"\\}").matcher(r);
        return m.find() ? Boolean.valueOf(m.group(1)) : null;
    }

    /** Sets a component only if HyperHDR reports a different state. Returns true if a change was sent. */
    boolean ensureComponent(String name, boolean on) {
        Boolean cur = componentEnabled(name);
        if (cur != null && cur == on) return false;
        Log.i("HyperHDR " + name + " " + cur + " -> " + on);
        component(name, on);
        return true;
    }

    /** Report the TV state to the tvled arbiter (same host as HyperHDR). Short timeouts; never blocks long. */
    boolean reportState(String state) {
        String h = host;
        if (h == null || cfg.arbiterPort <= 0) return false;
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + h + ":" + cfg.arbiterPort + "/tvstate").openConnection();
            c.setConnectTimeout(800); c.setReadTimeout(800);
            c.setRequestMethod("POST"); c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            byte[] d = ("{\"state\":\"" + state + "\"}").getBytes(StandardCharsets.UTF_8);
            c.setFixedLengthStreamingMode(d.length);
            try (OutputStream o = c.getOutputStream()) { o.write(d); }
            if (c.getResponseCode() != 200) return false;
            try (InputStream in = c.getInputStream()) {
                byte[] buf = new byte[256]; int n = in.read(buf);
                String r = n > 0 ? new String(buf, 0, n, StandardCharsets.UTF_8).replaceAll("\\s+", "") : "";
                streamAllowed = !r.contains("\"stream\":false");   // arbiter: Alexa off/colour -> don't stream
            }
            return true;
        } catch (Exception e) {
            return false;
        } finally { if (c != null) c.disconnect(); }
    }

    /** Enable/disable a HyperHDR component (e.g. VIDEOGRABBER, LEDDEVICE). Runtime state only (not saved config). */
    boolean component(String name, boolean on) {
        String h = ensureHost();
        if (h == null) return false;
        String r = json(h, "{\"command\":\"componentstate\",\"componentstate\":{\"component\":\"" + name
                + "\",\"state\":" + on + "}}", 2000);
        boolean ok = r != null && r.contains("\"success\":true");
        if (!ok) { Log.w("componentstate " + name + "=" + on + " failed: " + r); if (r == null) invalidate(); }
        return ok;
    }

    private String json(String h, String body, int timeoutMs) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + h + ":" + cfg.jsonPort + "/json-rpc").openConnection();
            c.setConnectTimeout(timeoutMs); c.setReadTimeout(timeoutMs);
            c.setRequestMethod("POST"); c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            byte[] d = body.getBytes(StandardCharsets.UTF_8);
            c.setFixedLengthStreamingMode(d.length);
            try (OutputStream o = c.getOutputStream()) { o.write(d); }
            try (InputStream in = c.getInputStream()) {
                ByteArrayOutputStream bo = new ByteArrayOutputStream();
                byte[] buf = new byte[4096]; int n;
                while ((n = in.read(buf)) > 0 && bo.size() < 65536) bo.write(buf, 0, n);
                return bo.toString("UTF-8").replaceAll("\\s+", "");
            }
        } catch (Exception e) {
            return null;
        } finally { if (c != null) c.disconnect(); }
    }

    // ---------------------------------------------------------------- flatbuffers stream (capture thread)

    boolean streamOpen() { return flat != null; }

    /** Connects and registers. Replies are drained by a daemon thread so the socket never stalls. */
    boolean openStream() {
        closeStream();
        String h = ensureHost();
        if (h == null) return false;
        try {
            Socket s = new Socket();
            s.setTcpNoDelay(true);
            s.connect(new InetSocketAddress(h, cfg.flatPort), 2000);
            flat = s; flatOut = new BufferedOutputStream(s.getOutputStream(), 16384);
            final InputStream in = s.getInputStream();
            Thread drain = new Thread(() -> {
                byte[] buf = new byte[1024];
                try { while (in.read(buf) >= 0) { /* replies discarded */ } } catch (IOException ignored) {}
            }, "hb-reply-drain");
            drain.setDaemon(true); drain.start();
            send(Flat.register(cfg.origin, cfg.priority));
            Log.i("stream open to " + h + ":" + cfg.flatPort + " priority " + cfg.priority);
            return true;
        } catch (IOException e) {
            Log.w("stream open failed: " + e);
            closeStream(); invalidate();
            return false;
        }
    }

    void send(byte[] frame) throws IOException { flatOut.write(frame); flatOut.flush(); }

    /** Clears our priority (so the Kodi capture card shows again); the connection (lease) stays open. */
    void clearPriority() throws IOException {
        send(Flat.clear(cfg.priority));
        send(Flat.register(cfg.origin, cfg.priority));
        Log.i("priority " + cfg.priority + " cleared (connection kept as lease)");
    }

    /** Keeps the idle lease connection inside HyperHDR's flatbuffers timeout (5 s by default). */
    void keepAlive() throws IOException { send(Flat.register(cfg.origin, cfg.priority)); }

    void closeStream() {
        if (flat != null) { try { flat.close(); } catch (IOException ignored) {} }
        flat = null; flatOut = null;
    }
}
