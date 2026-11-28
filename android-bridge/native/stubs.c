/*
 * Link-time stand-in for libandroid.so: declares the four NDK functions libhbnative uses, so the library can be
 * built without the NDK or a device. Only the symbol names and the soname matter; at runtime the device's real
 * libandroid.so (Android 8+, stable NDK ABI) provides them. Never shipped.
 */
void AHardwareBuffer_fromHardwareBuffer(void) {}
void AHardwareBuffer_describe(void) {}
void AHardwareBuffer_lock(void) {}
void AHardwareBuffer_unlock(void) {}
