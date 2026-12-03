# Mixing detector (heuristic, tuned per recipe)

**This is a heuristic, not general intelligence.** It doesn't know what "well mixed" means for a
batter. It notices that a uniformity signal inside the bowl has stopped changing after it fell,
while something was moving. It has to be tuned per recipe on real videos of that recipe, and the
engine treats its answer as a **suggestion only** (design decision 7):
- it says *"This looks mixed. Say done when you're happy."* once, and nothing else changes;
- it never completes the step and never starts, pauses or stops a timer: the step ends when you
  say done or when its timer (started by you, `docs/engine_rules.md` 6.1) runs out;
- when the detector says it can't judge, the engine says so and leaves it to you.

**Status: tuned on synthetic videos only.** `docs/mixing_tuning_report.md` has the numbers and
says so at the top.

## Signals (`app/vision/mixing_features.py`)
Computed inside the bowl, about 4 ms per frame at 640×480:

| Feature | What it tracks |
|---|---|
| `std_s`, `std_v` | Spatial spread of HSV saturation and value (streaks of flour, lumps) |
| `entropy` | Mean entropy of the H, S and V histograms |
| `homogeneity` | GLCM homogeneity of 16-level grey at 64×64 (texture smoothness) |
| `flow` | Mean Farneback optical-flow magnitude, pixels per frame at 160 px wide (is anyone mixing?) |
| `brightness` | Mean V (is the view usable?) |

`uniformity` combines the texture features into one number that falls as the batter blends.

**Region of interest**: found automatically as the largest Hough circle (inner 70% of the radius,
to avoid the rim and hands), or set manually with a `Roi`. `draw_overlay` draws the ROI and the
live values for debugging; the tuning page shows them over time.

## Decision rules (`app/vision/mixing.py`, `MixingCore`)
1. **Started**: flow ≥ `flow_start` for 0.5 s.
2. **Reference**: the peak of the smoothed uniformity since mixing started. Adding an ingredient
   mid-mix raises it again.
3. **Plateau**: over the last `window_s` of mixing frames, the slope is within ±`slope_eps` of the
   reference per second **and** the window mean is at least `min_drop` below the reference. This
   is relative, not an absolute threshold: a dark chocolate batter and a pale pancake batter
   start at very different levels.
4. **Done**: the plateau holds for `plateau_hold_s` and `min_mix_seconds` have passed.
5. **Inconclusive** (`MixingInconclusive`):
   - too dark: mean V under 25 for 3 s;
   - no contrast to measure.

   The engine's later camera-lost rule (H7) uses the same event.
6. After `max_mix_seconds` the detector stops judging (it says nothing more).
7. Frames without flow are skipped: if you stop to scrape the bowl, nothing changes.

## Tuning per recipe (`python -m app.vision.tune_mixing`)
1. Record **5 or more** videos of the recipe being mixed, from where the camera will really be.
   Vary the lighting and the batch. Put them in `data/mixing_videos/`.
2. `python -m app.vision.tune_mixing serve` opens a local page (127.0.0.1 only). Play each video,
   pause when the batter is truly done, and press **Mark done here**. This writes `clip.json`
   with `done_s`. The plot shows uniformity, flow, your label and what the current defaults
   would detect.
3. `python -m app.vision.tune_mixing tune --recipe pancakes --step whisk --write`:
   - grid plus random search over `flow_start`, `window_s`, `slope_eps`, `min_drop` and `plateau_hold_s`;
   - reports the per-video timing error for the defaults and the tuned values, plus a **leave-one-out** error, which is the honest one;
   - writes the tuned values into the recipe step's `completion.detector`.
4. Read the leave-one-out error before trusting it. With fewer than 5 videos, or an error of more
   than about a quarter of the mixing time, keep the time cue as the real guide.

Without labeled videos, `tune` generates synthetic ones (`app/vision/mixing_synth.py`: a blending
colour field, a circling spoon, noise, a moving shadow band, lighting drift, a dark batter) so the
tooling can be tested. Those results only show that the tuner works.

## Known failure cases
- **Bubbles and foam** (whisked eggs, pancake batter resting): they keep texture high or change it
  late, so detection is late or missed.
- **Add-ins** (chocolate chips, nuts, oats): they never blend, so the plateau sits higher. Tune
  `min_drop` down for those steps, or rely on time. The cookie "stir in chips" step is a good
  candidate to leave on time only.
- **Lighting changes** (the range hood light switched on, clouds) shift brightness and spread. A
  sudden change can look like progress or undo a plateau.
- **Moving shadows** (your head and arm over the bowl) add slow swings that can hide a plateau.
- **Spoon, whisk or hand filling the view**: the features describe the utensil, not the batter.
- **Batters that look uniform long before they're mixed** (wet into dry with similar colours):
  the detector can say done too early. This is why it only suggests: you decide.
- **Overmixing is not detected.** The detector reports "stopped changing", which for muffins and
  pancakes can already be too much. Keep `max_seconds` and the recipe's "don't overmix" wording.
- **Camera angle**: a bowl seen strongly from the side becomes an ellipse. The circle fit then
  covers the middle, which is usually fine; a bowl partly out of frame is not.
