package com.hyperbridge;

import android.app.ActivityTaskManager;
import android.app.IActivityTaskManager;
import android.content.ComponentName;
import android.graphics.Bitmap;
import android.hardware.hdmi.HdmiDeviceInfo;
import android.hardware.hdmi.IHdmiControlService;
import android.os.IPowerManager;
import android.os.ServiceManager;
import android.view.IWindowManager;
import android.window.ScreenCapture;

import java.io.*;
import java.util.Locale;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.LockSupport;

/**
 * HyperHDR bridge for the TV: streams a tiny capture of Android apps to HyperHDR and makes
 * HyperHDR's HDMI capture card / LED output follow what the TV is actually showing.
 *
 * Run as root:  CLASSPATH=hyperbridge.dex app_process /system/bin com.hyperbridge.Main
 */
public final class Main {
    enum State { STARTING, ANDROID, HDMI_MEDIA, OTHER_INPUT, SCREEN_OFF }

    private static final File REDISCOVER = new File(Config.RUN_DIR, "rediscover");
    private static final File STATUS = new File(Config.RUN_DIR, "status.txt");
    /** Each frame stays valid this long; the 2 s keep-alive renews it. A dead bridge lapses within this time. */
    private static final int FRAME_DURATION_MS = 3000;

    private final Config cfg = Config.load();
    private final HyperHdr hyper = new HyperHdr(cfg);
    private volatile State state = State.STARTING;
    private volatile String lastPkg = "";
    private volatile String lastError = "";
    private volatile long framesSent, framesSkipped;
    private volatile float curFps;
    private volatile String timing = "";
    private volatile long lostCaptures;
    private volatile boolean arbiterOk;
    private volatile boolean focusDirty = true, taskEvents = true;
    private long lastFocusQuery;
    private volatile String frameSize = "", readPath = "";
    /** Captures take ~13-15 ms (worst seen 56 ms). SurfaceFlinger silently drops ~1 in 3000 requests
     *  (no reply, nothing logged), so give up quickly: a lost one then costs less than HyperHDR smoothing (150 ms). */
    private static final int CAPTURE_TIMEOUT_MS = 120;

    private IActivityTaskManager atm;
    private IPowerManager power;
    private IHdmiControlService hdmi;
    private IWindowManager wm;

    public static void main(String[] args) throws Exception {
        new Main().run();
    }

    private void run() throws Exception {
        new File(Config.RUN_DIR).mkdirs();
        Log.i("hyperhdr-bridge starting (pid " + android.os.Process.myPid() + ")");
        atm = IActivityTaskManager.Stub.asInterface(ServiceManager.getService("activity_task"));
        power = IPowerManager.Stub.asInterface(ServiceManager.getService("power"));
        hdmi = IHdmiControlService.Stub.asInterface(ServiceManager.getService("hdmi_control"));
        wm = IWindowManager.Stub.asInterface(ServiceManager.getService("window"));
        try {   // be told when the front app changes instead of asking the system several times a second
            atm.registerTaskStackListener(new android.app.TaskStackListener() {
                @Override public void onTaskStackChanged() { focusDirty = true; }
                @Override public void onTaskFocusChanged(int id, boolean f) { focusDirty = true; }
                @Override public void onTaskMovedToFront(int id) { focusDirty = true; }
            });
            Log.i("task change notifications registered");
        } catch (Throwable t) {
            taskEvents = false;
            Log.w("task change notifications unavailable (" + t + "), polling the front app");
        }

        // No shutdown hook: ART does not run Java shutdown hooks on SIGTERM. If the bridge dies, its frames
        // expire after FRAME_DURATION_MS and the LibreELEC watchdog sees the lease connection vanish.
        Thread cap = new Thread(this::captureLoop, "hb-capture");
        cap.setDaemon(true);
        cap.start();

        long lastStatus = 0, lastReport = 0;
        State reportedState = null;
        String reportedApp = "";
        while (true) {
            try {
                cfg.reloadIfChanged();
                if (REDISCOVER.exists()) { REDISCOVER.delete(); hyper.forceRediscover(); Log.i("rediscovery requested"); }
                State want = decide();
                long now = System.currentTimeMillis();
                if (want != state) {
                    Log.i("state " + state + " -> " + want + " (focus " + lastPkg + ")");
                    state = want;
                }
                String app = lastPkg;
                if (want != reportedState || !app.equals(reportedApp) || now - lastReport > 2_000) {   // -> tvled arbiter
                    arbiterOk = hyper.reportState(want.name(), app);
                    reportedState = want; reportedApp = app; lastReport = now;
                }
                if (now - lastStatus > 5_000) { writeStatus(); lastStatus = now; }
            } catch (Throwable t) {
                lastError = t.toString();
                Log.w("main loop: " + t);
            }
            Thread.sleep(300);
        }
    }

