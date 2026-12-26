#!/usr/bin/env python3
"""
Optional step 1b: ask Claude ONLY about what the local rules couldn't handle, in as few tokens as possible.

Which rows: 'todo' rows (not locked) that either
  - have a weak monster match (needs_review=y), or
  - matched a monster but got only a generic creature-type palette (no specific color rule).

How tokens are kept low:
  - de-duplicated: one question per unique name, not per file (2000 files -> typically a few hundred names)
  - cached in data/llm_cache.json: a name is never asked twice, across runs and folders
  - compact pipe format both ways (no JSON, no descriptions): about 15 tokens in, 25 out per name
  - batched: up to 200 names per request, cheapest model by default
  - --dry-run shows the count and a token estimate before anything is sent

Two ways to run it:
  A) API, with your own key from https://platform.claude.com (usage is billed to your account):
       export ANTHROPIC_API_KEY=...
       python3 llm_fill.py manifest.csv --dry-run
       python3 llm_fill.py manifest.csv
  B) No API key: paste into a Claude chat instead
       python3 llm_fill.py manifest.csv --export-prompt ask.txt    # paste ask.txt into Claude
       python3 llm_fill.py manifest.csv --import-reply reply.txt   # save Claude's answer as reply.txt

Results are written into manifest.csv (monster/type/colors, palette_from=llm). Rows you have locked
(locked=y) are never touched. Re-running is free for names already in the cache.
"""
import argparse, csv, json, os, re, sys, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / "data" / "llm_cache.json"
DEFAULT_MODEL = "claude-haiku-5-5"
BATCH = 200
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
TYPES = ["aberration", "beast", "celestial", "construct", "dragon", "elemental", "fey", "fiend", "giant",
         "humanoid", "monstrosity", "ooze", "plant", "undead", "unknown"]

INSTRUCTIONS = (
    "Each line below is 'id|name' for a tabletop fantasy miniature, where the name comes from a filename "
    "(may include sculptor names, poses or noise words). For each, reply with exactly one line:\n"
    "id|creature|type|main|secondary|accent|glow\n"
    "creature = the D&D creature or character archetype it most likely is (short), or ? if unknowable\n"
    "type = one of: " + ",".join(TYPES) + "\n"
    "main,secondary,accent,glow = hex colors (#RRGGBB) for a typical paint job: main body color, secondary "
    "(clothes/underside), accent (metal/details/eyes), glow (a bright outline color that suits it). "
    "Prefer saturated, mid-to-bright colors (it will be shown on a black hologram display). "
    "Reply with the lines only, no other text.\n\n"
)


def load_cache():
    return json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}


def save_cache(c):
    CACHE.write_text(json.dumps(c, indent=0, sort_keys=True), encoding="utf-8")


def key_for(r):
    """Ask about the matched monster when the match is good, else about the filename words."""
    return (r["clean_name"] if r.get("needs_review") == "y" or not r["monster"] else r["monster"]).strip().lower()


def wanted(r):
    if r["status"] != "todo" or r.get("locked", "").lower() == "y" or r.get("paint"):
        return False
    return r.get("needs_review") == "y" or r.get("palette_from", "").startswith(("type:", "default"))


def prompt_for(names):
    return INSTRUCTIONS + "\n".join(f"{i}|{n}" for i, n in enumerate(names))


def parse_reply(text, names):
    out = {}
    for line in text.splitlines():
        p = [x.strip() for x in line.strip().split("|")]
        if len(p) != 7 or not p[0].isdigit() or int(p[0]) >= len(names):
            continue
        cols = p[3:7]
        if not all(HEX.match(c) for c in cols):
            continue
        t = p[2].lower() if p[2].lower() in TYPES else "unknown"
        out[names[int(p[0])]] = {"creature": "" if p[1] in ("?", "") else p[1], "type": t,
                                 "colors": [c.upper() for c in cols]}
    return out


