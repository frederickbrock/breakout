# Art config (`.claude/workflow.yaml`, `art:` block; written by workflow-onboard)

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
rounds (`--refine`, see `refinement.md`) count toward `max_refine_rounds`
instead of `max_rounds`; `artgen cost` reports the two counts as `rounds` and
`refine_rounds`.
