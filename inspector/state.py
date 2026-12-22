"""Workspace rules independent of Tk visibility and project serialization."""

from dataclasses import dataclass

DEFAULT_WIDTH = 320
MIN_WIDTH = 280
EDITOR_MIN = 660
SASH_WIDTH = 10


def fitted_width(preferred, body_width):
    """All widths are logical units. Never persist a temporary window constraint."""
    try:
        width = int(preferred)
    except (TypeError, ValueError, OverflowError):
        width = DEFAULT_WIDTH
    maximum = body_width - EDITOR_MIN - SASH_WIDTH if body_width > 1 else 520
    return max(MIN_WIDTH, min(int(maximum), width))


@dataclass(frozen=True)
class Availability:
    busy: bool
    media: bool
    processed: bool
    child: bool
    plan: bool
    layers: bool
    conversation: bool
    trims_loaded: bool
    active_cuts: bool
    montage: bool
    montage_view: bool
    copy: bool
    synchronized: bool

    @property
    def review(self):
        return self.processed and not self.busy

    @property
    def codex(self):
        return self.review and self.layers and self.trims_loaded

    @property
    def markdown(self):
        return self.codex and self.conversation

    @property
    def timeline(self):
        return self.media and not self.busy and (not self.montage_view or self.montage)

    @property
    def blocks(self):
        return (
            self.review
            and self.plan
            and not self.child
            and not (self.copy and self.synchronized)
        )

    @property
    def trimmed(self):
        return self.review and self.active_cuts and not self.copy

    @property
    def render_montage(self):
        return self.media and self.montage and not self.busy and not self.copy
