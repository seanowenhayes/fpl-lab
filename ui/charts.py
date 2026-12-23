"""Shared chart colours and styling, so every page reads as one system.

Use the roles, not raw hex. Categorical slots are taken in order and never
cycled; scatter plots use at most the first three. Magnitude uses `sequential`,
better/worse uses `diverging`. Pair a status colour with words, never alone.
"""
from __future__ import annotations

import plotly.graph_objects as go
from plotly.colors import sample_colorscale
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


def pitch(players, bench, changed="Changed", name=None, same="Same place"):
    """A starting XI in rows, goalkeeper at the top, with the bench below.

    Each player is a dict: ``pos`` (1 to 4), ``label``, ``under`` (a second
    line), ``value``, ``hover`` and ``changed``. Changed players get another
    colour and a square. ``changed`` and ``same`` name the two groups in the
    legend. The bench is drawn in the order given.
    """
    t = theme(name)
    rows = [[p for p in players if p["pos"] == pos] for pos in (1, 2, 3, 4)] + [bench]
    spots = [(p, (k + 1) / (len(row) + 1), -y - (0.3 if y == 4 else 0))
             for y, row in enumerate(rows) for k, p in enumerate(row)]
    fig = go.Figure()
    for flag, colour, symbol, legend in ((False, t["series"][0], "circle", same),
                                         (True, t["series"][1], "square", changed)):
        mine = [s for s in spots if bool(s[0].get("changed")) == flag]
        if not mine:
            continue
        xs, ys = [x for _, x, _ in mine], [y for _, _, y in mine]
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="markers+text", name=legend, showlegend=True,
            marker=dict(size=38, symbol=symbol, color=t["surface"],
                        line=dict(color=colour, width=3)),
            text=[f"{p['value']:.1f}" for p, _, _ in mine], textposition="middle center",
            customdata=[p["hover"] for p, _, _ in mine],
            hovertemplate="%{customdata}<extra></extra>"))
        fig.add_trace(go.Scatter(                     # the names, clear of the markers
            x=xs, y=ys, mode="markers+text", showlegend=False, hoverinfo="skip",
            marker=dict(size=38, opacity=0), textposition="bottom center",
            text=[f"{p['label']}<br><span style='color:{t['muted']}'>{p['under']}</span>"
                  for p, _, _ in mine], textfont_size=12))
    style(fig, height=600, name=name)
    fig.update_layout(showlegend=any(s[0].get("changed") for s in spots),
                      legend=dict(y=1.02, yanchor="bottom", itemclick=False,
                                  itemdoubleclick=False))
    fig.add_shape(type="rect", x0=0, x1=1, y0=0.4, y1=-3.75, layer="below",
                  line=dict(color=t["grid"], width=1))
    fig.add_shape(type="rect", x0=0.3, x1=0.7, y0=0.4, y1=-0.65, layer="below",
                  line=dict(color=t["grid"], width=1))
    fig.add_annotation(x=0, y=-3.88, text="Bench, in autosub order", showarrow=False,
                       xanchor="left", font_color=t["muted"])
    fig.update_xaxes(visible=False, range=[0, 1], fixedrange=True)
    fig.update_yaxes(visible=False, range=[-5.0, 0.45], fixedrange=True)
    return fig


def ink_on(value, top, scale):
    """Black or white, whichever reads better on ``value``'s cell colour."""
    share = min(max(value / top, 0.0), 1.0) if top else 0.0
    rgb = sample_colorscale(scale, [share], colortype="tuple")[0]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)
    return "#000000" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.179 else "#ffffff"


