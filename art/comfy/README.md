# ComfyUI workflows for artgen

The art pipeline can generate concepts on the local ComfyUI service (the
`comfyui` systemd user service, `http://127.0.0.1:8188`) instead of OpenRouter.
The **pipeline is the workflow file**: checkpoint, LoRA and strength, sampler,
steps, ControlNet type and strength all live in the JSON here. artgen only
fills in a few nodes, so you can change the look without touching code.

| File | Use |
|---|---|
| `sprite.json` | Sprites: SDXL base + fp16-fix VAE, LoRA `stlbrk_graffiti_v1-step00001500` 0.8 (the project's own graffiti LoRA, sim-7bu.4; recipe in `art/lora/graffiti-v1/`), ControlNet-Union promax (canny/lineart type, strength 0.8, steps 0–80%) fed by the asset-shape silhouette, 50 steps, cfg 10 (sim-7bu.1 sweep, user pick), dpmpp_2m karras |
| `transparent.json` | Transparent sprites: the `sprite.json` pipeline, then ComfyUI's **built-in** background removal (BiRefNet: `LoadBackgroundRemovalModel` → `RemoveBackground` → `InvertMask` → `JoinImageWithAlpha`) and an RGBA `SaveImage`. No keying, so `artgen process --bg none --trim --size WxH` |
| `tile_bg.json` | Seamless tiling backgrounds and parallax layers: a private SDXL instance (`unCLIPCheckpointLoader`) + the graffiti LoRA (step 1500 @ 0.8), with its model and VAE made circular (`SeamlessTile`, `MakeCircularVAE`; seamless-tiling pack). No ControlNet; `--size WxH` for wide layers |
| `img2img.json` | Close variants and recolours **of an existing image**: `--ref <png>` → `VAEEncode` → the custom sampler (`RandomNoise` = `artgen:seed`, `BasicScheduler` = `artgen:denoise`, `CFGGuider` cfg 10, `dpmpp_2m` karras, 50 steps) → `VAEDecode`. Same checkpoint, VAE and graffiti LoRA as `sprite.json`; no ControlNet (the ref is the shape). The latent is the ref itself, snapped by artgen to the SDXL bucket for its aspect (a 160×60 plate → 1536×640) |
| `ref_style.json` | Keep a picked look: `sprite.json` plus IP-Adapter plus SDXL (`style transfer`, weight 0.6, steps 0–100%) fed by `--ref <png>` through `artgen:ref`, greyscaled first (`art.comfy.ref_prep: grey`). The silhouette still sets the shape |

`.claude/workflow.yaml` → `art.comfy.workflow` says which file the
concept-artist uses.

## The slots

artgen finds nodes by their **title** and changes only these inputs. Every
graph must keep the titled nodes (right-click a node → *Title*):

| Title | Node | artgen sets | |
|---|---|---|---|
| `artgen:prompt` | CLIPTextEncode | `text` ← the prompt file | required |
| `artgen:seed` | KSampler (or `RandomNoise`) | `seed` (one per variation) | required |
| `artgen:negative` | CLIPTextEncode | `text` ← `--negative-file` | |
| `artgen:size` | EmptyLatentImage | `width`/`height` ← `--size`, or the SDXL bucket for `--control-size` | |
| `artgen:control` | LoadImage | `image` ← the uploaded control PNG (`--control-size` silhouette or `--control`) | |
| `artgen:ref` | LoadImage | `image` ← the uploaded `--ref` image (one only) | |
| `artgen:denoise` | BasicScheduler (or a KSampler without `artgen:seed`) | `denoise` ← `--denoise` (default 0.45 when the graph has this slot) | img2img |
| `artgen:sampler` | KSampler, or a split sampler's `BasicScheduler` and `CFGGuider` | `steps` ← `--steps` (1–200), `cfg` ← `--cfg` (above 0, at most 30); unset keeps the graph's value | refine rounds |
| `artgen:output` | SaveImage | the image artgen downloads | |

**One node, several slots.** A title can list slots separated by commas:
the KSampler in `sprite.json` is `artgen:seed,sampler`. `artgen:sampler` is
the only slot that may sit on more than one node, because the split sampler
in `img2img.json` keeps steps (`BasicScheduler`, titled `artgen:denoise,sampler`)
and cfg (`CFGGuider`, titled `artgen:sampler`) apart. `--steps` sets every
sampler node that has a `steps` input and `--cfg` every one with a `cfg`
input; a flag none of them can take is an error. `meta.json` records the
steps and cfg the round ran with, overridden or not.

Slots per graph: `sprite.json` and `transparent.json` have all of the
above except `artgen:ref`. `ref_style.json` adds `artgen:ref` (a LoadImage
for the `--ref` image, required for that graph). `tile_bg.json` has prompt,
negative, seed, size and output: no control, so don't pass
`--control-size`. `img2img.json` has prompt, negative, seed, ref, denoise
and output: it needs `--ref`, takes no `--size` or `--control-size`, and
uses the split sampler so that seed and denoise can each have their own
titled node. All five graphs carry `artgen:sampler`.

`artgen comfy-info --workflow art/comfy/sprite.json` lists the slots a file
has. A missing required slot, or a flag for a slot the graph lacks, fails
with an error that names the slot.

## Editing a workflow

1. In ComfyUI (`http://127.0.0.1:8188`): *Workflow → Open*, or drag
   `sprite.json` onto the canvas. The `artgen:control` LoadImage points at
   ComfyUI's bundled `example.png` so the graph also runs on its own there.
2. Change what you like: LoRA or strength, steps, cfg, ControlNet type or
   strength, extra nodes. Keep the `artgen:*` titles on the slot nodes.
3. *Workflow → Export (API)* and save over the file (or as a new file, then
   point `art.comfy.workflow` at it). The plain *Save* format (with `"nodes"`
   and `"links"`) is rejected: artgen needs the **API** export.
4. Check it with `artgen comfy-info --workflow <file>`, then run a round.

Each round's `meta.json` keeps the full filled-in graph, the seeds and the
workflow path, so any concept can be regenerated.

## Running a round by hand

```bash
ARTGEN="python3 ~/.claude/skills/art-pipeline/scripts/artgen.py"
$ARTGEN gen --backend comfy --workflow art/comfy/sprite.json --issue <id> --n 4 \
  --prompt-file prompt.txt --negative-file negative.txt --control-size 160x60
```

`--control-size` is the asset contract's size (e.g. a 160×60 brick or a
240×40 paddle). It draws a rounded-rect silhouette at that aspect ratio, which
keeps the object to that shape. Comfy rounds cost $0, count toward
`max_rounds` and not toward `budget_usd`.

