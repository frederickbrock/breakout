# Manifest (`art/manifest.toml`, committed with each asset PR)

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
