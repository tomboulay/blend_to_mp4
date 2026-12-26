#!/usr/bin/env python3
"""
Step 3: build holograms/review.html, a contact sheet of every rendered mini.
Hover a card to play its loop; type in the box to filter; click "needs review" to see weak matches.
run_batch.py calls this automatically; run it by hand with:
  python3 build_review.py manifest.csv holograms
"""
import csv, html, json, os, sys
from pathlib import Path


def main():
    manifest, out_root = sys.argv[1], Path(sys.argv[2]).resolve()
    rows = list(csv.DictReader(open(manifest, newline="", encoding="utf-8")))
    cards = []
    for r in rows:
        if r["status"] not in ("done", "preview", "failed"):
            continue
        outp = r.get("output") or ""
        stem = os.path.splitext(outp)[0]
        cards.append({
            "file": r["file"], "monster": r["monster"] or "?", "type": r["type"], "status": r["status"],
            "review": r.get("needs_review") == "y",
            "png": (r.get("thumbnail") or (stem + ".png")) if outp else "",
            "mp4": stem + ".mp4" if r["status"] == "done" else "",
            "colors": [r["primary"], r["secondary"], r["accent"], r["rim"]],
            "info": r.get("render_info", ""), "notes": r.get("notes", ""),
            "from": r.get("palette_from", "")})
    page = TEMPLATE.replace("__DATA__", json.dumps(cards).replace("</", "<\\/"))
    page = page.replace("__TITLE__", html.escape(f"Mini holograms ({len(cards)})"))
    (out_root / "review.html").write_text(page, encoding="utf-8")
    print(f"Review page: {out_root / 'review.html'}")


TEMPLATE = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>__TITLE__</title>
<style>
 body{background:#111;color:#ddd;font:14px -apple-system,system-ui,sans-serif;margin:0;padding:16px}
 header{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
 input{background:#222;color:#eee;border:1px solid #444;border-radius:6px;padding:7px 10px;width:260px}
 button{background:#222;color:#ddd;border:1px solid #444;border-radius:6px;padding:7px 10px;cursor:pointer}
 button.on{background:#2d4a7a;border-color:#5a8ad0}
 .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}
 .card{background:#1b1b1b;border:1px solid #2a2a2a;border-radius:10px;overflow:hidden}
 .card.fail{border-color:#a33}.card.rev{border-color:#b8860b}
 .media{aspect-ratio:1;background:#000;position:relative}
 .media img,.media video{width:100%;height:100%;object-fit:contain;position:absolute;inset:0}
 .meta{padding:8px 10px}.m{font-weight:600;color:#fff}.f{color:#888;font-size:12px;word-break:break-all}
 .sw{display:flex;gap:4px;margin:6px 0}.sw span{width:18px;height:18px;border-radius:4px;border:1px solid #0006}
 .i{color:#999;font-size:12px}
</style></head><body>
<header><b>__TITLE__</b><input id="q" placeholder="filter by name, monster, type..."/>
<button id="rev">needs review only</button><button id="fail">failed only</button><span id="n"></span></header>
<div class="grid" id="g"></div>
<script>
const D=__DATA__;let onlyRev=false,onlyFail=false;
const g=document.getElementById('g'),q=document.getElementById('q'),n=document.getElementById('n');
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function draw(){const t=q.value.toLowerCase();g.innerHTML='';let k=0;
 for(const c of D){if(onlyRev&&!c.review)continue;if(onlyFail&&c.status!=='failed')continue;
  if(t&&!(c.file+' '+c.monster+' '+c.type).toLowerCase().includes(t))continue;k++;
  const d=document.createElement('div');d.className='card'+(c.status==='failed'?' fail':c.review?' rev':'');
  d.innerHTML=`<div class="media">${c.png?`<img loading="lazy" src="${encodeURI(c.png)}">`:''}</div>
  <div class="meta"><div class="m">${esc(c.monster)} <span class="i">${esc(c.type)}</span></div>
  <div class="f">${esc(c.file)}</div><div class="sw">${c.colors.map(x=>`<span style="background:${esc(x)}" title="${esc(x)}"></span>`).join('')}</div>
  <div class="i">${esc(c.status)} · ${esc(c.from)}${c.info?' · '+esc(c.info):''}</div>${c.notes?`<div class="i">${esc(c.notes)}</div>`:''}</div>`;
  if(c.mp4){const m=d.querySelector('.media');let v;
   d.onmouseenter=()=>{v=document.createElement('video');v.src=encodeURI(c.mp4);v.muted=true;v.loop=true;v.playsInline=true;m.appendChild(v);v.play()};
   d.onmouseleave=()=>{if(v){v.remove();v=null}}}
  g.appendChild(d)}
 n.textContent=k+' shown'}
q.oninput=draw;
document.getElementById('rev').onclick=e=>{onlyRev=!onlyRev;e.target.classList.toggle('on',onlyRev);draw()};
document.getElementById('fail').onclick=e=>{onlyFail=!onlyFail;e.target.classList.toggle('on',onlyFail);draw()};
draw();
</script></body></html>
"""

if __name__ == "__main__":
    main()
