"""Step 4: build the folders.  python scripts/apply.py "/where/to/put/Sorted"

Reads labels from work/labels/*.json (Claude) and/or work/jev.json (Jev).
If both exist: Jev's answer wins when it is >= 70% confident, otherwise Claude's.
COPIES files into <output>/<Folder>/ and duplicates into <output>/_Review/duplicates/.
On a Mac (same disk) copies are APFS clones: instant and they take no extra space.
Originals are never moved, renamed or deleted. Also writes sorted.csv and duplicates.csv.
"""
import csv, glob, os, shutil, subprocess, sys

sys.path.insert(0, os.path.dirname(__file__))
from common import CATEGORIES, DATA, JEV_OUT, LABELS, PLACES_CATS, PLACES_CFG, WORK, all_categories, load, save

OVERRIDES = os.path.join(WORK, "overrides.json")
src_dir = load(os.path.join(DATA, "source.json"), {}).get("source", "")
default = os.path.join(os.path.dirname(src_dir.rstrip("/")), os.path.basename(src_dir.rstrip("/")) + " (sorted)") if src_dir else ""
dest = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else default)
if not dest:
    sys.exit('Usage: python scripts/apply.py "/where/to/put/Sorted"')
if src_dir and os.path.abspath(dest).startswith(os.path.abspath(src_dir) + os.sep):
    sys.exit("Put the sorted folders outside the photos folder, or the next scan would count them twice.")
recs = load(os.path.join(DATA, "inventory.json"))
all_cats_list = all_categories()
cats = {c["key"]: c for c in all_cats_list}
dupes = load(os.path.join(DATA, "dupes.json"), [])
blurry_ids = set(load(os.path.join(DATA, "blurry.json"), []))
overrides = load(OVERRIDES, {})

places_labels = load(os.path.join(LABELS, "_places.json"), {}) or {}
priority_cats = set((load(PLACES_CFG, {}) or {}).get("priority_categories") or [])
ai = {}
for f in sorted(glob.glob(os.path.join(LABELS, "*.json"))):
    if os.path.basename(f) == "_places.json":
        continue
    ai.update({str(k): v for k, v in load(f).items()})
jev = load(JEV_OUT, {})
if not ai and not jev and not places_labels:
    sys.exit("No labels yet. Label the files first (Ollama/OpenCode/Claude: work/labels/*.json, or Jev: scripts/label_jev.py).")

labels, fixed, missing = {}, 0, 0
for r in recs:
    k = str(r["id"])
    j = jev.get(k, {})
    ai_pick = j.get("key") if j.get("confidence", 0) >= 0.7 or k not in ai else ai.get(k)
    ai_pick = ai_pick or ai.get(k)
    place_pick = places_labels.get(k)
    # Priority order: priority visual categories (e.g. sunrise_sunset, food) > GPS location > other visual categories
    if ai_pick in priority_cats:
        pick = ai_pick
    elif place_pick:
        pick = place_pick
    else:
        pick = ai_pick
    if pick is None:
        missing += 1
    if pick not in cats or cats[pick]["kind"] != r["kind"]:  # photos only in photo folders, videos in video folders
        fallback = [c for c in cats.values() if c["kind"] == r["kind"]][-1]["key"]
        fixed += pick is not None
        pick = fallback
    labels[k] = pick

for k, v in overrides.items():  # moves made by hand in the dashboard win
    if k in labels and v in cats:
        labels[k] = v

save(os.path.join(DATA, "labels.json"), labels)
src_info = load(os.path.join(DATA, "source.json"), {})
src_info["sorted"] = os.path.abspath(dest)
save(os.path.join(DATA, "source.json"), src_info)
save(os.path.join(DATA, "categories.json"), all_cats_list)

dupe_of = {d: g for g in dupes for d in g["dupes"]}
byid = {r["id"]: r for r in recs}


def copy(src, dst):
    if sys.platform == "darwin" and subprocess.run(["cp", "-c", "-p", src, dst], capture_output=True).returncode == 0:
        return
    shutil.copy2(src, dst)


os.makedirs(dest, exist_ok=True)
old = os.path.join(dest, "sorted.csv")
if os.path.exists(old):  # rebuilding: remove only the copies this tool made last time
    with open(old) as f:
        for row in csv.DictReader(f):
            p = os.path.join(dest, row["file"])
            if os.path.isfile(p):
                os.remove(p)
    for d, subdirs, files in os.walk(dest, topdown=False):
        if d != dest and not os.listdir(d):
            os.rmdir(d)
with open(os.path.join(dest, "sorted.csv"), "w", newline="") as fc, \
     open(os.path.join(dest, "duplicates.csv"), "w", newline="") as fd:
    wc, wd = csv.writer(fc), csv.writer(fd)
    wc.writerow(["file", "folder", "original_path"])
    wd.writerow(["duplicate", "kept_copy", "type", "duplicate_path", "kept_path"])
    for n, r in enumerate(recs, 1):
        folder = cats[labels[str(r["id"])]]["label"].replace("&", "and").replace("/", "-")
        if r["id"] in dupe_of:
            g = dupe_of[r["id"]]
            k = byid[g["keep"]]
            wd.writerow([r["name"], k["name"], g["type"], r["path"], k["path"]])
            folder = os.path.join("_Review", "duplicates")
        elif r["id"] in blurry_ids and str(r["id"]) not in overrides:
            folder = os.path.join("_Review", "blurry")
        out_dir = os.path.join(dest, folder)
        os.makedirs(out_dir, exist_ok=True)
        target = os.path.join(out_dir, r["name"])
        if os.path.exists(target):  # same name from another folder/year
            b, e = os.path.splitext(r["name"])
            target = os.path.join(out_dir, f"{b}__{r['id']}{e}")
        if not os.path.exists(target):
            copy(r["path"], target)
        wc.writerow([os.path.relpath(target, dest), folder, r["path"]])
        if n % 25 == 0 or n == len(recs):
            print(f"PROGRESS {n} {len(recs)}", flush=True)
        if n % 500 == 0:
            print(f"  copied {n}/{len(recs)}", flush=True)

counts = {}
for r in recs:
    if r["id"] not in dupe_of:
        counts[labels[str(r["id"])]] = counts.get(labels[str(r["id"])], 0) + 1
print(f"Sorted into {dest}")
for k, c in cats.items():
    print(f"  {c['label']:24} {counts.get(k, 0)}")
print(f"  {'_Review/duplicates':24} {len(dupe_of)}")
if missing or fixed:
    print(f"  ({missing} files had no label and {fixed} had a wrong-type label; they went to the last folder of their kind)")
