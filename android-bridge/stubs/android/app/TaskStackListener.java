package android.app;
public abstract class TaskStackListener implements ITaskStackListener {
  public TaskStackListener() {}
  public void onTaskStackChanged() throws Exception {}
  public void onTaskFocusChanged(int taskId, boolean focused) throws Exception {}
  public void onTaskMovedToFront(int taskId) throws Exception {}
}
