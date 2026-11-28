package com.hyperbridge;

import java.io.File;

/** JNI fast path (native/hbnative.c): reads the screenshot buffer in place. Falls back to Bitmap copies if absent. */
final class Native {
    static volatile boolean ok;

    static {
        try {
            // module layout: <moddir>/hyperbridge.dex + <moddir>/lib/armeabi-v7a/libhbnative.so
            String cp = System.getenv("CLASSPATH");
            File dir = new File(cp == null ? "." : cp.split(":")[0]).getAbsoluteFile().getParentFile();
            File lib = new File(dir, "lib/armeabi-v7a/libhbnative.so");
            System.load(lib.getPath());
            ok = true;
            Log.i("native frame reader loaded");
        } catch (Throwable t) {
            Log.w("native frame reader unavailable (" + t + "), using Bitmap copies");
        }
    }

    /**
     * Converts the buffer's pixels to RGB at msg[off..] and diffs them against prev (updated when changed).
     * @return 1 changed, 0 unchanged, negative on error
     */
    static native int frame(android.hardware.HardwareBuffer hb, byte[] msg, int off, byte[] prev, int threshold);

    private Native() {}
}
