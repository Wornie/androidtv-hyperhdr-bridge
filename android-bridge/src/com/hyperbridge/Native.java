package com.hyperbridge;

import java.io.File;

/** JNI fast path (native/hbnative.c): reads the screenshot buffer in place. Falls back to Bitmap copies if absent. */
final class Native {
    static volatile boolean ok;

    static {
        try {
            // module layout: <moddir>/hyperbridge.dex + <moddir>/lib/<abi>/libhbnative.so, abi = this process's ABI
            // (a 64-bit device may run app_process as 64-bit, or as 32-bit where userspace is 32-bit)
            String cp = System.getenv("CLASSPATH");
            File dir = new File(cp == null ? "." : cp.split(":")[0]).getAbsoluteFile().getParentFile();
            File lib = new File(dir, "lib/" + abi() + "/libhbnative.so");
            System.load(lib.getPath());
            ok = true;
            Log.i("native frame reader loaded (" + abi() + ")");
        } catch (Throwable t) {
            Log.w("native frame reader unavailable (" + t + "), using Bitmap copies");
        }
    }

    /** ABI of the running process (not of the device: a 64-bit kernel can host a 32-bit userspace). */
    static String abi() {
        String a = String.valueOf(System.getProperty("os.arch")).toLowerCase(java.util.Locale.US);
        if (a.equals("aarch64") || a.equals("arm64")) return "arm64-v8a";
        if (a.equals("x86_64") || a.equals("amd64")) return "x86_64";
        if (a.startsWith("arm")) return "armeabi-v7a";                    // armv7l, armv8l (32-bit on 64-bit)
        if (a.matches("i[3-6]86|x86")) return "x86";
        return a;
    }

    /**
     * Converts the buffer's pixels to RGB at msg[off..] and diffs them against prev (updated when changed).
     * @return 1 changed, 0 unchanged, negative on error
     */
    static native int frame(android.hardware.HardwareBuffer hb, byte[] msg, int off, byte[] prev, int threshold);

    private Native() {}
}
