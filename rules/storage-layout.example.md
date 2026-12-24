---
trigger: always_on
description: "Keep video production projects, caches, models, and temporary files off the system drive."
---

# Media Storage Layout Rule (Example Template)

When creating, editing, rendering, or processing any clip, livestream recording, or MV project:

1. **Project Directory**: Place every project under `<DATA_DRIVE>\ClipProjects\<project-name>` instead of the system drive (`C:` or user home scratch folders).
2. **Temporary & Intermediate Files**: Never write large intermediate artifacts (audio stems, `.wav`/`.mp3` dumps, `.onnx`/model weights, `ffmpeg` intermediate renders, preview frames, Python venvs) to `%TEMP%` or the system drive. Store them inside `<PROJECT_ROOT>\tmp`, and clean them up once final outputs are verified.
3. **Shared Assets**: Store reusable tools, fonts, and ASR models in sibling directories such as `<DATA_DRIVE>\ClipProjects\_tools`, `_fonts`, and `_models`.
