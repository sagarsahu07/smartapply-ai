"""Visual building blocks for the Dashboard home: the hero, three status cards (profile, resume, Gmail) and recent history.

Pure presentation. All text is escaped; icons are small inline SVGs drawn for this app (no images, no downloads).
Every card that looks clickable has a real Streamlit button wired to a real action by views/dashboard.py.
"""

from __future__ import annotations

import streamlit as st

from ui import brand
from ui.application_widgets import email_state_badge_html
from ui.components import esc

_ICONS = {
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "doc": '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c1-4 4-6 8-6s7 2 8 6"/>',
    "stack": '<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 13l9 5 9-5"/>',
    "pencil": '<path d="M4 20l1-4L16 5l3 3L8 19z"/>',
    "send": '<path d="M21 3L10 14M21 3l-7 18-4-7-7-4z"/>',
    "star": '<path d="M12 3l2.6 5.6 6 .7-4.5 4.1 1.2 6L12 16.5 6.7 19.4l1.2-6L3.4 9.3l6-.7z"/>',
    "check": '<path d="M5 12l4 4 10-10"/>',
}


def icon(name: str, size: int = 22) -> str:
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_ICONS[name]}</svg>'
    )


_CSS = """
.st-key-sa-hero{background:linear-gradient(120deg,#312E81 0%,#4F46E5 55%,#7C3AED 100%);border-radius:1.5rem;padding:2rem 2.25rem;box-shadow:0 18px 40px -18px rgba(79,70,229,.55);position:relative;overflow:hidden}
.st-key-sa-hero:before{content:"";position:absolute;right:-60px;top:-80px;width:280px;height:280px;border-radius:50%;background:radial-gradient(circle,rgba(255,255,255,.18),rgba(255,255,255,0) 70%)}
.sa-hero-grid{display:flex;align-items:center;justify-content:space-between;gap:2rem;position:relative}
.sa-hero-eyebrow{display:inline-block;font-size:.8rem;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:#C7D2FE;margin-bottom:.4rem}
.st-key-sa-hero .sa-hero-h{font-size:2.35rem;line-height:1.15;font-weight:800;letter-spacing:-.02em;color:#fff!important;margin:0 0 .75rem;padding:0}
.st-key-sa-hero .sa-hero-p{color:#E0E7FF!important;font-size:1.05rem;line-height:1.55;max-width:36rem;margin:0}
.sa-hero-art{flex:none;width:230px;max-width:34%}
.st-key-sa-hero [data-testid="stHorizontalBlock"]{margin-top:1.2rem}
.st-key-sa-hero button{min-height:2.9rem;font-weight:650;border-radius:.8rem}
.st-key-sa-hero [data-testid="stBaseButton-primary"]{background:#fff;color:#312E81;border:0;box-shadow:0 6px 16px rgba(15,23,42,.2)}
.st-key-sa-hero [data-testid="stBaseButton-primary"]:hover{background:#EEF2FF}
.st-key-sa-hero [data-testid="stBaseButton-secondary"]{background:rgba(255,255,255,.1);color:#fff;border:1px solid rgba(255,255,255,.55)}
.st-key-sa-hero [data-testid="stBaseButton-secondary"]:hover{background:rgba(255,255,255,.2)}
.sa-sec-title{font-size:1.15rem;font-weight:750;letter-spacing:-.01em;color:var(--sa-text);margin:1.6rem 0 .15rem}
.sa-sec-sub{color:var(--sa-text-muted);font-size:.92rem;margin:0 0 .8rem}
[class*="st-key-sa-st-"]{background:var(--sa-surface);border:1px solid var(--sa-border);border-radius:1.1rem;padding:1.1rem 1.1rem .8rem;box-shadow:0 1px 2px rgba(15,23,42,.05)}
.sa-st-icon{width:2.6rem;height:2.6rem;border-radius:.8rem;display:flex;align-items:center;justify-content:center;background:var(--sa-primary-soft);color:var(--sa-primary);margin-bottom:.7rem}
.sa-st-title{font-weight:700;color:var(--sa-text);margin:.15rem 0 .1rem}
.sa-st-text{color:var(--sa-text-muted);font-size:.88rem;min-height:2.7rem;margin-bottom:.5rem;overflow-wrap:anywhere}
.sa-chip{display:inline-block;font-size:.72rem;font-weight:700;padding:.12rem .55rem;border-radius:999px}
.sa-chip-ok{background:var(--sa-success-soft);color:var(--sa-success)}
.sa-chip-todo{background:var(--sa-warning-soft);color:var(--sa-warning)}
.sa-chip-info{background:var(--sa-primary-soft);color:var(--sa-primary)}
.sa-act{display:grid;grid-template-columns:minmax(0,2.2fr) minmax(0,1fr) minmax(0,1.3fr);gap:.75rem;align-items:center}
.sa-act-title{font-weight:700;color:var(--sa-text);overflow-wrap:anywhere}
.sa-act-sub{color:var(--sa-text-muted);font-size:.85rem;overflow-wrap:anywhere}
.sa-act-date{color:var(--sa-text-subtle);font-size:.88rem}
[class*="st-key-sa-act-"]{background:var(--sa-surface);border:1px solid var(--sa-border);border-radius:1rem;padding:.7rem 1rem;margin-bottom:.55rem}
[class*="st-key-sa-act-"]:hover{border-color:#C7D2FE}
.st-key-sa-empty{background:linear-gradient(180deg,#F5F3FF 0%,#fff 100%);border:1px dashed #C7D2FE;border-radius:1.25rem;padding:1.75rem 1rem;text-align:center}
.sa-empty-art{width:170px;margin:0 auto .5rem;display:block}
.sa-empty-h{font-size:1.25rem;font-weight:750;color:var(--sa-text);margin:.25rem 0}
.sa-empty-p{color:var(--sa-text-muted);max-width:30rem;margin:0 auto .75rem}
@media (max-width:900px){.sa-hero-art{display:none}.sa-act{grid-template-columns:1fr}}
@media (max-width:640px){.sa-hero-h{font-size:1.65rem}.st-key-sa-hero{padding:1.4rem 1.2rem}}
"""

