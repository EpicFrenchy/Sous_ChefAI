"""Container identification from ArUco tags (design decision 1).

Loose ingredients are never classified by appearance. Each container carries an ArUco marker;
the registry maps marker id to what is inside. Detection of a fiducial marker is reliable, so the
only logic here is debouncing: a tag must be visible for ``confirm_frames`` consecutive frames,
and is announced again only after it has been out of view for ``forget_after_s``.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.events import ContainerPresented, EventBase
from app.domain.recipe import Recipe
from app.vision.base import Frame

UNKNOWN_LABEL = "an unlabeled container"


@dataclass(frozen=True)
class ArucoParams:
    """Debounce tunables."""

    confirm_frames: int = 3
    forget_after_s: float = 1.0


class ContainerRegistry:
    """Marker id -> contents label."""

    def __init__(self, mapping: dict[int, str] | None = None) -> None:
        self._map = dict(mapping or {})

    @classmethod
    def from_recipe(cls, recipe: Recipe, extra: dict[int, str] | None = None) -> ContainerRegistry:
        """Registry from the recipe's tagged ingredients plus any extra containers."""
        m = {
            i.container_tag_id: i.name for i in recipe.ingredients if i.container_tag_id is not None
        }
        m.update(extra or {})
        return cls(m)

    def label(self, tag_id: int) -> str:
        """What the container holds, or a generic label for unregistered tags."""
        return self._map.get(tag_id, UNKNOWN_LABEL)


class ArucoContainerDetector:
    """Debounced tag sightings -> ContainerPresented events."""

    def __init__(self, registry: ContainerRegistry, params: ArucoParams | None = None) -> None:
        self.registry = registry
        self.p = params or ArucoParams()
        self._streak: dict[int, int] = {}
        self._last_seen: dict[int, float] = {}
        self._announced: set[int] = set()

    def process(self, frame: Frame) -> list[EventBase]:
        """Consume one frame."""
        out: list[EventBase] = []
        visible = set(frame.tags)
        for tag in sorted(visible):
            self._streak[tag] = self._streak.get(tag, 0) + 1
            self._last_seen[tag] = frame.t
            if self._streak[tag] >= self.p.confirm_frames and tag not in self._announced:
                self._announced.add(tag)
                out.append(
                    ContainerPresented(source="vision", tag_id=tag, label=self.registry.label(tag))
                )
        for tag in list(self._streak):
            if tag not in visible:
                self._streak[tag] = 0
                if frame.t - self._last_seen[tag] >= self.p.forget_after_s:
                    self._announced.discard(tag)
        return out
