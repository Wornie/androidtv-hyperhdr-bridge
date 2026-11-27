#!/usr/bin/env python3
"""
Profile HyperHDR smoothing settings: latency (benefit) vs flicker passthrough (cost).
Runs ON the LibreELEC box (same clock for stimulus and measurement). Needs root (raw packet capture).

It NEVER writes HyperHDR's configuration (a partial 'setconfig' resets everything else to defaults
in HyperHDR 22 - that broke the database on 2026-11-23). It measures the smoothing that is currently
configured; change the value in HyperHDR's web UI between runs and pass --label to name the run.

For the current smoothing setting it:
  1. step test  - sends full-frame images that jump dark <-> bright and colour <-> colour,
                  measures how long HyperHDR's DDP output to the LEDs takes to reach 50% / 90%
                  of the new level, and the overshoot.
  2. noise test - sends a mid-grey picture with random per-pixel noise at 25/30/60 fps and measures
                  how much of that noise reaches the LEDs (frame-to-frame jitter of the output).
Then clears its test priority. Usage: python3 smoothing_profile.py [--label 150ms] [--password hyperhdr]
"""
import argparse, base64, json, random, socket, statistics, struct, threading, time

HOST = "127.0.0.1"
LED_HOST = None          # learned from the first DDP packet seen
PRIORITY = 2             # above everything else while testing
W, H = 16, 9             # stimulus image size


class Api:
    def __init__(self, password):
        self.s = socket.create_connection((HOST, 19444), timeout=5)
        self.f = self.s.makefile("rwb")
        r = self.call({"command": "authorize", "subcommand": "login", "password": password})
        if not r.get("success"):
            raise SystemExit("login failed: %s" % r)

    def call(self, obj, want_reply=True):
        self.f.write((json.dumps(obj) + "\n").encode()); self.f.flush()
        if not want_reply:
            return None
        while True:
            line = self.f.readline()
            if not line:
                raise SystemExit("HyperHDR closed the connection")
            r = json.loads(line)
            if r.get("command", "").startswith(obj["command"]) or "error" in r:
                return r

    def image(self, rgb_bytes):
        self.call({"command": "image", "imagewidth": W, "imageheight": H, "priority": PRIORITY,
                   "origin": "smoothing-profile",
                   "imagedata": base64.b64encode(rgb_bytes).decode()})

    def get_smoothing(self):
        r = self.call({"command": "config", "subcommand": "getconfig"})
        return r["info"]["smoothing"]


    def clear(self):
        self.call({"command": "clear", "priority": PRIORITY})


class Sniffer(threading.Thread):
    """Records (time, mean LED level, per-LED values) for every DDP packet HyperHDR sends."""
    def __init__(self):
        super().__init__(daemon=True)
        self.samples = []      # (t, level, values tuple)
        self.lock = threading.Lock()
        self.running = True

    def run(self):
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
        s.settimeout(0.2)
        while self.running:
            try:
                pkt, addr = s.recvfrom(65535)
            except socket.timeout:
                continue
            if addr[0] != "br0" or struct.unpack("!H", pkt[12:14])[0] != 0x0800:
                continue
            ip = pkt[14:]
            if ip[9] != 17:
                continue
            ihl = (ip[0] & 15) * 4
            if struct.unpack("!H", ip[ihl + 2:ihl + 4])[0] != 4048:
                continue
            data = ip[ihl + 8 + 10:]          # skip UDP header + 10-byte DDP header
            if not data:
                continue
            t = time.monotonic()
            level = sum(data) / len(data)
            with self.lock:
                self.samples.append((t, level, data))

    def window(self, t0, t1):
        with self.lock:
            return [x for x in self.samples if t0 <= x[0] <= t1]


def solid(r, g, b):
    return bytes([r, g, b]) * (W * H)


