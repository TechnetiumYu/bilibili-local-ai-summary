from __future__ import annotations

import argparse
from pathlib import Path

from huggingface_hub import snapshot_download


def main() -> None:
    parser = argparse.ArgumentParser(description="Download the two local Qwen models used by BiliAI.")
    parser.add_argument("--model-root", required=True)
    args = parser.parse_args()
    model_root = Path(args.model_root).expanduser().resolve()
    model_root.mkdir(parents=True, exist_ok=True)

    for repository, folder in (
        ("Qwen/Qwen3-ASR-1.7B", "Qwen3-ASR-1.7B"),
        ("Qwen/Qwen3-1.7B", "Qwen3-1.7B"),
    ):
        target = model_root / folder
        print(f"Downloading {repository} -> {target}", flush=True)
        snapshot_download(repo_id=repository, local_dir=str(target))
    print("Models are ready.", flush=True)


if __name__ == "__main__":
    main()
