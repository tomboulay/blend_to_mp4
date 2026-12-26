#!/usr/bin/env python3
"""
Convert square hologram MP4s into the fan's polar layout: one column per blade angle, one row per LED.

  python3 make_polar.py holograms/Goblin.mp4 -o polar/Goblin.mp4
  python3 make_polar.py holograms/ -o polar/            # a whole folder (subfolders mirrored)

Default layout (Holofex XG2C: 1600 angles x 384 LEDs):
  - columns = blade angle, starting at 3 o'clock, going counter-clockwise, one full turn
  - rows    = LEDs along one blade, row 0 = the outer LED (rim), last row = the centre
Holofex doesn't publish its exact layout, so every part of it is an option:
  --size 1600x384  --start right|top|left|bottom  --direction ccw|cw  --origin rim|center
  --span radius|diameter   (diameter: each column is a full blade through the centre, columns cover 180 degrees)
Try a combination on the fan; once one looks right, use the same options for everything.

Needs ffmpeg on the PATH (RunPod: apt-get install -y ffmpeg; setup_runpod.sh does it).
Only the Python standard library is used: the warp itself is ffmpeg's 'remap' filter.
"""
import argparse, math, os, shutil, struct, subprocess, sys, tempfile, time
from pathlib import Path


def build_maps(w, h, src, start, direction, origin, span, folder):
    """Write ffmpeg remap tables (16-bit PGM): for each output pixel, which source pixel to take."""
    c = (src - 1) / 2.0
    R = src / 2.0 - 0.5
    a0 = {"right": 0.0, "top": 90.0, "left": 180.0, "bottom": 270.0}[start]
    sgn = 1.0 if direction == "ccw" else -1.0
    cover = 360.0 if span == "radius" else 180.0
    xs, ys = bytearray(), bytearray()
    for i in range(h):
        if span == "radius":
            t = (i + 0.5) / h
            r = R * (1.0 - t) if origin == "rim" else R * t
        else:  # diameter: row 0 = one tip of the blade, last row = the opposite tip
            t = (i + 0.5) / h * 2.0 - 1.0
            r = R * (-t if origin == "rim" else t)
        for j in range(w):
            th = math.radians(a0 + sgn * cover * (j + 0.5) / w)
            x = min(src - 1, max(0, int(round(c + r * math.cos(th)))))
            y = min(src - 1, max(0, int(round(c - r * math.sin(th)))))   # image y points down
            xs += struct.pack(">H", x)
            ys += struct.pack(">H", y)
    hdr = f"P5\n{w} {h}\n65535\n".encode()
    xp, yp = Path(folder) / "xmap.pgm", Path(folder) / "ymap.pgm"
    xp.write_bytes(hdr + bytes(xs))
    yp.write_bytes(hdr + bytes(ys))
    return xp, yp


def probe_size(ffmpeg, path):
    out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    import re
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", out)
    if not m:
        raise RuntimeError(f"can't read video size of {path}")
    return int(m.group(1)), int(m.group(2))


def convert(ffmpeg, src_mp4, dst_mp4, maps, crf=18):
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    xp, yp = maps
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(src_mp4), "-i", str(xp), "-i", str(yp),
           "-filter_complex", "[0:v]gblur=sigma=0.6[s];[s][1:v][2:v]remap=fill=black,format=yuv420p",
           "-c:v", "libx264", "-crf", str(crf), "-preset", "medium", "-an", "-movflags", "+faststart",
           str(dst_mp4)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[-500:])


def add_layout_args(ap):
    ap.add_argument("--size", default="1600x384", help="ANGLESxLEDS, default 1600x384 (Holofex XG2C)")
    ap.add_argument("--start", default="right", choices=["right", "top", "left", "bottom"],
                    help="where column 0 points (default right = 3 o'clock)")
    ap.add_argument("--direction", default="ccw", choices=["ccw", "cw"], help="column order (default ccw)")
    ap.add_argument("--origin", default="rim", choices=["rim", "center"], help="what row 0 is (default rim)")
    ap.add_argument("--span", default="radius", choices=["radius", "diameter"],
                    help="LEDs along one radius (default) or across the full diameter")


class Polarizer:
    """Builds the remap tables once per (source size, layout) and converts files with them."""
    def __init__(self, a):
        self.ffmpeg = shutil.which("ffmpeg")
        if not self.ffmpeg:
            raise RuntimeError("ffmpeg not found. RunPod/Ubuntu: apt-get install -y ffmpeg. "
                             "Mac: download a static ffmpeg build (e.g. from ffmpeg.org's macOS links) "
                             "and put it on your PATH.")
        self.w, self.h = map(int, a.size.lower().split("x"))
        self.layout = (a.start, a.direction, a.origin, a.span)
        self.tmp = tempfile.mkdtemp(prefix="polar_")
        self.maps = {}

    def __call__(self, src, dst):
        sw, sh = probe_size(self.ffmpeg, src)
        if sw != sh:
            raise RuntimeError(f"{src} is {sw}x{sh}; expected a square hologram video")
        if sw not in self.maps:
            d = Path(self.tmp) / str(sw)
            d.mkdir(exist_ok=True)
            self.maps[sw] = build_maps(self.w, self.h, sw, *self.layout, d)
        convert(self.ffmpeg, src, dst, self.maps[sw])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="a square .mp4 or a folder of them")
    ap.add_argument("-o", "--out", required=True, help="output .mp4, or output folder for a folder input")
    add_layout_args(ap)
    a = ap.parse_args()
    pol = Polarizer(a)
    src = Path(a.input)
    jobs = [(src, Path(a.out))] if src.is_file() else \
        [(p, Path(a.out) / p.relative_to(src)) for p in sorted(src.rglob("*.mp4"))
         if "polar" not in p.relative_to(src).parts]
    t0, bad = time.time(), 0
    for k, (s, d) in enumerate(jobs, 1):
        try:
            pol(s, d)
            print(f"[{k}/{len(jobs)}] {d}", flush=True)
        except Exception as ex:
            bad += 1
            print(f"[{k}/{len(jobs)}] FAILED {s}: {ex}", flush=True)
    print(f"Done: {len(jobs) - bad} converted, {bad} failed, {time.time() - t0:.0f}s "
          f"(layout {a.size}, start {a.start}, {a.direction}, row 0 = {a.origin}, {a.span})")


if __name__ == "__main__":
    main()
