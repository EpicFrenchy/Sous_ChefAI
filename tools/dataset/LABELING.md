# Labeling guide (packaged items)

## Tool
- **CVAT** (self-hosted or cvat.ai): create a project with your classes in the same order as
  `--classes` at capture time; import `dataset/raw/`; draw rectangles; export **YOLO 1.1**.
- **Roboflow**: create an Object Detection project, upload, label, export **YOLOv8** format.
  Uploading to Roboflow's hosted service shares your kitchen photos with them; use CVAT locally
  if that matters to you.

## Rules
1. One box per visible item of a listed class, tight around the whole package, including the
   part covered by a hand if you can tell where it is.
2. Label an item if about a third or more of it is visible and you could recognize it yourself.
   Smaller fragments: leave unlabeled.
3. Do **not** label loose ingredients, bowls or containers with ArUco markers: those are not
   classes of this detector.
4. Keep the empty-scene negatives with **empty** label files; they teach the model what is not
   an item.
5. Class order must match `best.classes.txt` (one name per line, index = line number).

## Layout after export
```
dataset/
  data.yaml        # path, train, val, names
  train/images/*.jpg  train/labels/*.txt
  val/images/*.jpg    val/labels/*.txt
```
Split by **session**, not randomly: put whole capture days into `val/` so near-duplicate shots
don't leak between splits. 80/20 is fine.
