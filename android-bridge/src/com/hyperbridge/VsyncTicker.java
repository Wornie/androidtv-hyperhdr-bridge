package com.hyperbridge;

import android.os.Looper;
import android.view.Choreographer;

/**
 * Paces capture to the display's refresh (vsync) instead of a free-running timer, so captures land just
 * after a refresh at an even cadence and never drift against it (no double-grabbing one displayed frame
 * and then missing the next).
 *
 * Cheap by design: the capture thread sleeps on a normal timer until about one refresh before the next
 * capture is due, then asks Choreographer for a single vsync callback. That is ~1 callback per capture
 * (30/s at 30 fps) rather than one on every refresh (60/s). Falls back to timer pacing if vsync stalls.
 */
final class VsyncTicker implements Choreographer.FrameCallback {
    private static final long DEFAULT_VSYNC_NS = 16_666_667L;   // 60 Hz; refined from chained callbacks
    private final Object lock = new Object();
    private Choreographer choreographer;
    private boolean wanted;          // a capture is waiting for a refresh
    private boolean chained;         // previous callback re-posted directly (for refresh-period tracking)
    private long lastVsync, waitUntil, target, vsyncNs = DEFAULT_VSYNC_NS, fbNext;

    void start() {
        Thread t = new Thread(() -> {
            Looper.prepare();
            synchronized (lock) { choreographer = Choreographer.getInstance(); lock.notifyAll(); }
            Looper.loop();
        }, "hb-vsync");
        t.setDaemon(true);
        t.start();
        synchronized (lock) {
            long until = System.currentTimeMillis() + 2000;
            while (choreographer == null && System.currentTimeMillis() < until) {
                try { lock.wait(100); } catch (InterruptedException ignored) {}
            }
        }
        if (choreographer == null) Log.w("vsync: Choreographer unavailable, using timer pacing");
    }

    @Override public void doFrame(long frameTimeNanos) {
        boolean again;
        synchronized (lock) {
            if (chained && lastVsync != 0) {
                long d = frameTimeNanos - lastVsync;
                if (d > 4_000_000L && d < 30_000_000L) vsyncNs = (vsyncNs * 7 + d) / 8;
            }
            lastVsync = frameTimeNanos;
            again = wanted && lastVsync < waitUntil;   // fired a refresh too early: wait for the next one
            chained = again;
            lock.notifyAll();
        }
        if (again) choreographer.postFrameCallback(this);
    }

    /**
     * Returns at the first display refresh at/after the next point on an even `periodNs` grid
     * (30 fps on 60 Hz = every 2nd refresh; 25 fps alternates 2- and 3-refresh gaps, average 40 ms).
     */
    void awaitTick(long periodNs, boolean useVsync) throws InterruptedException {
        if (choreographer == null || !useVsync) { sleepFallback(periodNs); return; }
        long t, tol, vs;
        synchronized (lock) {
            long now = System.nanoTime();
            if (target == 0 || target < now - 4 * periodNs) target = now;     // first use / long pause: resync
            target += periodNs;
            t = target; vs = vsyncNs; tol = vs / 2;
        }
        long sleep = (t - tol - vs) - System.nanoTime();                     // wake ~1 refresh early
        if (sleep > 0) Thread.sleep(sleep / 1_000_000, (int) (sleep % 1_000_000));
        synchronized (lock) {
            waitUntil = t - tol;
            if (lastVsync >= waitUntil) return;
            wanted = true; chained = false;
            choreographer.postFrameCallback(this);
            long deadline = System.currentTimeMillis() + 100;
            while (lastVsync < waitUntil) {
                long left = deadline - System.currentTimeMillis();
                if (left <= 0) { target = System.nanoTime(); break; }          // vsync stalled: don't block capture
                lock.wait(left);
            }
            wanted = false;
        }
    }

    /** Capturing stopped: forget the cadence so the next start resyncs. */
    void pause() { synchronized (lock) { target = 0; wanted = false; } }

    private void sleepFallback(long periodNs) throws InterruptedException {
        long now = System.nanoTime();
        if (fbNext == 0 || fbNext < now - 4 * periodNs) fbNext = now;
        fbNext += periodNs;
        long s = fbNext - System.nanoTime();
        if (s > 0) Thread.sleep(s / 1_000_000, (int) (s % 1_000_000));
    }
}
