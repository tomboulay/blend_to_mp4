#!/usr/bin/env python3
"""
Step 2: render every 'todo' row of manifest.csv into a hologram MP4, a full-size PNG poster frame,
and a small JPEG thumbnail in <out>/thumbnails/ (same folder layout as your minis).

  python3 run_batch.py manifest.csv /path/to/minis            # renders into ./holograms
  python3 run_batch.py manifest.csv /path/to/minis --limit 5   # try a few first
  python3 run_batch.py manifest.csv /path/to/minis --only dragon --still-only   # quick look-dev

Progress is saved to the manifest after every mini, so you can stop (Ctrl-C) and re-run any
time; finished rows are skipped. Failed rows are retried with --retry-failed.

Blender is pinned to 4.5.17 LTS. The script looks for it in this order:
  --blender PATH, $BLENDER, "/Applications/Blender 4.5.17.app", "/Applications/Blender.app",
  then 'blender' on the PATH, and refuses to run with any other version.
"""
import argparse, csv, json, os, re, shutil, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
REQUIRED = "4.5.17"
MAC_CANDIDATES = ["/Applications/Blender 4.5.17.app/Contents/MacOS/Blender",
                  "/Applications/Blender 4.5.app/Contents/MacOS/Blender",
                  "/Applications/Blender.app/Contents/MacOS/Blender"]


