"""Compatibility re-export barrel for split UI widget modules."""

from __future__ import annotations

from .charts import (
    HtopCoreMatrix,
    PhosphorBar,
    PhosphorScope,
    SegmentedMemBar,
    SpectrumEqualizer,
)
from .hero import (
    AnalogTachDial,
    DesignHeroBanner,
    HeartbeatOscilloscope,
    draw_dot_matrix_text,
)
from .overlays import (
    CautionBanner,
    CommandPaletteOverlay,
    HelpOverlay,
    SessionPeakStrip,
)
from .sections import (
    TerminalSection,
    _SectionHeaderBar,
)
from .widget_utils import (
    OpacityBar,
    StatusTag,
    TerminalCursor,
    _damp,
    _lerp_color,
    fmt_bytes,
    fmt_kb,
    mono_font,
    schedule_once,
    set_style_cached,
)

__all__ = [
    "AnalogTachDial",
    "CautionBanner",
    "CommandPaletteOverlay",
    "DesignHeroBanner",
    "HeartbeatOscilloscope",
    "HelpOverlay",
    "HtopCoreMatrix",
    "OpacityBar",
    "PhosphorBar",
    "PhosphorScope",
    "SegmentedMemBar",
    "SessionPeakStrip",
    "SpectrumEqualizer",
    "StatusTag",
    "TerminalCursor",
    "TerminalSection",
    "_SectionHeaderBar",
    "_damp",
    "_lerp_color",
    "draw_dot_matrix_text",
    "fmt_bytes",
    "fmt_kb",
    "mono_font",
    "schedule_once",
    "set_style_cached",
]
