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
    private InputStream flatIn;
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

    /** Report the TV state (+ foreground app) to the tvled arbiter (same host as HyperHDR by default). Never blocks long. */
    boolean reportState(String state, String app) {
        String h = cfg.arbiterHost.isEmpty() ? host : cfg.arbiterHost;   // default: tvled runs with HyperHDR
        if (h == null || cfg.arbiterPort <= 0) return false;
        String r = http(h, cfg.arbiterPort, "/tvstate",
                "{\"state\":\"" + state + "\",\"app\":\"" + app.replace("\"", "") + "\"}", 800);
        if (r == null) return false;
        streamAllowed = !r.replaceAll("\\s+", "").contains("\"stream\":false");   // arbiter: Alexa off/colour -> don't stream
        return true;
    }

    private String json(String h, String body, int timeoutMs) {
        String r = http(h, cfg.jsonPort, "/json-rpc", body, timeoutMs);
        return r == null ? null : r.replaceAll("\\s+", "");
    }

    /**
     * Minimal HTTP/1.1 JSON POST over a plain socket (no HttpURLConnection: that pulls in Android's OkHttp
     * stack and its background threads). HyperHDR's web server ignores HTTP/1.0, so this speaks 1.1 with
     * Connection: close and stops after Content-Length bytes. Returns the body of a 200 reply, else null.
     */
    private static String http(String host, int port, String path, String body, int timeoutMs) {
        try (Socket s = new Socket()) {
            s.connect(new InetSocketAddress(host, port), timeoutMs);
            s.setSoTimeout(timeoutMs);
            byte[] d = body.getBytes(StandardCharsets.UTF_8);
            String head = "POST " + path + " HTTP/1.1\r\nHost: " + host + ":" + port + "\r\nContent-Type: application/json\r\n"
                    + "Content-Length: " + d.length + "\r\nConnection: close\r\n\r\n";
            OutputStream o = s.getOutputStream();
            o.write(head.getBytes(StandardCharsets.US_ASCII)); o.write(d); o.flush();
            InputStream in = s.getInputStream();
            ByteArrayOutputStream bo = new ByteArrayOutputStream(1024);
            byte[] buf = new byte[4096];
            int hdrEnd = -1, want = -1;
            for (int n; (n = in.read(buf)) > 0 && bo.size() < 262144; ) {
                bo.write(buf, 0, n);
                if (hdrEnd < 0) {
                    String sofar = bo.toString("ISO-8859-1");
                    hdrEnd = sofar.indexOf("\r\n\r\n");
                    if (hdrEnd >= 0) {
                        String h = sofar.substring(0, hdrEnd).toLowerCase(java.util.Locale.US);
                        int cl = h.indexOf("\r\ncontent-length:");
                        if (cl >= 0) {
                            int e = h.indexOf("\r\n", cl + 2);
                            want = Integer.parseInt(h.substring(cl + 17, e < 0 ? h.length() : e).trim());
                        }
                    }
                }
                if (hdrEnd >= 0 && want >= 0 && bo.size() >= hdrEnd + 4 + want) break;   // full body read
            }
            byte[] all = bo.toByteArray();
            String r = new String(all, StandardCharsets.ISO_8859_1);
            int sp = r.indexOf(' ');
            if (sp < 0 || hdrEnd < 0 || !r.startsWith("200", sp + 1)) return null;
            int len = want >= 0 ? Math.min(want, all.length - hdrEnd - 4) : all.length - hdrEnd - 4;
            return new String(all, hdrEnd + 4, len, StandardCharsets.UTF_8);
        } catch (Exception e) {
            return null;
        }
    }

    // ---------------------------------------------------------------- flatbuffers stream (capture thread)

    boolean streamOpen() { return flat != null; }

    /** Connects and registers. HyperHDR's replies are discarded in send() so the socket never stalls. */
    boolean openStream() {
        closeStream();
        String h = ensureHost();
        if (h == null) return false;
        try {
            Socket s = new Socket();
            s.setTcpNoDelay(true);
            s.connect(new InetSocketAddress(h, cfg.flatPort), 2000);
            flat = s; flatOut = new BufferedOutputStream(s.getOutputStream(), 32768); flatIn = s.getInputStream();
            send(Flat.register(cfg.origin, cfg.priority));
            Log.i("stream open to " + h + ":" + cfg.flatPort + " priority " + cfg.priority);
            return true;
        } catch (IOException e) {
            Log.w("stream open failed: " + e);
            closeStream(); invalidate();
            return false;
        }
    }

    private final byte[] sink = new byte[4096];

    void send(byte[] frame) throws IOException {
        flatOut.write(frame); flatOut.flush();
        for (int n; (n = flatIn.available()) > 0; ) {             // drop replies (no reader thread needed)
            if (flatIn.read(sink, 0, Math.min(n, sink.length)) < 0) throw new EOFException("HyperHDR closed the stream");
        }
    }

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
        flat = null; flatOut = null; flatIn = null;
    }
}
