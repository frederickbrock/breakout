---
name: art-pipeline
description: >
  The 2D art team's protocol: art stages on the beads queue (stage:brief →
  stage:concept → stage:pick → stage:produce → stage:pr), the `artgen` tool
  (OpenRouter or local ComfyUI image generation, contact sheets, background removal, resizing,
  recolours, sprite sheets, verification), prompt-building rules, the style
  guide, and the handoff to the coder. Loaded by the art-director,
  concept-artist and asset-producer agents; load it before touching an issue
  labelled `art`.
---

# Art pipeline

Built on top of `beads-queue` (load that too: shared DB, claim, hand-off,
bounce and escalate mechanics are identical). Art issues carry the label `art`
plus exactly one `stage:*` label.

## Stages

| Label | Owner | Meaning |
|---|---|---|
| `stage:brief` | art-director | brief being written; waiting for user approval |
| `stage:concept` | concept-artist | generate the next concept round (`rework` = user gave feedback) |
| `stage:pick` | art-director | round ready; user picks / refines / drops |
| `stage:produce` | asset-producer | pick recorded; make game-ready files, open asset PR |
| `stage:pr` | pr-manager | asset-only PR; merged per `gates.merge`, then closed |

Asset PRs skip `stage:review`/`stage:test`: the user already approved the
image, and `artgen verify` output in the PR body is the test evidence. The
pr-manager treats an `art` issue's `[asset]` comment as its review+test pass
(no `[review]`/`[test]` comments are expected) but still requires green CI
and a clean merge.

The coder issue the asset-producer files is a normal `stage:spec` issue for
the pm, blocked (`br dep add`) by the art issue until the asset PR merges.

## Comment tags (in addition to beads-queue's)

```
[brief] approved — <one-line summary>
[round] r<N> n=<k> model=<m> cost=$<x> total=$<y> dir=<path>
        (comfy rework: + a line  feedback: "<words>" → +<tags> / −<negative tags>)
[feedback] r<N> — <user's words, verbatim>
[pick] r<N>/v<k> — <user notes>
[refine] r<N>/v<k> mode=refine|variants denoise=<d> steps=<s> cfg=<c> n=<k> — <user's notes verbatim>
        (refine shipped art: source=<image path> in place of r<N>/v<k>; see *Refinement loop*)
[asset] pr=<url> files=<comma list> verify=pass
[handoff] coder-issue=<id>
```

`[refine]` is the art-director's order for one refine or variants round. The
concept-artist acts on the newest `[refine]` that no `[round]` answers yet;
the asset-producer ignores it (it only reads `[pick]`).

## Config (`.claude/workflow.yaml`, `art:` block; written by workflow-onboard)

```yaml
art:
  backend: openrouter                    # openrouter | comfy: concept rounds (this repo: comfy)
  backend_by_workflow: {}                # per kind of round: sprite, transparent, ref, tile (this repo: tile: openrouter)
  model: google/gemini-2.5-flash-image   # openrouter model for concept rounds
  alt_models: []                         # the director may ask for a round on one of these
  variations: 4                          # images per round
  max_rounds: 5                          # rounds per issue before escalating
  max_refine_rounds: 10                  # refine/variants rounds per issue (comfy img2img), counted apart
  budget_usd: 2.00                       # per issue, summed over rounds (artgen cost)
  concepts_dir: art/concepts             # relative to the main checkout; gitignored
  assets_dir: assets
  style_guide: art/style.md
  manifest: art/manifest.toml
```

Missing block → use these defaults and tell the user once.

Limits by backend: OpenRouter rounds count toward both `max_rounds` and
`budget_usd`. ComfyUI rounds (`--backend comfy`) record `cost_usd: 0`, so they
count toward `max_rounds` but never use up `budget_usd`. Refine and variants
rounds (`--refine`, see *Refinement loop*) count toward `max_refine_rounds`
instead of `max_rounds`; `artgen cost` reports the two counts as `rounds` and
`refine_rounds`.

## artgen

`python3 .claude/skills/art-pipeline/scripts/artgen.py <cmd>` (alias it as
`$ARTGEN`; `uv run artgen.py` pulls Pillow from the PEP 723 header). Needs Pillow;
`OPENROUTER_API_KEY` for `gen` with the default OpenRouter backend only. Concepts dir:
`$ART_CONCEPTS_DIR` (the launcher points it at the **main checkout** so the
user always looks in one place), else `--concepts-dir`, else `./art/concepts`.

