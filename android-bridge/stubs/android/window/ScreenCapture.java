package android.window;
public class ScreenCapture {
  public static class CaptureArgs { public static class Builder<T extends Builder<T>> { public Builder(){} public T setFrameScale(float f){return null;} public T setFrameScale(float x, float y){return null;} public T setPixelFormat(int f){return null;} public CaptureArgs build(){return null;} } }
  public static class ScreenshotHardwareBuffer { public android.graphics.Bitmap asBitmap(){return null;} public android.hardware.HardwareBuffer getHardwareBuffer(){return null;} public android.graphics.ColorSpace getColorSpace(){return null;} }
  public static class ScreenCaptureListener { public ScreenCaptureListener(java.util.function.Consumer<ScreenshotHardwareBuffer> c){} }
}
