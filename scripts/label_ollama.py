"""Label every file locally with Ollama (free, offline, no rate limits).

  python scripts/label_ollama.py                # all files (resumes where it stopped)
  python scripts/label_ollama.py --skip-placed  # only files without a GPS location folder
  python scripts/label_ollama.py --only 20      # just 20 files, to test

Sends each 256px preview thumbnail to Ollama's local /api/chat endpoint with
JSON-mode output. Results are saved incrementally to work/labels/ollama.json
so the dashboard animates photos flying into their folders live.

Optional environment variables:
  OLLAMA_HOST     base URL (default: http://127.0.0.1:11434)
  OLLAMA_MODEL    vision model name (default: auto-detect, prefers qwen2.5vl:7b)
  OLLAMA_WORKERS  parallel requests (default: 2)
"""
import base64, io, json, os, re, sys, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
from common import CAPTIONS_OUT, DATA, LABELS, PLACES_CFG, THUMBS, categories, load, save

HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
WORKERS = int(os.environ.get("OLLAMA_WORKERS", 1))
WITH_CAPTIONS = os.environ.get("OLLAMA_CAPTIONS", "0") == "1"
THUMB_PX = int(os.environ.get("OLLAMA_THUMB_PX", 168))
PREFERRED_MODELS = (
    "qwen2.5vl:3b",
    "gemma3:4b",
    "qwen2.5vl:7b",
    "qwen2.5vl",
    "qwen3-vl",
    "gemma3:12b",
    "llama3.2-vision",
    "minicpm-v",
    "llava",
)


def list_models():
    req = urllib.request.Request(f"{HOST}/api/tags")
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [m.get("name", "") for m in (data.get("models") or []) if m.get("name")]


def pick_model():
    env_model = os.environ.get("OLLAMA_MODEL", "").strip()
    try:
        installed = list_models()
    except Exception as e:
        sys.exit(f"Could not connect to Ollama at {HOST} ({e}). Make sure Ollama is running (`brew services start ollama`).")
    if env_model:
        return env_model
    for pref in PREFERRED_MODELS:
        for name in installed:
            if name == pref or name.startswith(pref + ":") or name.split(":")[0] == pref:
                return name
    if installed:
        return installed[0]
    sys.exit("No Ollama models installed. Run: ollama pull qwen2.5vl:7b")


