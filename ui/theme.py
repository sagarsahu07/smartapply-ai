"""SmartApply AI design system.

Single source of truth for colors, spacing, radius, typography, and status
colors. Tokens become CSS variables (--sa-*) so every page and component
shares the same look. Uses system fonts (no downloads) and no heavy animation.
"""

from __future__ import annotations

import streamlit as st

COLORS = {
    "primary": "#4F46E5",
    "primary_hover": "#4338CA",
    "primary_soft": "#EEF2FF",
    "violet_soft": "#F5F3FF",
    "accent": "#7C3AED",
    "ink": "#1E1B4B",
    "text": "#0F172A",
    "text_subtle": "#475569",
    "text_muted": "#64748B",
    "bg": "#F7F7FC",
    "surface": "#FFFFFF",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "success": "#15803D",
    "success_soft": "#DCFCE7",
    "warning": "#B45309",
    "warning_soft": "#FEF3C7",
    "danger": "#B91C1C",
    "danger_soft": "#FEE2E2",
    "info": "#4338CA",
    "info_soft": "#E0E7FF",
}

SPACING = {"xs": "0.25rem", "sm": "0.5rem", "md": "1rem", "lg": "1.5rem", "xl": "2rem"}
RADIUS = {"sm": "0.5rem", "md": "0.75rem", "lg": "1rem", "xl": "1.25rem"}
SHADOW = {
    "sm": "0 1px 2px rgba(15,23,42,.06)",
    "md": "0 6px 16px rgba(15,23,42,.08)",
}
FONT_STACK = (
    '-apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, '
    '"Helvetica Neue", Arial, sans-serif'
)

# Application status -> (background, text color)
STATUS_STYLES = {
    "Draft": ("#F1F5F9", "#475569"),
    "Sent": ("#E0E7FF", "#4338CA"),
    "Follow-up": ("#FEF3C7", "#B45309"),
    "Interview": ("#EDE9FE", "#6D28D9"),
    "Selected": ("#DCFCE7", "#15803D"),
    "Rejected": ("#FEE2E2", "#B91C1C"),
}
DEFAULT_STATUS_STYLE = ("#F1F5F9", "#475569")


def _root_variables() -> str:
    pairs = [f"--sa-{name.replace('_', '-')}:{value}" for name, value in COLORS.items()]
    pairs += [f"--sa-space-{name}:{value}" for name, value in SPACING.items()]
    pairs += [f"--sa-radius-{name}:{value}" for name, value in RADIUS.items()]
    pairs += [f"--sa-shadow-{name}:{value}" for name, value in SHADOW.items()]
    pairs.append(f"--sa-font:{FONT_STACK}")
    return ":root{" + ";".join(pairs) + "}"


