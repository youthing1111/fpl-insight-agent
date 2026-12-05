# 0003. Run Ollama and the app natively; Docker only for infrastructure

- **Status:** Accepted
- **Date:** 2026-11-19

## Context

Docker on macOS runs containers in a Linux VM with no access to the Apple GPU (Metal).
Ollama or Whisper in a container would be CPU-only, roughly 5–10× slower.

## Decision

- Ollama and mlx-whisper run natively on the host.
- The app runs natively via `uv run`.
- Docker is used only for supporting infrastructure that doesn't need the GPU: the
  self-hosted Langfuse stack (`infra/langfuse/`).

## Consequences

- Full Metal acceleration and a simpler development loop (no image rebuilds).
- Reproducibility comes from `uv.lock` and the pinned Python version instead of a container
  image.
- An app container can be added later for Linux/CI, pointing at the host's Ollama via
  `host.docker.internal:11434`.
