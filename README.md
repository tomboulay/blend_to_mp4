# blend_to_mp4

Turns a folder of monster miniatures (`.blend`, also `.stl` and `.obj`) into colored, looping turntable MP4s on a pure
black background, made for hologram fans such as the Holofex XG2C. It recognizes the monster from the file name, picks a
color scheme, and renders with Blender's Eevee engine, on a Mac or on a rented RunPod GPU.

Each video is a 768x768 H.264 file with a seamless 12-second 360 degree turn, sized to stay inside the fan's circle.

## Do I need an Anthropic API key?

**No, it's optional.** Built-in rules choose colors for most monsters. Claude is only asked about names the rules can't
place. No key is included: to use this step, supply your own.

1. Create a key at <https://platform.claude.com>. Usage is billed to your account.
2. Set it in the terminal you run the scripts from:

   ```bash
   export ANTHROPIC_API_KEY="your-key"
   ```

3. See what would be asked, and the token estimate, before sending anything (after `build_manifest.py`):

   ```bash
   python3 llm_fill.py manifest.csv --dry-run
   ```

Only the cleaned-up names of the miniatures are sent, never the models. Don't put your key in a file in this folder.

Without a key you can:
- do nothing: those minis get colors based on their creature type, or a neutral blue, or
- paste the question into a Claude chat with `--export-prompt` and `--import-reply` (see "Keeping LLM cost low").

## Requirements

- **Blender 4.5.17 LTS**, exactly. On a Mac the scripts look for `/Applications/Blender 4.5.17.app`,
  `/Applications/Blender 4.5.app`, then `/Applications/Blender.app`. Elsewhere, use `--blender PATH` or
  `export BLENDER=PATH`. On RunPod the setup script installs it.
- **Python 3.** No packages needed; `pip3 install rapidfuzz` makes name matching faster.
- **ffmpeg**, only for the polar fan videos.

## Whole collection in one command (e.g. 2000 .blend files)

```bash
cd blend_to_mp4
bash run_all.sh ~/Minis --limit 5     # first: render 5 and read the "avg ...s, ~h left" figure
bash run_all.sh ~/Minis               # then: everything (resumable; Ctrl-C and re-run any time)
```

`run_all.sh` builds the manifest, asks the LLM only about names the rules couldn't place (if
you set `ANTHROPIC_API_KEY`), then renders everything under `caffeinate` so the Mac stays awake.
Keep it plugged in. At the end it opens `holograms/review.html`.

Planning numbers:
- **Time:** heavy .blend files (hundreds of MB, millions of faces) take a minute or more just to open and
  simplify, before rendering. Use the 5-file test to project the total, and expect it to run over
  several nights for 2000 files.
- **Disk:** roughly 1–3 MB per mini at 768 px, so about 2–6 GB for 2000.
- **Better on a long run:** `--still-only` first (minutes per hundred) to check colors in
  `review.html`, then the full run.

## Render on a rented RunPod GPU (RTX 4090)

**1. Create the pod** (RunPod console → Pods → Deploy)
- GPU: **RTX 4090**, Community Cloud (cheapest; Secure Cloud costs more but isn't interrupted).
- Template: **Runpod PyTorch** (Ubuntu, with SSH set up). Pick a machine with a **public IP**, so you
  get full SSH, which scp and rsync need.
- Disk: container disk 30 GB. **Volume disk** = the size of your minis folder + 30% + 20 GB,
  mounted at `/workspace`. This disk survives pod restarts.
- Optional: under Environment Variables, add `NVIDIA_DRIVER_CAPABILITIES` = `all`. It may give the
  container NVIDIA's graphics libraries directly; the setup script works either way.
- Add your SSH public key in RunPod's account settings *before* starting the pod (`cat ~/.ssh/id_ed25519.pub` on the Mac;
  create one with `ssh-keygen -t ed25519` if needed).

