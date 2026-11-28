#!/bin/sh
# Builds module/lib/<abi>/libhbnative.so for every Android ABI (armeabi-v7a, arm64-v8a, x86_64, x86).
# Needs only a clang that can target Android, e.g. `zig cc` (pip install ziglang) - no NDK or device libraries:
# a stub libandroid.so (native/stubs.c) is generated per ABI just for linking; at runtime the device's real
# libandroid.so provides the four AHardwareBuffer functions (stable NDK ABI, Android 8+).
# Usage:  CC="zig cc" ./native/build.sh          (or CC="python -m ziglang cc")
set -e
cd "$(dirname "$0")/.."
: "${CC:=zig cc}"
TMP=build/native-stubs
for spec in "armeabi-v7a arm-linux-androideabi -mcpu=cortex_a7" "arm64-v8a aarch64-linux-android -mcpu=generic" \
            "x86_64 x86_64-linux-android -mcpu=x86_64" "x86 x86-linux-android -mcpu=i686"; do
  set -- $spec
  abi=$1; target=$2; cpu=$3
  mkdir -p "$TMP/$abi" "module/lib/$abi"
  $CC -target "$target" $cpu -O2 -fPIC -shared -nostdlib -Wl,-soname,libandroid.so \
      -o "$TMP/$abi/libandroid.so" native/stubs.c
  $CC -target "$target" $cpu -O2 -fPIC -shared -nostdlib -ffreestanding -fvisibility=hidden \
      -Wl,-soname,libhbnative.so -Wl,--hash-style=both -Wl,-z,noexecstack -s \
      -o "module/lib/$abi/libhbnative.so" native/hbnative.c "$TMP/$abi/libandroid.so"
  echo "built module/lib/$abi/libhbnative.so"
done
