"""Measure one real Demucs forward pass on the available inference devices."""
import json
import os
import subprocess
import time
from pathlib import Path


def graphics_adapters():
    if os.name != "nt":
        return []
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
             "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def check_device(model, sample, device):
    from demucs.apply import apply_model
    import torch

    try:
        start = time.perf_counter()
        with torch.inference_mode():
            output = apply_model(model, sample, device=device, shifts=0, split=False, progress=False)
        if device == "cuda":
            torch.cuda.synchronize()
        if output.shape[1] != 6 or not torch.isfinite(output).all():
            raise RuntimeError("分轨模型输出异常")
        return {"status": "passed", "elapsed_seconds": round(time.perf_counter() - start, 2)}
    except Exception as error:
        return {"status": "failed", "detail": type(error).__name__}


def main():
    import torch
    from demucs.pretrained import get_model

    adapters = graphics_adapters()
    if torch.version.cuda is None:
        gpu = {"status": "unsupported", "detail": "当前是 CPU 运行包，显卡不会参与分轨。"}
    elif not torch.cuda.is_available():
        gpu = {"status": "unavailable", "detail": "当前运行环境未能初始化 CUDA。"}
    else:
        gpu = {"status": "pending", "name": torch.cuda.get_device_name(0)}

    repo = Path(torch.hub.get_dir()) / "checkpoints"
    if not (repo / "5c90dfd2-34c22ccb.th").is_file():
        if gpu["status"] == "pending":
            gpu.update(status="unavailable", detail="缺少六轨分离模型。")
        print(json.dumps({"adapters": adapters, "cpu": {"status": "unavailable", "detail": "缺少六轨分离模型。"}, "gpu": gpu}))
        return
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    model = get_model("5c90dfd2", repo=repo).eval()
    t = torch.arange(model.samplerate, dtype=torch.float32) / model.samplerate
    sample = (0.1 * torch.sin(2 * torch.pi * 220 * t)).repeat(1, 2, 1)
    cpu = check_device(model, sample, "cpu")
    if gpu["status"] == "pending":
        gpu.update(check_device(model, sample, "cuda"))
    print(json.dumps({"adapters": adapters, "cpu": cpu, "gpu": gpu}))


if __name__ == "__main__":
    main()
