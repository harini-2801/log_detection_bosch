"""Look and feel: styles, cards and charts. Text from logs is always escaped before HTML."""

from html import escape

import altair as alt
import pandas as pd
import streamlit as st

# Categorical hues, in a fixed order checked for colour-blind separation on SURFACE.
BLUE, ORANGE, AQUA, YELLOW, MAGENTA = "#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b"
VIOLET = "#9887ef"
HUES = [BLUE, ORANGE, AQUA, YELLOW, MAGENTA]
MUTED, SURFACE = "#7d7d7d", "#151827"
INK, INK_2, GRID = "#efefef", "#a4a8bd", "#2b2f45"
GOOD, WARNING, SERIOUS, CRITICAL = "#0aac23", "#fbb315", "#f18a59", "#dc3c3d"
SEVERITY_COLORS = {"TRACE": MUTED, "DEBUG": MUTED, "INFO": BLUE, "WARNING": WARNING,
                   "ERROR": SERIOUS, "CRITICAL": CRITICAL, "FATAL": CRITICAL, "(none)": MUTED}
SEVERITY_ORDER = list(SEVERITY_COLORS)
STATUS = {"APPROVED": (GOOD, "✓"), "NEEDS_REVIEW": (WARNING, "!"), "REJECTED": (CRITICAL, "✕")}
LEVELS = {"high": (CRITICAL, "▲"), "medium": (SERIOUS, "◆"), "low": (WARNING, "●")}

# A detector keeps its colour everywhere, whatever is filtered out.
DETECTORS = {"zscore": ("Spike (Z-score)", BLUE, "📈"),
             "rare_template": ("New or rare template", ORANGE, "✨"),
             "timing": ("Slow VM step", AQUA, "⏱️"),
             "isoforest": ("Isolation Forest", YELLOW, "🌲"),
             "severity_rule": ("FATAL / CRITICAL rule", MAGENTA, "🚨")}

