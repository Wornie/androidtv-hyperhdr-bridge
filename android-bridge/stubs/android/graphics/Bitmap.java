package android.graphics;
public class Bitmap {
  public enum Config { ARGB_8888 }
  public static Bitmap wrapHardwareBuffer(android.hardware.HardwareBuffer b, ColorSpace c){return null;}
  public Bitmap copy(Config c, boolean m){return null;}
  public void getPixels(int[] p,int o,int s,int x,int y,int w,int h){}
  public void recycle(){}
}
