"""
Blender 4.5.17 LTS script: color one miniature and render a looping hologram turntable.

Run headless (run_batch.py does this for you):
  blender -b --factory-startup -P render_mini.py -- \
      --input goblin.stl --output goblin.mp4 \
      --palette '{"primary":"#6A9A3A","secondary":"#8A6A44","accent":"#FFD040","rim":"#B0E070"}'

Options (after the "--"):
  --input PATH [PATH..] .stl, .obj or .blend; several files (e.g. figure + base) are merged
  --output PATH         .mp4 to write (a full-size .png poster frame is written next to it)
  --thumb PATH          also write a small .jpg thumbnail here
  --thumb-size N        thumbnail size in pixels (default 256)
  --view-angle DEG      turntable angle for the poster/thumbnail (default 45 = three-quarter view)
  --palette JSON        primary / secondary / accent / rim hex colors
  --base-mode MODE      hide (default) | ring | keep
  --res N               square resolution, default 1024
  --seconds S --fps F   loop length, default 12 s at 30 fps
  --samples N           Eevee render samples (default 32)
Rendering always uses Eevee (BLENDER_EEVEE_NEXT in 4.5), which runs on the Mac's GPU through Metal.
  --max-faces N         decimate meshes above this many faces (default 400000)
  --paint SPEC.py       per-mini paint spec: named parts with exact colors (see paint_specs/)
  --still-only          render just the thumbnail (fast look-dev check)
  --angles 0,90,180     with --still-only: also render these turntable angles (look-dev)
  --save-blend PATH     also save the prepared scene (for tweaking by hand)
"""
import argparse, colorsys, json, math, os, sys, time

import bpy
import bmesh
import mathutils
import numpy as np

REQUIRED_VERSION = (4, 5, 17)


def die(msg):
    print("RENDER_MINI_ERROR:", msg, flush=True)
    sys.exit(2)


if tuple(bpy.app.version) != REQUIRED_VERSION and os.environ.get("BLEND2MP4_ALLOW_ANY_BLENDER") != "1":
    die(f"This pipeline is pinned to Blender {'.'.join(map(str, REQUIRED_VERSION))} LTS, "
        f"but this is {bpy.app.version_string}.")


# ---------------------------------------------------------------- arguments
def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, nargs="+")
    ap.add_argument("--output", required=True)
    ap.add_argument("--palette", default="{}")
    ap.add_argument("--base-mode", default="hide", choices=["hide", "ring", "keep"])
    ap.add_argument("--res", type=int, default=1024)
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--samples", type=int, default=0)
    ap.add_argument("--max-faces", type=int, default=400_000)
    ap.add_argument("--keep-materials", action="store_true", help=argparse.SUPPRESS)  # reserved
    ap.add_argument("--still-only", action="store_true")
    ap.add_argument("--paint", default="")
    ap.add_argument("--angles", default="")
    ap.add_argument("--thumb", default="")
    ap.add_argument("--thumb-size", type=int, default=256)
    ap.add_argument("--thumb-angles", default="",
                    help="extra thumbnails at these turntable angles, e.g. 0,90,180,270 -> <thumb>_a000.jpg ...")
    ap.add_argument("--view-angle", type=float, default=45.0)
    ap.add_argument("--fallback-up", choices=["z", "y", "guess"], default="z",
                    help="when no flat platform is found: z = trust the file (default), y = it's a Y-up export, "
                         "guess = Y-up if the model is much longer along Y")
    ap.add_argument("--color-by", choices=["shape", "auto", "object"], default="shape",
                    help="shape (default); object: one color per object; auto: object for multi-object .blend files")
    ap.add_argument("--shape-style", choices=["bold", "soft"], default="bold",
                    help="bold (default): distinct lower/middle/top color zones; soft: the earlier gentle blend")
    ap.add_argument("--require-gpu", action="store_true",
                    help="stop if Eevee is running in software (llvmpipe) instead of on a real GPU")
    ap.add_argument("--preview-seconds", type=float, default=0,
                    help="render only the first N seconds of the loop (same spin speed) for quick comparisons")
    ap.add_argument("--save-blend", default="")
    return ap.parse_args(argv)


# ---------------------------------------------------------------- colors
def hex_to_srgb(h):
    h = h.strip().lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def srgb_to_linear(c):
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


def fan_safe(hexcol, min_value):
    """Black = LED off on a hologram fan, so lift dark colors to a minimum brightness."""
    r, g, b = hex_to_srgb(hexcol)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    v = max(v, min_value)
    return srgb_to_linear(colorsys.hsv_to_rgb(h, s, v)) + (1.0,)


# ---------------------------------------------------------------- scene setup
def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    return bpy.context.scene


def _mesh_arrays(me):
    nv, nl, nf = len(me.vertices), len(me.loops), len(me.polygons)
    co = np.empty(nv * 3, np.float32); me.vertices.foreach_get("co", co)
    lv = np.empty(nl, np.int32); me.loops.foreach_get("vertex_index", lv)
    ls = np.empty(nf, np.int32); me.polygons.foreach_get("loop_start", ls)
    lt = np.empty(nf, np.int32); me.polygons.foreach_get("loop_total", lt)
    return co.reshape(-1, 3), lv, ls, lt


def _mesh_from_arrays(name, parts):
    """Build one mesh from a list of (co, loop_verts, loop_start, loop_total) arrays, fast."""
    co = np.concatenate([p[0] for p in parts]); vofs = np.cumsum([0] + [len(p[0]) for p in parts[:-1]])
    lv = np.concatenate([p[1] + o for p, o in zip(parts, vofs)])
    lofs = np.cumsum([0] + [len(p[1]) for p in parts[:-1]])
    ls = np.concatenate([p[2] + o for p, o in zip(parts, lofs)])
    lt = np.concatenate([p[3] for p in parts])
    me = bpy.data.meshes.new(name)
    me.vertices.add(len(co)); me.vertices.foreach_set("co", co.ravel())
    me.loops.add(len(lv)); me.loops.foreach_set("vertex_index", lv)
    me.polygons.add(len(ls)); me.polygons.foreach_set("loop_start", ls); me.polygons.foreach_set("loop_total", lt)
    me.update(calc_edges=True)
    me.validate(clean_customdata=False)
    return me


def _collect_render_meshes():
    """World-space mesh data of every object that would show up in a render (modifiers & pose applied)."""
    deps = bpy.context.evaluated_depsgraph_get()
    parts = []
    for o in bpy.context.scene.objects:
        if o.type not in {"MESH", "CURVE", "SURFACE", "META", "FONT"} or o.hide_render or not o.visible_get():
            continue
        ev = o.evaluated_get(deps)
        try:
            me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=False, depsgraph=deps)
        except RuntimeError:
            continue
        if len(me.polygons):
            me.transform(o.matrix_world)
            parts.append(_mesh_arrays(me) + (o.name,))
        bpy.data.meshes.remove(me)
    return parts