## Which graph when

- **A sprite with a transparent background:** `transparent.json` with
  `--control-size` from the contract. BiRefNet is good at outlines, but it
  can punch holes where an inner panel matches the background colour. Use
  the style guide's dark-grey background for light objects, and check each
  pick on the sheet.
- **A tiling background or parallax layer:** `tile_bg.json` with `--size`
  (e.g. `1536x640` for a wide layer). Check it tiled 2×2. How it stays safe:
  the seamless-tiling pack's copy modes break on ComfyUI 0.38, so it patches
  conv padding in place. It does so on a **private SDXL instance**: the graph
  loads the checkpoint with `unCLIPCheckpointLoader`, a loader class no other
  graph uses, and decodes with that checkpoint's own VAE. ComfyUI's node cache
  keys on the loader class and its inputs, so the `CheckpointLoaderSimple` and
  `VAELoader` objects the other graphs share are never touched. Verified: a
  fixed-seed `sprite.json` round gives a bit-identical image before and after
  a `tile_bg --keep-loaded` round. Keep the separate loader (and no
  `VAELoader`) when editing this graph. With `--keep-loaded` both SDXL
  instances stay in RAM.
- **Variants that keep an existing look** (a picked concept or a shipped
  plate): `ref_style.json --ref <png>` plus `--control-size`. Peak VRAM with
  IP-Adapter and ControlNet is about 11.5 GB of 12. Keep other GPU work off
  while it runs.
  artgen prepares the reference before upload (`--ref-prep`, default from
  `art.comfy.ref_prep`, else `auto`). `auto` floods a `#00FF00`/`#FF00FF` key
  background to plain light grey (`#d0d0d0`), so the key doesn't bleed into
  every image (sim-2vw). Any other reference is sent unchanged. `grey` does
  the same and then makes the reference greyscale. `none` sends it as-is.
  `round-N/ref.png` is the prepared image. `art.comfy.ref_prep` is for
  ref-style rounds only. An img2img ref is the start image, so artgen
  turns `grey` into `auto` there, warns, and records `requested: grey`
  in `meta.json`'s `ref_prep`.
