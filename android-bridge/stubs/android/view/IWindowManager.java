package android.view;
public interface IWindowManager {
  void captureDisplay(int displayId, android.window.ScreenCapture.CaptureArgs a, android.window.ScreenCapture.ScreenCaptureListener l) throws Exception;
  public static abstract class Stub { public static IWindowManager asInterface(android.os.IBinder b){return null;} }
}