def _load_parts(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        # Open the file as-is so armature poses, modifiers and collection visibility all apply,
        # bake what a render would show into plain arrays, then start a clean scene.
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
        for obj in bpy.context.scene.objects:      # render-level subdivision would multiply huge meshes
            for m in getattr(obj, "modifiers", []):
                if m.type == "SUBSURF":
                    m.levels = min(m.levels, 1)
        parts = _collect_render_meshes()
    elif ext in (".stl", ".obj"):
        reset_scene()
        (bpy.ops.wm.stl_import if ext == ".stl" else bpy.ops.wm.obj_import)(filepath=path)
        parts = _collect_render_meshes()
    else:
        die(f"unsupported file type: {ext}")
    if not parts:
        die(f"no visible mesh found in {os.path.basename(path)}")
    return parts


PART_NAMES = []   # original object names, indexed by the 'part' face attribute


def import_model(paths, keep_materials):
    """Load one or more files, merge them, return the mesh object in a fresh, empty scene.
    Each face remembers which input file it came from in the 'src' face attribute (0, 1, ...)."""
    parts, src, part_ids = [], [], []
    PART_NAMES.clear()
    for i, path in enumerate(paths):
        pp = _load_parts(path)
        for p in pp:
            src.append(np.full(len(p[2]), i, np.int32))
            part_ids.append(np.full(len(p[2]), len(PART_NAMES), np.int32))
            PART_NAMES.append(p[4])
            parts.append(p[:4])
    reset_scene()
    me = _mesh_from_arrays("mini", parts)
    at = me.attributes.new("src", "INT", "FACE")
    at.data.foreach_set("value", np.concatenate(src))
    at = me.attributes.new("part", "INT", "FACE")      # which original object each face came from
    at.data.foreach_set("value", np.concatenate(part_ids))
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new("mini", me)
    bpy.context.scene.collection.objects.link(ob)
    return ob, False


# Object-name keywords -> role. First matching role wins; checked against the name's words.
ROLE_WORDS = [
    ("glow",  "eye eyes eyeball pupil iris gem gems crystal crystals orb magic flame flames fire glow rune runes "
              "spark sparks sparkle sparkles energy spell wisp lightning"),
    ("base",  "base ground rock rocks stone stones plinth stand pedestal marker terrain floor platform"),
    ("metal", "armor armour helmet helm shield plate plates gauntlet gauntlets pauldron pauldrons sword swords "
              "axe blade spear dagger mace hammer weapon weapons bow arrow arrows metal chain chains buckle crown "
              "scimitar knife halberd trident lance greatsword sheath scabbard bracer bracers"),
    ("hair",  "hair hairs beard mustache moustache fur mane eyebrow eyebrows brow braid braids ponytail"),
    ("cloth", "cloth clothes clothing cloak cape robe robes coat shirt pants trousers dress tunic hood skirt "
              "sleeve sleeves scarf sash belt boot boots glove gloves shoe shoes leather strap straps bag pouch "
              "poofy outfit garment vest jacket"),
    ("skin",  "body skin head face hand hands arm arms leg legs torso foot feet ear ears nose neck character"),
    ("wing",  "wing wings feather feathers"),
    ("horn",  "horn horns tooth teeth tusk tusks nail nails talon talons spike spikes bone bones claw claws"),
    ("plant", "leaf leaves plant plants grass moss vine vines flower flowers petal petals bush foliage mushroom"),
    ("wood",  "wood wooden stump log logs branch branches stick barrel crate"),
]
ROLE_WORDS = [(r, set(w.split())) for r, w in ROLE_WORDS]
SKIN_TYPES = {"humanoid", "fey", "giant", "celestial"}


def _name_words(name):
    import re
    name = re.sub(r"\.\d+$", "", name)                    # "Leaf fat.027" -> "Leaf fat"
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)       # camelCase
    return re.sub(r"[^a-z]+", " ", name.lower()).split(), name


def object_colors(me, raw, mtype, mode):
    """
    Color each original object of a multi-object .blend separately (hair, body, cloak, sword, ...).
    Returns a list of (group, role, color, faces) or None when shape-based coloring should be used
    (single-object sculpts, or mode == "shape").
    """
    if mode == "shape" or "part" not in me.attributes or len(PART_NAMES) < 2:
        return None
    nf = len(me.polygons)
    part = np.empty(nf, np.int32)
    me.attributes["part"].data.foreach_get("value", part)
    counts = np.bincount(part, minlength=len(PART_NAMES))
    if mode == "auto" and counts.max() > 0.85 * nf:      # one object dominates: it's a single sculpt
        return None
    # group copies ("Leaf fat.001" ... ".028") and decide a role per group
    groups = {}
    for i, name in enumerate(PART_NAMES):
        words, stem = _name_words(name)
        g = groups.setdefault(stem, {"ids": [], "faces": 0, "words": set(words), "n": 0})
        g["ids"].append(i); g["faces"] += int(counts[i]); g["n"] += 1
    humanish = (mtype or "").lower() in SKIN_TYPES
    role_color = {
        "skin": "#E8B48C" if humanish else raw["primary"],
        "cloth": raw["primary"] if humanish else raw["secondary"],
        "hair": raw["secondary"] if humanish else raw["primary"],
        "metal": "#B9C3D0", "glow": raw["rim"], "wing": raw["secondary"], "horn": "#E6DCC2",
        "plant": "#6FB04A", "wood": "#8A5A34", "base": "#8A8780",
    }
    spare = [raw["primary"], raw["secondary"], raw["accent"], raw["rim"], "#C08AE0", "#E0A060"]
    # named parts first (hair, cloak, sword...), then generic names ("Cube", "Cylinder") get palette colors
    # that no named part already uses, so neighbouring parts stay distinguishable
    used, out, generic = set(), [], []
    for stem, g in sorted(groups.items(), key=lambda kv: -kv[1]["faces"]):
        if g["faces"] == 0:
            continue
        role = next((r for r, ws in ROLE_WORDS if g["words"] & ws), None)
        if role == "metal" and g["words"] & {"gold", "golden", "brass", "bronze"}:
            color = "#E0B040"
        elif role:
            color = role_color[role]
        elif g["n"] >= 5 and g["faces"] / g["n"] < 0.002 * nf:   # many tiny copies: sparkles, studs, beads
            role, color = "glow", raw["rim"]
        else:
            generic.append((stem, g))
            continue
        used.add(color.upper())
        out.append((stem, role, color, g["faces"], g["ids"]))
    for k, (stem, g) in enumerate(generic):
        free = [c for c in spare if c.upper() not in used]
        color = free[0] if free else spare[k % len(spare)]
        used.add(color.upper())
        out.append((stem, "palette", color, g["faces"], g["ids"]))
    out.sort(key=lambda t: -t[3])
    col = np.zeros((nf, 4), np.float32)
    glow = np.zeros(nf, np.float32)
    for stem, role, color, faces, ids in out:
        m = np.isin(part, ids)
        col[m] = fan_safe(color, 0.70 if role == "glow" else 0.36)
        glow[m] = 0.7 if role == "glow" else 0.0
    me.attributes.new("paint", "FLOAT_COLOR", "FACE").data.foreach_set("color", col.ravel())
    me.attributes.new("glow", "FLOAT", "FACE").data.foreach_set("value", glow)
    return [(stem, role, color, faces) for stem, role, color, faces, _ in out]


