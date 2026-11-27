package android.os;
public interface IPowerManager {
  boolean isInteractive() throws Exception;
  public static abstract class Stub { public static IPowerManager asInterface(IBinder b){return null;} }
}