def say(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def find_blender(explicit):
    cands = [explicit] if explicit else []
    if os.environ.get("BLENDER"):
        cands.append(os.environ["BLENDER"])
    cands += MAC_CANDIDATES + [shutil.which("blender") or ""]
    tried = []
    for c in cands:
        if not c or not os.path.exists(c):
            continue
        try:
            out = subprocess.run([c, "-b", "--factory-startup", "--version"], capture_output=True,
                                 text=True, timeout=120).stdout
        except Exception as ex:
            tried.append(f"{c}: {ex}")
            continue
        m = re.search(r"Blender (\d+\.\d+\.\d+)", out)
        ver = m.group(1) if m else "unknown"
        if ver == REQUIRED:
            return c, ver
        tried.append(f"{c}: version {ver}")
        if explicit:
            break
    sys.exit(f"Blender {REQUIRED} LTS not found.\n  Tried: " + ("\n  ".join(tried) or "nothing found") +
             f"\nInstall {REQUIRED} from https://download.blender.org/release/Blender4.5/ "
             f"(it can sit next to other versions, e.g. as 'Blender 4.5.17.app') or pass --blender PATH.")


def safe_name(s):
    s = re.sub(r"[^\w .\-]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip() or "mini"


def write_manifest(path, rows, fields):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


THUMB_SCRIPT = r"""
import bpy, json, os, sys
jobs = json.loads(open(sys.argv[sys.argv.index("--") + 1]).read())
sc = bpy.context.scene
sc.render.image_settings.file_format = "JPEG"; sc.render.image_settings.quality = 88
sc.render.image_settings.color_mode = "RGB"
for png, jpg, size in jobs:
    os.makedirs(os.path.dirname(jpg), exist_ok=True)
    img = bpy.data.images.load(png); img.scale(size, size); img.save_render(jpg, scene=sc)
    bpy.data.images.remove(img)
print("THUMBS_OK", len(jobs))
"""


def make_thumbs_from_posters(blender, rows, fields, a, out_root):
    """Thumbnails for minis rendered before thumbnails existed: one Blender process, no re-render."""
    import tempfile
    jobs = []
    for r in rows:
        if r["status"] not in ("done", "preview") or not r.get("output"):
            continue
        png = out_root / (os.path.splitext(r["output"])[0] + ".png")
        if not png.exists():
            continue
        rel = Path(r["output"]).with_suffix(".jpg")
        jpg = out_root / "thumbnails" / rel
        jobs.append((str(png), str(jpg), a.thumb_size))
        r["thumbnail"] = str(Path("thumbnails") / rel)
    if not jobs:
        print("No rendered posters found to make thumbnails from.")
        return
    with tempfile.TemporaryDirectory() as td:
        sp, jp = Path(td) / "thumbs.py", Path(td) / "jobs.json"
        sp.write_text(THUMB_SCRIPT); jp.write_text(json.dumps(jobs))
        out = subprocess.run([blender, "-b", "--factory-startup", "-P", str(sp), "--", str(jp)],
                             capture_output=True, text=True).stdout
    print(f"Thumbnails: {out.count('THUMBS_OK') and len(jobs)} written to {out_root / 'thumbnails'}")
    write_manifest(a.manifest, rows, fields)
    subprocess.run([sys.executable, str(HERE / "build_review.py"), a.manifest, str(out_root)])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("manifest")
    ap.add_argument("minis_dir", help="the folder you gave build_manifest.py")
    ap.add_argument("--out", default="holograms", help="output folder (default ./holograms)")
    ap.add_argument("--blender", default="")
    ap.add_argument("--res", type=int, default=768,
                    help="square size; 768 = 2 x 384 LEDs, the most the XG2C can show (default)")
    ap.add_argument("--seconds", type=float, default=12)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--samples", type=int, default=0, help="Eevee samples (default 32; 16 is faster, 64 smoother)")
    ap.add_argument("--max-faces", type=int, default=400_000, help="decimate meshes above this (default 400k)")
    ap.add_argument("--workers", type=int, default=1,
                    help="parallel Blender processes (1 is best for Eevee on a laptop GPU)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N renders")
    ap.add_argument("--only", default="", help="only rows whose file/monster contains this text")
    ap.add_argument("--still-only", action="store_true", help="poster + thumbnail only (fast colour check)")
    ap.add_argument("--thumb-size", type=int, default=256, help="thumbnail size in pixels (default 256)")
    ap.add_argument("--thumb-angles", default="0,90,180,270",
                    help="extra thumbnails at these turntable angles (default 0,90,180,270; '' for none). "
                         "Saved as thumbnails/<name>_a000.jpg, _a090.jpg ...")
    ap.add_argument("--view-angle", type=float, default=45,
                    help="turntable angle for poster/thumbnail: 45 three-quarter (default), 0 front for -Y-facing minis")
    ap.add_argument("--thumbs-only", action="store_true",
                    help="make thumbnails for rows already rendered (from their PNG posters, no re-render)")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--no-polar", dest="polar", action="store_false",
                    help="skip the polar MP4 (by default every mini gets a square MP4 and a polar one "
                         "in <out>/polar/; the polar one needs ffmpeg)")
    ap.set_defaults(polar=True)
    ap.add_argument("--polar", dest="polar", action="store_true", help=argparse.SUPPRESS)  # old flag, now the default
    ap.add_argument("--polar-only", action="store_true",
                    help="make polar MP4s for minis already rendered, without re-rendering (needs ffmpeg)")
    import make_polar
    pg = ap.add_argument_group("polar layout (see make_polar.py)")
    make_polar.add_layout_args(pg)
    ap.add_argument("--redo", action="store_true",
                    help="also re-render rows already done (combine with --only to pick which)")
    ap.add_argument("--timeout-min", type=float, default=60)
    ap.add_argument("-q", "--quiet", action="store_true", help="one line per mini, no step-by-step progress")
    ap.add_argument("--fallback-up", choices=["z", "y", "guess"], default="z",
                    help="minis without a flat platform: z = trust the file's up axis (default), y = Y-up exports, "
                         "guess = Y-up if much longer along Y")
    ap.add_argument("--color-by", choices=["shape", "auto", "object"], default="shape",
                    help="shape (default): color zones by shape; object: one color per object of a .blend; "
                         "auto: object for multi-object .blend files, shape otherwise")
    ap.add_argument("--shape-style", choices=["bold", "soft"], default="bold",
                    help="bold (default): distinct lower/middle/top zones and strong edge accents; soft: gentle blend")
    ap.add_argument("--require-gpu", action="store_true",
                    help="fail a mini if Eevee falls back to software rendering (use on rented GPU machines)")
    ap.add_argument("--gpu-backend", choices=["opengl", "vulkan"], default=os.environ.get("BLEND2MP4_GPU_BACKEND"),
                    help="Linux only: Blender graphics backend (setup_runpod.sh picks the one that works)")
    ap.add_argument("-v", "--verbose", action="store_true", help="also show Blender's own output and the command line")
    a = ap.parse_args()

    blender, ver = find_blender(a.blender)
    say(f"Blender {ver}: {blender}")
    script = HERE / "render_mini.py"
    root = Path(a.minis_dir).expanduser().resolve()
    out_root = Path(a.out).expanduser().resolve()
    (out_root / "_logs").mkdir(parents=True, exist_ok=True)

    with open(a.manifest, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)
    for extra in ("render_info", "thumbnail", "thumb_views", "polar"):
        if extra not in fields:
            fields = fields + [extra]
            for r in rows:
                r.setdefault(extra, "")

    if a.thumbs_only:
        make_thumbs_from_posters(blender, rows, fields, a, out_root)
        return
    polarize = None
    if (a.polar and not a.still_only) or a.polar_only:
        import make_polar
        try:
            polarize = make_polar.Polarizer(a)
            say(f"Polar output: {a.size}, column 0 at {a.start}, {a.direction}, row 0 = {a.origin}, {a.span} "
                f"-> {out_root / 'polar'}")
        except RuntimeError as ex:
            if a.polar_only:
                sys.exit(str(ex))
            say(f"WARNING: no polar videos this run ({ex}). Square videos are still made; "
                f"add the polar ones later with --polar-only.")
    if a.polar_only:
        done_rows = [r for r in rows if r["status"] == "done" and r.get("output", "").endswith(".mp4")
                     and (not a.only or a.only.lower() in (r["file"] + " " + r["monster"]).lower())]
        say(f"Converting {len(done_rows)} rendered minis to polar")
        for k, r in enumerate(done_rows, 1):
            src = out_root / r["output"]
            dst = out_root / "polar" / r["output"]
            try:
                polarize(src, dst)
                r["polar"] = str(dst.relative_to(out_root))
                say(f"[{k}/{len(done_rows)}] OK   {r['polar']}")
            except Exception as ex:
                say(f"[{k}/{len(done_rows)}] FAIL {r['output']}: {ex}")
        write_manifest(a.manifest, rows, fields)
        return

    # "preview" = only the still was rendered (--still-only), so a full run still has to make its video
    wanted = {"todo", "preview"} | ({"failed"} if a.retry_failed else set()) | ({"done", "failed"} if a.redo else set())
    todo = [r for r in rows if r["status"] in wanted
            and (not a.only or a.only.lower() in (r["file"] + " " + r["monster"]).lower())]
    if a.limit:
        todo = todo[:a.limit]
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    say(f"Manifest {a.manifest}: {len(rows)} rows (" + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) + ")")
    say(f"Settings: Eevee, {a.res}px, {a.seconds:g}s at {a.fps} fps"
        + (", stills only" if a.still_only else "") + f", workers {a.workers}, timeout {a.timeout_min:g} min, "
        f"output {out_root}")
    say(f"{len(todo)} to render now" + (f" (filter '{a.only}')" if a.only else "")
        + (f" (limit {a.limit})" if a.limit else ""))
    lock = threading.Lock()

    def render(r):
        files = [f.strip() for f in r["file"].split("|") if f.strip()]
        srcs = [str(root / f) for f in files]
        stem = Path(files[0]).stem
        if len(files) > 1:   # "1_Goblin King" + "2_Goblin King" -> "Goblin King"
            stem = re.sub(r"^\d+[ _\-.]+", "", stem) or stem
        name = safe_name(stem)
        sub = r["folder"] if r["folder"] not in ("", ".") else ""
        dst = out_root / sub / f"{name}.mp4"
        thumb = out_root / "thumbnails" / sub / f"{name}.jpg"
        pal = json.dumps({**{k: r[k] for k in ("primary", "secondary", "accent", "rim")}, "type": r.get("type", "")})
        cmd = [blender, "-b", "--factory-startup", "-noaudio"] + \
              (["--gpu-backend", a.gpu_backend] if a.gpu_backend else []) + ["-P", str(script), "--",
               "--input", *srcs, "--output", str(dst), "--palette", pal,
               "--base-mode", r.get("base_mode") or "hide", "--res", str(a.res),
               "--seconds", str(a.seconds), "--fps", str(a.fps), "--max-faces", str(a.max_faces),
               "--thumb", str(thumb), "--thumb-size", str(a.thumb_size), "--view-angle", str(a.view_angle),
               "--thumb-angles", a.thumb_angles]
        if a.samples:
            cmd += ["--samples", str(a.samples)]
        if r.get("paint"):   # exact per-part colors from a paint spec (path relative to this folder or absolute)
            spec = Path(r["paint"]).expanduser()
            cmd += ["--paint", str(spec if spec.is_absolute() else HERE / spec)]
        if a.still_only:
            cmd.append("--still-only")
        if a.require_gpu:
            cmd.append("--require-gpu")
        cmd += ["--color-by", a.color_by, "--shape-style", a.shape_style, "--fallback-up", a.fallback_up]
        t = time.time()
        log = out_root / "_logs" / sub / f"{name}.log"   # mirrors folders, so same-named minis don't clash
        log.parent.mkdir(parents=True, exist_ok=True)
        with lock:
            started[0] += 1
            idx = started[0]
        tag = f"[{idx}/{len(todo)}]"
        say(f"{tag} START {r['file']}")
        say(f"{' ' * len(tag)}  monster: {r['monster'] or '?'} ({r['type'] or 'type ?'}) | "
            + (f"paint spec {r['paint']}" if r.get("paint") else f"colors from {r['palette_from']}")
            + f" | base {r.get('base_mode') or 'hide'} | -> {dst.relative_to(out_root)}")
        if a.verbose:
            say("  command: " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
        prefix = f"   {name[:24]:24} " if a.workers > 1 else "   "
        lines = []
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                errors="replace", bufsize=1)
        timer = threading.Timer(a.timeout_min * 60, proc.kill)
        timer.start()
        try:
            for line in proc.stdout:       # stream Blender's output as it happens
                lines.append(line)
                if a.verbose or (not a.quiet and line.startswith("[mini]")):
                    print(prefix + line.rstrip().replace("[mini] ", ""), flush=True)
            proc.wait()
        finally:
            timer.cancel()
        text = "".join(lines)
        if time.time() - t >= a.timeout_min * 60 - 1:
            text += f"\nTIMEOUT after {a.timeout_min} min\n"
        log.write_text(text, encoding="utf-8", errors="replace")
        ok = re.search(r"RENDER_MINI_OK (\{.*\})", text)
        err = re.search(r"RENDER_MINI_ERROR: (.*)", text)
        with lock:
            if ok:
                info = json.loads(ok.group(1))
                if a.still_only and r["status"] == "done" and dst.exists():
                    pass   # new stills/thumbnails for a finished mini: keep its video and "done" status
                else:
                    r["status"] = "preview" if a.still_only else "done"
                    r["output"] = str(dst.relative_to(out_root)) if not a.still_only else str(dst.with_suffix(".png").relative_to(out_root))
                bits = ["base hidden" if info["base_found"] and r.get("base_mode", "hide") == "hide"
                        else ("base found" if info["base_found"] else "no base found")]
                if info["faces_in"] != info["faces_used"]:
                    bits.append(f"decimated {info['faces_in']:,}->{info['faces_used']:,} faces")
                bits.append(f"{info['seconds']}s")
                r["render_info"] = "; ".join(bits)
                r["thumbnail"] = str(thumb.relative_to(out_root)) if thumb.exists() else ""
                views = sorted(thumb.parent.glob(thumb.stem + "_a[0-9][0-9][0-9].jpg"))
                r["thumb_views"] = ";".join(str(v.relative_to(out_root)) for v in views)
                if polarize and not a.still_only:
                    pdst = out_root / "polar" / dst.relative_to(out_root)
                    try:
                        tp = time.time()
                        polarize(dst, pdst)
                        r["polar"] = str(pdst.relative_to(out_root))
                        bits.append("polar ok")
                        say(f"{' ' * len(tag)}  polar video -> {r['polar']} ({time.time() - tp:.1f}s)")
                    except Exception as ex:
                        bits.append("polar FAILED")
                        say(f"{' ' * len(tag)}  polar conversion failed: {ex}")
                    r["render_info"] = "; ".join(bits)
            else:
                tail = [l.rstrip() for l in lines if l.strip()][-12:]
                say(f"{tag} FAILED {r['file']}: " + (err.group(1) if err else "see log") + f"\n      log: {log}")
                for l in tail:
                    print("      | " + l, flush=True)
                r["status"] = "failed"
                r["render_info"] = ("FAILED: " + (err.group(1) if err else "see log " + log.name))[:200]
            write_manifest(a.manifest, rows, fields)
            dt = time.time() - t
            stats["done"] += 1
            stats["ok"] += ok is not None
            stats["spent"] += dt
            d = stats["done"]
            left = (len(todo) - d) * stats["spent"] / d / max(1, a.workers)
            eta = time.strftime("%a %H:%M", time.localtime(time.time() + left))
            say(f"{tag} {'OK  ' if ok else 'FAIL'} {dt:6.1f}s  {r['file']}"
                + (f"  ({r['render_info']})" if ok else "")
                + f"\n          {d}/{len(todo)} finished | avg {stats['spent'] / d:.0f}s per mini | "
                  f"~{left / 3600:.1f} h left | finish ~{eta}")
        return r, ok is not None, dt

    started, stats = [0], {"done": 0, "ok": 0, "spent": 0.0}
    t_all = time.time()
    try:
        with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
            futs = [ex.submit(render, r) for r in todo]
            for fu in as_completed(futs):
                fu.result()
    except KeyboardInterrupt:
        print("\nStopped. Progress is saved; re-run the same command to continue.")
    st = {}
    for r in rows:
        st[r["status"]] = st.get(r["status"], 0) + 1
    n_ok, done = stats["ok"], stats["done"]
    say(f"Batch finished: {n_ok} OK, {done - n_ok} failed this run, in {(time.time() - t_all) / 60:.1f} min. "
        f"Manifest now: " + ", ".join(f"{k}={v}" for k, v in sorted(st.items())))
    if done - n_ok:
        say(f"Failed rows: see the FAILED lines above and {out_root / '_logs'}; re-try with --retry-failed")
    subprocess.run([sys.executable, str(HERE / "build_review.py"), a.manifest, str(out_root)])


if __name__ == "__main__":
    main()
