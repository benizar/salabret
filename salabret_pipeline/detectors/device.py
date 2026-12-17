"""Select inference devices and release model memory between sequential runs."""

from __future__ import annotations

import gc


def _torch_device(requested: str) -> str:
    import torch

    if requested != "auto":
        return requested
    return "cuda" if torch.cuda.is_available() else "cpu"


def _release_torch() -> None:
    try:
        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        gc.collect()


def _is_cuda_failure(error: BaseException) -> bool:
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "cuda",
            "out of memory",
            "cublas",
            "same dtype",
            "float and half",
            "expected scalar type",
            "not implemented for 'half'",
        )
    )