def heatmap(rows, columns, values, text, hover, unit, x="", y="", name=None,
            span=None, scale=None, ticks=None):
    """A labelled grid, first row on top. A value of None is drawn as an empty cell.

    It shows magnitudes from zero unless given a ``span`` (lowest, highest) and
    ``scale``. ``ticks`` is a d3 format for the colour bar, such as ".0%"."""
    scale = scale or sequential(name)
    low, top = span or (0, max((v for row in values for v in row if v is not None),
                               default=0) or 1)
    empty = [dict(x=c, y=r, text=s, showarrow=False, font_color=theme(name)["muted"],
                  font_size=12) for r, row, words in zip(rows, values, text)
             for c, v, s in zip(columns, row, words) if v is None]
    text = [["" if v is None else
             f"<span style='color:{ink_on(v - low, top - low, scale)}'>{s}</span>"
             for v, s in zip(row, words)] for row, words in zip(values, text)]
    fig = go.Figure(go.Heatmap(
        x=columns, y=rows, z=values, text=text, customdata=hover,
        texttemplate="%{text}", textfont_size=12, hovertemplate="%{customdata}<extra></extra>",
        colorscale=scale, zmin=low, zmax=top, xgap=2, ygap=2,
        colorbar=dict(title=dict(text=unit, side="right"), outlinewidth=0, thickness=12,
                      tickformat=ticks)))
    style(fig, x=x, y=y, height=90 + 40 * len(rows), name=name)
    fig.update_layout(annotations=empty)
    fig.update_xaxes(showgrid=False, side="top")
    return fig.update_yaxes(showgrid=False, autorange="reversed", title_standoff=16)


def scatter(groups, x, y, name=None):
    """Points in up to three named groups, drawn in the order given.

    Each group is (legend name, rows, highlighted). A row is a dict: ``id``,
    ``x``, ``y``, ``hover`` and an optional ``label`` drawn beside the point.
    ``id`` comes back as ``customdata[0]`` when the chart reports a selection.
    A highlighted group is larger, so it does not rely on colour alone.
    """
    t = theme(name)
    fig = go.Figure()
    for k, (legend, rows, big) in enumerate(groups):
        fig.add_trace(go.Scatter(
            x=[r["x"] for r in rows], y=[r["y"] for r in rows], name=legend,
            mode="markers+text", text=[r.get("label", "") for r in rows],
            textposition="top center", textfont=dict(size=12, color=t["ink"]),
            marker=dict(size=13 if big else 8, color=t["series"][k],
                        symbol=("circle", "square", "diamond")[k],
                        opacity=1.0 if big else 0.7,
                        line=dict(color=t["surface"], width=1)),
            unselected=dict(marker_opacity=1.0 if big else 0.7),
            customdata=[[r["id"], r["hover"]] for r in rows],
            hovertemplate="%{customdata[1]}<extra></extra>"))
    style(fig, x=x, y=y, height=460, name=name)
    return fig.update_layout(dragmode=False, legend=dict(itemclick=False,
                                                         itemdoubleclick=False))


def ratings(groups, x, y, name=None):
    """A `scatter` of two ratings where 1 is average and a lower ``y`` is better,
    so the best corner is top right."""
    t = theme(name)
    fig = scatter(groups, x, y, name=name)
    dots = [r for _, rows, _ in groups for r in rows]

    def crowded(r):
        """Another point sits just above, where the label would go."""
        return any(o is not r and abs(o["x"] - r["x"]) < 0.04
                   and 0 <= r["y"] - o["y"] < 0.07 for o in dots)
    for trace, (_, rows, _) in zip(fig.data, groups):
        trace.textposition = ["bottom center" if crowded(r) else "top center"
                              for r in rows]
    for line in (fig.add_vline, fig.add_hline):
        line(1, line=dict(color=t["axis"], width=1, dash="dot"), layer="below")
    return fig.update_yaxes(autorange="reversed")


def waterfall(labels, deltas, total, hover, unit, name=None):
    """How ``deltas`` add up to ``total``: the first bar stands on zero, each
    later one starts where the last ended, and the total is drawn in grey."""
    t = theme(name)
    fig = go.Figure(go.Waterfall(
        x=labels + ["Final"], y=deltas + [total],
        measure=["relative"] * len(deltas) + ["total"], width=0.6,
        text=[f"{deltas[0]:.2f}"] + [f"{d:+.2f}" for d in deltas[1:]] + [f"{total:.2f}"],
        textposition="outside", textfont_color=t["ink"], cliponaxis=False,
        customdata=hover + [f"<b>Final</b><br>{total:.2f} {unit}"],
        hovertemplate="%{customdata}<extra></extra>",
        connector=dict(line=dict(color=t["axis"], width=1)),
        increasing_marker_color=t["series"][0], decreasing_marker_color=t["series"][7],
        totals_marker_color=t["muted"]))
    style(fig, x="Step", y=unit.capitalize(), height=400, name=name)
    return fig.update_xaxes(showgrid=False, type="category")


