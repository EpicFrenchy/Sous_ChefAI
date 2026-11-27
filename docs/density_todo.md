# Density values to verify

These entries in `data/densities.json` have `"needs_verification": true`. The intended source for most is the
King Arthur Baking Ingredient Weight Chart (<https://www.kingarthurbaking.com/learn/ingredient-weight-chart>). That host could not be reached from the
cloud session that wrote the table, so **every number below came from memory and must be checked**.
Salt values cite the manufacturer's Nutrition Facts serving size (1/4 tsp = N g), which is the most
direct per-volume weight a brand publishes.

To verify: compare each value against the source, fix it if needed, set `needs_verification` to `false`,
remove the row here, and run `make test`.

| key | value (grams per unit) | source |
|---|---|---|
| `all_purpose_flour` | cup=120 | King Arthur Baking — Ingredient Weight Chart |
| `bread_flour` | cup=120 | King Arthur Baking — Ingredient Weight Chart |
| `whole_wheat_flour` | cup=113 | King Arthur Baking — Ingredient Weight Chart |
| `cake_flour` | cup=120 | King Arthur Baking — Ingredient Weight Chart |
| `granulated_sugar` | cup=198 | King Arthur Baking — Ingredient Weight Chart |
| `brown_sugar_packed` | cup=213 | King Arthur Baking — Ingredient Weight Chart |
| `confectioners_sugar` | cup=113 | King Arthur Baking — Ingredient Weight Chart |
| `butter` | cup=227, tbsp=14 | King Arthur Baking — Ingredient Weight Chart |
| `vegetable_oil` | cup=198 | King Arthur Baking — Ingredient Weight Chart |
| `olive_oil` | cup=200 | King Arthur Baking — Ingredient Weight Chart |
| `milk_whole` | cup=227 | King Arthur Baking — Ingredient Weight Chart |
| `honey` | cup=336 | King Arthur Baking — Ingredient Weight Chart |
| `maple_syrup` | cup=312 | King Arthur Baking — Ingredient Weight Chart |
| `cocoa_powder` | cup=84 | King Arthur Baking — Ingredient Weight Chart |
| `baking_soda` | tsp=6 | King Arthur Baking — Ingredient Weight Chart |
| `baking_powder` | tsp=4 | King Arthur Baking — Ingredient Weight Chart |
| `table_salt` | tsp=6 | Morton Iodized Table Salt (1/4 tsp = 1.5 g) — product Nutrition Facts serving size |
| `kosher_salt_diamond_crystal` | tsp=2.8 | Diamond Crystal Kosher Salt (1/4 tsp = 0.7 g) — product Nutrition Facts serving size |
| `kosher_salt_morton` | tsp=4.8 | Morton Coarse Kosher Salt (1/4 tsp = 1.2 g) — product Nutrition Facts serving size |
| `sea_salt_fine` | tsp=6 | King Arthur Baking — Ingredient Weight Chart |
| `rolled_oats` | cup=89 | King Arthur Baking — Ingredient Weight Chart |
| `quick_oats` | cup=89 | King Arthur Baking — Ingredient Weight Chart |
| `walnuts_chopped` | cup=113 | King Arthur Baking — Ingredient Weight Chart |
| `pecans_chopped` | cup=113 | King Arthur Baking — Ingredient Weight Chart |
| `almonds_sliced` | cup=86 | King Arthur Baking — Ingredient Weight Chart |
| `chocolate_chips` | cup=170 | King Arthur Baking — Ingredient Weight Chart |
| `cornstarch` | cup=112 | King Arthur Baking — Ingredient Weight Chart |
| `vanilla_extract` | tsp=4 | King Arthur Baking — Ingredient Weight Chart |
| `buttermilk` | cup=227 | King Arthur Baking — Ingredient Weight Chart |
| `heavy_cream` | cup=227 | King Arthur Baking — Ingredient Weight Chart |
| `sour_cream` | cup=227 | King Arthur Baking — Ingredient Weight Chart |
| `yogurt` | cup=227 | King Arthur Baking — Ingredient Weight Chart |
| `egg_large` | each=50 | USDA FoodData Central — Egg, whole, raw, fresh (1 large = 50 g) |
| `molasses` | cup=340 | King Arthur Baking — Ingredient Weight Chart |
| `peanut_butter` | cup=270 | King Arthur Baking — Ingredient Weight Chart |
| `shredded_coconut` | cup=85 | King Arthur Baking — Ingredient Weight Chart |
| `raisins` | cup=149 | King Arthur Baking — Ingredient Weight Chart |
| `cornmeal` | cup=138 | King Arthur Baking — Ingredient Weight Chart |
| `instant_yeast` | tsp=3.1 | King Arthur Baking — Ingredient Weight Chart |

## Ambiguities (by design, not errors)
- **"salt"** resolves to table salt with `ambiguous` confidence, and the engine says so.
- **"kosher salt"** resolves to Diamond Crystal. Morton is ~1.7x heavier per teaspoon. Recipes should name the brand.
- **Eggs** are counted, not weighed by volume; 50 g is an average large egg without shell.
