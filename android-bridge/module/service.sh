#!/system/bin/sh
# HyperHDR Bridge launcher (Magisk late_start service). Restarts the bridge if it exits.
MODDIR=${0%/*}
# Single instance: Magisk has been seen to run this script twice at boot (-> two bridges).
# /dev is tmpfs, so the lock disappears on reboot.
mkdir /dev/.hyperhdr-bridge.lock 2>/dev/null || exit 0
DATA=/data/adb/hyperhdr-bridge
RUN=/dev/hyperhdr-bridge          # status + log in RAM (no periodic flash writes)
mkdir -p $DATA $RUN
[ -f $DATA/config.properties ] || cp $MODDIR/config.default.properties $DATA/config.properties
until [ "$(getprop sys.boot_completed)" = "1" ]; do sleep 5; done
# WindowManager logs a Debug line for every screen capture (30/s); raise that tag's threshold to Info.
# Runtime-only property: gone after a reboot if this module is removed.
setprop log.tag.WindowManager I
sleep 10
(
  while [ ! -f $MODDIR/disable ]; do
    echo "$(date '+%m-%d %H:%M:%S') launcher: starting bridge" >> $RUN/bridge.log
    CLASSPATH=$MODDIR/hyperbridge.dex nice -n 19 app_process /system/bin com.hyperbridge.Main >/dev/null 2>&1
    echo "$(date '+%m-%d %H:%M:%S') launcher: bridge exited ($?), restarting in 3s" >> $RUN/bridge.log
    sleep 3
  done
) &