def apply_paint(me, spec_path):
    """
    Run a paint spec (a small Python file) that names a part for every face, and store the
    part colors as face attributes 'paint' (color) and 'glow' (emission strength).
    Coordinates passed to the spec are those of the original files (before centering).
    """
    import importlib.util
    sp = importlib.util.spec_from_file_location("paint_spec", spec_path)
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    nf = len(me.polygons)
    P = np.empty(nf * 3, np.float32); me.polygons.foreach_get("center", P); P = P.reshape(-1, 3)
    N = np.empty(nf * 3, np.float32); me.polygons.foreach_get("normal", N); N = N.reshape(-1, 3)
    src = np.zeros(nf, np.int32)
    if "src" in me.attributes:
        me.attributes["src"].data.foreach_get("value", src)
    labels = np.asarray(mod.label(P, N, src, me), dtype=object)
    if labels.shape != (nf,):
        die(f"paint spec returned {labels.shape} labels for {nf} faces")
    col = np.zeros((nf, 4), np.float32)
    glow = np.zeros(nf, np.float32)
    counts = {}
    for name in sorted(set(labels.tolist())):
        if name not in mod.PARTS:
            die(f"paint spec labelled faces '{name}' but PARTS has no such entry")
        part = mod.PARTS[name]
        part = {"color": part} if isinstance(part, str) else part
        m = labels == name
        col[m] = fan_safe(part["color"], part.get("min_brightness", 0.36))
        glow[m] = part.get("glow", 0.0)
        counts[name] = int(m.sum())
    at = me.attributes.new("paint", "FLOAT_COLOR", "FACE")
    at.data.foreach_set("color", col.ravel())
    at = me.attributes.new("glow", "FLOAT", "FACE")
    at.data.foreach_set("value", glow)
    return getattr(mod, "RIM", None), counts


def decimate(ob, max_faces):
    n = len(ob.data.polygons)
    if n <= max_faces:
        return n, n
    mod = ob.modifiers.new("dec", "DECIMATE")
    mod.ratio = max_faces / n
    bpy.context.view_layer.objects.active = ob
    ob.select_set(True)
    bpy.ops.object.modifier_apply(modifier=mod.name)
    return n, len(ob.data.polygons)


def _face_arrays(me):
    nf = len(me.polygons)
    cen = np.empty(nf * 3, np.float32); me.polygons.foreach_get("center", cen)
    nrm = np.empty(nf * 3, np.float32); me.polygons.foreach_get("normal", nrm)
    area = np.empty(nf, np.float32); me.polygons.foreach_get("area", area)
    return cen.reshape(-1, 3), nrm.reshape(-1, 3), area


def _platform_score(cen, nrm, area, d):
    """How much the model looks like it stands on a flat platform whose bottom faces direction d."""
    proj = cen @ d
    hi, lo = float(proj.max()), float(proj.min())
    span = max(hi - lo, 1e-6)
    flat = (nrm @ d > 0.97) & (proj > hi - 0.02 * span)       # outward-facing flat faces at the extreme
    a = float(area[flat].sum())
    if a <= 0:
        return 0.0, 0.0
    # spread of that flat patch in its own plane -> radius and how "full" (round/square disc) it is
    u = np.cross(d, [1.0, 0, 0] if abs(d[0]) < 0.9 else [0, 1.0, 0]); u /= np.linalg.norm(u)
    v = np.cross(d, u)
    pts = np.c_[cen[flat] @ u, cen[flat] @ v]
    c = np.average(pts, axis=0, weights=area[flat])
    r = float(np.percentile(np.linalg.norm(pts - c, axis=1), 98)) + 1e-6
    r = max(r, math.sqrt(a / math.pi))      # one big n-gon cap has a single centre; its area still tells the size
    fullness = a / (math.pi * r * r)
    # model's size across this direction, for scale
    across = max(float(np.ptp(cen @ u)), float(np.ptp(cen @ v)), 1e-6)
    if fullness < 0.5 or r < 0.18 * across or a < 0.004 * float(area.sum()):
        return 0.0, r
    return a, r


def _refine_dir(cen, nrm, area, d, rounds=4):
    """Sharpen a rough platform direction by fitting a plane to the flat faces at that extreme."""
    for _ in range(rounds):
        proj = cen @ d
        hi, span = float(proj.max()), max(float(np.ptp(proj)), 1e-6)
        sel = (nrm @ d > 0.9) & (proj > hi - 0.06 * span)
        if sel.sum() < 6:
            return d
        pts = cen[sel]
        c = np.average(pts, axis=0, weights=area[sel])
        _, _, vt = np.linalg.svd((pts - c) * np.sqrt(area[sel] / area[sel].mean())[:, None], full_matrices=False)
        n = vt[-1]
        d = n if n @ d > 0 else -n
    return d / np.linalg.norm(d)


def find_platform(me):
    """
    Find a printable mini's flat round/square platform in any orientation.
    Returns (direction the platform's bottom faces, radius) or (None, 0).
    Prefers the file's own 'down' (-Z) when that already qualifies, so upright files are left alone.
    """
    cen, nrm, area = _face_arrays(me)
    if len(area) == 0:
        return None, 0.0
    cands = [np.array(v, float) for v in ((0, 0, -1), (0, 0, 1), (0, -1, 0), (0, 1, 0), (-1, 0, 0), (1, 0, 0))]
    # plus the main flat directions of the mesh (catches platforms tilted for printing)
    q = np.round(nrm * 12).astype(np.int32)                    # ~5 degree buckets
    keys, inv = np.unique(q, axis=0, return_inverse=True)
    w = np.bincount(inv.ravel(), weights=area)
    for k in np.argsort(w)[::-1][:6]:
        sel = inv.ravel() == k
        dv = np.average(nrm[sel], axis=0, weights=area[sel] + 1e-12)
        nv = np.linalg.norm(dv)
        if nv > 0.5:
            cands.append(dv / nv)
    cands = cands[:6] + [_refine_dir(cen, nrm, area, d) for d in cands[6:]]
    scored = [(_platform_score(cen, nrm, area, d), d) for d in cands]
    best = max(scored, key=lambda t: t[0][0])
    if best[0][0] <= 0:
        return None, 0.0
    if scored[0][0][0] >= 0.6 * best[0][0]:                   # already upright: keep the file's orientation
        return scored[0][1], scored[0][0][1]
    return best[1], best[0][1]


