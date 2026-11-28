# Packaged items and "what is this?"

**Optional, off by default.** Loose ingredients are identified only by ArUco containers
(`docs/markers.md`). This page covers the optional extras for packaged goods.

## Asking "what is this?"
Phrases such as "what is this", "what's that one", "what am I holding" or "what do you see"
(`WHAT_IS_THIS` in `app/voice/intents.py`) are answered from the camera by `ItemIdentifier`
(`app/vision/identify.py`), most reliable source first:

1. **A presented tagged container**: "That's the all-purpose flour container."
2. **The packaged-item detector**, if enabled and its label is stable (4 of the last 6 frames at
   confidence ≥ 0.5): "That looks like butter stick."
3. **An on-demand vision LLM** (Claude, only when Anthropic credentials are configured): "I think
   that's a carton of eggs, but I can't be sure." It sends one centred crop and never runs
   continuously. Answers are cached by a perceptual hash of the view, and calls are limited to
   one per 10 s and 30 per session. A detector that sees *something* below threshold for 3 s
   prefetches an answer into the cache, but nothing is spoken until you ask.
4. Otherwise: "I can't tell what that is. Hold it up closer to the camera, or just tell me what it
   is."

The answer is a `QuestionAnswered` event. The engine speaks it and does not change state, so a
guess can never advance or change a step. Without a camera, the question goes to the engine like
any question it can't answer.

## The detector
`app/vision/packaged.py`:
- `OnnxYoloDetector`: YOLOv8 ONNX (`[1, 4 + classes, anchors]`), letterboxed to 640, NMS, run
  with onnxruntime;
- `TemporalSmoother`: N-of-M smoothing and persistent-low-confidence detection;
- `PackagedItemDetector`: the pipeline processor.

Enable it with `VISION_PACKAGED_ITEMS=1 VISION_PACKAGED_MODEL=best.onnx`, plus a
`best.classes.txt` next to the model.

**Status: no dataset and no trained model exist.** Collecting and labeling photos, training and
evaluating are in `tools/dataset/README.md`. Evaluation writes `docs/packaged_eval.md` (per-class
precision and recall, confusion matrix) once you have a model. Licensing of the trainer
(Ultralytics, AGPL-3.0) and permissive alternatives: `docs/licenses.md`.

## Tests
`tests/unit/test_packaged.py` uses fake ONNX sessions and a fake vision model. They cover:
- decoding and NMS, smoothing, the feature flag;
- identifier precedence, caching, the rate limit, failure handling and prefetch;
- the Claude request shape (model, image block, fallbacks), refusal and "unknown" replies;
- voice routing;
- evaluation maths.

Nothing here has run against a real model or the real API.
