# ComfyUI backend (`--backend comfy`)

Runs a ComfyUI **API-format** workflow file through the local server
(`--comfy-url`, else `$COMFYUI_URL`, else `http://127.0.0.1:8188`; it's the
`comfyui` systemd user service — if artgen says it's unreachable, check
`systemctl --user status comfyui`). The graph *is* the pipeline: checkpoint,
LoRAs and strengths, sampler, steps, ControlNet type and strength all live in
the file, and artgen changes only the slot nodes below. To change the
pipeline, edit the graph in ComfyUI and re-export it; no artgen change needed.

**Slot convention:** give a node one of these titles (right-click → Title).
A title can list several slots separated by commas (`artgen:seed,sampler` on
one KSampler):

| Title | Node | artgen sets | |
|---|---|---|---|
| `artgen:prompt` | CLIPTextEncode | `inputs.text` ← `--prompt`/`--prompt-file` | required |
| `artgen:seed` | KSampler / RandomNoise | `inputs.seed` or `inputs.noise_seed` ← `--seed` (+i-1 per variation; default random) | required |
| `artgen:negative` | CLIPTextEncode | `inputs.text` ← `--negative`/`--negative-file` | optional |
| `artgen:size` | EmptyLatentImage | `inputs.width`/`height` ← `--size`, or the bucket from `--control-size` | optional |
| `artgen:control` | LoadImage | `inputs.image` ← the uploaded control PNG | optional |
| `artgen:ref` | LoadImage | `inputs.image` ← the uploaded `--ref` image (for a reference/style graph) | optional |
| `artgen:denoise` | BasicScheduler / KSampler | `inputs.denoise` ← `--denoise` (0..1; default 0.45 when the graph has this slot) | optional (img2img) |
| `artgen:sampler` | KSampler, or a split sampler's BasicScheduler + CFGGuider | `inputs.steps` ← `--steps` (1–200), `inputs.cfg` ← `--cfg` (above 0, at most 30); unset keeps the graph's value | optional (refine rounds) |
| `artgen:output` | SaveImage | the image artgen downloads | optional if the graph has exactly one SaveImage |

`artgen:sampler` is the only slot that may span several nodes: `--steps`
goes to every sampler node with a `steps` input and `--cfg` to every one with
a `cfg` input; a flag that none of them can take is an error. `meta.json`
records the `steps` and `cfg` the round ran with, overridden or not, and the
sheet shows them in the round's details.

A graph without `artgen:prompt`/`artgen:seed`, or a flag whose slot the graph
lacks (e.g. `--control-size` with no `artgen:control`), fails up front with
an error that names the slot. A UI-format file (with `"nodes"`) is rejected too.

**img2img** (`art/comfy/img2img.json`, a graph with `artgen:denoise`):
starts from `--ref` instead of noise; required there. artgen snaps the ref
to the SDXL bucket for its aspect (recorded in `meta.json` `ref_prep.resized`
and `size`) because the encoded ref *is* the latent, and records `denoise` in
`meta.json`. The snap is not uniform (160×60 → 1536×640 is about 10%
narrower), so crop or pad the source close to an SDXL aspect when the
proportions matter. `--ref-prep grey` (`art.comfy.ref_prep`) is for
ref-style rounds only. On an img2img graph artgen uses `auto` instead,
warns, and records `requested: "grey"` in `ref_prep`, so the source keeps
its colour. `--denoise` outside 0..1, `--denoise` on a graph without the
slot, or an img2img graph without `--ref` fail before anything is queued.
When to use it:
- **Variants of a pick:** `--denoise` 0.3–0.5 (0.3 keeps the composition,
  silhouette and colour with small detail changes; 0.5–0.6 adds new seams and
  wear on the same silhouette). Above about 0.7 the prompt takes over.
- **Recolours:** on a **neutral** source (grey metal) a colour prompt
  hardly tints it, even at 0.65. Run `artgen recolor IN OUT --color #hex`
  first, then img2img that at 0.35–0.5 with the colour in the prompt, which
  keeps the tint and re-renders the shading. A source that already has a
  colour may shift with a colour prompt at 0.5–0.65 (not measured yet).

**Refine rounds** (`--refine refine|variants`, img2img graph only, comfy
only): mark the round as a refine or variants round of an existing image.
`--refine-from` says what that image is (`r3/v2`, or an asset path; default
the `--ref` path). `meta.json` gets `refine: {mode, from}`, the sheet shows
the source (`round-N/ref.png`, dashed frame) first in the grid with a
`variants of r3/v2 · denoise 0.3, steps 60, cfg 9` line, and `cost` counts the
round under `refine_rounds`.

**Prompt lint (comfy only):** before generating, artgen drops whole-line
`# ...` comments from the prompt (so a `# ref:` header never reaches CLIP) and
lints what's left. It flags sentences (`. ` between words, or a clause of
more than ~12 words with no comma), negation words (`no`, `not`, `without`,
`never`), hex colours (`#RRGGBB`), and an estimated length over 150 tokens
(2 CLIP chunks). Findings go to stderr as `artgen: lint: <rule>: …` and into
`meta.json` `lint: [...]` (`[]` when clean), and the sheet shows them;
generation still runs. `--strict` exits 3 before generating if there are any.
OpenRouter prompts aren't linted. **Feedback translation:** with `--feedback`,
`--feedback-pos`/`--feedback-neg` record the tags the feedback became
(`meta.json` `feedback_map`); the sheet caption then reads
`feedback: "<words>" → +<tags> / −<negative tags>`.