def classify_one(rec, model, folders_by_kind, valid_by_kind):
    thumb = os.path.join(THUMBS, f"{rec['id']}.jpg")
    if not os.path.exists(thumb):
        return str(rec["id"]), None, "missing thumbnail"
    kind = rec["kind"]
    extra = ""
    if kind == "video":
        extra = f" This is a frame from a {rec.get('duration', 0):.0f}s video."
    elif rec.get("ext") == ".png":
        extra = " This file is a PNG (often a screenshot)."
    if WITH_CAPTIONS:
        prompt = (
            f"Classify this {kind} into one folder key from the list.{extra}\n"
            f"{folders_by_kind[kind]}\n"
            'Reply ONLY JSON: {"key": "food", "caption": "5-8 words", "text": "readable text or empty"}.'
        )
        num_predict = 96
    else:
        prompt = (
            f"Pick the single best folder key for this {kind}.{extra}\n"
            f"{folders_by_kind[kind]}\n"
            'Reply ONLY JSON: {"key": "food"}.'
        )
        num_predict = 18

    try:
        with Image.open(thumb) as im:
            im = im.convert("RGB").resize((THUMB_PX, THUMB_PX))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=75)
            img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        with open(thumb, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode("ascii")

    payload = json.dumps({
        "model": model,
        "stream": False,
        "format": "json",
        "keep_alive": "15m",
        "options": {"temperature": 0, "num_predict": num_predict, "num_ctx": 1024},
        "messages": [{"role": "user", "content": prompt, "images": [img_b64]}],
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{HOST}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    valid = valid_by_kind[kind]
    last_err = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = ((data.get("message") or {}).get("content") or "").strip()
            try:
                obj = json.loads(content)
            except ValueError:
                m = re.search(r"\{[^{}]*\}", content, re.S)
                obj = json.loads(m.group(0)) if m else {}
            key = str(obj.get("key") or obj.get("folder") or "").strip()
            cap = str(obj.get("caption") or "").strip()[:160]
            ocr = str(obj.get("text") or "").strip()[:240]
            if key in valid:
                return str(rec["id"]), key, cap, ocr, ""
            # Fallback: check if any valid key appears verbatim in the output
            for vk in valid:
                if re.search(rf"\b{re.escape(vk)}\b", content):
                    return str(rec["id"]), vk, cap, ocr, ""
            last_err = f"unexpected key: {content[:80]}"
        except Exception as e:
            last_err = str(e)[:120]
            if attempt == 0:
                time.sleep(1.5)
    return str(rec["id"]), None, "", "", last_err


def main():
    model = pick_model()
    inv = load(os.path.join(DATA, "inventory.json"), [])
    if not inv:
        sys.exit("No inventory found. Run scan.py first.")
    cats = categories()
    skip_placed = "--skip-placed" in sys.argv
    dupes = load(os.path.join(DATA, "dupes.json"), []) or []
    dupe_ids = {d for g in dupes for d in (g.get("dupes") or [])}
    priority_keys = set((load(PLACES_CFG, {}) or {}).get("priority_categories") or [])
    priority_kinds = {c["kind"] for c in cats if c["key"] in priority_keys}

    os.makedirs(LABELS, exist_ok=True)
    out_path = os.path.join(LABELS, "ollama.json")
    existing = load(out_path, {}) or {}
    captions = load(CAPTIONS_OUT, {}) or {}

    todo = []
    skipped_dupes, skipped_placed_kind = 0, 0
    for r in inv:
        if r["id"] in dupe_ids:
            skipped_dupes += 1
            continue
        if r.get("place_key"):
            if skip_placed or r["kind"] not in priority_kinds:
                skipped_placed_kind += 1
                continue
        if str(r["id"]) in existing:
            continue
        todo.append(r)

    if "--only" in sys.argv:
        todo = todo[:int(sys.argv[sys.argv.index("--only") + 1])]

    if not todo:
        print(f"All files are already labelled — skipping Ollama ({skipped_dupes} dupes, {skipped_placed_kind} placed).", flush=True)
        sys.exit(0)

    folders_by_kind = {}
    valid_by_kind = {}
    for kind in ("photo", "video"):
        kc = [c for c in cats if c["kind"] == kind]
        folders_by_kind[kind] = "\n".join(f"- {c['key']}: {c['rule']}" for c in kc)
        valid_by_kind[kind] = [c["key"] for c in kc]

    label_names = {c["key"]: c["label"] for c in cats}
    name_by_id = {str(r["id"]): r.get("name", f"#{r['id']}") for r in todo}

    print(f"Ollama ({model}) is labelling {len(todo)} files ({WORKERS} at a time, {len(existing)} cached)...", flush=True)
    t0, done, failed = time.time(), 0, 0
    lock = threading.Lock()

    with ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(classify_one, r, model, folders_by_kind, valid_by_kind) for r in todo]
        for f in as_completed(futs):
            rid, key, cap, ocr, err = f.result()
            with lock:
                done += 1
                fname = name_by_id.get(rid, f"#{rid}")
                if key:
                    existing[rid] = key
                    if cap or ocr:
                        captions[rid] = {"caption": cap, "text": ocr}
                    note = f" — {cap}" if cap else ""
                    print(f"✓ [{done}/{len(todo)}] {fname} → {label_names.get(key, key)}{note}", flush=True)
                else:
                    failed += 1
                    print(f"· [{done}/{len(todo)}] {fname} skipped ({err})", flush=True)
                print(f"PROGRESS {done} {len(todo)}", flush=True)
                if done % 10 == 0 or done == len(todo):
                    save(out_path, existing)
                    save(CAPTIONS_OUT, captions)

    save(out_path, existing)
    save(CAPTIONS_OUT, captions)
    print(f"Done in {time.time() - t0:.0f}s: {done - failed} labelled, {failed} skipped", flush=True)
    sys.exit(1 if failed > 0.1 * len(todo) else 0)


if __name__ == "__main__":
    main()
