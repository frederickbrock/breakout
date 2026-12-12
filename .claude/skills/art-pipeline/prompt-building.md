# Prompt building (concept-artist)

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

## SDXL variant (comfy backend)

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
