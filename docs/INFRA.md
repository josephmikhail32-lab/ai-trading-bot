# Infrastructure — the box this runs on

The bot, the n8n workflows, the dashboard, and a local ComfyUI / Flux inference server all run on a custom-built Windows 11 desktop I assembled to handle both algorithmic trading workloads and local AI inference for image / video generation.

## Hardware

| Component | Spec | Why |
|-----------|------|-----|
| CPU | Intel Core i9 | Plenty of fast cores for parallel agent threads + Python multiprocessing + LLM CPU offload. |
| RAM | 64 GB DDR4 | Lets me offload non-critical model layers (text encoders, VAE, low-priority weights) off VRAM during diffusion runs. Also lets the trading bot keep large dataframes in memory without paging. |
| GPU #1 | NVIDIA RTX 3060 — 12 GB VRAM | Primary inference card. Runs Flux Dev Q4 quant + PuLID for face-consistent generation, SDXL for fast iteration, and Llama 3.1 8B locally for offline LLM fallback when API tiers are exhausted. |
| GPU #2 | NVIDIA RTX 2070 — 8 GB VRAM | Stacked alongside #1 for ComfyUI's multi-GPU mode. Used for parallel batch jobs (variation grids), as a dedicated VAE / text-encoder card, and for the upscaler stage so the main card stays free for diffusion steps. |
| PSU | Stacked / dual-PSU setup | Single ATX PSU couldn't cleanly deliver transient spikes for both GPUs at full load. Added a second PSU on a synchronized power-on relay so each card has its own rail headroom. Eliminated thermal throttling and brownout shutdowns I was seeing on heavy ComfyUI batch runs. |
| Storage | NVMe primary + SATA SSD secondary | NVMe for the OS, Python venvs, and active model weights. SATA SSD for the model archive (cached safetensors, quantized GGUFs). |

## Why custom over off-the-shelf

A pre-built workstation in this performance class costs ~$3-4k. Building it myself ran ~$1.5k, and forced me to learn:

- PCIe lane allocation and bifurcation on consumer boards
- How NVIDIA's CUDA multi-GPU works in PyTorch / ComfyUI (`--cuda-malloc`, `--lowvram`, `--cpu-vae`, `--use-split-cross-attention`, `--reserve-vram`)
- PSU sizing under transient load — single 850W rail will trip on dual-GPU full-tilt
- Memory bandwidth tradeoffs between DDR4 and DDR5 for CPU-offloaded inference
- Thermal management — the 2070 throttles hard above 78°C, repositioning intake fans dropped sustained temps by 9°C

## Software stack on top

- **Windows 11** with WSL2 for any Linux-only tooling
- **CUDA 12.4** + PyTorch 2.x with multi-GPU support
- **ComfyUI** headless backend on port 8188, with a Gradio frontend (`face_gen.py`) on 7860 wrapping the daily workflows so I don't touch the raw node graph
- **Python 3.12** for the trading bot, agents, and dashboard
- **Node.js** for `n8n` self-hosted on port 5678 (auto-triages brand-deal emails)
- **SQLite (WAL mode)** for trading bot state, no separate DB server needed

## Why this matters for the trading bot

Running the LLM cascade fully cloud (Cerebras → Gemini → Groq) costs $0 on free tiers but is rate-limited and goes down. The local 8B model on the 3060 acts as a **last-resort fallback** when every cloud tier is exhausted — the bot stays online even when the public APIs all 429. The router code at `core/ai_router.py` has a hook for this; I haven't wired it as a tier yet but the box is ready for it.

Same idea for the n8n workflows — they call Groq for email drafting, but the local model can be swapped in if I ever want to keep emails private.