def call_api(prompt, model, key):
    body = json.dumps({"model": model, "max_tokens": 16000,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            d = json.load(resp)
    except urllib.error.HTTPError as ex:
        if ex.code == 401:
            sys.exit("Anthropic rejected the API key (401). Check ANTHROPIC_API_KEY, or unset it to run without the LLM.")
        try:
            msg = json.load(ex)["error"]["message"]
        except Exception:
            msg = ex.reason
        sys.exit(f"Anthropic API error {ex.code}: {msg}\nNames answered so far are saved; run again to continue, "
                 f"or unset ANTHROPIC_API_KEY to run without the LLM.")
    except urllib.error.URLError as ex:
        sys.exit(f"Could not reach the Anthropic API: {ex.reason}")
    if d.get("stop_reason") == "max_tokens":
        print("  the reply was cut off; names without an answer are asked again on the next run")
    u = d.get("usage", {})
    return "".join(b.get("text", "") for b in d.get("content", [])), u.get("input_tokens", 0), u.get("output_tokens", 0)


def apply(rows, cache):
    n = 0
    for r in rows:
        if not wanted(r):
            continue
        hit = cache.get(key_for(r))
        if not hit:
            continue
        r["primary"], r["secondary"], r["accent"], r["rim"] = hit["colors"]
        r["palette_from"] = "llm"
        if r.get("needs_review") == "y" and hit["creature"]:
            r["monster"] = hit["creature"].title()
            r["type"] = hit["type"].title()
            r["match_method"] = "llm"
            r["needs_review"] = ""
        n += 1
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("manifest")
    ap.add_argument("--dry-run", action="store_true", help="show what would be asked and the token estimate")
    ap.add_argument("--export-prompt", metavar="FILE", help="write the question(s) to paste into a Claude chat")
    ap.add_argument("--import-reply", metavar="FILE", help="read a pasted Claude reply into the cache")
    ap.add_argument("--model", default=os.environ.get("BLEND2MP4_MODEL", DEFAULT_MODEL))
    ap.add_argument("--max-names", type=int, default=2000, help="safety cap on names asked per run")
    a = ap.parse_args()

    with open(a.manifest, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        fields, rows = rd.fieldnames, list(rd)
    cache = load_cache()
    need = sorted({key_for(r) for r in rows if wanted(r)} - set(cache))[:a.max_names]
    rows_affected = sum(1 for r in rows if wanted(r))
    est_in = 350 + 15 * len(need)
    est_out = 25 * len(need)
    print(f"{rows_affected} rows need help; {len(need)} unique names not yet cached "
          f"({len(cache)} cached). Estimated ~{est_in:,} input + ~{est_out:,} output tokens "
          f"in {max(1, -(-len(need) // BATCH)) if need else 0} request(s).")

    if a.import_reply:
        # the export numbers each batch from 0, so match against the same ordering
        text = Path(a.import_reply).read_text(encoding="utf-8")
        got = {}
        for i in range(0, len(need), BATCH):
            chunk = need[i:i + BATCH]
            section = re.split(r"^=+ BATCH", text, flags=re.M)
            part = section[i // BATCH + 1] if len(section) > i // BATCH + 1 else text
            got.update(parse_reply(part, chunk))
        cache.update(got)
        save_cache(cache)
        print(f"Imported {len(got)} of {len(need)} names from the reply.")
    elif a.export_prompt:
        parts = [f"===== BATCH {k + 1} (paste this whole block as one message; when replying for more than "
                 f"one batch, start each answer with a line '===== BATCH {k + 1}') =====\n" + prompt_for(need[i:i + BATCH])
                 for k, i in enumerate(range(0, len(need), BATCH))]
        Path(a.export_prompt).write_text("\n\n".join(parts), encoding="utf-8")
        print(f"Wrote {a.export_prompt}. Paste it into Claude, save the reply, then run --import-reply.")
        return
    elif not a.dry_run and need:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            sys.exit("Set ANTHROPIC_API_KEY to your own Anthropic API key, or use --export-prompt / --import-reply "
                     "to go through a Claude chat.")
        tin = tout = 0
        for i in range(0, len(need), BATCH):
            chunk = need[i:i + BATCH]
            text, ti, to = call_api(prompt_for(chunk), a.model, key)
            got = parse_reply(text, chunk)
            cache.update(got)
            save_cache(cache)           # save after every batch, so an interruption loses nothing
            tin += ti; tout += to
            print(f"  batch {i // BATCH + 1}: {len(got)}/{len(chunk)} answered ({ti:,} in / {to:,} out tokens)")
        print(f"Total: {tin:,} input + {tout:,} output tokens with {a.model}.")

    if a.dry_run:
        for n in need[:15]:
            print("   ", n)
        if len(need) > 15:
            print(f"    ... and {len(need) - 15} more")
        return
    n = apply(rows, cache)
    tmp = a.manifest + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, a.manifest)
    print(f"Updated {n} rows in {a.manifest} from the cache.")


if __name__ == "__main__":
    main()