    /** What should drive the LEDs right now? */
    private State decide() throws Exception {
        if (!power.isInteractive()) return State.SCREEN_OFF;
        long now = System.currentTimeMillis();
        if (!taskEvents || focusDirty || now - lastFocusQuery > 5_000) {   // notification, or 5 s safety net
            focusDirty = false;
            lastFocusQuery = now;
            ActivityTaskManager.RootTaskInfo ti = atm.getFocusedRootTaskInfo();
            ComponentName top = ti == null ? null : ti.topActivity;
            lastPkg = top == null ? "" : top.getPackageName();
        }
        String pkg = lastPkg;
        if (cfg.overlayPackages.contains(pkg) && state != State.STARTING) return state;   // menus over the picture: keep
        if (cfg.tvInputPackages.contains(pkg)) {
            int port = activeHdmiPort();
            return (port == cfg.mediaHdmiPort || port == 0) ? State.HDMI_MEDIA : State.OTHER_INPUT;
        }
        if (!cfg.captureHome && cfg.homePackages.contains(pkg)) return State.OTHER_INPUT;
        return State.ANDROID;
    }

    /** HDMI port of the current CEC active source (1..4), or 0 if unknown/the TV itself. */
    private int activeHdmiPort() {
        try {
            HdmiDeviceInfo d = hdmi == null ? null : hdmi.getActiveSource();
            if (d == null) return 0;
            return (d.getPhysicalAddress() >> 12) & 0xF;
        } catch (Exception e) { return 0; }
    }


    // ------------------------------------------------------------------ capture