**2. On your Mac first: get the LLM colors and pack the upload.** This way the pod needs no API key
and spends no tokens.

```bash
cd blend_to_mp4
bash prep_for_runpod.sh ~/Minis
```

- **With `ANTHROPIC_API_KEY` set**, it asks the LLM about the names the rules couldn't place, once per
  unique name, and saves the answers.
- **Without a key**, it writes `ask.txt` and stops. Paste `ask.txt` into a Claude chat, save the
  whole answer as `reply.txt` in this folder, and run the script again.
- To skip the LLM entirely, run `SKIP_LLM=1 bash prep_for_runpod.sh ~/Minis`.

It ends by creating `blend_to_mp4_upload.zip` next to the folder: the code, the manifest, and
`data/llm_cache.json` with every LLM answer. On the pod, `build_manifest.py` (run by `run_all.sh`)
reapplies the saved answers automatically, so the colors come out identical without calling the
LLM. Your manual edits to the manifest survive too, as long as you mark those rows `locked=y`.

**Then upload and set up the pod**, using the IP and port from the pod's Connect →
"SSH over exposed TCP" line:

```bash
POD="root@IP"; PORT=12345
scp -P $PORT ../blend_to_mp4_upload.zip $POD:/workspace/
ssh -p $PORT $POD "cd /workspace && python3 -m zipfile -e blend_to_mp4_upload.zip . && bash blend_to_mp4/runpod/setup_runpod.sh"
```

