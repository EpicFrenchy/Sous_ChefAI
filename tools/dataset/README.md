# Packaged-item dataset and detector (optional)

Off by default (`VISION_PACKAGED_ITEMS=0`). Loose ingredients are always identified by ArUco
containers; this detector only helps answer "what is this?" for packaged goods (a butter stick,
an egg carton, a bag of chocolate chips). **Nothing here has been trained yet**: there is no
dataset in the repository and no model.

## 1. Capture
```bash
cd backend && uv run python ../tools/dataset/capture.py --classes butter_stick egg_carton chocolate_chips --per-class 60
```
It shows a prompt for each shot so the set has variety: distance (near, arm's length, counter),
angle (front, tilted, upside down), lighting (overhead, window, hood light, dim), partly covered
by a hand, other items in view, and empty-scene negatives. Aim for **at least 150 images per
class**, taken over several days and lighting conditions, with at least two different packages
of each product if you buy different brands. Images go to `dataset/raw/<class>/`.

## 2. Label
See `LABELING.md` (CVAT or Roboflow, YOLO 1.1 export, class order, box rules).

## 3. Train (needs the optional `train` extra, not installed by default)
```bash
cd backend && uv pip install ultralytics   # AGPL-3.0, see docs/licenses.md; pulls in torch
uv run python ../tools/dataset/train.py --data ../dataset/data.yaml --epochs 80
```
`yolov8n` fine-tuned with strong augmentation (HSV, scale, rotation, perspective, mosaic, blur).
It exports `best.onnx` plus `best.classes.txt`.

## 4. Evaluate
```bash
uv run python ../tools/dataset/evaluate.py --model runs/.../best.onnx --split ../dataset/val
```
Writes per-class precision and recall at IoU 0.5 and a confusion matrix to
`docs/packaged_eval.md`. Keep the validation split from different sessions than training
(different day or lighting), or the numbers will be optimistic.

## 5. Enable
```bash
export VISION_PACKAGED_ITEMS=1 VISION_PACKAGED_MODEL=/path/to/best.onnx
```
Runtime needs only onnxruntime (already a dependency). The detector's label must appear with
confidence ≥ 0.5 in 4 of the last 6 frames before it is used in an answer.
