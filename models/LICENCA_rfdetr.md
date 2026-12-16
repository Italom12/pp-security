# RF-DETR model notice

The person and vehicle detector uses RF-DETR by Roboflow, pretrained on COCO.

- Code and the Nano, Small, Medium and Large detection weights: Apache License 2.0.
  (RF-DETR XL, 2XL, Atto, Femto and Pico are under the Roboflow Platform Model License and are
  NOT used here.)
- Source: <https://github.com/roboflow/rf-detr> (package `rfdetr` 1.12.1 on PyPI)
- License: <https://github.com/roboflow/rf-detr/blob/main/LICENSE>

Files:

- `rfdetr_small_int8.onnx`: RF-DETR Small, 512x512, weights `rf-detr-small.pth`
  (sha256 d81979a9...959b33), exported with `RFDETRSmall().export()` and quantized to int8
  (dynamic, MatMul/Gemm) with onnxruntime. sha256 of the .onnx:
  97074d7621991b2b5f52acf49b5ef487441328d624d5e0f8726544ac5f440f39
- `rfdetr_small320_int8.onnx`: RF-DETR Small exported at 320x320 (`RFDETRSmall().export(shape=(320, 320))`),
  same weights and quantization, for slow PCs. sha256 of the .onnx:
  e8d556073b4fae920b59d7f374d2a86788ca9c81e3cc5b02beec5b270d712ae6
- `rfdetr_large_int8.onnx`: RF-DETR Large, 704x704, weights `rf-detr-large-2026.pth`
  (sha256 0f4e20e1...79ccf38), same export and quantization. sha256 of the .onnx:
  d5d0cb10bf10a922766f22263be314b689166df69d7f5b2601ceaf2ae3ad33be
- `rfdetr_nano.onnx` / `rfdetr_medium.onnx` (downloaded by `instalar.bat`, not bundled):
  Transformers.js exports by onnx-community, Apache-2.0:
  <https://huggingface.co/onnx-community/rfdetr_nano-ONNX>,
  <https://huggingface.co/onnx-community/rfdetr_medium-ONNX>

Changes made: conversion to ONNX and int8 quantization only. The weights were not retrained.

Full Apache 2.0 text: `LICENCA_apache-2.0.md` (copied from the RF-DETR repository).

Fallback detector `yolox_s.onnx`: YOLOX by Megvii, Apache License 2.0,
<https://github.com/Megvii-BaseDetection/YOLOX>.