def columns(x, values, hover, xlabel, unit, name=None):
    """Vertical bars in the order given, for one measure over time."""
    fig = go.Figure(go.Bar(
        x=x, y=values, marker_color=theme(name)["series"][0], customdata=hover,
        hovertemplate="%{customdata}<extra></extra>"))
    style(fig, x=xlabel, y=unit, height=280, name=name)
    return fig.update_xaxes(showgrid=False, type="category")


def paired(x, series, xlabel, unit, name=None):
    """Two or three bars side by side at each x. ``series`` is {name: values}."""
    fig = go.Figure([go.Bar(x=x, y=values, name=label, hovertemplate="%{y}",
                            marker_color=theme(name)["series"][k])
                     for k, (label, values) in enumerate(series.items())])
    style(fig, x=xlabel, y=unit, height=280, name=name)
    fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.08,
                      hovermode="x unified", legend=dict(y=1.02, yanchor="bottom"))
    return fig.update_xaxes(showgrid=False, type="category")


def lines(x, series, xlabel, unit, step=False, name=None, slots=(0, 1, 2), form=".2f"):
    """Lines over a shared x, compared at one hover. ``series`` is {name: values}.

    ``slots`` are the colours, so a model keeps its own across charts. ``form`` is
    the d3 format of the values on hover."""
    t = theme(name)
    fig = go.Figure([go.Scatter(
        x=x, y=values, name=label, mode="lines+markers",
        line=dict(color=t["series"][slots[k]], width=2, shape="hv" if step else "linear",
                  dash=("solid", "dash", "dot")[k]),
        marker_size=8, hovertemplate=f"%{{y:{form}}}") for k, (label, values)
        in enumerate(series.items())])
    style(fig, x=xlabel, y=unit, height=280, name=name)
    return fig.update_layout(hovermode="x unified", showlegend=len(series) > 1,
                             legend=dict(y=1.02, yanchor="bottom"))


def calibration(groups, x, y, name=None, slots=(0, 1, 2)):
    """Predicted against actual means, with a dotted line where they are equal.

    ``groups`` is {model: rows}, a row being a dict of ``x``, ``y`` and ``hover``."""
    t = theme(name)
    top = max(v for rows in groups.values() for r in rows for v in (r["x"], r["y"]))
    fig = go.Figure(go.Scatter(x=[0, top], y=[0, top], mode="lines", name="Perfect",
                               hoverinfo="skip",
                               line=dict(color=t["muted"], width=1, dash="dot")))
    for k, (label, rows) in enumerate(groups.items()):
        fig.add_trace(go.Scatter(
            x=[r["x"] for r in rows], y=[r["y"] for r in rows], name=label,
            mode="lines+markers", line=dict(color=t["series"][slots[k]], width=2),
            marker=dict(size=9, symbol=("circle", "square", "diamond")[k]),
            customdata=[r["hover"] for r in rows],
            hovertemplate="%{customdata}<extra></extra>"))
    style(fig, x=x, y=y, height=340, name=name)
    return fig.update_layout(legend=dict(y=1.02, yanchor="bottom"))


def intervals(rows, unit, name=None):
    """Differences with their 95% intervals, first row on top, against a line at zero.

    A row is (label, difference, low, high). An interval that crosses the line
    could be chance."""
    t = theme(name)
    fig = go.Figure(go.Scatter(
        x=[d for _, d, _, _ in rows], y=[label for label, *_ in rows],
        mode="markers", marker=dict(size=11, color=t["series"][0]),
        error_x=dict(type="data", symmetric=False, thickness=2, width=5,
                     color=t["series"][0], array=[hi - d for _, d, _, hi in rows],
                     arrayminus=[d - lo for _, d, lo, _ in rows]),
        customdata=[f"<b>{label}</b><br>{d:+.2f}, 95% interval {lo:+.2f} to {hi:+.2f}"
                    for label, d, lo, hi in rows],
        hovertemplate="%{customdata}<extra></extra>"))
    style(fig, x=unit, height=90 + 40 * len(rows), name=name)
    fig.add_vline(0, line=dict(color=t["muted"], width=1, dash="dot"), layer="below")
    return fig.update_yaxes(autorange="reversed", showgrid=False)


def show(fig, key=None, **kw):
    # theme=None: Streamlit's own theme would override the colours above
    return st.plotly_chart(fig, theme=None, key=key, config={"displayModeBar": False},
                           **kw)