**Exporting a workflow:** build and test it in the ComfyUI UI → title the slot
nodes → *Workflow → Export (API)* → save the `.json` (e.g. under
`art/comfy/`). `artgen comfy-info --workflow <file>` confirms the slots it sees.

**Shape control:** `--control-size WxH` (the asset size, e.g. `160x60`) draws
a white rounded rect at that aspect, centred on black, at the generation size
(`--size`, else the SDXL ~1 MP bucket closest to that aspect, which also sets
`artgen:size` if present). `--control PNG` uses your own image instead and
overrides `--control-size`. Either way the image is saved as
`round-N/control.png` and uploaded to ComfyUI. ControlNet-Union graphs need
`SetUnionControlNetType` between `ControlNetLoader` and `ControlNetApplyAdvanced`.

**Reference image:** `--ref PNG` with comfy needs a graph with an
`artgen:ref` LoadImage (otherwise the error names the slot) and takes exactly
one image. It is saved as `round-N/ref.png`, uploaded like the control image,
and recorded in `meta.json` (`ref`, plus the source path in `refs`, and
`ref_note` from `--ref-note`: why that image was chosen).

**Reference prep (sim-2vw):** before upload, `--ref-prep` prepares the ref
(pass `art.comfy.ref_prep`; default `auto`):
- `auto`: a reference whose background is a key colour (`--ref-key HEX`,
  repeatable, default `#00ff00` and `#ff00ff`) gets that background flooded to
  plain light grey (`--ref-bg`, default `#d0d0d0`), the ground the isolation
  tags ask for. Otherwise the IP-Adapter carries the key into every image.
  "Key background" = its hue family (±30°, not near-grey or near-black) covers
  half the border ring or 3 of the 4 corners; generated keys come back muted,
  so it matches on hue, not RGB distance. Only the key region connected to the
  edge is filled. Any other reference is untouched.
- `grey`: the same, then greyscale, so the ref gives line treatment and the
  subject tags decide colour.
- `none`: sent as-is.
`round-N/ref.png` is the prepared image (what ComfyUI got), and `meta.json`
records `ref_prep` (`mode`, the `key` found or null, `greyscale`, `bg`).

**Ref default (sprites, sim-7bu.2):** with `art.comfy.ref_default: true`
(default), a `sprite` round on the comfy backend runs `art.comfy.workflows.ref`
(`ref_style.json`, IP-Adapter) with a reference from `artgen ref-pick`, which
held the look best in the sim-4ws.5 comparison. `ref-pick` reads
`art/manifest.toml`:
- **Family:** shipped files in the same folder as the target asset, ranked by
  shared name tokens (`mystic_intact` → `*_intact`). A subfolder
  (`sprites/bricks/`) is a family even without a shared token; the flat
  top-level sprite folder needs one (`paddle_cap` → `paddle_*`, `laser` →
  nothing).
- **Ties:** files with a full-size pick win, then the newest manifest entry.
  The latest entry that lists a file is its current source.
- **The pick** is read from the entry's `source`: `name=rN/vK` for the file's
  stem or a token of it, or a single bare `rN/vK`. A pick marked `cells`
  (cropped from a sheet) isn't full-size. The pick's file must exist under
  `<concepts>/<issue>/round-N/vK.png`; otherwise the shipped PNG is used.
- **Overrides:** the brief's `ref: <path>` wins; `ref: none` (or
  `ref_default: false`) means the plain sprite graph without a ref.
- **Pinned reference:** `art.comfy.ref_image` (passed as `--default-ref`)
  comes after the brief's `ref:` and before the family pick. sim-7bu.4 pins
  the sim-73n.3 r4/v1 frame-panel pick: with the graffiti LoRA it gave the
  user's preferred look (navy steel, copper trim). It also adds soft gradient
  backgrounds, so watch the cut-out on `transparent` work.

The concept-artist passes the reason as `--ref-note` and writes it as a
`# ref:` header in the round's copy of `prompt.txt`, never in the file sent
to CLIP. Backgrounds, tiles and `transparent` rounds get no ref default.

**Running:** all variations are queued, then each is polled (`--timeout`,
default 600 s per variation). One failed variation is recorded as
`{v, error}` and the round continues; exit 2 only if all of them fail.

**Memory:** when a comfy round ends, whether it succeeded or failed, artgen
asks ComfyUI to unload its models and free memory (`POST /free`). Otherwise
SDXL stays resident in RAM (about 9 GB idle) next to trunk builds and the
agent team. `--keep-loaded` skips the unload for quick back-to-back rounds,
so the next round skips reloading (a few seconds). Run the last round without
it, or the memory stays held. A failed unload only warns. The `comfyui`
service also runs with `--disable-pinned-memory` and
`MALLOC_MMAP_THRESHOLD_=131072`, so the freed memory goes back to the OS:
about 1.1 GB at idle and about 2.5 GB after an unloaded round (it was about
5 GB, and 9.4 GB before). `--model` is optional and only a label
(default `comfy:<workflow stem>`).

**Provenance in `meta.json`:** `backend: comfy`, `workflow` (path), `graph`
(the full filled-in graph of v1, so you can reproduce it), `negative`,
`seeds[]`, `size`, `control`, `cost_usd: 0`, plus the usual fields. The
contact sheet shows the model label, seeds and control image.
