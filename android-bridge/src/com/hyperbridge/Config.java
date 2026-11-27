package com.hyperbridge;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;

/**
 * Settings from /data/adb/hyperhdr-bridge/config.properties (survives module updates).
 * Re-read automatically when the file changes.
 */
final class Config {
    static final String DIR = "/data/adb/hyperhdr-bridge";
    static final File FILE = new File(DIR, "config.properties");
    static final File CACHE = new File(DIR, "host.cache");
    /** Status, log and flag files live in RAM (tmpfs): this TV's eMMC is worn, so nothing periodic goes to flash. */
    static final String RUN_DIR = "/dev/hyperhdr-bridge";

    String host = "auto";          // "auto", or host/IP (comma-separated list allowed)
    int flatPort = 19400;          // HyperHDR flatbuffers server
    int jsonPort = 8090;           // HyperHDR web/JSON-RPC port
    int priority = 150;            // 50..250, lower wins; Kodi capture card is 240
    String origin = "AndroidTV";
    int width = 64, height = 36;   // capture size sent to HyperHDR
    int fps = 25;                  // capture rate while the picture changes (capped at 30)
    int idleFps = 5;               // capture rate while the picture is static
    int kodiHdmiPort = 1;          // TV HDMI port the Kodi box (capture card source) is on
    boolean captureHome = true;    // capture the launcher/home screen too
    boolean vsyncSync = false;     // pace captures on display refreshes (false = plain timer)
    int changeThreshold = 2;       // a frame counts as changed if any channel moves more than this (noise)
    String arbiterHost = "";       // tvled host; empty = the HyperHDR host
    int arbiterPort = 80;          // tvled arbiter on the HyperHDR host; TV state is reported there (0 = off)
    Set<String> overlayPackages = new HashSet<>(Arrays.asList(
            "com.android.tv.settings", "com.google.android.katniss",
            "com.mediatek.tv.service", "com.android.systemui"));
    Set<String> tvInputPackages = new HashSet<>(Arrays.asList("com.mediatek.wwtv.tvcenter"));
    Set<String> homePackages = new HashSet<>(Arrays.asList(
            "com.spocky.projengmenu", "com.google.android.tvlauncher", "com.google.android.apps.tv.launcherx"));
    long lastModified;

    static Config load() {
        Config c = new Config();
        c.reloadIfChanged();
        return c;
    }

    boolean reloadIfChanged() {
        long m = FILE.lastModified();
        if (m == lastModified) return false;
        lastModified = m;
        Properties p = new Properties();
        try (Reader r = new InputStreamReader(new FileInputStream(FILE), StandardCharsets.UTF_8)) { p.load(r); }
        catch (IOException e) { Log.w("config not readable (" + e.getMessage() + "), using defaults"); return true; }
        host = p.getProperty("host", host).trim();
        flatPort = i(p, "flatbuffers_port", flatPort);
        jsonPort = i(p, "json_port", jsonPort);
        priority = Math.max(50, Math.min(250, i(p, "priority", priority)));
        origin = p.getProperty("origin", origin).trim();
        width = Math.max(8, Math.min(320, i(p, "width", width)));
        height = Math.max(8, Math.min(180, i(p, "height", height)));
        fps = Math.max(1, Math.min(30, i(p, "fps", fps)));
        idleFps = Math.max(1, Math.min(fps, i(p, "idle_fps", idleFps)));
        kodiHdmiPort = i(p, "kodi_hdmi_port", kodiHdmiPort);
        captureHome = b(p, "capture_home", captureHome);
        vsyncSync = b(p, "vsync_sync", vsyncSync);
        changeThreshold = Math.max(0, Math.min(64, i(p, "change_threshold", changeThreshold)));
        arbiterPort = i(p, "arbiter_port", arbiterPort);
        arbiterHost = p.getProperty("arbiter_host", "").trim();
        String ov = p.getProperty("overlay_packages");
        String tip = p.getProperty("tv_input_packages");
        if (tip != null) { tvInputPackages.clear(); for (String s : tip.split(",")) if (!s.trim().isEmpty()) tvInputPackages.add(s.trim()); }
        String hp = p.getProperty("home_packages");
        if (hp != null) { homePackages.clear(); for (String s : hp.split(",")) if (!s.trim().isEmpty()) homePackages.add(s.trim()); }
        if (ov != null) { overlayPackages.clear(); for (String s : ov.split(",")) if (!s.trim().isEmpty()) overlayPackages.add(s.trim()); }
        Log.i("config loaded: host=" + host + " priority=" + priority + " " + width + "x" + height + " fps=" + fps + "/" + idleFps
                + " kodiPort=" + kodiHdmiPort + " captureHome=" + captureHome + " vsync=" + vsyncSync + " changeThreshold=" + changeThreshold + " arbiterPort=" + arbiterPort);
        return true;
    }

    String readCache() {
        try (BufferedReader r = new BufferedReader(new FileReader(CACHE))) { String s = r.readLine(); return s == null ? null : s.trim(); }
        catch (IOException e) { return null; }
    }

    void writeCache(String h) {
        try (Writer w = new FileWriter(CACHE)) { w.write(h + "\n"); } catch (IOException ignored) {}
    }

    private static int i(Properties p, String k, int d) {
        try { return Integer.parseInt(p.getProperty(k, "" + d).trim()); } catch (NumberFormatException e) { return d; }
    }
    private static boolean b(Properties p, String k, boolean d) {
        String v = p.getProperty(k); return v == null ? d : v.trim().equalsIgnoreCase("true");
    }
}