_HERO_ART = """
<svg class="sa-hero-art" viewBox="0 0 240 190" role="img" aria-label="A resume and a job posting turned into an email by AI">
<rect x="8" y="28" width="86" height="112" rx="10" fill="#fff" opacity=".95"/>
<rect x="20" y="44" width="34" height="6" rx="3" fill="#6366F1"/><rect x="20" y="58" width="60" height="5" rx="2.5" fill="#C7D2FE"/>
<rect x="20" y="70" width="52" height="5" rx="2.5" fill="#E0E7FF"/><rect x="20" y="86" width="60" height="5" rx="2.5" fill="#C7D2FE"/>
<rect x="20" y="98" width="44" height="5" rx="2.5" fill="#E0E7FF"/><rect x="20" y="114" width="56" height="5" rx="2.5" fill="#C7D2FE"/>
<circle cx="116" cy="84" r="17" fill="#FDE68A"/><path d="M116 72l3 8 8 3-8 3-3 8-3-8-8-3 8-3z" fill="#F59E0B"/>
<path d="M98 84h-4M138 84h6" stroke="#fff" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="1 6"/>
<rect x="146" y="52" width="86" height="64" rx="10" fill="#fff"/>
<path d="M146 62l43 30 43-30" fill="none" stroke="#7C3AED" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
<rect x="160" y="100" width="40" height="5" rx="2.5" fill="#DDD6FE"/>
<path d="M196 150l24-12-8 24-6-9z" fill="#C7D2FE"/><circle cx="30" cy="162" r="4" fill="#A5B4FC"/><circle cx="226" cy="30" r="3" fill="#A5B4FC"/>
</svg>
"""

_EMPTY_ART = """
<svg class="sa-empty-art" viewBox="0 0 170 120" role="img" aria-label="An empty folder with an email">
<rect x="25" y="30" width="120" height="76" rx="10" fill="#EDE9FE"/><path d="M25 42a8 8 0 0 1 8-8h30l10 10h64a8 8 0 0 1 8 8v54a8 8 0 0 1-8 8H33a8 8 0 0 1-8-8z" fill="#C4B5FD"/>
<rect x="45" y="22" width="80" height="56" rx="8" fill="#fff" stroke="#A78BFA" stroke-width="2"/>
<path d="M45 32l40 28 40-28" fill="none" stroke="#7C3AED" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M138 14l3 7 7 3-7 3-3 7-3-7-7-3 7-3z" fill="#FDE68A"/>
</svg>
"""


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_css() -> None:
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


def hero_html(first_name: str) -> str:
    eyebrow = f"Welcome back, {first_name}" if first_name else "Welcome to SmartApply AI"
    return (
        f'<div class="sa-hero-grid"><div><div style="margin-bottom:1rem">{brand.logo_html("white", 34)}</div>'
        f'<span class="sa-hero-eyebrow">{esc(eyebrow)}</span>'
        '<h1 class="sa-hero-h">Your Next Career Opportunity Starts Here.</h1>'
        '<p class="sa-hero-p">SmartApply AI turns your profile, resume and a job description into a personalized '
        "application email in seconds. You review and edit every email, and nothing is sent until you confirm.</p></div>"
        f"{_HERO_ART}</div>"
    )


def section(title: str, subtitle: str = "") -> None:
    sub = f'<p class="sa-sec-sub">{esc(subtitle)}</p>' if subtitle else ""
    _md(f'<div class="sa-sec-title">{esc(title)}</div>{sub}')


def status_card_html(icon_name: str, title: str, text: str, chip: str, chip_kind: str) -> str:
    """One of the three status cards (profile, resume, Gmail). chip_kind: ok | todo | info."""
    return (
        f'<div class="sa-st-icon">{icon(icon_name)}</div>'
        f'<span class="sa-chip sa-chip-{chip_kind}">{esc(chip)}</span>'
        f'<div class="sa-st-title">{esc(title)}</div><div class="sa-st-text">{esc(text)}</div>'
    )


def activity_html(role: str, company: str, recruiter: str, date_text: str, email_state: str) -> str:
    """One history row: job title at company, recruiter email, application date and the email's status."""
    return (
        f'<div class="sa-act"><div><div class="sa-act-title">{esc(role)} at {esc(company)}</div>'
        f'<div class="sa-act-sub">{esc(recruiter)}</div></div>'
        f'<div class="sa-act-date">{esc(date_text)}</div><div>{email_state_badge_html(email_state)}</div></div>'
    )


def empty_art() -> str:
    return _EMPTY_ART
