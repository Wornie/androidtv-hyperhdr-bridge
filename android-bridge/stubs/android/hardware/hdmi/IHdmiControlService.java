package android.hardware.hdmi;
public interface IHdmiControlService {
  HdmiDeviceInfo getActiveSource() throws Exception;
  public static abstract class Stub { public static IHdmiControlService asInterface(android.os.IBinder b){return null;} }
}
