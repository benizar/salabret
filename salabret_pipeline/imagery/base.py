"""Common imagery source interfaces and read results."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .grid import RasterGrid


@dataclass(frozen=True)
class ImageryRead:
    """RGB pixels, validity, and per-pixel contributor indices for one source."""

    data: NDArray[np.generic]
    valid_mask: NDArray[np.bool_]
    contributor_index: NDArray[np.int32]
    contributors: tuple[dict[str, Any], ...]
    metadata: dict[str, Any]

    def validate(self, grid: RasterGrid) -> None:
        """Validate that a source result exactly matches its requested grid."""
        if self.data.ndim != 3 or self.data.shape != (
            3,
            grid.height,
            grid.width,
        ):
            raise ValueError(
                "Imagery source returned data outside the requested RGB grid"
            )
        if self.valid_mask.shape != (grid.height, grid.width):
            raise ValueError("Imagery source returned an invalid mask shape")
        if self.contributor_index.shape != (grid.height, grid.width):
            raise ValueError("Imagery source returned an invalid contributor map")
        if np.any(self.valid_mask & (self.contributor_index < 0)):
            raise ValueError("Valid imagery pixels must identify a contributor")
        if np.any(self.contributor_index >= len(self.contributors)):
            raise ValueError("Imagery contributor map contains an unknown index")

    @classmethod
    def empty(cls, grid: RasterGrid) -> "ImageryRead":
        """Create an empty source result for a requested grid."""
        return cls(
            data=np.zeros((3, grid.height, grid.width), dtype=np.uint8),
            valid_mask=np.zeros((grid.height, grid.width), dtype=bool),
            contributor_index=np.full(
                (grid.height, grid.width), -1, dtype=np.int32
            ),
            contributors=(),
            metadata={},
        )


class ImagerySource(ABC):
    """Source capable of reading RGB imagery onto an exact target grid."""

    def __init__(self, name: str) -> None:
        """Initialize a named source."""
        if not name.strip():
            raise ValueError("Imagery source name must be non-empty")
        self.name = name.strip()

    def refresh(self) -> Any:
        """Refresh source metadata, if the source maintains a catalog."""
        return None

    @abstractmethod
    def describe(self) -> dict[str, Any]:
        """Return stable source configuration metadata."""

    @abstractmethod
    def state(self, grid: RasterGrid) -> dict[str, Any]:
        """Return state that invalidates cached output when source data changes."""

    @abstractmethod
    def read(self, grid: RasterGrid) -> ImageryRead:
        """Read source pixels reprojected onto the exact target grid."""