Setup installs Blender for Linux inside the project, in `blend_to_mp4/blender/`, on the pod's volume so it
survives restarts (or in `/root/blender` if the volume doesn't allow running programs). Setup takes about 5 minutes. It must end with **"Eevee renders on the GPU"**, and the check line
should name the RTX 4090. If it says it can't reach the GPU, stop and terminate the pod, because
rendering would run on the CPU. See troubleshooting below.

Upload your minis to `/workspace/Minis` with the same folder structure as `~/Minis` on the Mac
(the next step does exactly that). The manifest finds each file by its path inside that folder.

**3. Upload your minis.** `rsync` resumes if the connection drops; re-run the same command.

```bash
rsync -rvP --size-only -e "ssh -p $PORT" ~/Minis/ $POD:/workspace/Minis/
```

(Not `rsync -a`: network volumes refuse the owner and permission changes it makes. `--size-only` skips files already
uploaded; if you edit a mini without changing its size, delete the pod's copy first.)

**4. Render inside tmux**, so it keeps going after you disconnect:

```bash
ssh -p $PORT $POD
tmux new -s holo
source /workspace/blend_env.sh
cd /workspace/blend_to_mp4
bash run_all.sh /workspace/Minis --limit 20 --require-gpu --workers 2     # test: read the avg s per mini and the ETA
bash run_all.sh /workspace/Minis --require-gpu --workers 2                # everything
```

- Detach with Ctrl-b then d; reconnect later with `tmux attach -t holo`.
- `--workers 2` lets one mini load while another renders; the pod has 6 CPU cores.
- `--require-gpu` fails a mini instead of letting it silently render on the CPU.
- Each mini's log shows `GPU used: NVIDIA ... RTX 4090`.

**5. Download the results and shut down:**

```bash
rsync -avP -e "ssh -p $PORT" $POD:/workspace/blend_to_mp4/holograms/ ~/Holograms/
rsync -avP -e "ssh -p $PORT" $POD:/workspace/blend_to_mp4/manifest.csv ~/Holograms/
```

Then **terminate** the pod in the console. A stopped pod still charges for its volume disk.

**RunPod troubleshooting**
- **Setup can't reach the GPU** (the check shows `llvmpipe`): some RunPod hosts don't let containers
  use NVIDIA's graphics drivers. Terminate the pod and deploy another with
  `NVIDIA_DRIVER_CAPABILITIES=all`, or in a different region.
- **`Permission denied (publickey)`:** the pod started before your key was added. Add the key to
  `~/.ssh/authorized_keys` from the pod's web terminal, or redeploy.
- **`Permission denied` running `./setup_runpod.sh`, or `chmod: Operation not permitted`:** RunPod network volumes
  (`/workspace`) refuse permission changes. Don't use `chmod` or `./`; start scripts with `bash`:
  `bash /workspace/blend_to_mp4/runpod/setup_runpod.sh`.
- **`git clone` fails with a permission error under `/workspace`:** clone to the pod's own disk and run it from there:
  `git clone https://github.com/tomboulay/blend_to_mp4.git /root/blend_to_mp4 && bash /root/blend_to_mp4/runpod/setup_runpod.sh`.
  Keep your models and the output under `/workspace` (`--out /workspace/holograms`), because `/root` is erased when the pod restarts.
- **Setup says it's using the pod's own disk:** the volume doesn't allow running programs, so Blender went into
  `/root/blender`. Everything works as usual, but run the setup again if the pod restarts.
- **Upload is slow:** the speed is limited by your home upload. Start with one subfolder, render it
  while the next uploads, or compress first (`tar czf`); .blend files often shrink a lot.
- **Pod was interrupted** (Community Cloud): start it again, run `setup_runpod.sh` (fast, Blender is
  already on the volume) and the same `run_all.sh` command. Finished minis are skipped.

## What you get per mini

```
holograms/
  Goblin_Boss.mp4                 the hologram loop for the fan
  Goblin_Boss.png                 full-size poster frame (same size as the video)
  thumbnails/Goblin_Boss.jpg      256 px thumbnail (~10 KB); 2000 of them take ~20 MB
  review.html                     browse everything (uses the thumbnails, so it loads fast)
```

Subfolders of your minis folder are mirrored in both `holograms/` and `holograms/thumbnails/`.
The manifest records each thumbnail's path in a `thumbnail` column.

- Each mini also gets four view thumbnails, `thumbnails/<name>_a000.jpg`, `_a090.jpg`, `_a180.jpg` and
  `_a270.jpg`, from four sides of the turntable (`--thumb-angles 0,90,180,270`, the default; pick other
  angles with e.g. `--thumb-angles 0,45,90,135,180,225,270,315`, or none with `--thumb-angles ""`). The
  manifest lists them in a `thumb_views` column.
- To add view thumbnails to minis already rendered, without touching their videos:
  `python3 run_batch.py manifest.csv ~/Minis --redo --still-only`. Finished minis keep their videos and
  stay "done".
- `--thumb-size 400` makes bigger thumbnails.
- `--view-angle 0` makes the poster and thumbnail a front view. That works for minis that face −Y,
  Blender's usual front. The default is 45, a three-quarter view, which suits most minis.
- `--thumbs-only` makes thumbnails for minis you rendered before this feature existed, from their PNG
  posters, without re-rendering.

## Step by step

```bash
cd blend_to_mp4
# 1. list files, match monsters, pick colors  ->  manifest.csv
python3 build_manifest.py ~/Minis
python3 llm_fill.py manifest.csv --dry-run     # optional: see what the LLM would be asked

# 2. open manifest.csv, fix anything flagged needs_review=y (see below), then:
python3 run_batch.py manifest.csv ~/Minis --limit 5              # try 5 first
python3 run_batch.py manifest.csv ~/Minis --still-only           # fast: thumbnails only, check colors
python3 run_batch.py manifest.csv ~/Minis                        # everything, resumable

# 3. open holograms/review.html: hover a card to play its loop
```

Stop any time with Ctrl-C; re-running the same command picks up where it left off.
`--retry-failed` re-tries failures (logs are in `holograms/_logs/`). `--redo` re-renders rows already
done, e.g. after a color change: `--redo --only Pixie`, or `--redo` alone for everything.

## Keeping LLM cost low

The pipeline is built so the LLM is optional and only sees the leftovers:

1. **Local rules first, at no token cost.** Filename cleaning, monster matching against ~3,000 names,
   and keyword color rules handle most files.
2. **`llm_fill.py` only for the leftovers:**
   - It covers weak name matches and monsters that only got a generic creature-type palette.
   - It asks once per *unique name* (2000 files usually come down to a few hundred names).
   - It uses a compact one-line-per-name format, batches of 200, and the cheapest model.
   - `--dry-run` shows the count and token estimate before anything is sent. Expect roughly 15 input
     and 25 output tokens per name.
3. **Cached forever** in `data/llm_cache.json`: re-runs, new folders and new files with known names
   cost nothing. `build_manifest.py` reapplies the cache on every run, on any machine.
4. **No API key?** Use `--export-prompt ask.txt`, paste it into a Claude chat, save the reply, then
   `--import-reply reply.txt`.
5. **Fix colors by category, not by file.** If all your vampires look wrong, edit one rule in
   `data/palette_rules.json` and re-run `build_manifest.py`; there's no need to ask the LLM again.
6. **Use paint specs (exact per-part colors) only for favorites.** Writing one takes a
   back-and-forth with gridded renders and images, which costs far more tokens than the rest
   of the collection combined.
7. **Never upload .blend files to a chat for bulk work.** Everything runs locally. If you need help,
   share the few `needs_review` rows or a screenshot of `review.html`, not the models.

## Polar videos for the Holofex fan

Every mini gets **both** videos:
- `holograms/<name>.mp4`: the normal square turntable (768 × 768), for previewing on any screen.
- `holograms/polar/<name>.mp4`: the fan's polar layout, **1600 × 384** (1600 blade angles × 384
  LEDs, the Holofex XG2C). Copy the `polar` folder to the fan.

```bash
bash run_all.sh ~/Minis                                       # square + polar (default)
bash run_all.sh ~/Minis --no-polar                            # square only
python3 run_batch.py manifest.csv ~/Minis --polar-only     # polar versions of minis already rendered
python3 make_polar.py holograms/ -o polar/                 # or convert any folder of square MP4s directly
```

The polar step takes a few seconds per mini and needs `ffmpeg`. RunPod's setup script installs it.
On a Mac without ffmpeg, the run prints a warning and still makes the square videos; add the polar
ones later with `--polar-only` once ffmpeg is on your PATH.

**Check the layout once with the calibration video.** Holofex doesn't publish the exact polar
layout, so play `calibration/Holofex calibration (polar 1600x384).mp4` on the fan and compare it with
`calibration/Holofex calibration (what you should see).png`: a white arrow pointing up, a readable "R",
green at 12, red at 3, yellow at 6, blue at 9.

| What you see on the fan | Fix (add to `--polar` / `--polar-only` / `make_polar.py`) |
|---|---|
| Correct | nothing; the defaults are right |
| Rotated (e.g. green dot at 3 o'clock) | `--start top`, `left` or `bottom` until green is at 12 |
| "R" is mirrored | `--direction cw` |
| Inside out (dots near the centre, arrow at the rim) | `--origin center` |
| Two half-size copies, or garbled | `--span diameter` |
| Squashed or stretched | `--size` with the size Holofex support gives you (default `1600x384`) |

Re-run the calibration video with the new options until it looks right (`make_polar.py
calibration.mp4 -o test.mp4 --direction cw ...`). Then use the same options for `--polar-only` on
everything.

## manifest.csv columns you may edit

| column | what it does |
|---|---|
| `monster`, `type` | the identified creature (just for your reference/review page) |
| `primary`, `secondary`, `accent`, `rim` | hex colors: main body, underside/lower areas, raised edges, glowing outline |
| `base_mode` | `hide` (base invisible, mini floats; default), `ring` (thin glowing ring), `keep` (stone base, or the paint spec's colors) |
| `paint` | optional paint spec for exact colors (see below) |
| `status` | `todo` to (re)render, `done`, `failed`, `skip_part`, `skip_duplicate`; set to `skip` to leave a file out |
| `locked` | `y` keeps your edits if you re-run `build_manifest.py` |

Rows flagged `needs_review=y` had a weak name match; their colors fall back to a neutral
"hologram blue". Fix the `monster` and colors (or leave them) and set `locked=y`.

To change colors for a whole kind of monster, edit `data/palette_rules.json` (first matching rule wins)
and re-run `build_manifest.py` (locked rows are left alone).

## Minis split across several files

Numbered files that share a name in one folder (`1_Goblin_King.stl` = figure, `2_Goblin_King.stl` = base) are
treated as one mini. They become a single manifest row with `file` = `1_Goblin_King.stl | 2_Goblin_King.stl`,
and they're merged before rendering. You can also join files by hand in the CSV with ` | `.

## Exact colors for favorite minis: paint specs

The automatic palette paints by shape. When you want a specific paint job (for example, to match a
reference image), write a small paint spec and put its path in the manifest's `paint` column (relative
to this folder, e.g. `paint_specs/example.py`). Set `base_mode` to `keep` if the spec also colors the base.

A paint spec has two things:
- **`PARTS`**: each part name with its color, optionally `glow` (0–1, for orbs, flames, runes).
- **`label(P, N, src, mesh)`**: returns a part name for every face, using face positions in the file's
  own millimetre coordinates. Typical rules are height bands, boxes, distance from an axis, and a sphere
  fit for an orb.

`paint_specs/example.py` is a worked example, written for one particular figure: it has a coat, trim, hands, a hat, an orb found with a
robust sphere fit, a scimitar, and leaves colored one by one.

To check colors quickly from several sides before rendering the loop:

```bash
BL="/Applications/Blender 4.5.17.app/Contents/MacOS/Blender"
"$BL" -b --factory-startup -P render_mini.py -- --input "1_Goblin_King.stl" "2_Goblin_King.stl" \
   --paint paint_specs/example.py --base-mode keep --output look/goblin_king.mp4 \
   --still-only --angles 0,90,180,270
```

To find coordinates for new rules, it helps to render gray views with a millimetre grid.

## What it does to each mini

- **.blend files** are opened as they are, so armature poses, modifiers and hidden objects behave as in a
  render. Everything visible is merged. Lights, cameras and the file's own materials are ignored.
- Meshes over 400k faces are decimated (`--max-faces`). The fan only resolves about 384 pixels across,
  so this costs nothing visible.
- **Orientation:** printable minis stand on a flat platform. The renderer finds that flat round or
  square platform in any direction (lying on its side, upside down, or tilted for printing) and
  rotates the mini so the platform faces down. Files that are already upright are left alone.
- **Minis without a platform** keep their file's up axis. For files exported Y-up (lying on their
  back), add `--fallback-up y`. `--fallback-up guess` stands a model upright if it's much longer along
  Y, but that misfires on long horizontal creatures such as aboleths, snakes and dragons, so it's off
  by default.
- **Platform removal:** with `base_mode` `hide` (the default), the platform is deleted before rendering,
  so the figure floats:
  - When the stand is its own object in the .blend (a disc, or a disc with a post or flight stand
    holding the figure up), the whole object is removed, post included.
  - Otherwise, everything below the platform's top surface is cut away.

  The turntable then spins around the figure itself, which matters when it sat off-center on a
  flight stand. `ring` draws a thin glowing ring instead of the platform; `keep` shows it. The log
  says what happened, e.g. "base removed from the render: stand object 'Cylinder'".
- **Colors by shape (default)** come from the mini's 4-color palette, in distinct zones:
  - the lower body (about the bottom third) and downward-facing surfaces in the **secondary** color,
  - the head/top (about the top fifth) in an **accent-tinted** color,
  - the **primary** color in between,
  - raised edges in the **accent** color, like dry-brushing, and a glowing rim outline.

  `--shape-style soft` gives the earlier, gentler blend.
- **Colors by object** (`--color-by object`): multi-object .blend files (separate hair, body, clothes,
  weapon... objects) get one color per object, by object name where possible (hair, skin/body,
  cloth, armor/sword = steel, eyes/gems = glow, horns = bone, leaves, wood, base). `--color-by auto`
  uses object coloring only for multi-object .blend files and shape coloring for everything else.
- Shape coloring details:
  - The lower areas and undersides get the secondary color.
  - Raised edges get the accent, like dry-brushing.
  - Crevices are darkened, and a rim glow outlines the figure.
  - Dark colors are brightened automatically, because black is "LED off" on the fan.
- The mini is centered on its footprint and scaled so nothing leaves the fan's circle while it spins.

## Terminal output

Both scripts print timestamped progress.

**`build_manifest.py`** shows:
- what it found and loaded,
- one line per file (status, matched monster with score, where the colors came from, notes),
- a summary at the end.

`-q` shows only the summary.

**`run_batch.py`** shows, for each mini:
- a START line with its monster, colors and output path,
- live steps from Blender: loading, decimation, base detection, poster and thumbnail, frame
  progress every 10% with seconds per frame,
- an OK/FAIL line with the running average, hours left and estimated finish time.

Failures print the error and the last lines of Blender's log. The full log for each mini is in
`holograms/_logs/` (same subfolders as your minis). `-q` gives one line per mini; `-v` also shows
Blender's own output and the exact command.

## Duplicates

Files in *different* folders are never treated as duplicates. Within one folder, files count as
duplicates only when their names differ just by support/hollow words, a scale tag like `32mm`, or the
file type (e.g. `Troll.blend` and `Troll_supported.stl`). The manifest keeps one and marks the
others `skip_duplicate`. `Goblin_A` / `Goblin_B` and `Orc_v1` / `Orc_v2` all render.
`build_manifest.py --no-dedup` turns this off entirely.

## Options (run_batch.py)

Rendering always uses Eevee (GPU via Metal on Apple Silicon) · `--res 768` · `--seconds 12` ·
`--fps 30` · `--samples N` · `--max-faces N` · `--no-polar` · `--polar-only` · `--size 1600x384` · `--thumb-size 256` · `--thumb-angles 0,90,180,270` · `--view-angle 45` · `--fallback-up z|y|guess` · `--thumbs-only` · `--workers N` (keep 1 for Eevee) · `--only text` · `--out folder`

## Known limits

- Pre-supported STLs show their supports. Use the unsupported versions when you have them
  (the manifest prefers them automatically when both are present).
- Multi-part minis (separate head/arms/weapon files) are skipped. Assemble them into one file first.
- Colors are painted by shape, not by real paint zones. Think "stylized painted mini", not a
  hand-painted one.

## Credits

- **Monster names** come through [Open5e](https://open5e.com) from the D&D System Reference Document 5.1 (Wizards of the
  Coast), *Tome of Beasts* 1, 2 and 3, *Creature Codex* and the *Black Flag Reference Document* (Kobold Press), *Monstrous
  Menagerie* (EN Publishing) and *Tal'Dorei Campaign Setting* (Green Ronin Publishing). Another 50 well-known D&D names
  belong to Wizards of the Coast.
- **Miniatures:** built for the models sculpted by Miguel Zavala ([mz4250 on Patreon](https://www.patreon.com/mz4250)). No
  models are included.

Authors, licenses and copyright notices are in [CREDITS.md](CREDITS.md). This project is unofficial and not affiliated with
or endorsed by any of them.

## License

The code is under the [MIT License](LICENSE). It doesn't cover the monster names in `data/monsters.csv` and
`data/extra_monsters.csv`, which stay under the terms in [CREDITS.md](CREDITS.md), or any miniatures you render.
