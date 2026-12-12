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
        (refine shipped art: source=<image path> in place of r<N>/v<k>; see `refinement.md`)
[asset] pr=<url> files=<comma list> verify=pass
[handoff] coder-issue=<id>
```

`[refine]` is the art-director's order for one refine or variants round. The
concept-artist acts on the newest `[refine]` that no `[round]` answers yet;
the asset-producer ignores it (it only reads `[pick]`).

## Config

`art:` in `.claude/workflow.yaml`: `backend`, `backend_by_workflow`, `model`,
`alt_models`, `variations`, `max_rounds`, `max_refine_rounds`, `budget_usd`,
`concepts_dir`, `assets_dir`, `style_guide`, `manifest`, `comfy.*`. Defaults
and how each backend counts toward the limits: `config.md`.

## Reference files (read on demand)

In this skill's directory; read only the one the current step needs.

| File | Read it when |
|---|---|
| `brief.md` | writing a brief (art-director) |
| `style-guide.md` | creating or changing `art/style.md` |
| `prompt-building.md` | building a round's prompt; Gemini and SDXL (comfy) rules, feedback → tags |
| `artgen.md` | running any `artgen` command; contact sheet link, game-asset-web, tests |
| `comfy.md` | a round on the comfy backend: slots, img2img, lint, refs, ref default, memory |
| `refinement.md` | refine a pick, variants, or refine shipped art (director and concept-artist) |
| `nine-slice.md` | a 9-slice UI frame: contract, `verify --slice`, `slice-preview` |
| `manifest.md` | recording an asset in `art/manifest.toml` (asset-producer) |
| `config.md` | the `art:` defaults and round/budget limits |