def step_test(api, sn, a, b, hold=1.4, reps=3):
    """Alternate solid colours a/b; returns list of (t50_ms, t90_ms, overshoot_pct)."""
    results = []
    api.image(solid(*a)); time.sleep(hold)
    for i in range(reps * 2):
        src, dst = (a, b) if i % 2 == 0 else (b, a)
        before = sn.window(time.monotonic() - 0.3, time.monotonic())
        t0 = time.monotonic()
        api.image(solid(*dst))
        time.sleep(hold)
        after = sn.window(t0, time.monotonic())
        if not before or len(after) < 10:
            continue
        start = statistics.mean(x[1] for x in before[-10:])
        end = statistics.mean(x[1] for x in after[-15:])
        span = end - start
        if abs(span) < 1:
            continue
        t50 = t90 = None
        peak = 0.0
        for t, lvl, _ in after:
            frac = (lvl - start) / span
            peak = max(peak, frac)
            if t50 is None and frac >= 0.5: t50 = (t - t0) * 1000
            if t90 is None and frac >= 0.9: t90 = (t - t0) * 1000
        results.append((t50, t90, max(0.0, (peak - 1) * 100)))
    return results


def noise_test(api, sn, fps, seconds=5.0, amp=40):
    """Mid-grey + random noise at `fps`. Returns (input jitter, output jitter) as mean |delta| per LED channel."""
    rnd = random.Random(1234)
    period = 1.0 / fps
    t0 = time.monotonic(); nxt = t0; prev_in = None; in_d = []
    while time.monotonic() - t0 < seconds:
        frame = bytes(max(0, min(255, 128 + rnd.randint(-amp, amp))) for _ in range(W * H * 3))
        api.image(frame)
        if prev_in is not None:
            in_d.append(sum(abs(x - y) for x, y in zip(frame, prev_in)) / len(frame))
        prev_in = frame
        nxt += period
        time.sleep(max(0, nxt - time.monotonic()))
    out = sn.window(t0 + 1.0, time.monotonic())      # skip the first second (settling)
    # sample the LED output at the input frame rate so both jitters are per-frame
    picks, nt = [], out[0][0] if out else 0
    for s in out:
        if s[0] >= nt:
            picks.append(s[2]); nt += period
    out_d = [sum(abs(x - y) for x, y in zip(p, q)) / len(p) for p, q in zip(picks[1:], picks)]
    return (statistics.mean(in_d) if in_d else 0, statistics.mean(out_d) if out_d else 0)


def cpu_ticks(pid):
    with open("/proc/%d/stat" % pid) as f:
        p = f.read().split(")")[1].split()
    return int(p[11]) + int(p[12])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="current", help="name for this run, e.g. the smoothing time set in the web UI")
    ap.add_argument("--password", default="hyperhdr")
    args = ap.parse_args()

    import subprocess
    hpid = int(subprocess.check_output(["pidof", "hyperhdr"]).split()[0])
    api = Api(args.password)
    print("current smoothing (read-only):", json.dumps(api.get_smoothing()))
    sn = Sniffer(); sn.start()
    try:
        time.sleep(1.0)
        c0, w0 = cpu_ticks(hpid), time.monotonic()
        bw = step_test(api, sn, (8, 8, 8), (230, 230, 230))
        col = step_test(api, sn, (220, 30, 20), (20, 40, 220), reps=2)
        noise = {f: noise_test(api, sn, f) for f in (25, 30, 60)}
        cpu = (cpu_ticks(hpid) - c0) / os_hz() / (time.monotonic() - w0) * 100
        def agg(rs, i):
            v = [r[i] for r in rs if r[i] is not None]
            return statistics.median(v) if v else float("nan")
        passed = {f: (n[1] / n[0] * 100 if n[0] else float("nan")) for f, n in noise.items()}
        print("%s: b/w t50=%5.0f ms t90=%5.0f ms overshoot=%4.1f%%  colour t90=%5.0f ms  "
              "noise passed 25fps=%4.0f%% 30fps=%4.0f%% 60fps=%4.0f%%  hyperhdr cpu=%4.1f%%"
              % (args.label, agg(bw, 0), agg(bw, 1), agg(bw, 2), agg(col, 1), passed[25], passed[30], passed[60], cpu), flush=True)
    finally:
        api.clear()
        sn.running = False
        print("cleared test priority (configuration was not modified)")


def os_hz():
    import os
    return os.sysconf(os.sysconf_names["SC_CLK_TCK"])


if __name__ == "__main__":
    main()
