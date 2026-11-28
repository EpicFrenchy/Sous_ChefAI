# Third-party licenses that affect how you can use this project

| Component | License | Where | Note |
|---|---|---|---|
| OpenCV (`opencv-python-headless`) | Apache-2.0 | camera, ArUco, mixing features | |
| onnxruntime | MIT | Silero VAD, optional packaged-item inference | |
| faster-whisper / CTranslate2 | MIT | speech-to-text | Whisper weights: MIT |
| Piper TTS | MIT (code) | text-to-speech | Each voice has its own license; the default `joe` voice is CC0; see `docs/voice_choices.md` |
| pyserial / pyserial-asyncio | BSD-3-Clause | scale driver | |
| Pillow | MIT-CMU (HPND) | marker PDF | |
| HX711 Arduino library (`bogde/HX711`) | MIT | firmware | |
| Arduino-ESP32 core | LGPL-2.1 | firmware | Linked into the firmware binary you flash |

## Packaged-item detector (optional)
- **Ultralytics YOLO (training, `tools/dataset/train.py`) is AGPL-3.0.** It is *not* a
  dependency of this project and is not installed by default. If you train with it, the
  trained weights and any software you distribute or offer over a network that incorporates
  Ultralytics code fall under AGPL-3.0 obligations (or an Ultralytics enterprise license).
  The runtime here only loads an exported ONNX file with onnxruntime. Whether exported
  weights are covered is Ultralytics' position (they say yes); get advice if you distribute.
- **Permissive alternatives** that also export YOLO-style ONNX: **YOLOX** (Apache-2.0,
  Megvii) and **RT-DETR** in PaddleDetection (Apache-2.0). `OnnxYoloDetector` expects the
  YOLOv8 output layout `[1, 4 + classes, anchors]`; a YOLOX export needs a different decoder
  (`decode_yolov8` is the place to add one).
- The on-demand vision fallback calls the Anthropic API when credentials are configured; the
  image crop is sent to Anthropic under your API terms. It is off without a key.
