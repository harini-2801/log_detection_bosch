"""Look and feel: styles, cards and charts. Text from logs is always escaped before HTML."""

from html import escape

import altair as alt
import pandas as pd
import streamlit as st

BLUE, MUTED = "#338ced", "#7d7d7d"
INK, INK_2, GRID = "#efefef", "#9c9c9c", "#303030"
GOOD, WARNING, SERIOUS, CRITICAL = "#0aac23", "#fbb315", "#f18a59", "#dc3c3d"
SEVERITY_COLORS = {"TRACE": MUTED, "DEBUG": MUTED, "INFO": BLUE, "WARNING": WARNING,
                   "ERROR": SERIOUS, "CRITICAL": CRITICAL, "FATAL": CRITICAL, "(none)": MUTED}
SEVERITY_ORDER = list(SEVERITY_COLORS)
STATUS = {"APPROVED": (GOOD, "✓"), "NEEDS_REVIEW": (WARNING, "!"), "REJECTED": (CRITICAL, "✕")}

CSS = """
<style>
.block-container {padding-top: 2.2rem; max-width: 1320px;}
.hero {border:1px solid rgba(255,255,255,.10); border-radius:16px; padding:22px 26px; margin-bottom:18px;
       background:linear-gradient(120deg,#101b2e 0%,#16365c 55%,#1b64be 130%);}
.hero h1 {font-size:1.65rem; margin:0; padding:0; color:#fff;}
.hero p {margin:6px 0 0; color:#c9dcf5; font-size:.95rem;}
.cards {display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:12px; margin:4px 0 18px;}
.card {background:#191919; border:1px solid rgba(255,255,255,.10); border-radius:14px; padding:14px 16px;}
.card .label {color:#9c9c9c; font-size:.76rem; text-transform:uppercase; letter-spacing:.06em;}
.card .value {color:#efefef; font-size:1.75rem; font-weight:650; line-height:1.25; margin-top:4px;}
.card .note {color:#9c9c9c; font-size:.8rem;}
.flow {display:flex; flex-wrap:wrap; gap:8px; margin:4px 0 20px; align-items:stretch;}
.step {flex:1 1 130px; background:#191919; border:1px solid rgba(255,255,255,.10);
       border-top:3px solid #338ced; border-radius:10px; padding:10px 12px;}
.step b {display:block; color:#efefef; font-size:.86rem;}
.step span {color:#9c9c9c; font-size:.78rem;}
.badge {display:inline-block; border-radius:999px; padding:3px 12px; font-size:.82rem; font-weight:650;
        border:1px solid; color:#efefef;}
.section {color:#efefef; font-size:1.02rem; font-weight:650; margin:14px 0 6px;}
</style>
"""


def html(markup: str):
    st.markdown(markup, unsafe_allow_html=True)


def hero(title: str, subtitle: str):
    html(f'<div class="hero"><h1>{escape(title)}</h1><p>{escape(subtitle)}</p></div>')


def section(title: str, caption: str = ""):
    html(f'<div class="section">{escape(title)}</div>')
    if caption:
        st.caption(caption)


def cards(items):
    """items: (label, value, note)"""
    body = "".join(
        f'<div class="card"><div class="label">{escape(str(label))}</div>'
        f'<div class="value">{escape(str(value))}</div>'
        f'<div class="note">{escape(str(note))}</div></div>' for label, value, note in items)
    html(f'<div class="cards">{body}</div>')


def flow(steps):
    """steps: (title, detail)"""
    body = "".join(f'<div class="step"><b>{i}. {escape(t)}</b><span>{escape(str(d))}</span></div>'
                   for i, (t, d) in enumerate(steps, 1))
    html(f'<div class="flow">{body}</div>')


def badge(status: str):
    color, icon = STATUS.get(status, (MUTED, "?"))
    html(f'<span class="badge" style="border-color:{color};background:{color}26">'
         f'{icon} {escape(status)}</span>')


def bars(rows, label: str, value: str, order=None, colors=None, percent=False):
    """Horizontal bars with the value printed at the end of each, so tiny ones stay readable."""
    if not rows:
        st.info("Nothing to show.")
        return
    frame = pd.DataFrame(rows)
    frame["text"] = [f"{v:.1%}" if percent else f"{v:,.0f}" for v in frame[value]]
    top = float(frame[value].max()) or 1.0
    sort = [x for x in order if x in set(frame[label])] if order else None
    base = alt.Chart(frame).encode(
        y=alt.Y(f"{label}:N", sort=sort or "-x", title=None,
                axis=alt.Axis(labelLimit=260, labelColor=INK_2, ticks=False, domainColor=GRID)),
        x=alt.X(f"{value}:Q", title=None, axis=None, scale=alt.Scale(domain=[0, top * 1.22])),
        tooltip=[alt.Tooltip(f"{label}:N", title=label), alt.Tooltip("text:N", title=value)],
    )
    color = (alt.Color(f"{label}:N", legend=None, scale=alt.Scale(
        domain=list(colors), range=list(colors.values()))) if colors else alt.value(BLUE))
    chart = (base.mark_bar(height=16, cornerRadiusEnd=4).encode(color=color)
             + base.mark_text(align="left", dx=6, color=INK).encode(text="text:N"))
    st.altair_chart(chart.properties(height=max(len(frame) * 30, 60), background="transparent")
                    .configure_view(stroke=None), theme=None, width="stretch")


def table(rows, **options):
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True, **options)