def normalize(ob, fallback_up="z"):
    """Platform (or the file's own bottom) down, centred on the origin in XY, bottom at z=0.
    Returns (vertex coords, info string, platform_found)."""
    me = ob.data
    d, r = find_platform(me)
    info = "no flat platform found, kept the file's up axis"
    if d is not None:
        rot = mathutils.Vector(d).rotation_difference(mathutils.Vector((0, 0, -1))).to_matrix().to_4x4()
        angle = math.degrees(math.acos(max(-1.0, min(1.0, -float(d[2])))))
        if angle > 1.0:
            me.transform(rot)
            me.update()
            info = f"flat platform found (radius {r:.1f}); rotated {angle:.0f} degrees so it faces down"
        else:
            info = f"flat platform found (radius {r:.1f}), already facing down"
    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    if d is None and fallback_up != "z":
        ext = co.max(0) - co.min(0)
        if fallback_up == "y" or (ext[1] > ext[2] * 1.6 and ext[1] > ext[0] * 1.2):
            co = co[:, [0, 2, 1]] * np.array([1, -1, 1], dtype=np.float32)
            info = f"no flat platform found; treated as a Y-up export (--fallback-up {fallback_up}), stood it upright"
    co[:, 2] -= co[:, 2].min()
    # spin around the centre of the footprint (the base), not the bounding box:
    # tails and wings that overhang the base would otherwise make it wobble
    foot = co[co[:, 2] < co[:, 2].max() * 0.03 + 1e-6]
    if len(foot) < 8:
        foot = co
    fmn, fmx = foot.min(0), foot.max(0)
    co[:, 0] -= (fmn[0] + fmx[0]) / 2
    co[:, 1] -= (fmn[1] + fmx[1]) / 2
    me.vertices.foreach_set("co", co.ravel())
    me.update()
    return co, info, d is not None


STAND_WORDS = {"base", "stand", "plinth", "pedestal", "marker", "pillar", "post", "pole", "rod", "flight",
               "cylinder", "support", "column", "peg", "disc", "disk", "round", "ground", "terrain", "platform"}


def _stand_part(me, base_r):
    """
    If the platform is its own object in a multi-object .blend (a disc, maybe with a post holding the figure up),
    return its part id so the whole object can be removed, post included.
    """
    if "part" not in me.attributes or len(PART_NAMES) < 2:
        return None
    nf = len(me.polygons)
    part = np.empty(nf, np.int32)
    me.attributes["part"].data.foreach_get("value", part)
    cen, nrm, area = _face_arrays(me)
    zmin = float(cen[:, 2].min())
    h = float(np.ptp(cen[:, 2])) + 1e-6
    bottom = (nrm[:, 2] < -0.9) & (cen[:, 2] < zmin + 0.02 * h)     # the platform's underside
    if not bottom.any():
        return None
    p = int(np.bincount(part[bottom], weights=area[bottom]).argmax())
    share = (part == p).sum() / nf
    words = set(_name_words(PART_NAMES[p])[0])
    pz = cen[part == p, 2]
    # a separate stand: small next to the figure, or named like one, and not most of the model
    if share < 0.5 and (share < 0.25 or words & STAND_WORDS or float(np.ptp(pz)) < 0.5 * h):
        return p
    return None


def remove_base(ob, base_top, base_r, h):
    """
    Delete the platform: the whole stand object when it is a separate object (disc + post), otherwise every
    face below the platform's top surface inside its radius. Returns (faces deleted, how).
    """
    me = ob.data
    cen, _, _ = _face_arrays(me)
    rc = np.hypot(cen[:, 0], cen[:, 1])
    kill = (cen[:, 2] < base_top + 0.004 * h) & (rc < base_r * 1.05) if base_top > 0 else np.zeros(len(cen), bool)
    how = "faces below the platform top"
    p = _stand_part(me, base_r)
    if p is not None:
        part = np.empty(len(cen), np.int32)
        me.attributes["part"].data.foreach_get("value", part)
        kill |= part == p
        how = f"stand object '{PART_NAMES[p]}'" + (" + faces below the platform top" if base_top > 0 else "")
    idx = np.flatnonzero(kill)
    if len(idx) == 0:
        return 0, "nothing"
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[i] for i in idx], context="FACES")
    bm.to_mesh(me)
    bm.free()
    me.update()
    return len(idx), how


def recenter_on_figure(me):
    """After the stand is gone, spin around the figure itself (it may sit off-centre on a flight stand)."""
    cen, _, area = _face_arrays(me)
    if len(area) == 0 or area.sum() <= 0:
        return 0.0
    cx, cy = np.average(cen[:, 0], weights=area), np.average(cen[:, 1], weights=area)
    co = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    co[:, 0] -= cx
    co[:, 1] -= cy
    co[:, 2] -= co[:, 2].min()
    me.vertices.foreach_set("co", co.ravel())
    me.update()
    return float(math.hypot(cx, cy))


def find_base(me, co, platform=False):
    """
    Detect a round/flat display base: a bottom slab clearly wider than the figure standing on it.
    The base's top is found as the big upward-facing surface in the outer ring of the footprint
    (where the figure rarely stands). Works for plain discs (vertices only on the rims) and
    textured bases. Returns (base_top_z or 0, base_radius).
    """
    h = float(co[:, 2].max())
    if h <= 0:
        return 0.0, 0.0
    r_xy = np.hypot(co[:, 0], co[:, 1])
    low = co[:, 2] < h * 0.03 + 1e-6
    if low.sum() < 8:
        return 0.0, 0.0
    r0 = float(np.percentile(r_xy[low], 99))          # footprint radius at the very bottom
    upper = co[:, 2] > h * 0.35
    r_upper = float(np.percentile(r_xy[upper], 85)) if upper.sum() > 20 else r0
    # without a detected platform, only treat the bottom as a base if the figure is clearly narrower;
    # with one (a flat round/square bottom), wide creatures like dragons count too
    if r_upper > r0 * 0.8 and not platform:
        return 0.0, r0
    nf = len(me.polygons)
    cen = np.empty(nf * 3, np.float32); me.polygons.foreach_get("center", cen); cen = cen.reshape(-1, 3)
    nrm = np.empty(nf * 3, np.float32); me.polygons.foreach_get("normal", nrm); nrm = nrm.reshape(-1, 3)
    area = np.empty(nf, np.float32); me.polygons.foreach_get("area", area)
    rc = np.hypot(cen[:, 0], cen[:, 1])
    sel = (nrm[:, 2] > 0.6) & (cen[:, 2] > h * 0.01) & (cen[:, 2] < h * 0.3) & (rc > r0 * 0.55) & (rc < r0 * 1.02)
    if area[sel].sum() < 0.25 * math.pi * r0 * r0:     # not enough flat top surface to be a base
        return 0.0, r0
    z, w = cen[sel, 2], area[sel] * nrm[sel, 2]
    order = np.argsort(z)
    cw = np.cumsum(w[order]) / w.sum()
    top = float(z[order][np.searchsorted(cw, 0.9)])    # 90% of the base-top area lies at or below this
    return top, r0


