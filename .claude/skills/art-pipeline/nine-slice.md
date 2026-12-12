# 9-slice frames (UI panels, buttons, plates)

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
