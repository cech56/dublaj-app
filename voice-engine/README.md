---
title: DUB LAJ Turkish Voice Engine
emoji: 🎙️
colorFrom: purple
colorTo: pink
sdk: gradio
app_file: app.py
pinned: false
license: cc-by-4.0
---

# DUB LAJ Turkish Voice Engine

Six built-in Turkish voices powered by Pocket TTS Turkish, served on Hugging Face ZeroGPU.

The application integration code is Apache-2.0. The model weights are CC-BY-4.0. Preserve attribution to Pocket TTS Turkish and its upstream authors.

## Voices

- male_1 — calm and deep
- male_2 — energetic and bright
- male_3 — confident and crisp
- female_1 — bright and energetic
- female_2 — warm and friendly
- female_3 — confident and clear

## API

The Gradio API endpoint is named `synthesize`. Inputs: text, voice ID, emotion. Output: 24 kHz audio.

This Space uses ZeroGPU. Free personal accounts must meet Hugging Face eligibility requirements; ZeroGPU has usage quotas and may sleep when idle.