def vertex_curvature(me, co):
    """Signed curvature per vertex: + concave (crevices), - convex (edges). Normalised to -1..1."""
    nv = len(me.vertices)
    nrm = np.empty(nv * 3, dtype=np.float32)
    me.vertex_normals.foreach_get("vector", nrm)
    nrm = nrm.reshape(-1, 3)
    ed = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", ed)
    ed = ed.reshape(-1, 2)
    a, b = ed[:, 0], ed[:, 1]
    d = co[b] - co[a]
    elen = np.linalg.norm(d, axis=1) + 1e-9
    ca = np.einsum("ij,ij->i", d, nrm[a]) / elen
    cb = np.einsum("ij,ij->i", -d, nrm[b]) / elen
    deg = np.bincount(a, minlength=nv) + np.bincount(b, minlength=nv) + 1e-9
    curv = (np.bincount(a, ca, nv) + np.bincount(b, cb, nv)) / deg
    for _ in range(2):  # light smoothing so noise doesn't sparkle
        curv = 0.5 * curv + 0.5 * (np.bincount(a, curv[b], nv) + np.bincount(b, curv[a], nv)) / deg
    scale = np.percentile(np.abs(curv), 97) + 1e-9
    return np.clip(curv / scale, -1, 1).astype(np.float32)


def add_attr(me, name, values):
    at = me.attributes.get(name) or me.attributes.new(name, "FLOAT", "POINT")
    at.data.foreach_set("value", values.astype(np.float32))


# ---------------------------------------------------------------- material
def build_material(pal, base_mode, base_top, base_r, height, painted=False, shape_style="bold"):
    m = bpy.data.materials.new("mini")
    m.use_nodes = True
    nt = m.node_tree
    N, L = nt.nodes, nt.links
    N.clear()

    def node(t, x, y, **kw):
        n = N.new(t)
        n.location = (x, y)
        for k, v in kw.items():
            setattr(n, k, v)
        return n

    def attr(name, y):
        n = node("ShaderNodeAttribute", -1400, y, attribute_name=name, attribute_type="GEOMETRY")
        return n.outputs["Fac"]

    def math_node(op, a, b, x, y, clamp=False):
        n = node("ShaderNodeMath", x, y, operation=op, use_clamp=clamp)
        for i, v in enumerate((a, b)):
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                L.new(v, n.inputs[i])
        return n.outputs[0]

    def mix(fac, a, b, x, y, blend="MIX"):
        n = node("ShaderNodeMix", x, y, data_type="RGBA", blend_type=blend, clamp_factor=True)
        for sock, v in ((n.inputs[0], fac), (n.inputs[6], a), (n.inputs[7], b)):
            if isinstance(v, (int, float)):
                sock.default_value = v
            elif isinstance(v, tuple):
                sock.default_value = v
            else:
                L.new(v, sock)
        return n.outputs[2]

    curv = attr("curv", 100)
    # Object-space position: unaffected by the turntable rotation, exact per pixel
    # (vertex attributes would smear across big flat base faces that only have rim vertices)
    tc = node("ShaderNodeTexCoord", -1600, 900)
    pos = node("ShaderNodeSeparateXYZ", -1600, 200)
    L.new(tc.outputs["Object"], pos.inputs[0])
    hgt_n = node("ShaderNodeMapRange", -1400, 300)
    L.new(pos.outputs["Z"], hgt_n.inputs["Value"])
    hgt_n.inputs["From Min"].default_value = base_top
    hgt_n.inputs["From Max"].default_value = max(height, base_top + 1e-3)
    hgt = hgt_n.outputs["Result"]
    isbase = math_node("LESS_THAN", pos.outputs["Z"], base_top + 0.004 * height, -1400, -100) if base_top > 0 else None
    rxy = math_node("SQRT", math_node("ADD", math_node("MULTIPLY", pos.outputs["X"], pos.outputs["X"], -1500, -300),
                                      math_node("MULTIPLY", pos.outputs["Y"], pos.outputs["Y"], -1500, -400), -1400, -350), 0, -1300, -350)
    ring = math_node("MULTIPLY", math_node("GREATER_THAN", rxy, base_r * 0.93, -1200, -350), isbase, -1100, -350) if isbase else None

    def band(v, lo, hi, x, y):
        n = node("ShaderNodeMapRange", x, y)
        L.new(v, n.inputs["Value"])
        n.inputs["From Min"].default_value, n.inputs["From Max"].default_value = lo, hi
        return n.outputs["Result"]

    # underside / lower areas -> secondary colour, broken up with a little noise
    geo = node("ShaderNodeNewGeometry", -1400, 600)
    sep = node("ShaderNodeSeparateXYZ", -1200, 600)
    L.new(geo.outputs["Normal"], sep.inputs[0])
    noise = node("ShaderNodeTexNoise", -1200, 900)
    noise.inputs["Scale"].default_value = 4.0 / max(height, 1e-3)
    noise.inputs["Detail"].default_value = 3.0
    L.new(tc.outputs["Object"], noise.inputs["Vector"])
    under = math_node("MULTIPLY", sep.outputs["Z"], -0.5, -1000, 600)
    under = math_node("ADD", under, 0.5, -850, 600)
    low = math_node("SUBTRACT", 1.0, hgt, -1000, 400)
    f = math_node("ADD", math_node("MULTIPLY", under, 0.65, -700, 600),
                  math_node("MULTIPLY", low, 0.35, -700, 400), -550, 500)
    f = math_node("ADD", f, math_node("MULTIPLY", math_node("SUBTRACT", noise.outputs["Fac"], 0.5, -1000, 900),
                                      0.35, -850, 900), -400, 600)
    ramp = node("ShaderNodeMapRange", -250, 600)
    ramp.inputs["From Min"].default_value = 0.42
    ramp.inputs["From Max"].default_value = 0.62
    L.new(f, ramp.inputs["Value"])
    body = mix(ramp.outputs["Result"], pal["primary"], pal["secondary"], -50, 600)
    if not painted and shape_style == "bold":
        # Distinct color zones instead of a gentle blend: lower body + undersides in the secondary color,
        # head/top in an accent-tinted color, primary in between. Edges wobble a little with large-scale
        # noise so the boundaries don't look like a ruler line.
        wob = math_node("MULTIPLY", math_node("SUBTRACT", noise.outputs["Fac"], 0.5, -1000, 1100), 0.14, -850, 1100)
        hn = math_node("ADD", hgt, wob, -700, 1100)
        low_f = band(hn, 0.40, 0.34, -550, 1100)          # 1 below ~37% of the height, 0 above
        under_f = band(under, 0.62, 0.70, -550, 950)       # faces pointing down
        sec_f = math_node("MAXIMUM", low_f, under_f, -400, 1000)
        top_f = band(hn, 0.80, 0.85, -550, 1250)           # top ~18%: head, hat, helmet, crest
        top_only = math_node("MULTIPLY", top_f, math_node("SUBTRACT", 1.0, sec_f, -400, 1200), -250, 1250)
        topcol = tuple(0.4 * p + 0.6 * q for p, q in zip(pal["primary"], pal["accent"]))
        body = mix(sec_f, pal["primary"], pal["secondary"], -100, 1000)
        body = mix(top_only, body, topcol, 50, 1000)
    if painted:   # exact colors from the paint spec instead of the automatic palette
        pa = node("ShaderNodeAttribute", -400, 800, attribute_name="paint", attribute_type="GEOMETRY")
        body = pa.outputs["Color"]

    # sharpest convex edges -> accent (like dry-brushing), crevices -> darker (never black)
    convex = band(math_node("MULTIPLY", curv, -1.0, -1100, 100), 0.35, 1.0, -950, 100)
    concave = band(curv, 0.15, 0.9, -950, -50)
    if painted:   # highlight each part in a lighter shade of its own color
        light = mix(0.6, body, body, 0, 250, blend="SCREEN")
        body = mix(math_node("MULTIPLY", convex, 0.7, -800, 100), body, light, 150, 400)
    else:   # raised edges in the accent color (stronger in bold style)
        conv_w = math_node("MULTIPLY", band(math_node("MULTIPLY", curv, -1.0, -1100, 250), 0.22, 0.85, -950, 250),
                           0.75, -800, 250) if shape_style == "bold" else math_node("MULTIPLY", convex, 0.45, -800, 100)
        body = mix(conv_w, body, pal["accent"], 150, 400)
    dark = mix(1.0, body, (0.42, 0.42, 0.48, 1.0), 300, 200, blend="MULTIPLY")
    body = mix(math_node("MULTIPLY", concave, 0.8, -800, -50), body, dark, 450, 400)

    bsdf = node("ShaderNodeBsdfPrincipled", 700, 500)
    bsdf.inputs["Roughness"].default_value = 0.45
    bsdf.inputs["Specular IOR Level"].default_value = 0.35
    L.new(body, bsdf.inputs["Base Color"])
    # self-illumination floor so shadow sides stay visible on the fan
    L.new(body, bsdf.inputs["Emission Color"])
    bsdf.inputs["Emission Strength"].default_value = 0.12

    # glowing rim / outline
    lw = node("ShaderNodeLayerWeight", 500, 100)
    lw.inputs["Blend"].default_value = 0.35
    rimf = math_node("POWER", lw.outputs["Facing"], 2.2, 700, 100)
    rim_em = node("ShaderNodeEmission", 900, 100)
    rim_em.inputs["Color"].default_value = pal["rim"]
    L.new(math_node("MULTIPLY", rimf, 0.7 if painted else 1.2, 850, -50), rim_em.inputs["Strength"])
    add = node("ShaderNodeAddShader", 1100, 400)
    L.new(bsdf.outputs[0], add.inputs[0])
    L.new(rim_em.outputs[0], add.inputs[1])
    surface = add.outputs[0]
    if painted:   # glowing parts (orbs, runes, flames...) from the spec's "glow" values
        gl = node("ShaderNodeAttribute", 900, -250, attribute_name="glow", attribute_type="GEOMETRY")
        em = node("ShaderNodeEmission", 1100, -250)
        L.new(body, em.inputs["Color"])
        L.new(math_node("MULTIPLY", gl.outputs["Fac"], 4.0, 1000, -400), em.inputs["Strength"])
        add2 = node("ShaderNodeAddShader", 1250, 400)
        L.new(surface, add2.inputs[0])
        L.new(em.outputs[0], add2.inputs[1])
        surface = add2.outputs[0]

    # base treatment
    if isbase is None:
        pass
    elif base_mode in ("hide", "ring"):
        black = node("ShaderNodeEmission", 1100, -100)
        black.inputs["Color"].default_value = (0, 0, 0, 1)
        black.inputs["Strength"].default_value = 0.0
        base_sh = black.outputs[0]
        if base_mode == "ring":
            glow = node("ShaderNodeEmission", 1100, -300)
            glow.inputs["Color"].default_value = pal["rim"]
            glow.inputs["Strength"].default_value = 2.0
            mr = node("ShaderNodeMixShader", 1300, -200)
            L.new(ring, mr.inputs[0])
            L.new(black.outputs[0], mr.inputs[1])
            L.new(glow.outputs[0], mr.inputs[2])
            base_sh = mr.outputs[0]
        mb = node("ShaderNodeMixShader", 1500, 300)
        L.new(isbase, mb.inputs[0])
        L.new(surface, mb.inputs[1])
        L.new(base_sh, mb.inputs[2])
        surface = mb.outputs[0]
    elif base_mode == "keep" and isbase is not None and not painted:
        stone = node("ShaderNodeBsdfPrincipled", 1100, -100)
        stone.inputs["Base Color"].default_value = fan_safe("#7A7A80", 0.45)
        stone.inputs["Emission Color"].default_value = fan_safe("#7A7A80", 0.45)
        stone.inputs["Emission Strength"].default_value = 0.2
        mb = node("ShaderNodeMixShader", 1500, 300)
        L.new(isbase, mb.inputs[0])
        L.new(surface, mb.inputs[1])
        L.new(stone.outputs[0], mb.inputs[2])
        surface = mb.outputs[0]

    out = node("ShaderNodeOutputMaterial", 1700, 300)
    L.new(surface, out.inputs["Surface"])
    return m


