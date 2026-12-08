# artgen command reference

`python3 .claude/skills/art-pipeline/scripts/artgen.py <cmd>` (alias it as
`$ARTGEN`; `uv run artgen.py` pulls Pillow from the PEP 723 header). Needs Pillow;
`OPENROUTER_API_KEY` for `gen` with the default OpenRouter backend only. Concepts dir:
`$ART_CONCEPTS_DIR` (the launcher points it at the **main checkout** so the
user always looks in one place), else `--concepts-dir`, else `./art/concepts`.

| Command | Use |
|---|---|
| `models` | image-capable OpenRouter models + prices |
| `gen --issue ID --model M --prompt-file F [--n N] [--ref IMG]... [--feedback TEXT]` | one round → `round-N/v1..vN.png`, `meta.json`, rebuilt sheet; prints JSON with `cost_usd`, `total_cost_usd`, failures |
| `gen --backend comfy --workflow G.json --issue ID --prompt-file F [--negative-file F] [--seed S] [--size WxH] [--control-size WxH \| --control PNG] [--ref PNG [--ref-note TEXT] [--ref-prep auto\|grey\|none]] [--denoise D] [--steps N] [--cfg C] [--refine refine\|variants [--refine-from LABEL]] [--feedback TEXT [--feedback-pos TAGS] [--feedback-neg TAGS]] [--strict] [--keep-loaded] [--n N]` | same round layout from a local ComfyUI workflow file, $0; lints the prompt (`comfy.md` → *Prompt lint*) |
| `ref-pick --asset PATH [--brief-ref PATH\|none] [--default-ref PATH] [--repo DIR] [--manifest F]` | the `--ref` for a ref-style sprite round: brief `ref:` → pinned `--default-ref` (`art.comfy.ref_image`) → same-family shipped asset's full-size concept pick → that shipped PNG → none; prints JSON `{ref, reason, shipped, issue}` (`comfy.md` → *Ref default*) |
| `source --asset PATH [--repo DIR] [--manifest F]` | the image a **refine of that shipped asset** starts from: its own full-size concept pick (recipe line → `source` field → one-file `pick.json`; recolours followed to the base) else the shipped PNG; prints JSON `{source, kind: pick\|shipped, pick, issue, recolor[], base, superseded, reason}` (`refinement.md`) |
| `comfy-info [--workflow G.json]` | checkpoints / LoRAs / ControlNets the ComfyUI server has; with `--workflow`, the `artgen:*` slots in that graph |
| `sheet --issue ID` | rebuild `<ID>/index.html` |
| `pick --issue ID rN/vK [--note]` | record the pick (highlighted on the sheet) |
| `cost --issue ID` | `rounds` (count toward `max_rounds`), `refine_rounds` (toward `max_refine_rounds`), total spend |
| `process IN OUT [--bg flood\|key\|none] [--key-color #ff00ff] [--tolerance 40] [--trim] [--size WxH] [--fit contain\|cover\|stretch] [--pixel] [--slice L,T,R,B]` | background removal → trim → exact size; with `--slice` (a 9-slice frame): no `--trim` allowed, insets that don't fit are rejected, an odd width/height is padded to even by repeating the centre's middle column/row (edges and insets stay exact) |
| `recolor IN OUT --color #hex [--strength 0-1]` | colour variants from one base sprite |
| `pack OUT FRAME... [--cols N] [--padding P]` | grid sheet + `OUT.json` with the matching `TextureAtlasLayout::from_grid` call |
| `verify FILE [--size WxH] [--alpha] [--max-kb K] [--slice L,T,R,B [--tile-sides]]` | exit 1 + problems list if it fails the contract; `--slice` adds the 9-slice checks, each problem prefixed with its name (`nine-slice.md`) |
| `slice-preview IMG --slice L,T,R,B [--tile-sides] [--out PNG]` | one contact sheet of the frame as the game's slicer draws it: 240×56 (button), 300×500 (panel), 600×120 (card) logical px × UiScale 1.0 / 1.25 / 1.5, `max_corner_scale` 0.5; default `<concepts>/_slice/<stem>.png` (on game-asset-web under `/visual/_slice/`) |

## Tests

Tests: `cd scripts && uv run --with pillow python -m unittest` (or plain
`python3 -m unittest` where Pillow is installed). They use a fake ComfyUI and
OpenRouter, so they pass with the service stopped.

## Contact sheet and game-asset-web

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
