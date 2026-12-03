# Container markers (ArUco)

Loose ingredients are identified by the **container**, never by how the powder looks (design
decision 1). Each container carries a printed ArUco marker from OpenCV's `DICT_4X4_50`
dictionary (ids 0–49). `data/containers.json` says what each marker's container holds; recipes
refer to the same ids (`container_tag_id`).

## Printing
```bash
uv run --project backend python tools/make_tags.py --size-mm 50 --out tags.pdf
uv run --project backend python tools/make_tags.py --ids 7 8 --label 7=sugar --label 8="brown sugar"
```
Or in the app: **Settings → Containers → Print markers (PDF)** (`GET /api/markers.pdf`), which
labels each tag with what you registered. Both refuse tags smaller than **40 mm**
(`scripts/make_markers.py` is the older name of the same tool).
- Print at **100% / actual size**, not "fit to page". Measure the black square with a ruler.
- **Keep the white border** (the quiet zone, 2 cells wide in the PDF). The detector finds the
  black outer frame against white; a marker cut flush to its black edge, or stuck on a dark lid
  without white around it, is often missed.
- Matte paper or a matte laminating pouch. Glossy finishes cause glare, which is the most
  common real failure (see below).
- Stick the marker flat on the side of the container you'll face to the camera. Curved jars:
  put it on the lid, or on a flat card taped to the jar; strong curvature distorts the grid.
- Register it in **Settings → Containers** (tag number → what's inside). Your tags override
  `data/containers.json` for your sessions. Then hold it up on **`/camera-test`**: the tag gets an
  outline with its number and ingredient, with the analysed frame rate, brightness and a glare
  warning. A tag that isn't registered is shown as "not registered" and ignored while cooking.
- Recommended size: **50 mm**, or **70 mm** if the camera is more than about 0.8 m from where you
  hold containers.

## Size and distance
From the synthetic sweep (`docs/marker_sweep.md`, **rendered frames, not webcam footage**): a
handheld marker (motion blur, tilt) needs about 48 pixels across for 95% per-frame detection; a
still one about 14. With a typical 65° webcam:

| Printed size | 640×480 | 1280×720 |
|---|---|---|
| 30 mm | 0.3 m | 0.5 m |
| 50 mm | 0.4 m | 0.8 m |
| 70 mm | 0.6 m | 1.2 m |

`WebcamSource` therefore asks for 1280×720. These are upper-bound estimates; check yours with the
manual test below.

## Registry (`data/containers.json`)
```json
{"marker_id": 1, "ingredient": "all-purpose flour", "label": "FLOUR", "capacity_g": 2300, "tare_g": 410}
```
- `ingredient` is matched against the recipe's ingredient names (the engine compares marker ids;
  the name is what it says aloud).
- `label` is printed under the marker.
- `capacity_g` and `tare_g` (the empty container's weight) are optional, for display and sanity
  checks.
- Ids must be unique and within 0–49. Marker ids in recipes that the file doesn't list still
  work (they're added from the recipe).

## How recognition decides (`app/vision/markers.py`)
- **Primary marker**: with several in view, the largest and most central wins (the container
  you hold up is usually closest to the camera).
- **Presented**: seen for at least 0.7 s, and the primary in at least 80% of frames since it
  appeared (looking back at most 1 s). At 10 fps that's about 0.8 s after the marker comes into
  view. A brief glimpse or a few misreads don't trigger anything; a gap of more than 0.35 s
  restarts the count.
- **Switching** to another container needs the same evidence again, so the "that's the wrong
  container" correction doesn't flicker.
- **Removed**: 1 s after the presented marker leaves the view, `ContainerRemoved` (logged; the
  engine says nothing).
- **Nothing visible → no events.** A hidden or unreadable marker is never "wrong"; the engine
  keeps waiting and you can always say "done" or "no, this is flour".
- Unregistered markers count as "an unlabeled container", which the engine corrects by voice.

## What works and what doesn't (synthetic tests, `tests/unit/test_markers.py`)
| Condition | Result |
|---|---|
| Any rotation, tilt up to about 60° | detected |
| Defocus blur σ 3 px, sensor noise σ 25 | detected (at 80 px) |
| Motion blur 9 px | detected (at 80 px) |
| A finger over 10% of the marker | detected |
| A finger over 30% of the marker | **missed**: the black border must be complete |
| Strong specular glare across the marker | **missed** |
| Marker smaller than about 14 px (still) or 48 px (moving) | unreliable |

## Manual check with your camera
1. `cd backend && uv run python -m app.vision.markers_cli --camera 0` shows what the camera reads
   (ids, size in pixels, the presented container).
2. Hold each container where you would while cooking. It should be announced within 1–2
   seconds. Note the pixel size it reports: below about 50 px, print bigger or move closer.
3. Tilt it, move it quickly, and try under the range hood light. Glare is the usual problem: if
   a glossy marker disappears at some angles, reprint on matte paper.