# ---------------------------------------------------------------- lights, camera, render
def add_light(name, kind, energy, loc, color=(1, 1, 1), size=None, target=None):
    ld = bpy.data.lights.new(name, kind)
    ld.energy = energy
    ld.color = color
    if size is not None and kind == "AREA":
        ld.size = size
    ob = bpy.data.objects.new(name, ld)
    bpy.context.scene.collection.objects.link(ob)
    ob.location = loc
    target = mathutils.Vector(target or (0, 0, 0))
    ob.rotation_euler = (target - ob.location).to_track_quat("-Z", "Y").to_euler()
    return ob


def setup_world_and_render(scene, a, frame_size, center_z):
    scene.world = bpy.data.worlds.new("black")
    scene.world.use_nodes = True
    bg = scene.world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0, 0, 0, 1)
    bg.inputs["Strength"].default_value = 0.0

    r = scene.render
    r.resolution_x = r.resolution_y = a.res
    r.resolution_percentage = 100
    r.film_transparent = False
    r.fps = a.fps
    scene.view_settings.view_transform = "Standard"   # AgX/Filmic would desaturate the palette
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0

    # Eevee only (forced). In Blender 4.5 the engine id is BLENDER_EEVEE_NEXT.
    r.engine = "BLENDER_EEVEE_NEXT"
    if r.engine != "BLENDER_EEVEE_NEXT":
        die(f"could not switch to Eevee (engine is {r.engine})")
    e = scene.eevee
    e.taa_render_samples = a.samples or 32
    e.use_raytracing = False
    e.use_shadows = True

    # camera: orthographic, slightly above, so every mini fills the circle the same way
    cam_d = bpy.data.cameras.new("cam")
    cam_d.type = "ORTHO"
    cam_d.ortho_scale = frame_size
    cam = bpy.data.objects.new("cam", cam_d)
    scene.collection.objects.link(cam)
    elev = math.radians(12)
    dist = frame_size * 4
    cam.location = (0, -dist * math.cos(elev), center_z + dist * math.sin(elev))
    cam.rotation_euler = (math.radians(90) - elev, 0, 0)
    cam_d.clip_end = dist * 3
    scene.camera = cam

    s = frame_size
    add_light("key", "AREA", 22 * s * s, (-s * 1.2, -s * 1.5, center_z + s * 1.5), size=s, target=(0, 0, center_z))
    add_light("fill", "AREA", 7 * s * s, (s * 1.6, -s * 1.0, center_z + s * 0.4), size=s, target=(0, 0, center_z))
    add_light("rimL", "AREA", 40 * s * s, (-s * 1.4, s * 1.6, center_z + s * 0.8), color=(0.85, 0.92, 1.0), size=s * 0.6, target=(0, 0, center_z))
    add_light("rimR", "AREA", 40 * s * s, (s * 1.4, s * 1.6, center_z + s * 0.8), color=(0.85, 0.92, 1.0), size=s * 0.6, target=(0, 0, center_z))
    add_light("top", "AREA", 10 * s * s, (0, 0, center_z + s * 2.0), size=s, target=(0, 0, center_z))