| Command | Use |
|---|---|
| `models` | image-capable OpenRouter models + prices |
| `gen --issue ID --model M --prompt-file F [--n N] [--ref IMG]... [--feedback TEXT]` | one round → `round-N/v1..vN.png`, `meta.json`, rebuilt sheet; prints JSON with `cost_usd`, `total_cost_usd`, failures |
| `gen --backend comfy --workflow G.json --issue ID --prompt-file F [--negative-file F] [--seed S] [--size WxH] [--control-size WxH \| --control PNG] [--ref PNG [--ref-note TEXT] [--ref-prep auto\|grey\|none]] [--denoise D] [--steps N] [--cfg C] [--refine refine\|variants [--refine-from LABEL]] [--feedback TEXT [--feedback-pos TAGS] [--feedback-neg TAGS]] [--strict] [--keep-loaded] [--n N]` | same round layout from a local ComfyUI workflow file, $0; lints the prompt (see below) |
| `ref-pick --asset PATH [--brief-ref PATH\|none] [--default-ref PATH] [--repo DIR] [--manifest F]` | the `--ref` for a ref-style sprite round: brief `ref:` → pinned `--default-ref` (`art.comfy.ref_image`) → same-family shipped asset's full-size concept pick → that shipped PNG → none; prints JSON `{ref, reason, shipped, issue}` (see *Ref default*) |
| `source --asset PATH [--repo DIR] [--manifest F]` | the image a **refine of that shipped asset** starts from: its own full-size concept pick (recipe line → `source` field → one-file `pick.json`; recolours followed to the base) else the shipped PNG; prints JSON `{source, kind: pick\|shipped, pick, issue, recolor[], base, superseded, reason}` (see *Refinement loop*) |
| `comfy-info [--workflow G.json]` | checkpoints / LoRAs / ControlNets the ComfyUI server has; with `--workflow`, the `artgen:*` slots in that graph |
| `sheet --issue ID` | rebuild `<ID>/index.html` |
| `pick --issue ID rN/vK [--note]` | record the pick (highlighted on the sheet) |
| `cost --issue ID` | `rounds` (count toward `max_rounds`), `refine_rounds` (toward `max_refine_rounds`), total spend |
| `process IN OUT [--bg flood\|key\|none] [--key-color #ff00ff] [--tolerance 40] [--trim] [--size WxH] [--fit contain\|cover\|stretch] [--pixel] [--slice L,T,R,B]` | background removal → trim → exact size; with `--slice` (a 9-slice frame): no `--trim` allowed, insets that don't fit are rejected, an odd width/height is padded to even by repeating the centre's middle column/row (edges and insets stay exact) |
| `recolor IN OUT --color #hex [--strength 0-1]` | colour variants from one base sprite |
| `pack OUT FRAME... [--cols N] [--padding P]` | grid sheet + `OUT.json` with the matching `TextureAtlasLayout::from_grid` call |
| `verify FILE [--size WxH] [--alpha] [--max-kb K] [--slice L,T,R,B [--tile-sides]]` | exit 1 + problems list if it fails the contract; `--slice` adds the 9-slice checks, each problem prefixed with its name (see *9-slice frames*) |
| `slice-preview IMG --slice L,T,R,B [--tile-sides] [--out PNG]` | one contact sheet of the frame as the game's slicer draws it: 240×56 (button), 300×500 (panel), 600×120 (card) logical px × UiScale 1.0 / 1.25 / 1.5, `max_corner_scale` 0.5; default `<concepts>/_slice/<stem>.png` (on game-asset-web under `/visual/_slice/`) |

### 9-slice frames (UI panels, buttons, plates)

A 9-slice image is cut into 3×3 parts by four insets (`L,T,R,B`, image px):
the corners stay fixed, the sides stretch along one axis, the centre both ways,
so one small frame skins a node of any size. The contract (engine side: Bevy's
`TextureSlicer` with `max_corner_scale = 0.5`):