    private void captureLoop() {
        android.os.Process.setThreadPriority(19);          // THREAD_PRIORITY_LOWEST: never compete with playback
        Flat.ImageMsg msg = null;
        byte[] prev = null;
        int[] px = null;
        float scaleX = 0, scaleY = 0;
        int sameCount = 0, wantW = 0, wantH = 0;
        long lastSend = 0, winStart = System.currentTimeMillis(), winFrames = 0, nextDue = 0;
        long winCapNs = 0, winCapMaxNs = 0, winCaps = 0, winGapMaxMs = 0;
        boolean streaming = false;
        while (true) {
            try {
                // The flatbuffers connection is a lease: it stays open whenever the bridge runs, so the
                // LibreELEC watchdog can tell "bridge alive" (connection present) from "bridge dead".
                if (!hyper.streamOpen() && !hyper.openStream()) { Thread.sleep(2000); continue; }
                if (state != State.ANDROID || !hyper.streamAllowed) {
                    if (streaming) { hyper.clearPriority(); streaming = false; }
                    long nowMs = System.currentTimeMillis();
                    if (nowMs - lastSend > 2000) { hyper.keepAlive(); lastSend = nowMs; }
                    Thread.sleep(200);
                    nextDue = 0;
                    continue;
                }
                streaming = true;
                if (scaleX == 0 || wantW != cfg.width || wantH != cfg.height) {   // learn display size (and on resize)
                    ScreenCapture.ScreenshotHardwareBuffer probe = capture(0.05f, 0.05f);
                    if (probe == null) { Thread.sleep(500); continue; }
                    android.hardware.HardwareBuffer pb = probe.getHardwareBuffer();
                    float dispW = pb.getWidth() / 0.05f, dispH = pb.getHeight() / 0.05f;
                    pb.close();
                    wantW = cfg.width; wantH = cfg.height;
                    scaleX = wantW / dispW; scaleY = wantH / dispH;
                    Log.i("display ~" + Math.round(dispW) + "x" + Math.round(dispH) + ", capture scale " + scaleX + "x" + scaleY);
                }
                long c0 = System.nanoTime();
                ScreenCapture.ScreenshotHardwareBuffer sb = capture(scaleX, scaleY);
                long capNs = System.nanoTime() - c0;
                winCapNs += capNs; winCaps++; if (capNs > winCapMaxNs) winCapMaxNs = capNs;
                if (sb == null) { Thread.sleep(10); continue; }
                android.hardware.HardwareBuffer hb = sb.getHardwareBuffer();
                boolean changed;
                try {
                    int w = hb.getWidth(), h = hb.getHeight();
                    if (msg == null || msg.width != w || msg.height != h) {
                        msg = Flat.image(w, h, FRAME_DURATION_MS); prev = new byte[w * h * 3]; px = null;
                        frameSize = w + "x" + h;
                        Log.i("frame size " + frameSize);
                    }
                    int r = Native.ok ? Native.frame(hb, msg.frame, msg.pixelOffset, prev, cfg.changeThreshold) : -9;
                    if (r < 0 && Native.ok) { Native.ok = false; Log.w("native frame read failed (" + r + "), using Bitmap copies"); }
                    if (r >= 0) { changed = r == 1; readPath = "native"; }
                    else {                                       // slow path: HWUI readback into a software bitmap
                        if (px == null) px = new int[w * h];
                        changed = bitmapFrame(sb, px, msg, prev, w, h);
                        readPath = "bitmap";
                    }
                } finally { hb.close(); }
                long nowMs = System.currentTimeMillis();
                sameCount = changed ? 0 : sameCount + 1;
                if (changed || nowMs - lastSend > 2000) {      // unchanged frames: only a 2 s keep-alive
                    hyper.send(msg.frame);
                    if (lastSend != 0 && sameCount == 0) winGapMaxMs = Math.max(winGapMaxMs, nowMs - lastSend);
                    lastSend = nowMs; framesSent++; winFrames++;
                } else framesSkipped++;
                if (nowMs - winStart >= 5000) {
                    curFps = winFrames * 1000f / (nowMs - winStart);
                    timing = String.format(Locale.US, "capture avg %.1f ms, max %.1f ms; longest gap between sent frames %d ms",
                            winCaps == 0 ? 0 : winCapNs / 1e6 / winCaps, winCapMaxNs / 1e6, winGapMaxMs);
                    if (winCapMaxNs > 100_000_000L || winGapMaxMs > 200) Log.w("slow window: " + timing);
                    winFrames = 0; winStart = nowMs; winCapNs = 0; winCapMaxNs = 0; winCaps = 0; winGapMaxMs = 0;
                }
                // fixed-cadence timer (no drift); ~1 s of static picture -> idle rate
                long period = 1_000_000_000L / (sameCount >= cfg.fps ? cfg.idleFps : cfg.fps);
                long t = System.nanoTime();
                nextDue = (nextDue == 0 || t - nextDue > period) ? t + period : nextDue + period;
                for (long wait; (wait = nextDue - System.nanoTime()) > 0; ) LockSupport.parkNanos(wait);
            } catch (Throwable t) {
                lastError = t.toString();
                Log.w("capture: " + t);
                hyper.closeStream(); hyper.invalidate();
                scaleX = 0; streaming = false; nextDue = 0;
                try { Thread.sleep(2000); } catch (InterruptedException ignored) {}
            }
        }
    }

