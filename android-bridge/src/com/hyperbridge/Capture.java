package com.hyperbridge;

import android.hardware.HardwareBuffer;
import android.os.IBinder;
import android.os.ServiceManager;

import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;
import java.util.function.ObjIntConsumer;

/**
 * GPU-scaled screenshots of display 0 as a HardwareBuffer, across Android versions. The screenshot API is internal
 * and changed in almost every release, so it is reached by reflection and the right backend is picked at runtime:
 *
 *   Android 14+     IWindowManager.captureDisplay(displayId, ScreenCapture.CaptureArgs, ScreenCaptureListener)
 *                   (listener takes a Consumer on 14, an ObjIntConsumer with a status on 15+)
 *   Android 12-13   SurfaceControl.captureDisplay(DisplayCaptureArgs), synchronous
 *   Android 10-11   SurfaceControl.screenshotToBuffer(...) -> GraphicBuffer -> HardwareBuffer
 *
 * Verified on Android 14; the others follow the AOSP sources for those versions.
 */
final class Capture {
    /** One screenshot. Close it when done (releases the graphics buffer). */
    static final class Shot implements AutoCloseable {
        final HardwareBuffer buffer;
        final Object colorSpace;                       // android.graphics.ColorSpace, for the Bitmap fallback
        Shot(HardwareBuffer b, Object cs) { buffer = b; colorSpace = cs; }
        @Override public void close() { try { buffer.close(); } catch (Throwable ignored) {} }
    }

    interface Backend {
        /** A screenshot scaled to about w x h, or null if this one was lost (the caller just tries again). */
        Shot grab(int w, int h) throws Exception;
        String name();
    }

    static Backend create() {
        StringBuilder why = new StringBuilder();
        for (int i = 0; i < 3; i++) {
            try {
                Backend b = i == 0 ? new WindowManagerAsync() : i == 1 ? new SurfaceControlSync() : new SurfaceControlLegacy();
                Log.i("screen capture: " + b.name());
                return b;
            } catch (Throwable t) {
                why.append(i == 0 ? "async: " : i == 1 ? "; sync: " : "; legacy: ").append(t);
            }
        }
        throw new IllegalStateException("no screen capture API found (" + why + ")");
    }

    private static Object call(Method m, Object target, Object... args) throws Exception {
        try { return m.invoke(target, args); }
        catch (java.lang.reflect.InvocationTargetException e) {
            Throwable c = e.getCause();
            throw c instanceof Exception ? (Exception) c : new RuntimeException(c);
        }
    }

    // ------------------------------------------------------------------ Android 14+

    static final class WindowManagerAsync implements Backend {
        /** Captures take ~8 ms; SurfaceFlinger silently drops ~1 in 3000 requests, so give up quickly. */
        private static final int TIMEOUT_MS = 120;
        private final Object wm;
        private final Method captureDisplay, setFrameScale, build, getBuffer, getColorSpace;
        private final Constructor<?> builderCtor;
        private final Object listener;
        private final Semaphore captured = new Semaphore(0);
        private volatile Object reply;
        // The native listener holds only a WEAK reference to the consumer: keep these fields, or once the GC
        // collects them every reply is dropped ("ScreenCaptureListenerWrapper consumer not alive").
        private final Consumer<Object> consumer = this::onReply;
        private final ObjIntConsumer<Object> objIntConsumer = (b, status) -> onReply(b);
        private Object args;
        private int argsW, argsH;
        private float dispW, dispH;

        WindowManagerAsync() throws Exception {
            IBinder b = ServiceManager.getService("window");
            wm = Class.forName("android.view.IWindowManager$Stub").getMethod("asInterface", IBinder.class).invoke(null, b);
            Class<?> argsCls = Class.forName("android.window.ScreenCapture$CaptureArgs");
            Class<?> builderCls = Class.forName("android.window.ScreenCapture$CaptureArgs$Builder");
            Class<?> listenerCls = Class.forName("android.window.ScreenCapture$ScreenCaptureListener");
            Class<?> shotCls = Class.forName("android.window.ScreenCapture$ScreenshotHardwareBuffer");
            builderCtor = builderCls.getConstructor();
            setFrameScale = builderCls.getMethod("setFrameScale", float.class, float.class);
            build = builderCls.getMethod("build");
            getBuffer = shotCls.getMethod("getHardwareBuffer");
            getColorSpace = shotCls.getMethod("getColorSpace");
            captureDisplay = wm.getClass().getMethod("captureDisplay", int.class, argsCls, listenerCls);
            Object l;
            try { l = listenerCls.getConstructor(Consumer.class).newInstance(consumer); }                 // Android 14
            catch (NoSuchMethodException e) { l = listenerCls.getConstructor(ObjIntConsumer.class).newInstance(objIntConsumer); }
            listener = l;
        }

        private void onReply(Object b) {
            Object old = reply;
            reply = b;
            if (old != null && old != b) closeQuietly(old);
            captured.release();
        }

        private void closeQuietly(Object shot) {
            try { ((HardwareBuffer) getBuffer.invoke(shot)).close(); } catch (Throwable ignored) {}
        }

        private Object args(float sx, float sy) throws Exception {
            return build.invoke(setFrameScale.invoke(builderCtor.newInstance(), sx, sy));
        }

        private Object request(Object a) throws Exception {
            captured.drainPermits();                     // forget a late reply to a timed-out request
            Object stale = reply;
            reply = null;
            if (stale != null) closeQuietly(stale);
            call(captureDisplay, wm, 0, a, listener);
            if (!captured.tryAcquire(TIMEOUT_MS, TimeUnit.MILLISECONDS)) return null;
            Object r = reply;
            reply = null;
            return r;
        }

