# Refinement loop (refine a pick, variants, refine shipped art)

Take an existing image and refine it or make close variants, spending more
steps and CFG on fewer images. Comfy only (rounds cost $0), even when the
issue's normal backend is OpenRouter. The art-director handles the request,
the concept-artist runs it on `art.comfy.workflows.img2img`
(`art/comfy/img2img.json`). Inpainting, masks, upscalers and OpenRouter refine
rounds are out of scope.

**Three ways in:**

1. **Refine a pick** (issue at `stage:pick`): "refine v3: thicker outlines,
   less orange". img2img from that image plus the user's notes, so the
   composition stays. `mode=refine`.
2. **Variants of a pick** (at `stage:pick`): "4 more like v3". img2img at low
   denoise with new seeds and no new notes, for brick families, recolours and
   alternate frames. `mode=variants`.
3. **Refine shipped art:** "refine assets/…/titanium.png" (or any manifest
   entry). The art-director opens a **new art issue** at `stage:brief`:
   - brief = the original asset's brief and contract from `art/manifest.toml`
     (same size, same files; link the original art issue);
   - source image = `artgen source --asset <path> --repo <main>` (not
     `ref-pick`, which returns a same-family *other* asset). It reads the
     **last** manifest entry listing the file (later entries reskin earlier
     ones; older ones show up as `superseded`) and returns the asset's own
     full-size concept pick: its `processing` recipe line (`process
     round-N/vK.png -> <file>`), else its `source` field (`name=rN/vK` or one
     bare `rN/vK`; a `cells` crop doesn't count), else the issue's `pick.json`
     for a one-file entry. No pick on disk → the shipped PNG (img2img snaps it
     to the SDXL bucket). Write it into the brief as `refine-source: <path>`.
   - **Recolour-derived assets** (`recolor <base> -> <file> --color #hex`):
     the source is the **base's** pick, and the JSON's `recolor` list holds
     the steps. The round refines the base; the brief says
     `refine-recolor: <from> -> <to> <#hex> <strength>` per step, and the
     asset-producer re-applies them in order (`artgen recolor`) after
     processing the new base. When the base's pick is missing, the shipped
     recoloured PNG is the source and there's nothing to re-apply.
   It needs the user's normal brief approval. Then the art-director posts the
   `[refine] source=<path> mode=refine …` comment and the issue runs concept →
   pick → produce → PR as usual; the asset PR replaces the shipped files and
   `artgen verify` must pass on them.

**Settings are asked each time.** For every refine or variants request the
art-director asks for denoise, steps, CFG and the image count, suggesting:

| Knob | What it does (one line to the user) | Suggest |
|---|---|---|
| denoise | how far from the source to move: 0 keeps it, 1 ignores it | refine 0.4–0.6 · variants 0.25–0.35 |
| steps | how long the sampler works on each image; more = finer detail, slower | 50 (the graph default, sim-7bu.1); 60–80 for a final polish |
| cfg | how strictly it follows the prompt; higher = punchier, can overcook | 10 (graph default); 7–9 if colours burn |
| n | images in the round | 4 |

It records the answer as a `[refine]` comment (tag list in SKILL.md → *Comment tags*), with the
user's notes verbatim, and hands the issue to `stage:concept` with `rework`.

**The concept-artist** on a `[refine]` comment:
- `--workflow art/comfy/img2img.json --ref <round-N/vK.png, or the source path>
  --refine <mode> --refine-from <rN/vK or the path> --denoise D --steps S --cfg C --n K`;
- prompt = the SDXL tag preamble + the subject tags + the notes turned into
  tags (the feedback-to-tags rules in `prompt-building.md` → *SDXL variant*; unwanted things go to the
  negative); a variants round adds no new tags;
- the `[round]` comment adds `refine=<mode> from=<rN/vK>`;
- limits: `artgen cost` → `refine_rounds` ≥ `art.max_refine_rounds` (default
  10) → escalate as usual. These rounds don't count toward `max_rounds`, and
  `budget_usd` is untouched.