- **Close variants or a recolour of one image** (a pick, or a shipped
  sprite): `img2img.json --ref <png> --denoise <d>`. How far it moves from
  the ref (sim-7bu.3 sheet, a titanium plate):
  - **0.3–0.4:** the same plate with small detail changes. Composition,
    silhouette and colour all kept.
  - **0.5–0.6:** new seams, panel lines and wear on the same silhouette.
  - **0.7 and up:** the prompt takes over; use `sprite.json` instead.
  - **Aspect:** the bucket snap stretches the ref to the bucket's aspect,
    so it isn't uniform. A 160×60 plate (2.67:1) becomes 1536×640 (2.4:1),
    and the variants come back about 10% narrower. Crop or pad the source
    close to an SDXL aspect first when the exact proportions matter.
  - **Recolours:** a colour prompt barely tints a **neutral** source (grey
    titanium stayed grey at 0.5 and was only faintly violet at a weighted
    0.65). Run `artgen recolor <in> <out> --color #hex` first, then
    `img2img.json` at 0.35–0.5 with the colour in the prompt. The tint holds
    and the plate is re-rendered with its shading and highlights. A source
    that already has a colour may shift with a colour prompt at 0.5–0.65
    (not measured in sim-7bu.3).
- **Refine a pick, variants of a pick, refine shipped art** (sim-7bu.7):
  `img2img.json --ref <image> --refine refine|variants --refine-from <r3/v2 or
  asset path>` with the `--denoise`, `--steps` and `--cfg` the user chose.
  For shipped art, the `<image>` comes from `artgen source --asset <path>`:
  the asset's own full-size concept pick from its latest manifest entry
  (recipe line, `source` field or `pick.json`), else the shipped PNG. A
  recolour-derived asset refines its base's pick and re-applies the recolour
  at produce. (`artgen ref-pick` is for new sprites: it picks a sibling.)
  The round's sheet shows the source next to the results. These rounds don't
  count toward `art.max_rounds`; they have their own `art.max_refine_rounds`
  in `.claude/workflow.yaml`.
- **Anything else:** `sprite.json`.

Installed models, node packs and their hashes and licences:
`~/Projects/ComfyUI/models/MODELS.md` (outside git).

The graphs load SDXL base. sim-7bu.1 A/B'd base against Animagine XL 4.0-Opt and
Proteus v0.4 on the same seeds (contact sheet `/visual/sim-7bu.1/`). Base with the
style guide's sprite block kept the graffiti keylines best. Animagine draws clean
illustrated game bricks but only with booru tags in its own order (no humans, safe,
…, quality tags last), Euler a, 28 steps and cfg 5, and without the graffiti look.
Proteus goes painterly or photoreal. Both stay installed for other uses.

All four graphs load the project's own LoRA `stlbrk_graffiti_v1-step00001500.safetensors`
at 0.8 (model and clip) in place of `sdxl-boldline`. The user picked it from the sim-7bu.4
A/B (`/visual/sim-7bu.4/`, stage 1 = steps 1000/1500/2000 × strength 0.6/0.8/1.0;
stage 2 = ± IP-Adapter ref, ± boldline/lineart-style-xl stacked). The winner was
**step 1500 @ 0.8 with the IP-Adapter reference** (r43–45). Prompts start with the
trigger `stlbrk_graffiti` (style.md). `sdxl-boldline` and `lineart-style-xl` stay
installed but aren't loaded by default. The recipe is in `art/lora/graffiti-v1/`.

`ref_style.json`'s IP-Adapter settings come from the sim-2vw A/B (`/visual/sim-2vw/ab.html`:
7 settings × violet brick, green capsule, red explosive brick, titanium plate, × 2 seeds).
A full-colour reference at 0.8 pulled every sprite toward the pinned reference's navy and teal.
Lower weights (0.6, 0.4), `strong style transfer` and `end_at 0.6` only weakened that a bit.
The installed IPAdapter_plus has no `style transfer precise`. A **greyscale** reference keeps
the graffiti line treatment and lets the subject tags set the colour. The user picked
greyscale at **0.6**: weight 0.6 here, and `art.comfy.ref_prep: grey` in workflow.yaml.
