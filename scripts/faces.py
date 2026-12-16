"""Local face / people grouping using macOS Apple Vision (runs on Apple Neural Engine).

  python scripts/faces.py            # cluster faces across all scanned photos
  python scripts/faces.py --only 200 # test on first 200 photos

Detects faces on 256px thumbnails with VNDetectFaceRectanglesRequest, crops each
face, extracts a 768-dim Vision feature print, and groups similar faces into
clusters in dashboard/data/people.json (with 128px avatars in dashboard/data/faces/).
100% local and offline; originals are never touched.
"""
import io, math, os, shutil, struct, sys, time

from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, THUMBS, WORK, load, save

FACES_DIR = os.path.join(DATA, "faces")
PEOPLE_OUT = os.path.join(DATA, "people.json")
PEOPLE_NAMES = os.path.join(WORK, "people_names.json")
SIM_THRESHOLD = float(os.environ.get("FACE_SIM_THRESHOLD", 0.56))


def main():
    if sys.platform != "darwin":
        print("Local face clustering uses macOS Vision framework (macOS only).", flush=True)
        save(PEOPLE_OUT, [])
        return
    try:
        import Vision
        from Foundation import NSData, NSURL
    except ImportError:
        sys.exit("Missing Apple Vision bindings. Run: .venv/bin/pip install pyobjc-framework-Vision pyobjc-framework-Quartz")

    inv = load(os.path.join(DATA, "inventory.json"), [])
    photos = [r for r in inv if r.get("kind") == "photo" and "error" not in r]
    if "--only" in sys.argv:
        photos = photos[:int(sys.argv[sys.argv.index("--only") + 1])]
    if not photos:
        save(PEOPLE_OUT, [])
        return

    print(f"Scanning {len(photos)} photos for faces (Apple Vision)...", flush=True)
    t0 = time.time()
    faces = []  # (photo_id, vec, crop_im, face_area)

    for idx, r in enumerate(photos, 1):
        thumb_path = os.path.join(THUMBS, f"{r['id']}.jpg")
        if not os.path.exists(thumb_path):
            continue
        try:
            url = NSURL.fileURLWithPath_(thumb_path)
            handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
            req = Vision.VNDetectFaceRectanglesRequest.alloc().init()
            ok, _ = handler.performRequests_error_([req], None)
            obs_list = req.results() or [] if ok else []
            if not obs_list:
                continue
            with Image.open(thumb_path) as im:
                im = im.convert("RGB")
                W, H = im.size
                for obs in obs_list:
                    bb = obs.boundingBox()
                    bw, bh = bb.size.width, bb.size.height
                    if bw < 0.09 or bh < 0.09:
                        continue  # skip tiny background faces
                    # Vision origin is bottom-left; PIL origin is top-left
                    cx = (bb.origin.x + bw / 2.0) * W
                    cy = (1.0 - (bb.origin.y + bh / 2.0)) * H
                    side = max(bw * W, bh * H) * 1.45
                    x0 = max(0, int(cx - side / 2))
                    y0 = max(0, int(cy - side / 2))
                    x1 = min(W, int(cx + side / 2))
                    y1 = min(H, int(cy + side / 2))
                    if x1 - x0 < 20 or y1 - y0 < 20:
                        continue
                    crop = im.crop((x0, y0, x1, y1)).resize((128, 128))
                    buf = io.BytesIO()
                    crop.save(buf, format="JPEG", quality=85)
                    nsdata = NSData.dataWithBytes_length_(buf.getvalue(), buf.tell())
                    fh = Vision.VNImageRequestHandler.alloc().initWithData_options_(nsdata, None)
                    fp = Vision.VNGenerateImageFeaturePrintRequest.alloc().init()
                    fok, _ = fh.performRequests_error_([fp], None)
                    if not fok or not fp.results():
                        continue
                    fobs = fp.results()[0]
                    n = fobs.elementCount()
                    raw = bytes(fobs.data())
                    v = struct.unpack(f"{n}f", raw)
                    norm = math.sqrt(sum(x * x for x in v)) or 1.0
                    vec = [x / norm for x in v]
                    faces.append((r["id"], vec, crop, bw * bh))
        except Exception:
            pass
        if idx % 25 == 0 or idx == len(photos):
            print(f"PROGRESS {idx} {len(photos)}", flush=True)
        if idx % 200 == 0 or idx == len(photos):
            print(f"👤 Scanned {idx}/{len(photos)} photos ({len(faces)} faces detected)", flush=True)

    # Greedy centroid clustering
    clusters = []  # [{"centroid": [...], "count": n, "photo_ids": set(), "best_area": a, "avatar": im}]
    for pid, vec, crop, area in faces:
        best_i, best_sim = -1, -1.0
        for ci, cl in enumerate(clusters):
            sim = sum(a * b for a, b in zip(vec, cl["centroid"]))
            if sim > best_sim:
                best_sim, best_i = sim, ci
        if best_sim >= SIM_THRESHOLD and best_i >= 0:
            cl = clusters[best_i]
            n = cl["count"]
            c = [(cl["centroid"][k] * n + vec[k]) / (n + 1) for k in range(len(vec))]
            cnorm = math.sqrt(sum(x * x for x in c)) or 1.0
            cl["centroid"] = [x / cnorm for x in c]
            cl["count"] = n + 1
            cl["photo_ids"].add(pid)
            if area > cl["best_area"]:
                cl["best_area"] = area
                cl["avatar"] = crop
        else:
            clusters.append({
                "centroid": vec,
                "count": 1,
                "photo_ids": {pid},
                "best_area": area,
                "avatar": crop,
            })

    # Keep clusters appearing in >= 2 distinct photos, sorted by size
    kept = [c for c in clusters if len(c["photo_ids"]) >= 2]
    kept.sort(key=lambda c: -len(c["photo_ids"]))
    kept = kept[:60]

    if os.path.isdir(FACES_DIR):
        shutil.rmtree(FACES_DIR)
    os.makedirs(FACES_DIR, exist_ok=True)
    saved_names = load(PEOPLE_NAMES, {}) or {}

    people = []
    for i, cl in enumerate(kept, 1):
        pid = f"person_{i}"
        avatar_rel = f"data/faces/{pid}.jpg"
        cl["avatar"].save(os.path.join(FACES_DIR, f"{pid}.jpg"), quality=85)
        people.append({
            "id": pid,
            "name": saved_names.get(pid) or f"Person {i}",
            "avatar": avatar_rel,
            "count": len(cl["photo_ids"]),
            "photo_ids": sorted(cl["photo_ids"]),
        })

    save(PEOPLE_OUT, people)
    print(f"Done in {time.time() - t0:.1f}s: found {len(faces)} faces -> {len(people)} people groups", flush=True)


if __name__ == "__main__":
    main()
