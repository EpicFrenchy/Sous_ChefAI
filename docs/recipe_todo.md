# Recipe numbers to verify

Both recipes were written from memory. I could not check them against a source in the cloud session
that wrote them. In the JSON, uncertain values carry `_notes*` keys (JSON has no comments).
`make validate-recipes` prints every one as `needs verification`.

**All gram values are computed**, not typed in. The loader converts each ingredient's volume to grams
with `data/densities.json`. So checking the densities (see `docs/density_todo.md`) also checks the grams below.

## Chocolate chip cookies (`data/recipes/chocolate_chip_cookies.json`)
Quantities follow the classic Nestlé Toll House recipe printed on the chip bag, as I remember it:

| What | Value used | Computed grams | Check |
|---|---|---|---|
| All-purpose flour | 2 1/4 cups | 270 g | quantity and density |
| Baking soda | 1 tsp | 6 g | |
| Salt | 1 tsp **table** salt | 6 g | The original says "salt"; I assumed table salt |
| Butter | 1 cup (2 sticks), softened | 227 g | |
| Granulated sugar | 3/4 cup | 148.5 g | |
| Brown sugar, packed | 3/4 cup | 159.8 g | |
| Vanilla extract | 1 tsp | 4 g (below 5 g, so voice confirm) | |
| Eggs | 2 large | 100 g (counted, not weighed) | |
| Semisweet chips | 2 cups (12 oz bag) | 340 g | 12 oz is 340 g, which matches the density |
| Oven | 375 °F (190 °C) | — | |
| Bake time | 9–11 min; we time the range (check at 9, alert at 11; bugfix 7) | — | |
| Cool on sheet | 2 min | — | |
| Yield | about 5 dozen | — | |
| Preheat timer | **10 min** (my estimate) | — | |
| Creaming window | min 90 s / max 240 s (my tuning) | — | Heuristic thresholds, not from the source |

The original's optional 1 cup chopped nuts is omitted.

**Step audit (bugfix 7, M5).** Against the Toll House method as remembered: preheat; combine flour,
baking soda and salt in a small bowl; beat butter, sugars and vanilla until creamy; add eggs one at
a time, beating well; gradually beat in the flour mixture; stir in the chips; drop rounded
tablespoons onto ungreased sheets; bake 9–11 min until golden brown; cool on the sheets 2 min;
move to wire racks to cool completely. Every one of these is a step of ours, except:
- *Combine flour, baking soda and salt in a small bowl* is replaced on purpose by weighing each
  into the one bowl (flour, baking soda, salt steps, then "Mix on low until just combined"); the
  attribution says so.
- Vanilla goes in after creaming instead of with it (one ingredient per weighed step).
No storing, lining or serving step exists in the source, so none was added (no invented steps).

## Pancakes (`data/recipes/pancakes.json`)
Proportions follow a widely published basic American pancake recipe, from memory:

| What | Value used | Computed grams | Check |
|---|---|---|---|
| All-purpose flour | 1 1/2 cups | 180 g | |
| Baking powder | 3 1/2 tsp | 14 g | |
| Salt | 1 tsp table salt | 6 g | **Most uncertain.** Some versions use 1/4 tsp |
| Sugar | 1 tbsp | 12.4 g | |
| Whole milk | 1 1/4 cups | 283.8 g | |
| Egg | 1 large | 50 g (counted) | |
| Butter, melted | 3 tbsp | 42 g | Tolerance loosened because some butter stays in the dish |
| Griddle preheat | **5 min** (my estimate) | — | |
| Batter rest | **5 min** (common advice; optional) | — | |
| Side one / side two | 2 min / 90 s (my estimates) | — | |
| Yield | about 8 pancakes of 1/4 cup each | — | |

## Engine tunables used by both recipes
- Weight tolerances: 3% or 2 g by default. Tiny leavening and salt steps use 10% or 1 g.
- `scale_min_reliable_g` = 5 g: vanilla (4 g) is confirmed by voice instead of weighed. If your scale is reliable to 1 g, lower this value.
- Mixing min/max windows are tuning choices, not recipe facts.

## Apple Pie (`data/recipes/apple_pie.json`, seed for duplicate checks)
All numbers are from memory of a common double-crust apple pie: **needs_verification**.

| Item | Value | Note |
|---|---|---|
| Apples | 900 g (about 6 medium, 6 cups sliced) | Weight per cup of sliced apple varies a lot |
| Sugar | 3/4 cup | |
| Flour | 2 tbsp | |
| Cinnamon / salt | 1 tsp / 1/4 tsp | |
| Oven | 425°F, 45 min | Many recipes start at 425°F and lower to 375°F |
| Cooling | 2 h | |
