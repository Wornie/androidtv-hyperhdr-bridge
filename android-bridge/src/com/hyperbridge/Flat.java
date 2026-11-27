package com.hyperbridge;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * Minimal hand-written FlatBuffers encoder for the three HyperHDR requests we need
 * (schema: HyperHDR include/flatbuffers/parser/hyperhdr_request.fbs, namespace hyperhdrnet).
 *
 * Wire framing: 4-byte big-endian length, then the FlatBuffer.
 * Request.command is a union: NONE=0, Color=1, Image=2, Clear=3, Register=4.
 * Image.data is a union:     NONE=0, RawImage=1, NV12Image=2.
 *
 * Layout is written front-to-back (tables before their children, all offsets point forward),
 * which is valid FlatBuffers and lets the image message be built once and reused every frame.
 */
final class Flat {
    private static final int CMD_IMAGE = 2, CMD_CLEAR = 3, CMD_REGISTER = 4, IMG_RAW = 1;

    /** A pre-built image message; write RGB bytes at {@link #pixelOffset} and send {@link #frame}. */
    static final class ImageMsg {
        final byte[] frame; final int pixelOffset; final int width, height;
        ImageMsg(byte[] f, int off, int w, int h) { frame = f; pixelOffset = off; width = w; height = h; }
    }

    static byte[] register(String origin, int priority) {
        W w = new W(256);
        int rootRef = w.rootRef();
        int reqField = w.unionTable(CMD_REGISTER);          // Request{command_type, command}
        w.patch(rootRef, w.tableStartOfLast);
        // Register { origin:string (id0), priority:int (id1) }
        int regTable = w.table(new int[][]{{0, F_OFFSET, 0}, {1, F_INT, priority}});
        w.patch(reqField, regTable);
        w.patch(w.lastOffsetFields.get(0), w.string(origin));
        return w.framed();
    }

    static byte[] clear(int priority) {
        W w = new W(128);
        int rootRef = w.rootRef();
        int reqField = w.unionTable(CMD_CLEAR);
        w.patch(rootRef, w.tableStartOfLast);
        int clearTable = w.table(new int[][]{{0, F_INT, priority}});   // Clear { priority:int }
        w.patch(reqField, clearTable);
        return w.framed();
    }

    static ImageMsg image(int width, int height, int durationMs) {
        int n = width * height * 3;
        W w = new W(n + 256);
        int rootRef = w.rootRef();
        int reqField = w.unionTable(CMD_IMAGE);
        w.patch(rootRef, w.tableStartOfLast);
        // Image { data_type:ubyte (id0), data:offset (id1), duration:int (id2, ms; frames expire if the bridge dies) }
        int imgTable = w.table(new int[][]{{0, F_BYTE, IMG_RAW}, {1, F_OFFSET, 0}, {2, F_INT, durationMs}});
        int imgDataField = w.lastOffsetFields.get(0);
        w.patch(reqField, imgTable);
        // RawImage { data:[ubyte] (id0), width:int (id1), height:int (id2) }
        int rawTable = w.table(new int[][]{{0, F_OFFSET, 0}, {1, F_INT, width}, {2, F_INT, height}});
        int rawDataField = w.lastOffsetFields.get(0);
        w.patch(imgDataField, rawTable);
        int vec = w.byteVector(n);
        w.patch(rawDataField, vec);
        byte[] framed = w.framed();
        return new ImageMsg(framed, 4 + vec + 4, width, height);   // +4 frame prefix, +4 vector length
    }

    private static final int F_BYTE = 1, F_INT = 2, F_OFFSET = 3;

    /** Forward FlatBuffer writer. Positions are relative to the start of the FlatBuffer. */
    private static final class W {
        final ByteBuffer b;
        int tableStartOfLast;
        final List<Integer> lastOffsetFields = new ArrayList<>();

        W(int cap) { b = ByteBuffer.allocate(cap).order(ByteOrder.LITTLE_ENDIAN); }

        void align(int a) { while (b.position() % a != 0) b.put((byte) 0); }

        int rootRef() { int p = b.position(); b.putInt(0); return p; }

        /** uoffset stored at fieldPos must point forward to target. */
        void patch(int fieldPos, int target) { b.putInt(fieldPos, target - fieldPos); }

        /** Request table: command_type (id0, ubyte) + command (id1, offset). Returns the command field position. */
        int unionTable(int type) {
            table(new int[][]{{0, F_BYTE, type}, {1, F_OFFSET, 0}});
            return lastOffsetFields.get(0);
        }

        /** Writes vtable + table. fields: {id, kind, value}. Returns table start position. */
        int table(int[][] fields) {
            int maxId = -1;
            for (int[] f : fields) maxId = Math.max(maxId, f[0]);
            int nSlots = maxId + 1;
            // table layout: soffset(4), then 4-byte fields, then 1-byte fields, padded to 4
            int[] fieldOff = new int[nSlots];
            int off = 4;
            for (int[] f : fields) if (f[1] != F_BYTE) { fieldOff[f[0]] = off; off += 4; }
            for (int[] f : fields) if (f[1] == F_BYTE) { fieldOff[f[0]] = off; off += 1; }
            int tableSize = (off + 3) & ~3;
            // vtable (2-aligned), placed so that the table after it is 4-aligned
            align(2);
            int vtSize = 4 + 2 * nSlots;
            if ((b.position() + vtSize) % 4 != 0) b.putShort((short) 0);
            int vt = b.position();
            b.putShort((short) vtSize).putShort((short) tableSize);
            for (int i = 0; i < nSlots; i++) b.putShort((short) fieldOff[i]);
            int t = b.position();                      // 4-aligned by construction
            b.putInt(t - vt);                          // soffset: vtable = table - soffset
            lastOffsetFields.clear();
            for (int[] f : fields) {
                int p = t + fieldOff[f[0]];
                if (f[1] == F_BYTE) b.put(p, (byte) f[2]);
                else if (f[1] == F_INT) b.putInt(p, f[2]);
                else { b.putInt(p, 0); lastOffsetFields.add(p); }
            }
            b.position(t + tableSize);
            tableStartOfLast = t;
            return t;
        }

        int byteVector(int n) {
            align(4);
            int p = b.position();
            b.putInt(n);
            b.position(p + 4 + n);
            align(4);
            return p;
        }

        int string(String s) {
            byte[] d = s.getBytes(StandardCharsets.UTF_8);
            align(4);
            int p = b.position();
            b.putInt(d.length).put(d).put((byte) 0);
            align(4);
            return p;
        }

        byte[] framed() {
            int len = b.position();
            byte[] out = new byte[len + 4];
            out[0] = (byte) (len >>> 24); out[1] = (byte) (len >>> 16); out[2] = (byte) (len >>> 8); out[3] = (byte) len;
            System.arraycopy(b.array(), 0, out, 4, len);
            return out;
        }
    }

    private Flat() {}
}