| Item | Rule |
|---|---|
| Authoring scale | **2×**: insets in 2× px; corners show at 1× logical size |
| Size limit | `image size × 0.5 ≤` the smallest node it skins (a 56-px button → frame ≤ 112 px tall) |
| Insets | all four sides, multiples of 2 (button ~16, panel ~32); line art and ornaments only inside them |
| Min node size | `(L + R, T + B) × 0.5` logical px |
| Centre | flat colour or transparent; no gradient or texture across a stretch axis (`Stretch`) |
| Sides | `Stretch` for plain lines; `Tile` only for a seamless repeating pattern (verify/preview `--tile-sides`) |
| Size | exact pixels, never trimmed; frames touch the image edges; transparent outside the frame |
| Look check | `slice-preview` at the three sizes × UiScale 1.0 / 1.25 / 1.5 |
| Insets live in | the game's skin data, and in the asset's manifest entry as `slice = [l, t, r, b]` |

`verify --slice` checks, by name:
- **insets**: the image is larger than `L + R` by `T + B` (otherwise the only problem reported);
- **even**: width, height and every inset are even (2× authoring);
- **centre**: the centre is uniform, i.e. the std dev of its premultiplied RGBA ≤ 4.0 (0–255; noise passes, a gradient doesn't; transparent pixels count as equal);
- **sides**: each side strip is uniform along its stretch axis (every row of the top/bottom strips, every column of the left/right ones, same 4.0 limit); skipped with `--tile-sides`;
- **corners**: every corner region holds at least one opaque (alpha ≥ 250) pixel.

Producing a frame: `process --bg none --slice L,T,R,B` (plus `--size` to the 2× target),
then `verify --slice`, then `slice-preview` for the pick step; record `slice` in the manifest.

### ComfyUI backend (`--backend comfy`)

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

Tests: `cd scripts && uv run --with pillow python -m unittest` (or plain
`python3 -m unittest` where Pillow is installed). They use a fake ComfyUI and
OpenRouter, so they pass with the service stopped.

Contact sheet link for the user: if `curl -sf http://localhost:9090/` succeeds, give
**`http://localhost:9090/visual/<ID>/`**, which the user prefers. Otherwise fall back to the local
file `<main>/art/concepts/<ID>/index.html` (open with `xdg-open`). The sheet auto-refreshes every
30 s.

The server is **game-asset-web**: `scripts/asset_web.py`, run by `agent-team up art` in the
`game-asset-web` tmux window and stopped by `agent-team down art` (or `down game-asset-web`). It
binds 127.0.0.1:9090 and serves:
- `/visual/` = `<main>/art/concepts`
- `/audio/` = `<main>/audio/concepts`, for the sound pipeline; audio files get audio/* types

`/` is an index of both, issues newest first. Old `/<ID>/` links redirect to `/visual/<ID>/`. Keep
the `/visual/<ID>/` and `/audio/<ID>/` layout stable: the planned asset app keeps it. Tests:
`python3 -m unittest test_asset_web` in `scripts/`.

## Refinement loop (refine a pick, variants, refine shipped art)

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

It records the answer as a `[refine]` comment (tag list above), with the
user's notes verbatim, and hands the issue to `stage:concept` with `rework`.

**The concept-artist** on a `[refine]` comment:
- `--workflow art/comfy/img2img.json --ref <round-N/vK.png, or the source path>
  --refine <mode> --refine-from <rN/vK or the path> --denoise D --steps S --cfg C --n K`;
- prompt = the SDXL tag preamble + the subject tags + the notes turned into
  tags (the feedback-to-tags rules below; unwanted things go to the
  negative); a variants round adds no new tags;
- the `[round]` comment adds `refine=<mode> from=<rN/vK>`;
- limits: `artgen cost` → `refine_rounds` ≥ `art.max_refine_rounds` (default
  10) → escalate as usual. These rounds don't count toward `max_rounds`, and
  `budget_usd` is untouched.

## Brief format (issue fields)

`description`:
```
## Subject            what it is, in one sentence
## Use in game        which entity/screen, gameplay readability needs
## Variants           count and how they differ (e.g. 5 brick colours via recolor)
## Frames             animation frames, if any
## References         words / links / existing assets to match
```
`acceptance_criteria` — the asset contract the producer verifies, e.g.:
```
- [ ] assets/sprites/paddle.png, RGBA, exactly 128x24, transparent background
- [ ] readable against the game background at 1x
- [ ] matches art/style.md palette
```

## Prompt building (concept-artist)

Compose each round's prompt file from, in order (Gemini / openrouter; for
comfy use the *SDXL variant* below):
1. The style guide's prompt preamble (`art/style.md` → "Prompt preamble").
2. The subject + use + variant notes from the brief.
3. Production constraints that make processing reliable: *single isolated
   object, centred, whole object in frame, orthographic front/top view as the
   brief needs, plain flat solid background (#FF00FF magenta unless the
   object is pink/purple — then flat #00FF00), no text, no border, no shadow
   on the background, no scenery*.
4. For rework rounds: the user's feedback verbatim, and pass the referenced
   picks as `--ref` images ("keep the shape of the reference, change …").
Keep the prompt file in the round dir (`round-N/prompt.txt`) — `gen` records it
in `meta.json` anyway, but the file is easier to diff between rounds.

### SDXL variant (comfy backend)

SDXL's CLIP encoder reads comma tags: it weights the start of each 75-token
chunk most, gets nothing from prose or hex codes, and turns "no X" into X.
So for every comfy round (sprite, transparent, tile **and ref**):
1. **Positive, all tags, in this order:** the subject as comma tags (with the
   style guide's trigger token first if it has one), then the style guide's
   SDXL sprite or background block, then the isolation tags (*single isolated
   object, centered, whole object in frame, plain flat light grey
   background*, or dark grey for a light object). Join each block's lines into
   one comma-separated line.
2. **Anything unwanted goes in the negative file**, never as "no X" in the
   positive. No hex codes anywhere; the size comes from the latent
   (`--control-size`), not the prompt.
   - **Small or emissive detail** the style block tends to drown (glowing runes,
     lights, symbols): put it as tags right after the subject's material and
     weight it, naming the object and its light separately, e.g.
     `(glowing magenta rune sigils:1.5), (runes emitting magenta light:1.3),
     (magenta glow halo around the runes:1.2), neon, luminous, bloom`. If the
     detail is **glyph-like** (runes, sigils, symbols), remove text-like words
     (`lettering, text, letters, numbers`) from that round's negative, since
     they suppress glyphs. Keep the LoRA at its configured strength: a stronger
     LoRA flattens fine detail. Measured in sim-7bu.8: glyphs on 7 of 8, but
     **only 3 of 8 glowed** (the glow tends to land on the edges). So when
     the detail must glow, generate more and pick, or add the glow afterwards
     (img2img over a pick, or in the game), and say so in the round notes.
3. **Rework feedback is translated, not appended.** Keep the user's words
   verbatim in `[feedback]` and `--feedback`, and split them:
   - wanted things become **positive tags**, placed right after the subject
     tags ("thicker outlines" → `thick bold outlines`);
   - anything phrased *no X*, *without X*, *less X* or *fewer X* becomes
     **negative tags** (`X`), and nothing of it stays in the positive.

   Write the results to `prompt.txt` / `negative.txt` and pass
   `--feedback-pos "<tags>" --feedback-neg "<tags>"` so the sheet shows the
   mapping. Show it, don't ask: the `[round]` comment carries the same
   `feedback: "<words>" → +<tags> / −<negative tags>` line, and a wrong
   translation gets corrected in the next feedback.
4. **Lint-clean.** `gen` prints `artgen: lint:` warnings; fix the prompt
   before the next round.

The Gemini (openrouter) path above is unchanged.

## Style guide (`art/style.md`, owned by art-director, committed)

Sections: *Look* (2-3 sentences), *Palette* (hex list), *Resolution & scale*
(pixel art vs smooth, base tile size), *Prompt preamble* (verbatim text
prepended to every prompt), *Do / Don't*. Created on the first brief of a
project by interviewing the user; changed only with the user.

## Manifest (`art/manifest.toml`, committed with each asset PR)

```toml
[[asset]]
id = "paddle"
issue = "sim-abc"
files = ["assets/sprites/paddle.png"]
source = "r2/v3"
model = "google/gemini-2.5-flash-image"   # or comfy:<workflow stem>; also record the workflow file + seed
prompt_file = "art/prompts/sim-abc-r2.txt"   # copied from the concept round
processing = ["process --bg key --trim --size 128x24"]
# slice = [16, 16, 16, 16]   # optional, 9-slice frames only: insets l, t, r, b in image px
```

`slice` (optional) marks a 9-slice frame and holds its insets, the same values the
game's skin uses; `verify --slice` must pass with them.

The prompt file of the picked round is copied into `art/prompts/` so the
asset can be regenerated without the (gitignored) concepts dir.
