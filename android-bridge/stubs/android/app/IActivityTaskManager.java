package android.app;
public interface IActivityTaskManager {
  ActivityTaskManager.RootTaskInfo getFocusedRootTaskInfo() throws Exception;
  public static abstract class Stub { public static IActivityTaskManager asInterface(android.os.IBinder b){return null;} }
}