    /** Fallback when the native reader is unavailable: GPU readback into a software Bitmap (much costlier). */
    private boolean bitmapFrame(ScreenCapture.ScreenshotHardwareBuffer sb, int[] px, Flat.ImageMsg msg, byte[] prev, int w, int h) {
        Bitmap hwb = Bitmap.wrapHardwareBuffer(sb.getHardwareBuffer(), sb.getColorSpace());
        Bitmap bmp = hwb == null ? null : hwb.copy(Bitmap.Config.ARGB_8888, false);
        if (hwb != null) hwb.recycle();
        if (bmp == null) return false;
        bmp.getPixels(px, 0, w, 0, 0, w, h);
        bmp.recycle();
        // "changed" = any channel moved more than change_threshold since the last SENT frame, so capture noise
        // on a static picture is not sent, while slow drifts still accumulate and go out
        boolean changed = false;
        int thr = cfg.changeThreshold;
        byte[] f = msg.frame; int o = msg.pixelOffset;
        for (int i = 0, j = 0; i < px.length; i++, j += 3) {
            int p = px[i];
            int r = (p >> 16) & 255, g = (p >> 8) & 255, b = p & 255;
            if (!changed && (Math.abs(r - (prev[j] & 255)) > thr || Math.abs(g - (prev[j + 1] & 255)) > thr
                    || Math.abs(b - (prev[j + 2] & 255)) > thr)) changed = true;
            f[o + j] = (byte) r; f[o + j + 1] = (byte) g; f[o + j + 2] = (byte) b;
        }
        if (changed) System.arraycopy(f, o, prev, 0, prev.length);
        return changed;
    }

    private ScreenCapture.CaptureArgs args;
    private float argsX, argsY;
    /** One long-lived listener: no per-frame allocations, and nothing for the GC to free mid-capture. */
    private final Semaphore captured = new Semaphore(0);
    private volatile ScreenCapture.ScreenshotHardwareBuffer reply;
    /** Must stay strongly reachable: the native listener only holds a WEAK reference to this consumer, so once
     *  the GC collects it every capture reply is dropped ("ScreenCaptureListenerWrapper consumer not alive"). */
    private final java.util.function.Consumer<ScreenCapture.ScreenshotHardwareBuffer> onCapture = b -> {
        ScreenCapture.ScreenshotHardwareBuffer old = reply;
        reply = b;
        if (old != null && old != b) closeQuietly(old);
        captured.release();
    };
    private final ScreenCapture.ScreenCaptureListener listener = new ScreenCapture.ScreenCaptureListener(onCapture);

    private static void closeQuietly(ScreenCapture.ScreenshotHardwareBuffer b) {
        try { b.getHardwareBuffer().close(); } catch (Throwable ignored) {}
    }

    /** One GPU-scaled screenshot of display 0 (SurfaceFlinger waits for the GPU before replying). */
    private ScreenCapture.ScreenshotHardwareBuffer capture(float sx, float sy) throws Exception {
        if (args == null || sx != argsX || sy != argsY) {            // reuse: built once per scale
            args = new ScreenCapture.CaptureArgs.Builder().setFrameScale(sx, sy).build();
            argsX = sx; argsY = sy;
        }
        captured.drainPermits();                                     // forget a late reply to a timed-out request
        ScreenCapture.ScreenshotHardwareBuffer stale = reply;
        reply = null;
        if (stale != null) closeQuietly(stale);
        wm.captureDisplay(0, args, listener);
        if (!captured.tryAcquire(CAPTURE_TIMEOUT_MS, TimeUnit.MILLISECONDS)) { lostCaptures++; return null; }
        ScreenCapture.ScreenshotHardwareBuffer b = reply;
        reply = null;
        if (b == null) lostCaptures++;
        return b;
    }

    String statusText() {
        return "state=" + state + "\nfocus=" + lastPkg + "\nhyperhdr=" + hyper.host()
                + "\nconnected=" + hyper.streamOpen() + "\nsend_fps_5s=" + String.format(Locale.US, "%.1f", curFps)
                + "\ntiming_5s=" + timing
                + "\nframes_sent=" + framesSent + "\nframes_skipped_static=" + framesSkipped
                + "\ncaptures_lost=" + lostCaptures + "\narbiter_reachable=" + arbiterOk
                + "\nframe_size=" + frameSize + "\nread_path=" + readPath
                + "\nlast_error=" + lastError + "\nupdated=" + new java.util.Date() + "\n";
    }

    private void writeStatus() {
        try (Writer w = new FileWriter(STATUS)) { w.write(statusText()); } catch (IOException ignored) {}
    }
}
