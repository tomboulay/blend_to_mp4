#!/usr/bin/env python3
"""
Step 1: scan a folder of miniature files and write manifest.csv.

For every .stl / .obj / .blend file it:
  - cleans the filename into words ("Red_Dragon_Adult_v2_supported.stl" -> "red dragon adult")
  - matches a monster name (SRD first, then other open-license bestiaries from Open5e)
  - picks a 4-color palette from data/palette_rules.json (by keyword, else by creature type)
  - flags pre-supported duplicates and multi-part files (head/arm/weapon...) to skip

Re-running is safe: rows you have edited by hand (any row whose 'locked' column is 'y')
and rows already rendered keep their values; new files are appended.

Usage:
  python3 build_manifest.py /path/to/minis            # writes ./manifest.csv
  python3 build_manifest.py /path/to/minis -o my.csv

Only the Python standard library is needed. If 'rapidfuzz' is installed it is used for
faster, slightly better fuzzy matching (pip install rapidfuzz).
"""
import argparse, csv, json, os, re, sys, time
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXTS = {".stl", ".obj", ".blend"}

# Words that say nothing about which monster it is.
NOISE = set("""
supported presupported pre sup supp unsupported unsup nosup nosupports nosupport supports support
hollow hollowed solid stl obj blend lychee chitubox lys ctb print printable ready final fixed repaired
merged mesh model mini minis miniature miniatures scale scaled mm cm inch v ver version var variant alt
alternate pose posed base based bases nobase withbase on with without and the of a an copy new old
lowpoly highpoly hires lores decimated full complete whole one piece pieces set pack bundle
""".split())
# Words that suggest the file is only one part of a mini.
PARTS = set("""
head heads arm arms leftarm rightarm hand hands weapon weapons sword shield axe staff bow spear wing wings
tail tails leg legs torso body bodies part parts piece1 piece2 left right l r cape cloak accessory
accessories bits key keyed connector magnet
""".split())
DEDUP_IGNORE = {"supported", "presupported", "pre", "sup", "supp", "supports", "unsupported", "unsup",
                "nosup", "nosupports", "nosupport", "hollow", "hollowed", "solid"}
SUPPORT_WORDS = {"supported", "presupported", "sup", "supp", "supports"}
UNSUPPORT_WORDS = {"unsupported", "unsup", "nosup", "nosupports", "nosupport"}


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def singular(w):
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def words_of(text):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)          # camelCase -> camel Case
    text = re.sub(r"[_\-.+()\[\]{},]+", " ", text)
    raw = [w.lower() for w in text.split()]
    return raw


def clean_words(stem):
    raw = words_of(stem)
    out, shown = [], []
    for w in raw:
        if re.fullmatch(r"v?\d+(mm|cm)?|\d+[a-z]?|[a-z]\d+", w):  # v2, 32mm, 01, 3b
            continue
        if w in NOISE or len(w) == 1:
            continue
        out.append(singular(w))
        shown.append(w)
    return raw, out, shown


def load_monsters():
    rows = list(csv.DictReader(open(HERE / "data" / "monsters.csv", newline="", encoding="utf-8")))
    seen = {r["name"].lower() for r in rows}
    extra = HERE / "data" / "extra_monsters.csv"   # well-known monsters missing from the open-license lists
    if extra.exists():
        rows += [r for r in csv.DictReader(open(extra, newline="", encoding="utf-8")) if r["name"].lower() not in seen]
    for r in rows:
        r["_words"] = [singular(w) for w in words_of(r["name"])]
        r["_key"] = " ".join(sorted(r["_words"]))
    return rows


def match_monster(words, monsters):
    """Return (monster_row or None, score 0-1, method)."""
    if not words:
        return None, 0.0, "none"
    wset = set(words)
    # 1) every word of a monster name appears in the filename -> take the longest such name
    contained = [m for m in monsters if m["_words"] and set(m["_words"]) <= wset]
    if contained:
        best = max(contained, key=lambda m: (len(m["_words"]), m["source"] in ("wotc-srd", "common")))
        extra = len(wset) - len(best["_words"])
        return best, max(0.7, 1.0 - 0.05 * extra), "contained"
    # 2) fuzzy on sorted words (handles typos and word order)
    key = " ".join(sorted(words))
    try:
        from rapidfuzz import process, fuzz
        hit = process.extractOne(key, [m["_key"] for m in monsters], scorer=fuzz.token_set_ratio)
        if hit:
            return monsters[hit[2]], hit[1] / 100.0, "fuzzy"
    except ImportError:
        best, bs = None, 0.0
        for m in monsters:
            s = SequenceMatcher(None, key, m["_key"]).ratio()
            if s > bs or (s == bs and best is not None and m["source"] == "wotc-srd"):
                best, bs = m, s
        return best, bs, "fuzzy"
    return None, 0.0, "none"


