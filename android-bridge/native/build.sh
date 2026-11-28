#!/bin/sh
# Builds module/lib/armeabi-v7a/libhbnative.so (32-bit ARM; the TVs this targets run armv7 userspace).
# Needs a clang that can target Android ARM: either the NDK's, or `zig cc` (pip install ziglang).
# The library is freestanding; it links against the stable NDK stub libraries:
#   libandroid.so, libnativewindow.so, libc.so  (from NDK sysroot/usr/lib/arm-linux-androideabi/30, or pulled
#   from any armv7 Android 11+ device's /system/lib - the NDK ABI of these symbols never changes)
# Usage:  LIBS=/path/to/dir/with/those/libs CC="python -m ziglang cc" ./native/build.sh
set -e
cd "$(dirname "$0")/.."
: "${LIBS:?set LIBS to a directory holding libandroid.so, libnativewindow.so and libc.so (armv7)}"
: "${CC:=zig cc}"
mkdir -p module/lib/armeabi-v7a
$CC -target arm-linux-androideabi -mcpu=cortex_a7 -mfloat-abi=softfp -O2 -fPIC -shared -nostdlib \
    -ffreestanding -fvisibility=hidden -Wl,-soname,libhbnative.so -Wl,--hash-style=both -Wl,-z,noexecstack -s \
    -o module/lib/armeabi-v7a/libhbnative.so native/hbnative.c \
    "$LIBS/libandroid.so" "$LIBS/libnativewindow.so" "$LIBS/libc.so"
echo "built module/lib/armeabi-v7a/libhbnative.so"
