/*
 * libhbnative.so - reads SurfaceFlinger's screenshot buffer directly from the CPU.
 *
 * SurfaceFlinger allocates screenshot buffers CPU-readable (usage SW_READ_OFTEN), so the frame can be
 * locked and read in place: no HWUI readback (RenderThread + a GL context + a Bitmap per frame), which was
 * about half of the bridge's CPU time. RGBA is converted straight into the pre-built HyperHDR flatbuffers
 * message and compared against the last sent frame in the same pass.
 *
 * Freestanding on purpose (no NDK headers): only the stable NDK ABI of libandroid / libnativewindow and
 * three JNI table slots are used. Build: native/build.sh (zig cc, or any clang targeting armv7 Android).
 */
typedef unsigned char u8;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef int i32;

/* ---- JNI: JNIEnv is a pointer to the function table; slots from the JNI specification ---- */
typedef const void *const *JNIEnv;
typedef void *jobject;
#define JNI_SLOT(env, n) ((*(env))[n])
typedef i32 (*GetArrayLength_t)(JNIEnv *, jobject);
typedef void *(*GetCritical_t)(JNIEnv *, jobject, u8 *);
typedef void (*ReleaseCritical_t)(JNIEnv *, jobject, void *, i32);
#define GET_ARRAY_LENGTH 171
#define GET_CRITICAL 222
#define RELEASE_CRITICAL 223
#define JNI_ABORT 2

/* ---- NDK AHardwareBuffer ABI (API 26+) ---- */
typedef struct AHardwareBuffer AHardwareBuffer;
typedef struct { u32 width, height, layers, format; u64 usage; u32 stride, rfu0; u64 rfu1; } AHardwareBuffer_Desc;
AHardwareBuffer *AHardwareBuffer_fromHardwareBuffer(JNIEnv *env, jobject hardwareBufferObj);
void AHardwareBuffer_describe(const AHardwareBuffer *buffer, AHardwareBuffer_Desc *outDesc);
int AHardwareBuffer_lock(AHardwareBuffer *buffer, u64 usage, i32 fence, const void *rect, void **outAddr);
int AHardwareBuffer_unlock(AHardwareBuffer *buffer, i32 *fence);
#define USAGE_CPU_READ_OFTEN 3ULL
#define FMT_RGBA_8888 1
#define FMT_RGBX_8888 2
#define FMT_RGB_888 3
#define FMT_RGBA_1010102 0x2b

static inline int absdiff(int a, int b) { return a > b ? a - b : b - a; }

/*
 * int Native.frame(HardwareBuffer hb, byte[] msg, int pixelOffset, byte[] prev, int threshold)
 * Writes width*height RGB triplets into msg at pixelOffset. If any channel differs from prev by more
 * than threshold, copies the new frame into prev and returns 1; returns 0 if unchanged.
 * Errors (caller falls back to the slow path): -1 no buffer, -2 size mismatch, -3 format, -4 lock failed.
 */
__attribute__((visibility("default")))
i32 Java_com_hyperbridge_Native_frame(JNIEnv *env, jobject cls, jobject hb, jobject msgArr, i32 off,
                                      jobject prevArr, i32 thr) {
    (void) cls;
    AHardwareBuffer *buf = AHardwareBuffer_fromHardwareBuffer(env, hb);
    if (!buf) return -1;
    AHardwareBuffer_Desc d;
    AHardwareBuffer_describe(buf, &d);
    u32 w = d.width, h = d.height, n = w * h * 3;
    int bpp;
    switch (d.format) {
        case FMT_RGBA_8888: case FMT_RGBX_8888: case FMT_RGBA_1010102: bpp = 4; break;
        case FMT_RGB_888: bpp = 3; break;
        default: return -3;
    }
    i32 msgLen = ((GetArrayLength_t) JNI_SLOT(env, GET_ARRAY_LENGTH))(env, msgArr);
    i32 prevLen = ((GetArrayLength_t) JNI_SLOT(env, GET_ARRAY_LENGTH))(env, prevArr);
    if (off < 0 || (u32) (msgLen - off) < n || (u32) prevLen < n) return -2;

    void *px = 0;
    if (AHardwareBuffer_lock(buf, USAGE_CPU_READ_OFTEN, -1, 0, &px) != 0 || !px) return -4;
    GetCritical_t get = (GetCritical_t) JNI_SLOT(env, GET_CRITICAL);
    ReleaseCritical_t rel = (ReleaseCritical_t) JNI_SLOT(env, RELEASE_CRITICAL);
    u8 *msg = (u8 *) get(env, msgArr, 0);
    u8 *prev = (u8 *) get(env, prevArr, 0);
    int changed = 0;
    if (msg && prev) {
        u8 *o = msg + off;
        u32 rowBytes = d.stride * (u32) bpp;
        for (u32 y = 0; y < h; y++) {
            const u8 *s = (const u8 *) px + y * rowBytes;
            u8 *p = prev + y * w * 3;
            u8 *dst = o + y * w * 3;
            for (u32 x = 0; x < w; x++, dst += 3, p += 3) {
                int r, g, b;
                if (d.format == FMT_RGBA_1010102) {
                    u32 v = (u32) s[0] | (u32) s[1] << 8 | (u32) s[2] << 16 | (u32) s[3] << 24;
                    r = (v >> 2) & 255; g = (v >> 12) & 255; b = (v >> 22) & 255;
                } else { r = s[0]; g = s[1]; b = s[2]; }
                s += bpp;
                dst[0] = (u8) r; dst[1] = (u8) g; dst[2] = (u8) b;
                if (!changed && (absdiff(r, p[0]) > thr || absdiff(g, p[1]) > thr || absdiff(b, p[2]) > thr))
                    changed = 1;
            }
        }
        if (changed) for (u32 i = 0; i < n; i++) prev[i] = o[i];
    }
    if (prev) rel(env, prevArr, prev, 0);
    if (msg) rel(env, msgArr, msg, 0);
    AHardwareBuffer_unlock(buf, 0);
    return (msg && prev) ? changed : -2;
}
