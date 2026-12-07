#!/bin/sh
# Run after the guest reaches boot_completed: aligns the Android cursor with the host pointer.
S=${BOOT28_ADB_SERIAL:-vsock:3:5555}
adb connect $S >/dev/null
adb -s $S push "$(dirname "$0")/../abs-pointer-bridge" /data/local/tmp/ >/dev/null
adb -s $S shell 'chmod 755 /data/local/tmp/abs-pointer-bridge; for u in $(pm list users | grep -oE "\{[0-9]+" | tr -d "{"); do settings --user $u put system mouse_pointer_acceleration_enabled 0; settings --user $u put system pointer_speed 0; done; pidof abs-pointer-bridge >/dev/null || setsid nohup /data/local/tmp/abs-pointer-bridge 1920 1080 1.125 >/data/local/tmp/abs-pointer-bridge.log 2>&1 </dev/null &'
