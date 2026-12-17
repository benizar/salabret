"""Measure host capabilities, process RSS and CUDA allocator peaks without loading model weights."""

from __future__ import annotations

import os
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any


def _command_output(command: list[str]) -> str | None:
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _system_memory_bytes() -> int | None:
    if sys.platform.startswith("linux"):
        try:
            lines = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
            for line in lines:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
        except (OSError, IndexError, ValueError):
            pass
    if sys.platform == "darwin":
        value = _command_output(["sysctl", "-n", "hw.memsize"])
        if value is not None:
            try:
                return int(value)
            except ValueError:
                pass
    if sys.platform == "win32":
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_ulong),
                    ("memory_load", ctypes.c_ulong),
                    ("total_physical", ctypes.c_ulonglong),
                    ("available_physical", ctypes.c_ulonglong),
                    ("total_page_file", ctypes.c_ulonglong),
                    ("available_page_file", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong),
                    ("available_virtual", ctypes.c_ulonglong),
                    ("available_extended_virtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.total_physical)
        except (AttributeError, OSError):
            pass
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def _cpu_metadata() -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "cpu_model": platform.processor() or None,
        "physical_cpu_count": None,
        "physical_core_count": None,
    }
    if sys.platform.startswith("linux"):
        try:
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
        except OSError:
            text = ""
        records = [
            dict(
                line.split(":", 1)
                for line in block.splitlines()
                if ":" in line
            )
            for block in text.split("\n\n")
            if block.strip()
        ]
        for record in records:
            normalized = {
                key.strip(): value.strip() for key, value in record.items()
            }
            model = (
                normalized.get("model name")
                or normalized.get("Processor")
                or normalized.get("Hardware")
            )
            if model:
                metadata["cpu_model"] = model
                break
        packages: set[str] = set()
        cores: set[tuple[str, str]] = set()
        for record in records:
            normalized = {
                key.strip(): value.strip() for key, value in record.items()
            }
            package = normalized.get("physical id")
            core = normalized.get("core id")
            if package is not None:
                packages.add(package)
            if package is not None and core is not None:
                cores.add((package, core))
        if packages:
            metadata["physical_cpu_count"] = len(packages)
        if cores:
            metadata["physical_core_count"] = len(cores)
    elif sys.platform == "darwin":
        values = {
            "cpu_model": _command_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"]
            ),
            "physical_cpu_count": _command_output(["sysctl", "-n", "hw.packages"]),
            "physical_core_count": _command_output(["sysctl", "-n", "hw.physicalcpu"]),
        }
        for key, value in values.items():
            if value is None:
                continue
            try:
                metadata[key] = int(value) if key.endswith("_count") else value
            except ValueError:
                continue
    elif sys.platform == "win32":
        metadata["cpu_model"] = os.environ.get("PROCESSOR_IDENTIFIER") or metadata[
            "cpu_model"
        ]
    return metadata


def _nvidia_smi_gpus() -> list[dict[str, Any]]:
    output = _command_output(
        [
            "nvidia-smi",
            "--query-gpu=index,name,memory.total",
            "--format=csv,noheader,nounits",
        ]
    )
    if output is None:
        return []
    gpus: list[dict[str, Any]] = []
    for line in output.splitlines():
        fields = [value.strip() for value in line.split(",", 2)]
        if len(fields) != 3:
            continue
        try:
            gpus.append(
                {
                    "index": int(fields[0]),
                    "name": fields[1],
                    "total_vram_bytes": int(float(fields[2]) * 1024**2),
                }
            )
        except ValueError:
            continue
    return gpus


def _gpu_metadata() -> dict[str, Any]:
    metadata: dict[str, Any] = {"cuda_available": False}
    try:
        import torch
    except ImportError:
        torch = None
    gpus: list[dict[str, Any]] = []
    if torch is not None:
        metadata["torch_version"] = str(torch.__version__)
        try:
            metadata["cuda_available"] = bool(torch.cuda.is_available())
        except (AttributeError, OSError, RuntimeError):
            metadata["cuda_available"] = False
        if metadata["cuda_available"]:
            try:
                device_count = int(torch.cuda.device_count())
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                device_count = 0
            for index in range(device_count):
                try:
                    properties = torch.cuda.get_device_properties(index)
                    gpu = {
                        "index": index,
                        "name": str(properties.name),
                        "total_vram_bytes": int(properties.total_memory),
                    }
                    gpus.append(gpu)
                    torch.cuda.reset_peak_memory_stats(index)
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                    continue
    if not gpus:
        gpus = _nvidia_smi_gpus()
        # A visible NVIDIA board is not proof this PyTorch runtime can use CUDA.
    metadata["cuda_device_count"] = len(gpus) if metadata['cuda_available'] else 0
    metadata["gpus"] = gpus
    if gpus:
        metadata["cuda_device"] = gpus[0]["name"]
    return metadata


def _peak_process_memory_bytes() -> int | None:
    try:
        import resource

        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (ImportError, OSError, ValueError):
        return None
    return peak if sys.platform == "darwin" else peak * 1024


def _gpu_peak_metadata() -> list[dict[str, int]]:
    try:
        import torch
    except ImportError:
        return []
    try:
        available = bool(torch.cuda.is_available())
    except (AttributeError, OSError, RuntimeError):
        return []
    if not available:
        return []
    peaks: list[dict[str, int]] = []
    try:
        device_count = int(torch.cuda.device_count())
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return []
    for index in range(device_count):
        try:
            peaks.append(
                {
                    "index": index,
                    "peak_memory_allocated_bytes": int(
                        torch.cuda.max_memory_allocated(index)
                    ),
                    "peak_memory_reserved_bytes": int(
                        torch.cuda.max_memory_reserved(index)
                    ),
                }
            )
        except (AttributeError, OSError, RuntimeError, TypeError):
            continue
    return peaks


def _hardware_metadata(device_requested: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or None,
        "python_version": platform.python_version(),
        "system_ram_bytes": _system_memory_bytes(),
        "logical_cpu_count": os.cpu_count(),
        "device_requested": device_requested,
    }
    metadata.update(_cpu_metadata())
    metadata.update(_gpu_metadata())
    return metadata


def _refresh_peak_hardware_metadata(metadata: dict[str, Any]) -> None:
    """Add final process and per-device peak memory values in place."""
    metadata["peak_process_memory_bytes"] = _peak_process_memory_bytes()
    gpu_by_index = {
        int(gpu["index"]): gpu
        for gpu in metadata.get("gpus", [])
        if isinstance(gpu, dict) and isinstance(gpu.get("index"), int)
    }
    for peak in _gpu_peak_metadata():
        gpu_by_index.setdefault(peak["index"], {"index": peak["index"]}).update(peak)
    metadata["gpus"] = [gpu_by_index[index] for index in sorted(gpu_by_index)]