CSS = """
<style>
.stApp {background:
  radial-gradient(900px 500px at 8% -5%, rgba(152,135,239,.20), transparent 60%),
  radial-gradient(900px 500px at 100% 0%, rgba(0,168,136,.14), transparent 60%),
  radial-gradient(900px 600px at 70% 110%, rgba(226,77,139,.12), transparent 60%), #0d0f1a;}
[data-testid="stSidebar"] {background:linear-gradient(185deg,#221a45 0%,#151827 45%,#0f2a2c 100%);}
[data-testid="stHeader"] {background:transparent;}
.block-container {padding-top: 2.2rem; max-width: 1320px;}
.brand {font-size:1.7rem; font-weight:800; margin:0;
        background:linear-gradient(90deg,#9887ef,#e24d8b 50%,#f2a600);
        -webkit-background-clip:text; background-clip:text; color:transparent;}
.hero {position:relative; overflow:hidden; border-radius:20px; padding:24px 28px; margin-bottom:18px;
       background:linear-gradient(115deg,#3b2a8c 0%,#1b64be 45%,#007a68 100%);
       box-shadow:0 10px 34px rgba(59,42,140,.35);}
.hero:after {content:""; position:absolute; right:-60px; top:-90px; width:300px; height:300px;
       border-radius:50%; background:radial-gradient(circle,rgba(226,77,139,.55),transparent 68%);}
.hero h1 {font-size:1.75rem; margin:0; padding:0; color:#fff; position:relative; z-index:1;}
.hero p {margin:6px 0 0; color:#e3ecff; font-size:.96rem; position:relative; z-index:1;}
.cards {display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin:4px 0 18px;}
.card {border-radius:16px; padding:14px 16px; border:1px solid rgba(255,255,255,.10);
       border-top:4px solid var(--c); transition:transform .15s ease;
       background:linear-gradient(165deg, color-mix(in srgb, var(--c) 24%, #151827), #151827 75%);}
.card:hover {transform:translateY(-3px);}
.card .label {color:#c3c7da; font-size:.74rem; text-transform:uppercase; letter-spacing:.07em;}
.card .value {color:#fff; font-size:1.8rem; font-weight:700; line-height:1.25; margin-top:4px;}
.card .note {color:#a4a8bd; font-size:.8rem;}
.flow {display:flex; flex-wrap:wrap; gap:8px; margin:4px 0 20px; align-items:stretch;}
.step {flex:1 1 130px; border:1px solid rgba(255,255,255,.10); border-top:4px solid var(--c);
       border-radius:12px; padding:10px 12px;
       background:linear-gradient(180deg, color-mix(in srgb, var(--c) 18%, #151827), #151827);}
.step b {display:block; color:#fff; font-size:.86rem;}
.step span {color:#b4b8cc; font-size:.78rem;}
.badge {display:inline-block; border-radius:999px; padding:3px 12px; font-size:.82rem; font-weight:650;
        border:1px solid; color:#efefef; margin:0 6px 6px 0;}
.section {color:#fff; font-size:1.06rem; font-weight:700; margin:18px 0 8px;
          border-left:5px solid #9887ef; padding-left:10px;}
.signal {border-radius:14px; padding:12px 16px; margin:10px 0 4px; border-left:6px solid var(--c);
         background:linear-gradient(90deg, color-mix(in srgb, var(--c) 20%, #151827), #151827);}
.signal b {color:#fff;} .signal p {margin:4px 0 0; color:#d5d8ea; font-size:.9rem;}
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
    """items: (label, value, note) or (label, value, note, colour)"""
    body = "".join(
        f'<div class="card" style="--c:{rest[0] if rest else HUES[i % len(HUES)]}">'
        f'<div class="label">{escape(str(label))}</div>'
        f'<div class="value">{escape(str(value))}</div>'
        f'<div class="note">{escape(str(note))}</div></div>'
        for i, (label, value, note, *rest) in enumerate(items))
    html(f'<div class="cards">{body}</div>')


def flow(steps):
    """steps: (title, detail)"""
    body = "".join(
        f'<div class="step" style="--c:{HUES[(i - 1) % len(HUES)]}"><b>{i}. {escape(t)}</b>'
        f'<span>{escape(str(d))}</span></div>' for i, (t, d) in enumerate(steps, 1))
    html(f'<div class="flow">{body}</div>')


def pill(text: str, color: str, icon: str = "") -> str:
    return (f'<span class="badge" style="border-color:{color};background:{color}33">'
            f'{icon} {escape(text)}</span>')


def badge(status: str):
    color, icon = STATUS.get(status, (MUTED, "?"))
    html(pill(status, color, icon))


def signal_card(detector: str, title: str, detail: str):
    color = DETECTORS.get(detector, ("", MUTED, ""))[1]
    html(f'<div class="signal" style="--c:{color}"><b>{escape(title)}</b>'
         f'<p>{escape(detail)}</p></div>')


def detector_scale(names) -> alt.Scale:
    return alt.Scale(domain=[DETECTORS[n][0] for n in names],
                     range=[DETECTORS[n][1] for n in names])


def show(chart):
    """One look for every chart: transparent, recessive grid, readable ink."""
    st.altair_chart(
        chart.properties(background="transparent")
        .configure_view(stroke=None)
        .configure_axis(labelColor=INK_2, titleColor=INK_2, gridColor=GRID, domainColor=GRID,
                        tickColor=GRID, labelLimit=260)
        .configure_legend(labelColor=INK, titleColor=INK_2, orient="top", title=None,
                          labelLimit=220),
        theme=None, width="stretch")


def bars(rows, label: str, value: str, order=None, colors=None, percent=False, color=BLUE):
    """Horizontal bars with the value printed at the end of each, so tiny ones stay readable."""
    if not rows:
        st.info("Nothing to show.")
        return
    frame = pd.DataFrame(rows)
    frame["text"] = [f"{v:.1%}" if percent else f"{v:,.0f}" for v in frame[value]]
    top = float(frame[value].max()) or 1.0
    sort = [x for x in order if x in set(frame[label])] if order else None
    base = alt.Chart(frame).encode(
        y=alt.Y(f"{label}:N", sort=sort or "-x", title=None, axis=alt.Axis(ticks=False)),
        x=alt.X(f"{value}:Q", title=None, axis=None, scale=alt.Scale(domain=[0, top * 1.22])),
        tooltip=[alt.Tooltip(f"{label}:N", title=label), alt.Tooltip("text:N", title=value)],
    )
    paint = (alt.Color(f"{label}:N", legend=None, scale=alt.Scale(
        domain=list(colors), range=list(colors.values()))) if colors else alt.value(color))
    chart = (base.mark_bar(height=16, cornerRadiusEnd=4).encode(color=paint)
             + base.mark_text(align="left", dx=6, color=INK).encode(text="text:N"))
    show(chart.properties(height=max(len(frame) * 30, 60)))


def table(rows, **options):
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True, **options)