def load_rules():
    data = json.load(open(HERE / "data" / "palette_rules.json", encoding="utf-8"))
    for r in data["rules"]:
        r["_sets"] = [set(singular(w) for w in group) for group in r["words"]]
    return data


def pick_palette(words, monster, rules):
    pool = set(words)
    if monster:
        pool |= set(monster["_words"])
    for r in rules["rules"]:
        for s in r["_sets"]:
            if s <= pool:
                return r["palette"], "rule:" + " ".join(sorted(s))
    t = (monster or {}).get("type", "").lower()
    if t in rules["types"]:
        return rules["types"][t], "type:" + t
    return rules["types"]["unknown"], "default"


FIELDS = ["file", "folder", "clean_name", "monster", "type", "size", "source", "match_score",
          "match_method", "needs_review", "primary", "secondary", "accent", "rim", "palette_from",
          "base_mode", "paint", "status", "locked", "notes", "output", "render_info"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("-o", "--out", default="manifest.csv")
    ap.add_argument("--review-below", type=float, default=0.85,
                    help="flag matches scoring below this for review (default 0.85)")
    ap.add_argument("--base-mode", default="hide", choices=["hide", "ring", "keep"],
                    help="default base treatment: hide (invisible, floats), ring (thin glow), keep (stone)")
    ap.add_argument("--no-dedup", action="store_true", help="never mark files as duplicates")
    ap.add_argument("-q", "--quiet", action="store_true", help="summary only, no per-file lines")
    a = ap.parse_args()

    t0 = time.time()
    root = Path(a.folder).expanduser().resolve()
    log(f"Scanning {root} (all subfolders) for {', '.join(sorted(EXTS))} ...")
    # every subfolder, any depth; skips hidden folders/files (.Trash, .git, macOS "._" files)
    # and Blender's .blend1/.blend2 backup copies (their extension isn't .blend)
    files = sorted(p for p in root.rglob("*") if p.suffix.lower() in EXTS and p.is_file()
                   and not any(part.startswith(".") for part in p.relative_to(root).parts))
    if not files:
        sys.exit(f"No .stl/.obj/.blend files found under {root}")
    from collections import Counter
    by_ext = Counter(p.suffix.lower() for p in files)
    n_dirs = len({p.parent for p in files})
    log(f"Found {len(files)} files in {n_dirs} folders ({', '.join(f'{k} {v}' for k, v in sorted(by_ext.items()))}) "
        f"in {time.time() - t0:.1f}s")

    monsters, rules = load_monsters(), load_rules()
    log(f"Loaded {len(monsters)} monster names and {len(rules['rules'])} color rules")
    existing = {}
    if os.path.exists(a.out):
        for r in csv.DictReader(open(a.out, newline="", encoding="utf-8")):
            existing[r["file"]] = r
        kept = sum(1 for r in existing.values() if r.get("locked", "").lower() == "y" or r.get("status") == "done")
        log(f"Existing {a.out}: {len(existing)} rows, {kept} locked or already rendered (kept as they are)")
    log("Matching names and picking colors ...")

    rows = []
    for i, p in enumerate(files, 1):
        if not a.quiet and len(files) > 200 and i % 200 == 0:
            log(f"  ... {i}/{len(files)}")
        rel = str(p.relative_to(root))
        old = existing.get(rel)
        if old and (old.get("locked", "").lower() == "y" or old.get("status") == "done"):
            rows.append({k: old.get(k, "") for k in FIELDS})
            continue
        raw, words, shown = clean_words(p.stem)
        # folder names often carry the monster when files are called "body.stl" etc.
        if not words or set(words) <= PARTS:
            _, pw, ps = clean_words(p.parent.name)
            words = pw + [w for w in words if w not in pw]
            shown = ps + [w for w in shown if w not in ps]
        # match on the full name first ("Shield Guardian"); only fall back to dropping
        # part words ("Goblin head") if that gives a better match
        m, score, method = match_monster(words, monsters)
        core = [w for w in words if w not in PARTS]
        if core != words:
            m2, s2, meth2 = match_monster(core, monsters)
            if s2 > score:
                m, score, method = m2, s2, meth2
        # a weak guess shouldn't decide the colors: only trust the matched monster when confident
        pal, pal_from = pick_palette(words, m if score >= a.review_below else None, rules)
        row = dict(file=rel, folder=str(p.parent.relative_to(root)), clean_name=" ".join(shown),
                   monster=m["name"] if m else "", type=m["type"] if m else "",
                   size=m["size"] if m else "", source=m["source"] if m else "",
                   match_score=f"{score:.2f}", match_method=method,
                   needs_review="y" if score < a.review_below else "",
                   primary=pal[0], secondary=pal[1], accent=pal[2], rim=pal[3], palette_from=pal_from,
                   base_mode=a.base_mode, paint="", status="todo", locked="", notes="", output="")
        rawset = set(raw)
        row["_part"] = bool(rawset & PARTS)
        row["_sup"] = bool(rawset & SUPPORT_WORDS) and not (rawset & UNSUPPORT_WORDS)
        # duplicate key: same folder AND same filename apart from support/hollow words and file type.
        # Version numbers, letters and pose words are kept, so Goblin_A / Goblin_B both render.
        row["_key"] = (row["folder"], " ".join(w for w in raw if w not in DEDUP_IGNORE
                                                 and not re.fullmatch(r"\d+(mm|cm)", w)))
        rows.append(row)

    # Numbered parts that belong together ("1_Goblin King.stl" figure + "2_Goblin King.stl" base) become one
    # row whose 'file' lists them all, separated by " | ". They are rendered merged, in number order.
    numbered = {}
    for r in rows:
        if r.get("status") != "todo" or "|" in r["file"]:
            continue
        m = re.match(r"^(\d+)[ _\-.]+(.+)$", Path(r["file"]).stem)
        if m:
            numbered.setdefault((r["folder"], m.group(2).lower()), []).append((int(m.group(1)), r))
    for g in numbered.values():
        if len(g) < 2:
            continue
        g.sort(key=lambda t: t[0])
        head = g[0][1]
        head["file"] = " | ".join(r["file"] for _, r in g)
        head["_part"] = False
        head["notes"] = f"{len(g)} files merged (numbered parts)"
        for _, r in g[1:]:
            rows.remove(r)

    # Multi-part minis: 2+ part-named files in one folder -> skip them (parts are usually laid out
    # for printing, not assembled). Merge them into one file in Blender and re-run to include it.
    from collections import Counter
    part_folders = Counter(r["folder"] for r in rows if r.get("_part"))
    for r in rows:
        if r.get("_part") and part_folders[r["folder"]] >= 2 and r["status"] == "todo":
            r["status"] = "skip_part"
            r["notes"] = "one part of a multi-part mini: assemble the parts into one file to include it"

    # Duplicates: same folder + same name except support/hollow words or file type.
    # Keep one: unsupported > plain > supported, .stl > .obj > .blend. Files in different folders never collide.
    groups = {}
    for r in rows:
        if "_key" in r and r["status"] == "todo" and not a.no_dedup:
            groups.setdefault(r["_key"], []).append(r)
    ext_rank = {".stl": 0, ".obj": 1, ".blend": 2}
    for g in groups.values():
        if len(g) < 2:
            continue
        g.sort(key=lambda r: (r["_sup"], ext_rank.get(Path(r["file"]).suffix.lower(), 3), len(r["file"])))
        for r in g[1:]:
            r["status"], r["notes"] = "skip_duplicate", f"duplicate of {g[0]['file']}"
    for r in rows:
        if r.get("_sup") and r["status"] == "todo":
            r["notes"] = (r["notes"] + "; " if r["notes"] else "") + \
                         "pre-supported file: supports will show in the hologram, use an unsupported version if you have one"

    # Reuse saved LLM answers (data/llm_cache.json) so colors fetched once - e.g. on the Mac before
    # uploading - come back identically on any machine, with no API key and no tokens spent.
    import llm_fill
    cache = llm_fill.load_cache()
    if cache:
        n_llm = llm_fill.apply(rows, cache)
        log(f"Applied {n_llm} saved LLM answers from data/llm_cache.json ({len(cache)} names cached)")

    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    # ---- terminal report
    if not a.quiet:
        log("Per-file results (status | file -> monster [score, method] | colors from):")
        for r in rows:
            flag = " REVIEW" if r["needs_review"] == "y" and r["status"] == "todo" else ""
            print(f"  {r['status']:14} | {r['file']} -> {r['monster'] or '?'} "
                  f"[{r['match_score']}, {r['match_method']}] | {r['palette_from']}{flag}"
                  + (f" | {r['notes']}" if r['notes'] else ""), flush=True)
    st = Counter(r["status"] for r in rows)
    todo = [r for r in rows if r["status"] == "todo"]
    rev = sum(1 for r in todo if r["needs_review"] == "y")
    log(f"Wrote {a.out}: {len(rows)} rows | " + ", ".join(f"{k}={v}" for k, v in sorted(st.items())))
    log("  matching: " + ", ".join(f"{k}={v}" for k, v in Counter(r["match_method"] for r in todo).most_common()))
    log("  colors:   " + ", ".join(f"{k}={v}" for k, v in Counter(
        r["palette_from"].split(":")[0] for r in todo).most_common()))
    log(f"  {rev} rows to render are flagged needs_review=y (low-confidence monster match)")
    if st.get("skip_duplicate"):
        log(f"  {st['skip_duplicate']} duplicates skipped (same folder, differ only by support words or file type); "
            f"--no-dedup keeps them all")
    log(f"Done in {time.time() - t0:.1f}s. Edit the CSV as needed (set locked=y on rows you fix), then run run_batch.py.")


if __name__ == "__main__":
    main()
