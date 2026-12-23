"""Shared chart colours and styling, so every page reads as one system.

Use the roles, not raw hex. Categorical slots are taken in order and never
cycled; scatter plots use at most the first three. Magnitude uses `sequential`,
better/worse uses `diverging`. Pair a status colour with words, never alone.
"""
from __future__ import annotations

import plotly.graph_objects as go
import streamlit as st

THEMES = {
    "light": {
        "surface": "#ffffff", "ink": "#191919", "muted": "#666666",
        "grid": "#e7e7e7", "axis": "#c2c2c2", "middle": "#efefef",
        "series": ["#257de0", "#f47230", "#00b894", "#f2a600",
                   "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
    },
    "dark": {
        "surface": "#191919", "ink": "#efefef", "muted": "#9c9c9c",
        "grid": "#303030", "axis": "#474747", "middle": "#383838",
        "series": ["#338ced", "#e76624", "#00a888", "#d28e05",
                   "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
    },
}
STATUS = {"good": "#0aac23", "warning": "#fbb315",
          "serious": "#f18a59", "critical": "#dc3c3d"}
BLUES = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def mode():
    """'light' or 'dark', following the viewer's Streamlit theme."""
    return "dark" if st.context.theme.type == "dark" else "light"


def theme(name=None):
    return THEMES[name or mode()]


def _scale(colors):
    return [[i / (len(colors) - 1), c] for i, c in enumerate(colors)]


def sequential(name=None):
    """Near zero recedes into the surface, in either mode."""
    return _scale(BLUES[::-1] if (name or mode()) == "dark" else BLUES)


def diverging(name=None):
    """Red for worse, grey for no difference, blue for better."""
    t = theme(name)
    return _scale([t["series"][7], t["middle"], t["series"][0]])


def style(fig, x="", y="", height=360, name=None):
    """Apply the house style. Both axes need a title that says the unit."""
    t = theme(name)
    axis = dict(gridcolor=t["grid"], linecolor=t["axis"], zerolinecolor=t["axis"],
                tickfont_color=t["muted"], title_font_color=t["muted"], automargin=True)
    fig.update_layout(
        height=height, margin=dict(l=8, r=16, t=24, b=8), barcornerradius=4,
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, color=t["ink"], size=13), colorway=t["series"],
        hoverlabel=dict(bgcolor=t["surface"], bordercolor=t["axis"],
                        font=dict(family=FONT, color=t["ink"])),
        legend=dict(orientation="h", y=1.08, x=0, font_color=t["muted"]))
    fig.update_xaxes(title_text=x, **axis)
    fig.update_yaxes(title_text=y, **axis)
    return fig


def ranked_bars(labels, values, unit, hover=None, name=None):
    """Horizontal bars, largest on top, each labelled with its value."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    pick = lambda xs: [xs[i] for i in order]                      # noqa: E731
    fig = go.Figure(go.Bar(
        x=pick(values), y=pick(labels), orientation="h", width=0.6,
        marker_color=theme(name)["series"][0],
        text=[f"{v:.2f}" for v in pick(values)], textposition="outside",
        cliponaxis=False, customdata=pick(hover or [""] * len(values)),
        hovertemplate="<b>%{y}</b><br>%{x:.2f} " + unit + "%{customdata}<extra></extra>"))
    style(fig, x=unit.capitalize(), height=60 + 28 * len(values), name=name)
    return fig.update_yaxes(showgrid=False)


def show(fig, key=None):
    # theme=None: Streamlit's own theme would override the colours above
    st.plotly_chart(fig, theme=None, key=key, config={"displayModeBar": False})
