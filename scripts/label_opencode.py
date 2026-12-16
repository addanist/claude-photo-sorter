"""Label every file with OpenCode running headless in the background.

  python scripts/label_opencode.py            # all batches (resumes where it stopped)
  python scripts/label_opencode.py --only 1   # just the first batch, to test

Uses the `opencode` CLI (from PATH, OpenCode Desktop, or Herd).
Contact sheets of 30 previews are grouped 3 per batch (about 90 files) and up to 4
batches run at once. Each batch's answer is saved to work/labels/opencode_NN.json,
so the dashboard can show progress and fly those photos into their folders.

Optional environment variables:
  OPENCODE_BIN       path to the opencode / opencode-cli binary
  OPENCODE_MODEL     model in provider/model format (defaults to OpenCode's default)
  OPENCODE_WORKERS   parallel batches (default: 4)
"""
import glob, json, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, LABELS, WORK, categories, find_opencode, load, save

SHEETS_PER_BATCH = int(os.environ.get("OPENCODE_SHEETS_PER_BATCH", 3))
WORKERS = int(os.environ.get("OPENCODE_WORKERS", 4))
MODEL = os.environ.get("OPENCODE_MODEL", "").strip()

opencode = find_opencode()
if not opencode:
    sys.exit("The `opencode` command was not found. Install OpenCode, or pick another labeler under Advanced.")

skip_placed = "--skip-placed" in sys.argv
sheet_dir = os.path.join(WORK, "sheets")
manifest_path = os.path.join(sheet_dir, "manifest.json")
if skip_placed or not glob.glob(os.path.join(sheet_dir, "sheet_*.jpg")):
    cmd_sheets = [sys.executable, os.path.join(os.path.dirname(__file__), "sheets.py")]
    if skip_placed:
        cmd_sheets.append("--unplaced")
    subprocess.run(cmd_sheets, check=True)
sheets = sorted(glob.glob(os.path.join(sheet_dir, "sheet_*.jpg")))
manifest = load(manifest_path, {}) or {}
inv = load(os.path.join(DATA, "inventory.json"))
cats = categories()
os.makedirs(LABELS, exist_ok=True)
if not sheets:
    print("All files already have location folders — skipping AI labeling.", flush=True)
    sys.exit(0)

folders = "\n".join(f"- {c['key']} ({c['kind']}): {c['rule']}" for c in cats)
batches = [sheets[i:i + SHEETS_PER_BATCH] for i in range(0, len(sheets), SHEETS_PER_BATCH)]
if "--only" in sys.argv:
    batches = batches[:int(sys.argv[sys.argv.index("--only") + 1])]


def ids_in(batch):
    if manifest:
        ids = []
        for s in batch:
            ids.extend(manifest.get(os.path.basename(s), []))
        if ids:
            return ids
    first = int(re.search(r"sheet_(\d+)", batch[0]).group(1)) * 30
    last = (int(re.search(r"sheet_(\d+)", batch[-1]).group(1)) + 1) * 30
    return [str(r["id"]) for r in inv[first:last]]


def parse_opencode_output(stdout):
    """Extract concatenated assistant text, total cost, and any error event from OpenCode --format json NDJSON."""
    texts, cost, err_msg, err_type, retry_ms = [], 0.0, "", "", 0
    parsed_any = False
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        parsed_any = True
        part = ev.get("part") or {}
        if ev.get("type") == "text" and isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif ev.get("type") == "step_finish" and isinstance(part.get("cost"), (int, float)):
            cost += float(part["cost"])
        elif ev.get("type") == "error":
            err = ev.get("error") or {}
            err_type = str(err.get("type") or "")
            err_msg = str(err.get("message") or err_type or "OpenCode error")
            retry_ms = int(err.get("retryAfterMs") or 0)
    if parsed_any:
        return "\n".join(texts), cost, err_msg, err_type, retry_ms
    return stdout or "", 0.0, "", "", 0


