"""Dashboard UI pieces: the status pipeline and a few formatting helpers.

Reuses the Phase 2/3 design tokens. No business logic and no storage access here.
"""

from __future__ import annotations

from typing import Sequence

import streamlit as st

from services.dashboard_service import PipelineStage
from ui.components import esc
from ui.theme import DEFAULT_STATUS_STYLE, STATUS_STYLES

_CSS = """
.sa-pipe-row{display:grid;grid-template-columns:7rem 1fr 5.5rem;gap:.75rem;align-items:center;margin:.55rem 0}
.sa-pipe-label{font-weight:600}
.sa-pipe-track{height:.7rem;background:var(--sa-border);border-radius:999px;overflow:hidden}
.sa-pipe-fill{display:block;height:100%;border-radius:999px}
.sa-pipe-count{text-align:right;font-weight:700}
.sa-pipe-pct{color:var(--sa-text-muted);font-weight:500;font-size:.8rem}
@media (max-width:640px){.sa-pipe-row{grid-template-columns:5.5rem 1fr 4.5rem}}
"""


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_dashboard_css() -> None:
    """Call once at the top of the dashboard page."""
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


def pct(value: float | None) -> str:
    """'—' when there is nothing to divide by."""
    return "—" if value is None else f"{round(value * 100)}%"


def pipeline(stages: Sequence[PipelineStage], total: int) -> None:
    """Current applications per status, in lifecycle order. Every row has a text label and a number,
    so nothing depends on colour alone. Status is user-managed: this is NOT a forced sequence."""
    rows = []
    for stage in stages:
        _, color = STATUS_STYLES.get(stage.label, DEFAULT_STATUS_STYLE)
        share = (stage.count / total * 100) if total else 0
        width = max(share, 2) if stage.count else 0
        rows.append(
            f'<div class="sa-pipe-row"><div class="sa-pipe-label">{esc(stage.label)}</div>'
            f'<div class="sa-pipe-track"><span class="sa-pipe-fill" style="width:{width:.1f}%;background:{color}"></span></div>'
            f'<div class="sa-pipe-count">{stage.count} <span class="sa-pipe-pct">{round(share)}%</span></div></div>'
        )
    _md("".join(rows))
