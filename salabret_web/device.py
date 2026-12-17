"""Capabilities of the Python runtime shared with the local job runner."""


def cuda_available() -> bool | None:
    """Probe PyTorch, not the browser or installed device names. None means unknown."""
    try:
        import torch

        return bool(torch.cuda.is_available())
    except ImportError:
        return False
    except (RuntimeError, OSError):
        return None