        @Override public Shot grab(int w, int h) throws Exception {
            if (dispW == 0) {                            // this API scales by a factor: learn the display size once
                Object probe = request(args(0.05f, 0.05f));
                if (probe == null) return null;
                HardwareBuffer pb = (HardwareBuffer) getBuffer.invoke(probe);
                dispW = pb.getWidth() / 0.05f; dispH = pb.getHeight() / 0.05f;
                pb.close();
                Log.i("display ~" + Math.round(dispW) + "x" + Math.round(dispH));
            }
            if (args == null || argsW != w || argsH != h) { args = args(w / dispW, h / dispH); argsW = w; argsH = h; }
            Object r = request(args);
            return r == null ? null : new Shot((HardwareBuffer) getBuffer.invoke(r), getColorSpace.invoke(r));
        }

        @Override public String name() { return "IWindowManager.captureDisplay (Android 14+)"; }
    }

    // ------------------------------------------------------------------ Android 12-13

    static final class SurfaceControlSync implements Backend {
        private final Object token;
        private final Constructor<?> builderCtor;
        private final Method setSize, build, captureDisplay, getBuffer, getColorSpace;
        private Object args;
        private int argsW, argsH;

        SurfaceControlSync() throws Exception {
            Class<?> sc = Class.forName("android.view.SurfaceControl");
            token = sc.getMethod("getInternalDisplayToken").invoke(null);
            if (token == null) throw new IllegalStateException("no internal display token");
            Class<?> argsCls = Class.forName("android.view.SurfaceControl$DisplayCaptureArgs");
            Class<?> builderCls = Class.forName("android.view.SurfaceControl$DisplayCaptureArgs$Builder");
            Class<?> shotCls = Class.forName("android.view.SurfaceControl$ScreenshotHardwareBuffer");
            builderCtor = builderCls.getConstructor(IBinder.class);
            setSize = builderCls.getMethod("setSize", int.class, int.class);
            build = builderCls.getMethod("build");
            captureDisplay = sc.getMethod("captureDisplay", argsCls);
            getBuffer = shotCls.getMethod("getHardwareBuffer");
            getColorSpace = shotCls.getMethod("getColorSpace");
        }

        @Override public Shot grab(int w, int h) throws Exception {
            if (args == null || argsW != w || argsH != h) {
                args = build.invoke(setSize.invoke(builderCtor.newInstance(token), w, h));
                argsW = w; argsH = h;
            }
            Object r = call(captureDisplay, null, args);
            return r == null ? null : new Shot((HardwareBuffer) getBuffer.invoke(r), getColorSpace.invoke(r));
        }

        @Override public String name() { return "SurfaceControl.captureDisplay (Android 12-13)"; }
    }

    // ------------------------------------------------------------------ Android 10-11

    static final class SurfaceControlLegacy implements Backend {
        private final Object token, emptyRect, srgb;
        private final Method screenshotToBuffer, getGraphicBuffer, fromGraphicBuffer;
        private Method getColorSpace;

        SurfaceControlLegacy() throws Exception {
            Class<?> sc = Class.forName("android.view.SurfaceControl");
            token = sc.getMethod("getInternalDisplayToken").invoke(null);
            if (token == null) throw new IllegalStateException("no internal display token");
            Class<?> rect = Class.forName("android.graphics.Rect");
            emptyRect = rect.getConstructor().newInstance();          // empty crop = whole display
            screenshotToBuffer = sc.getMethod("screenshotToBuffer", IBinder.class, rect, int.class, int.class,
                    boolean.class, int.class);
            Class<?> shotCls = Class.forName("android.view.SurfaceControl$ScreenshotGraphicBuffer");
            getGraphicBuffer = shotCls.getMethod("getGraphicBuffer");
            try { getColorSpace = shotCls.getMethod("getColorSpace"); } catch (NoSuchMethodException ignored) {}
            fromGraphicBuffer = HardwareBuffer.class.getMethod("createFromGraphicBuffer",
                    Class.forName("android.graphics.GraphicBuffer"));
            Class<?> cs = Class.forName("android.graphics.ColorSpace");
            Class<?> named = Class.forName("android.graphics.ColorSpace$Named");
            srgb = cs.getMethod("get", named).invoke(null, named.getField("SRGB").get(null));
        }

        @Override public Shot grab(int w, int h) throws Exception {
            Object r = call(screenshotToBuffer, null, token, emptyRect, w, h, false, 0);
            if (r == null) return null;
            Object gb = getGraphicBuffer.invoke(r);
            if (gb == null) return null;
            HardwareBuffer hb = (HardwareBuffer) fromGraphicBuffer.invoke(null, gb);
            Object cs = getColorSpace == null ? srgb : getColorSpace.invoke(r);
            return new Shot(hb, cs == null ? srgb : cs);
        }

        @Override public String name() { return "SurfaceControl.screenshotToBuffer (Android 10-11)"; }
    }

    // ------------------------------------------------------------------ front app

    private static Method focused;
    private static java.lang.reflect.Field topActivity;

    /** Package of the focused app: getFocusedRootTaskInfo() on Android 12+, getFocusedStackInfo() on 10-11. */
    static String focusedPackage(Object atm) throws Exception {
        if (focused == null) {
            try { focused = atm.getClass().getMethod("getFocusedRootTaskInfo"); }
            catch (NoSuchMethodException e) { focused = atm.getClass().getMethod("getFocusedStackInfo"); }
        }
        Object info = call(focused, atm);
        if (info == null) return "";
        if (topActivity == null) topActivity = info.getClass().getField("topActivity");
        Object cn = topActivity.get(info);
        return cn == null ? "" : ((android.content.ComponentName) cn).getPackageName();
    }

    private Capture() {}
}
