#!/system/bin/sh
# Magisk "Action" button: rediscover HyperHDR and show status.
DATA=/data/adb/hyperhdr-bridge
echo "HyperHDR Bridge"
echo "Config: $DATA/config.properties"
touch $DATA/rediscover
echo "Rediscovering HyperHDR..."
i=0; while [ -f $DATA/rediscover ] && [ $i -lt 10 ]; do sleep 1; i=$((i+1)); done
sleep 4
echo
cat $DATA/status.txt 2>/dev/null || echo "(no status yet - is the bridge running?)"
echo
echo "Last log lines:"
tail -n 8 $DATA/bridge.log 2>/dev/null