def run(n, batch):
    out = os.path.join(LABELS, f"opencode_{n:02d}.json")
    want = ids_in(batch)
    if os.path.exists(out) and set(want) <= set(load(out, {})):
        return n, len(want), 0.0, "cached"
    prompt = (
        "You sort a camera roll into folders. These are the folders, as key (kind): what goes in it\n"
        f"{folders}\n\n"
        "Look at all attached contact sheet images. "
        "Each sheet shows up to 30 square previews, each tagged in yellow with a number (its id). "
        "A tag with VIDEO is a video and must get a (video) folder. Every other tile is a photo and must get a "
        "(photo) folder. PNG usually means a screenshot. Give every id you see exactly one folder key from the list.\n\n"
        "Reply with only a JSON object mapping id to folder key, like {\"12\": \"food\", \"13\": \"selfies\"}. No other text.")
    cmd = [opencode, "run", "--archived", "--auto", "--format", "json"]
    if MODEL:
        cmd += ["--model", MODEL]
    for s in batch:
        cmd += ["-f", s]
    cmd.append(prompt)

    t0, why = time.time(), ""
    for attempt in range(4):
        if attempt:
            time.sleep(8 * attempt)
        try:
            r = subprocess.run(cmd, cwd=WORK, capture_output=True, text=True, timeout=900)
        except subprocess.TimeoutExpired:
            why = "took longer than 15 minutes"
            continue
        text, cost, err_msg, err_type, retry_ms = parse_opencode_output(r.stdout)
        if err_type == "provider.free-limit":
            mins = max(1, round(retry_ms / 60000)) if retry_ms else 60
            raise RuntimeError(f"OpenCode free usage limit reached (resets in ~{mins} min). Connect a provider in OpenCode, wait for reset, or use another labeler.")
        if not text and err_msg:
            text = err_msg
        elif not text and r.stderr:
            text = r.stderr
        m = re.search(r"\{[^{}]*\}", text, re.S)
        try:
            labels = {str(k): v for k, v in json.loads(m.group(0)).items() if str(k) in want} if m else {}
        except ValueError:
            labels = {}
        if len(labels) >= 0.9 * len(want):
            save(out, labels)
            return n, len(labels), cost, f"{time.time() - t0:.0f}s" + (f", try {attempt + 1}" if attempt else "")
        why = " ".join(text.split())[:160] or (r.stderr or "").strip()[:160] or "empty answer"
        with open(os.path.join(WORK, f"opencode_failed_{n:02d}.txt"), "w") as f:
            f.write(r.stdout or r.stderr or "")
        print(f"  batch {n + 1}: try {attempt + 1} gave no usable labels ({why}), retrying", flush=True)
    raise RuntimeError(f"batch {n + 1} failed after 4 tries: {why}")


model_desc = MODEL or "default"
print(f"OpenCode is labelling {len(inv)} files in {len(batches)} batches ({WORKERS} at a time, model {model_desc})...", flush=True)
t0, done, cost, failed = time.time(), 0, 0.0, []
with ThreadPoolExecutor(WORKERS) as ex:
    futs = [ex.submit(run, n, b) for n, b in enumerate(batches)]
    for f in as_completed(futs):
        try:
            n, k, c, how = f.result()
            done += 1
            cost += c
            print(f"PROGRESS {done} {len(batches)}", flush=True)
            print(f"  batch {done}/{len(batches)} done: {k} files ({how})", flush=True)
        except Exception as e:
            failed.append(str(e))
            print(f"  {e}", flush=True)

labelled = set()
for f in glob.glob(os.path.join(LABELS, "*.json")):
    labelled |= set(load(f, {}))
missing = len(inv) - len(labelled & {str(r["id"]) for r in inv})
print(f"Done in {time.time() - t0:.0f}s: {len(inv) - missing} labelled, {missing} missing"
      + (f", {len(failed)} batches failed (run again to retry)" if failed else ""), flush=True)
sys.exit(1 if failed else 0)
