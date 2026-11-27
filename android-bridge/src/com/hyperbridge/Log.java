package com.hyperbridge;

import java.io.*;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** Tiny size-capped file logger (/dev/hyperhdr-bridge/bridge.log in RAM, rotated at 256 KB). */
final class Log {
    private static final File F = new File(Config.RUN_DIR, "bridge.log");
    private static final SimpleDateFormat TS = new SimpleDateFormat("MM-dd HH:mm:ss", Locale.US);

    static void i(String m) { write("I", m); }
    static void w(String m) { write("W", m); }

    private static synchronized void write(String lvl, String m) {
        String line = TS.format(new Date()) + " " + lvl + " " + m + "\n";
        System.out.print(line);
        try {
            if (F.length() > 256 * 1024) F.renameTo(new File(Config.RUN_DIR, "bridge.log.1"));
            try (FileWriter w = new FileWriter(F, true)) { w.write(line); }
        } catch (IOException ignored) {}
    }

    private Log() {}
}