# One rule per line; build_css() minifies it.
_BASE_CSS = """
.stApp{background:var(--sa-bg);font-family:var(--sa-font);color:var(--sa-text)}
.block-container{max-width:1120px;padding:2rem 1.5rem 4rem}
#MainMenu,footer{visibility:hidden}
[data-testid="stHeader"]{background:transparent}
[data-testid="stSidebar"]{background:var(--sa-surface);border-right:1px solid var(--sa-border)}
[data-testid="stSidebarNavLink"]{border-radius:var(--sa-radius-md);font-weight:500}
[data-testid="stSidebarNavLink"][aria-current="page"]{background:var(--sa-primary-soft);color:var(--sa-primary);font-weight:600}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"]{border-radius:var(--sa-radius-md);font-weight:600;padding:.5rem .75rem;color:var(--sa-text-subtle);transition:background .15s}
[data-testid="stSidebar"] [class*="st-key-nav"]{margin-bottom:-.35rem}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"]:hover{background:var(--sa-violet-soft);color:var(--sa-ink)}
[data-testid="stSidebar"] [class*="st-key-navact-"] [data-testid="stPageLink-NavLink"]{background:linear-gradient(90deg,#E0E7FF,#F5F3FF);color:#3730A3;box-shadow:inset 3px 0 0 var(--sa-accent)}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"] p{font-size:.92rem}
.sa-side-title{display:flex;justify-content:space-between;align-items:baseline;margin:1.1rem .5rem .3rem;font-size:.7rem;font-weight:800;letter-spacing:.09em;text-transform:uppercase;color:var(--sa-text-muted)}
.sa-side-title span{font-weight:600;letter-spacing:0;text-transform:none;color:var(--sa-accent)}
.sa-side-spacer{height:1rem}
.sa-wf{list-style:none;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.6rem;padding:0;margin:0 0 1.25rem}
.sa-wf .sa-wf-step{padding:.6rem .8rem!important;margin:0!important;display:flex;gap:.55rem;align-items:center;border:1px solid var(--sa-border);border-radius:var(--sa-radius-md);background:var(--sa-surface);font-weight:600;font-size:.85rem;color:var(--sa-text-muted)}
.sa-wf-dot{width:1.5rem;height:1.5rem;border-radius:50%;display:flex;align-items:center;justify-content:center;background:var(--sa-border);color:var(--sa-text-subtle);font-size:.78rem;font-weight:700;flex:none}
.sa-wf-label{overflow-wrap:anywhere;line-height:1.2}
.sa-wf-current{border-color:var(--sa-primary);color:var(--sa-ink);box-shadow:0 0 0 3px rgba(79,70,229,.12)}
.sa-wf-current .sa-wf-dot{background:var(--sa-primary);color:#fff}
.sa-wf-done{color:var(--sa-success);border-color:#BBF7D0;background:#F7FEF9}
.sa-wf-done .sa-wf-dot{background:var(--sa-success);color:#fff}
h1,h2,h3{color:var(--sa-text);letter-spacing:-.01em}
[data-testid="stWidgetLabel"] p{font-weight:600;font-size:.875rem;color:var(--sa-text-subtle)}
.stButton button,.stFormSubmitButton button,[data-testid="stPopover"] button{border-radius:var(--sa-radius-md);font-weight:600;padding:.5rem 1.1rem;transition:background .15s,box-shadow .15s,border-color .15s}
.stButton button:hover,.stFormSubmitButton button:hover{box-shadow:var(--sa-shadow-md)}
[data-baseweb="input"],[data-baseweb="textarea"],[data-baseweb="select"]>div{border-radius:var(--sa-radius-md)!important}
[data-testid="stForm"]{border:0;padding:0;background:transparent}
[data-testid="stFileUploaderDropzone"]{border:2px dashed var(--sa-border-strong);background:var(--sa-primary-soft);border-radius:var(--sa-radius-lg);padding:1.5rem}
[data-testid="stFileUploaderDropzone"]:hover{border-color:var(--sa-primary)}
div[class*="st-key-sa-card"]{background:var(--sa-surface);border:1px solid var(--sa-border);border-radius:var(--sa-radius-lg);padding:1.25rem;box-shadow:var(--sa-shadow-sm)}
div[class*="st-key-sa-card-danger"]{border-color:#FECACA}
div[class*="st-key-sa-center"]{align-items:center}
.sa-page-header{margin-bottom:1.25rem}
.sa-page-title{font-size:1.75rem;font-weight:700;line-height:1.2;color:var(--sa-text)}
.sa-page-subtitle{margin:.35rem 0 0;color:var(--sa-text-muted);font-size:1rem}
.sa-section-title{font-size:1.05rem;font-weight:650;color:var(--sa-text)}
.sa-section-desc{font-size:.875rem;color:var(--sa-text-muted);margin:.2rem 0 .5rem}
.sa-block-title{font-weight:650;font-size:1rem;color:var(--sa-text)}
.sa-meta{color:var(--sa-text-muted);font-size:.85rem}
.sa-hero{background:linear-gradient(135deg,#312E81,var(--sa-primary) 55%,var(--sa-accent));border-radius:var(--sa-radius-xl);padding:1.75rem;box-shadow:var(--sa-shadow-md)}
.sa-hero,.sa-hero *{color:#fff}
.sa-hero-brand{display:flex;align-items:center;gap:.6rem;font-weight:700;font-size:1.1rem}
.sa-hero-logo{width:2rem;height:2rem;border-radius:.6rem;background:rgba(255,255,255,.22);display:flex;align-items:center;justify-content:center}
.sa-hero-title{font-size:1.55rem;font-weight:700;line-height:1.25;margin:1rem 0 .4rem}
.sa-hero-text{opacity:.92;font-size:.95rem;max-width:34rem}
.sa-user{display:flex;gap:.75rem;align-items:center}
.sa-avatar{width:2.5rem;height:2.5rem;border-radius:50%;background:var(--sa-primary);color:#fff;font-weight:700;display:flex;align-items:center;justify-content:center;flex:none}
.sa-user-name{font-weight:650;line-height:1.2}
.sa-user-email{font-size:.8rem;color:var(--sa-text-muted);word-break:break-all}
.sa-progress-head{display:flex;justify-content:space-between;font-size:.85rem;margin:.75rem 0 .35rem;color:var(--sa-text-subtle)}
.sa-progress{height:.5rem;border-radius:999px;background:var(--sa-border);overflow:hidden}
.sa-progress>span{display:block;height:100%;background:var(--sa-primary);border-radius:999px}
.sa-stat{background:var(--sa-surface);border:1px solid var(--sa-border);border-radius:var(--sa-radius-lg);padding:1.1rem 1.25rem;box-shadow:var(--sa-shadow-sm)}
.sa-stat-top{display:flex;align-items:center;justify-content:space-between;gap:.5rem}
.sa-stat-label{font-size:.75rem;font-weight:600;color:var(--sa-text-muted);text-transform:uppercase;letter-spacing:.04em}
.sa-stat-icon{width:2rem;height:2rem;border-radius:.6rem;background:var(--sa-primary-soft);display:flex;align-items:center;justify-content:center}
.sa-stat-value{font-size:2rem;font-weight:700;margin-top:.5rem;line-height:1.1}
.sa-stat-hint{font-size:.8rem;color:var(--sa-text-muted);margin-top:.25rem}
.sa-badge{display:inline-flex;align-items:center;gap:.35rem;padding:.2rem .65rem;border-radius:999px;font-size:.75rem;font-weight:600;white-space:nowrap}
.sa-badge::before{content:"";width:.4rem;height:.4rem;border-radius:50%;background:currentColor}
.sa-badge-neutral{background:#F1F5F9;color:#475569}
.sa-badge-success{background:var(--sa-success-soft);color:var(--sa-success)}
.sa-badge-warning{background:var(--sa-warning-soft);color:var(--sa-warning)}
.sa-badge-danger{background:var(--sa-danger-soft);color:var(--sa-danger)}
.sa-badge-info{background:var(--sa-info-soft);color:var(--sa-info)}
.sa-empty{text-align:center;padding:2rem 1rem;border:1px dashed var(--sa-border-strong);border-radius:var(--sa-radius-lg);background:var(--sa-surface);margin-bottom:.75rem}
.sa-empty-title{font-weight:650;font-size:1.05rem}
.sa-empty-desc{color:var(--sa-text-muted);font-size:.9rem;margin-top:.25rem}
.sa-notice{display:flex;gap:.75rem;align-items:flex-start;padding:.8rem 1rem;border-radius:var(--sa-radius-md);border:1px solid;font-size:.9rem;margin:.25rem 0 .5rem}
.sa-notice-title{font-weight:650}
.sa-notice-mark{width:1.25rem;height:1.25rem;border-radius:50%;border:2px solid currentColor;font-size:.75rem;font-weight:800;line-height:1;display:flex;align-items:center;justify-content:center;flex:none;margin-top:.1rem}
.sa-notice ul{margin:.3rem 0 0;padding-left:1.1rem}
.sa-notice-success{background:var(--sa-success-soft);color:var(--sa-success);border-color:#BBF7D0}
.sa-notice-error{background:var(--sa-danger-soft);color:var(--sa-danger);border-color:#FECACA}
.sa-notice-warning{background:var(--sa-warning-soft);color:var(--sa-warning);border-color:#FDE68A}
.sa-notice-info{background:var(--sa-info-soft);color:var(--sa-info);border-color:#BFDBFE}
.sa-loading{display:flex;gap:.9rem;align-items:center;padding:1rem 1.25rem;border:1px solid var(--sa-border);border-radius:var(--sa-radius-lg);background:var(--sa-surface)}
.sa-spinner{width:1.25rem;height:1.25rem;border:3px solid var(--sa-primary-soft);border-top-color:var(--sa-primary);border-radius:50%;animation:sa-spin .8s linear infinite;flex:none}
@keyframes sa-spin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.sa-spinner{animation:none}}
.sa-disabled-hint{color:var(--sa-text-muted);font-size:.85rem}
.sa-row{display:flex;gap:1rem;align-items:center;justify-content:space-between;flex-wrap:wrap;padding:.85rem 1rem;border:1px solid var(--sa-border);border-radius:var(--sa-radius-md);background:var(--sa-surface);margin-bottom:.5rem}
.sa-row-title{font-weight:600}
.sa-file{display:flex;gap:.9rem;align-items:center;margin-bottom:.8rem}
.sa-file-icon{width:2.75rem;height:2.75rem;border-radius:.75rem;background:var(--sa-primary-soft);color:var(--sa-primary);display:flex;align-items:center;justify-content:center;font-size:.7rem;font-weight:800;letter-spacing:.04em;flex:none}
.sa-file-name{font-weight:650;display:flex;gap:.5rem;align-items:center;flex-wrap:wrap}
.sa-step{display:flex;gap:.75rem;margin-bottom:.9rem}
.sa-step-num{width:1.5rem;height:1.5rem;border-radius:50%;background:var(--sa-primary-soft);color:var(--sa-primary);font-weight:700;font-size:.8rem;display:flex;align-items:center;justify-content:center;flex:none}
.sa-step-title{font-weight:600;font-size:.9rem}
button:focus-visible,a:focus-visible,[data-baseweb="input"]:focus-within,[data-baseweb="textarea"]:focus-within{outline:2px solid var(--sa-primary)!important;outline-offset:2px}
[data-testid="stSidebarNavLink"]:hover{background:var(--sa-primary-soft)}
.sa-row-title,.sa-file-name,.sa-user-name{overflow-wrap:anywhere}
@media (max-width:900px){.sa-row{flex-direction:column;align-items:flex-start}}
@media (max-width:760px){.sa-wf{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:640px){.block-container{padding:1.25rem 1rem 3rem}.sa-page-title{font-size:1.4rem}.sa-stat-value{font-size:1.6rem}.sa-hero{padding:1.25rem}.sa-hero-title{font-size:1.3rem}}
"""


def build_css() -> str:
    css = _root_variables() + _BASE_CSS
    return "".join(line.strip() for line in css.splitlines())


def inject_theme() -> None:
    """Inject the design system CSS. Call once per run from app.py."""
    st.markdown(f"<style>{build_css()}</style>", unsafe_allow_html=True)
