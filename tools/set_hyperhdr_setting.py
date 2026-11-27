#!/usr/bin/env python3
"""
Safely change ONE key of ONE HyperHDR setting by editing its SQLite database OFFLINE (run on the LibreELEC box).
Never uses the JSON 'setconfig' API (a partial setconfig resets the rest of the config in HyperHDR 22).

  1. backs up hyperhdr.db
  2. stops service.hyperhdr (so it cannot overwrite the file from memory)
  3. changes only <type>.<key> for instance 0
  4. verifies: integrity ok, exactly one row changed, and in that row only <key> differs
     (otherwise restores the backup)
  5. starts service.hyperhdr

Usage: python3 set_hyperhdr_setting.py <type> <key> <json value>
   e.g. set_hyperhdr_setting.py smoothing time_ms 100
        set_hyperhdr_setting.py device restoreOriginalState false
"""
import json, shutil, sqlite3, subprocess, sys, time

DB = "/storage/.kodi/userdata/addon_data/service.hyperhdr/db/hyperhdr.db"


def rows(path):
    c = sqlite3.connect(path)
    r = {(t, i): (cfg, u) for t, cfg, i, u in c.execute("select type, config, hyperhdr_instance, updated_at from settings")}
    ok = c.execute("pragma integrity_check").fetchone()[0]
    c.close()
    return r, ok


def main():
    stype, skey, new_val = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
    backup = DB + time.strftime(".bak-%Y%m%d-%H%M%S")
    shutil.copy2(DB, backup)
    print("backup:", backup)

    subprocess.run(["systemctl", "stop", "service.hyperhdr"], check=True)
    for _ in range(30):
        if subprocess.run(["systemctl", "is-active", "--quiet", "service.hyperhdr"]).returncode != 0:
            break
        time.sleep(0.5)
    else:
        raise SystemExit("service.hyperhdr did not stop; nothing changed")
    print("service.hyperhdr stopped")

    before, ok = rows(DB)
    if ok != "ok":
        raise SystemExit("integrity check failed before edit: %s (nothing changed)" % ok)
    key = (stype, 0)
    if key not in before:
        raise SystemExit("no setting %s for instance 0 (nothing changed)" % stype)
    cfg = json.loads(before[key][0])
    if skey not in cfg:
        raise SystemExit("key %s not present in %s (nothing changed)" % (skey, stype))
    old_val = cfg[skey]
    cfg[skey] = new_val
    new_json = json.dumps(cfg, separators=(",", ":"))

    c = sqlite3.connect(DB)
    c.execute("update settings set config=? where type=? and hyperhdr_instance=0", (new_json, stype))
    c.commit(); c.close()

    after, ok = rows(DB)
    changed = [k for k in before if before[k][0] != after.get(k, (None,))[0]] + [k for k in after if k not in before]
    a, b = json.loads(before[key][0]), json.loads(after[key][0])
    diff_keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    if ok != "ok" or changed != [key] or diff_keys != [skey]:
        shutil.copy2(backup, DB)
        subprocess.run(["systemctl", "start", "service.hyperhdr"])
        raise SystemExit("verification failed (integrity=%s changed=%s diff=%s); backup restored" % (ok, changed, diff_keys))
    print("verified: integrity ok; only row %s changed; only key %s: %s -> %s" % (key, skey, old_val, new_val))
    print("other %d setting rows identical" % (len(after) - 1))

    subprocess.run(["systemctl", "start", "service.hyperhdr"], check=True)
    print("service.hyperhdr started")


if __name__ == "__main__":
    main()