def _fcurves(action):
    """F-curves of an action in Blender 4.4/4.5 (layered actions), with the legacy path as fallback."""
    curves = []
    for layer in getattr(action, "layers", []):
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", []):
                curves += list(bag.fcurves)
    if not curves and hasattr(action, "fcurves"):
        curves = list(action.fcurves)
    return curves


def make_linear(ob):
    """Constant-speed spin: an eased (Bezier) turn pauses at the loop point and visibly hitches."""
    curves = _fcurves(ob.animation_data.action)
    if not curves:
        die("could not find the turntable animation curve")
    for fc in curves:
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"
        fc.update()


def add_glow(scene):
    """Gentle bloom in the compositor so highlights 'pop' on the fan."""
    try:
        scene.use_nodes = True
        nt = scene.node_tree
        rl = nt.nodes.get("Render Layers") or nt.nodes.new("CompositorNodeRLayers")
        comp = nt.nodes.get("Composite") or nt.nodes.new("CompositorNodeComposite")
        gl = nt.nodes.new("CompositorNodeGlare")
        gl.glare_type = "BLOOM" if "BLOOM" in [i.identifier for i in gl.bl_rna.properties["glare_type"].enum_items] else "FOG_GLOW"
        # 4.5 exposes these as inputs; older builds as properties
        for key, val in (("Threshold", 0.85), ("Strength", 0.35), ("Size", 0.5)):
            if key in gl.inputs:
                gl.inputs[key].default_value = val
        nt.links.new(rl.outputs["Image"], gl.inputs["Image"])
        nt.links.new(gl.outputs["Image"], comp.inputs["Image"])
    except Exception as ex:  # glow is optional; never fail a render over it
        print("glow skipped:", ex)


def gpu_renderer():
    """Name of the device Eevee actually rendered on (valid after the first render)."""
    try:
        import gpu
        return f"{gpu.platform.vendor_get()} | {gpu.platform.renderer_get()} | {gpu.platform.backend_type_get()}"
    except Exception as ex:
        return f"unknown ({ex})"


def make_thumbnail(png, jpg, size):
    """Downscale the poster frame to a small JPEG (Blender only; no Pillow needed on the Mac)."""
    os.makedirs(os.path.dirname(jpg), exist_ok=True)
    img = bpy.data.images.load(png)
    img.scale(size, size)
    sc = bpy.context.scene
    sc.render.image_settings.file_format = "JPEG"
    sc.render.image_settings.quality = 88
    sc.render.image_settings.color_mode = "RGB"
    img.save_render(jpg, scene=sc)
    bpy.data.images.remove(img)


_T0 = time.time()


def say(msg):
    """Progress line for the terminal; run_batch.py shows every line that starts with [mini]."""
    print(f"[mini] +{time.time() - _T0:6.1f}s  {msg}", flush=True)


def main():
    a = parse_args()
    t0 = time.time()
    say(f"Blender {bpy.app.version_string} | inputs: {', '.join(os.path.basename(p) for p in a.input)}")
    raw = json.loads(a.palette or "{}")
    defaults = {"primary": "#5AA0E0", "secondary": "#E0C080", "accent": "#FFFFFF", "rim": "#8AD0FF"}
    mtype = raw.get("type", "")
    raw = {k: raw.get(k) or v for k, v in defaults.items()}
    raw["type"] = mtype
    pal = {"primary": fan_safe(raw["primary"], 0.50), "secondary": fan_safe(raw["secondary"], 0.42),
           "accent": fan_safe(raw["accent"], 0.70), "rim": fan_safe(raw["rim"], 0.80)}

    say("loading and merging meshes (poses and modifiers applied) ...")
    ob, kept = import_model([os.path.abspath(p) for p in a.input], a.keep_materials)
    scene = bpy.context.scene
    say(f"loaded: {len(ob.data.vertices):,} vertices, {len(ob.data.polygons):,} faces")
    n0, n1 = decimate(ob, a.max_faces)
    if n1 != n0:
        say(f"decimated {n0:,} -> {n1:,} faces (limit {a.max_faces:,})")
    paint_counts, object_mode = None, False
    if a.paint:
        rim, paint_counts = apply_paint(ob.data, os.path.abspath(a.paint))
        if rim:
            pal["rim"] = fan_safe(rim, 0.80)
        say(f"paint spec {os.path.basename(a.paint)}: " + ", ".join(f"{k} {v:,}" for k, v in paint_counts.items()))
    else:
        say("colors: " + " ".join(f"{k}={raw[k]}" for k in ("primary", "secondary", "accent", "rim")))
        obj = object_colors(ob.data, raw, raw.get("type", ""), a.color_by)
        if obj:
            object_mode = True
            say(f"coloring by object: {len(PART_NAMES)} objects in {len(obj)} groups")
            for stem, role, color, faces in obj[:12]:
                say(f"    {stem[:32]:32} {role:7} {color}  ({faces:,} faces)")
            if len(obj) > 12:
                say(f"    ... and {len(obj) - 12} more groups")
        else:
            say("coloring by shape" + (" (one object makes up most of the model)" if len(PART_NAMES) > 1 else ""))
    co, orient_info, platform = normalize(ob, a.fallback_up)
    me = ob.data
    say("orientation: " + orient_info)

    base_top, base_r = find_base(me, co, platform)
    h = float(co[:, 2].max())
    ext = co.max(0) - co.min(0)
    say(f"size {ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} (file units) | "
        + (f"base found (top at {base_top:.2f}, radius {base_r:.1f}), mode '{a.base_mode}'" if base_top > 0
           else "no separate base found"))
    if a.base_mode == "hide" and (base_top > 0 or platform):
        n_del, how = remove_base(ob, base_top, base_r, h)
        if n_del:
            shift = recenter_on_figure(me)
            base_top = 0.0                    # geometry is gone; nothing left for the shader to hide
            say(f"base removed from the render: {how} ({n_del:,} faces deleted)"
                + (f"; re-centred the spin on the figure (moved {shift:.1f})" if shift > 0.05 * h else ""))
        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        h = float(co[:, 2].max())
    r_xy = np.hypot(co[:, 0], co[:, 1])
    add_attr(me, "curv", vertex_curvature(me, co))
    say("edge/crevice shading computed")
    for p in me.polygons:
        p.use_smooth = False  # minis are dense; flat shading keeps sculpted facets crisp & avoids STL normal artefacts

    if not kept:
        me.materials.clear()
        me.materials.append(build_material(pal, a.base_mode, base_top, base_r, h,
                                           painted=bool(a.paint) or object_mode, shape_style=a.shape_style))

    # framing: whatever is visible must stay inside the fan's circle on every frame of the spin.
    # Distance from the spin centre in 3D bounds where a point can appear in the (orthographic) frame.
    vis = (co[:, 2] > base_top) if (a.base_mode == "hide" and base_top > 0) else np.ones(len(co), bool)
    zv = co[vis, 2]
    z0, z1 = float(zv.min()), float(zv.max())
    center_z = (z0 + z1) / 2
    dist = np.sqrt(r_xy[vis] ** 2 + (co[vis, 2] - center_z) ** 2)
    frame_size = 2 * float(np.percentile(dist, 99.95)) / 0.94

    setup_world_and_render(scene, a, frame_size, center_z)
    gpu = getattr(bpy.context.preferences.system, "gpu_backend", "?")
    say(f"scene ready: Eevee ({scene.render.engine}), GPU backend {gpu}, {a.res}x{a.res}, "
        f"{scene.eevee.taa_render_samples} samples")
    if a.paint or object_mode:   # exact colors: a little less exposure keeps them saturated, not pastel
        scene.view_settings.exposure = -0.35
    add_glow(scene)

    # turntable: one full turn, seamless loop (last frame is one step before 360 degrees)
    nframes = max(2, int(round(a.seconds * a.fps)))
    scene.frame_start, scene.frame_end = 1, nframes
    if a.preview_seconds:
        scene.frame_end = max(2, min(nframes, int(round(a.preview_seconds * a.fps))))
    ob.rotation_euler = (0, 0, 0)
    ob.keyframe_insert("rotation_euler", index=2, frame=1)
    ob.rotation_euler = (0, 0, 2 * math.pi)
    ob.keyframe_insert("rotation_euler", index=2, frame=nframes + 1)
    make_linear(ob)

    if a.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(a.save_blend), check_existing=False)

    out = os.path.abspath(a.output)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    stem = os.path.splitext(out)[0]

    # poster frame (default three-quarter view) + small JPEG thumbnail
    scene.frame_set(1 + int(round(nframes * (a.view_angle % 360) / 360)) % nframes)
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = stem + ".png"
    ts = time.time()
    bpy.ops.render.render(write_still=True)
    say(f"poster frame rendered in {time.time() - ts:.1f}s -> {os.path.basename(stem)}.png")
    gpu_name = gpu_renderer()
    software = any(w in gpu_name.lower() for w in ("llvmpipe", "softpipe", "software", "swrast", "lavapipe"))
    say(f"GPU used: {gpu_name}" + ("   <-- WARNING: software rendering (CPU), very slow" if software else ""))
    if software and a.require_gpu:
        die(f"Eevee is rendering in software ({gpu_name}), not on the GPU (--require-gpu is set)")
    if a.thumb:
        make_thumbnail(stem + ".png", os.path.abspath(a.thumb), a.thumb_size)
        say(f"thumbnail {a.thumb_size}px -> {a.thumb}")
        extra = [float(x) for x in a.thumb_angles.split(",") if x.strip()]
        if extra:
            import tempfile
            tbase = os.path.splitext(os.path.abspath(a.thumb))[0]
            tmp_png = os.path.join(tempfile.gettempdir(), f"blend2mp4_view_{os.getpid()}.png")
            ts = time.time()
            for ang in extra:
                scene.frame_set(1 + int(round(nframes * (ang % 360) / 360)) % nframes)
                scene.render.image_settings.file_format = "PNG"
                scene.render.filepath = tmp_png
                bpy.ops.render.render(write_still=True)
                make_thumbnail(tmp_png, f"{tbase}_a{int(ang) % 360:03d}.jpg", a.thumb_size)
            if os.path.exists(tmp_png):
                os.remove(tmp_png)
            say(f"{len(extra)} view thumbnails ({', '.join(f'{int(x) % 360}' for x in extra)} degrees) "
                f"-> {os.path.basename(tbase)}_aNNN.jpg ({time.time() - ts:.1f}s)")
    for ang in [float(x) for x in a.angles.split(",") if x.strip()] if a.still_only else []:
        scene.frame_set(1 + int(round(nframes * (ang % 360) / 360)))
        scene.render.filepath = f"{stem}_a{int(ang):03d}.png"
        bpy.ops.render.render(write_still=True)

    if not a.still_only:
        r = scene.render
        r.image_settings.file_format = "FFMPEG"
        r.ffmpeg.format = "MPEG4"
        r.ffmpeg.codec = "H264"
        r.ffmpeg.constant_rate_factor = "HIGH"
        r.ffmpeg.ffmpeg_preset = "GOOD"
        r.ffmpeg.gopsize = a.fps
        r.ffmpeg.audio_codec = "NONE"
        r.use_file_extension = False
        r.filepath = out
        scene.frame_set(1)
        todo_frames = scene.frame_end - scene.frame_start + 1
        say(f"rendering {todo_frames} of {nframes} frames ({a.seconds:g}s loop at {a.fps} fps) -> {os.path.basename(out)}")
        nframes_loop, nframes = nframes, todo_frames
        tr, step, seen = time.time(), max(1, nframes // 10), [0]

        def progress(*_):
            seen[0] += 1
            n = seen[0]
            if n % step == 0 or n == nframes:
                el = time.time() - tr
                say(f"  frame {n}/{nframes} ({100 * n // nframes}%), {el / n:.2f}s/frame, "
                    f"~{el / n * (nframes - n):.0f}s left")
        bpy.app.handlers.render_post.append(progress)
        bpy.ops.render.render(animation=True)
        bpy.app.handlers.render_post.remove(progress)
        say(f"video written: {os.path.getsize(out) / 1e6:.2f} MB in {time.time() - tr:.0f}s")

    print("RENDER_MINI_OK " + json.dumps({
        "faces_in": n0, "faces_used": n1, "height": round(h, 3), "base_top": round(base_top, 3),
        "base_found": base_top > 0, "frames": 0 if a.still_only else nframes,
        "seconds": round(time.time() - t0, 1), "paint": paint_counts}), flush=True)


try:
    main()
except SystemExit:
    raise
except Exception as ex:
    import traceback
    traceback.print_exc()
    die(str(ex))
