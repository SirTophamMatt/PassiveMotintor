# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Shared UI helpers: KPI cards, figure theming, table styles."""
import pandas as pd
from dash import html

# dcc.Graph `config` for map figures. Plotly disables mouse-wheel zoom on
# map figures by default (only the +/- buttons work); scrollZoom re-enables it.
# Use on MAP graphs only — enabling it on cartesian line charts would hijack
# page scrolling. `displayModeBar: "hover"` keeps the toolbar out of the way.
MAP_CONFIG = {"scrollZoom": True, "displayModeBar": "hover"}


def apply_theme(fig, dark):
    fig.update_layout(
        template="plotly_dark" if dark else "plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=40, r=20, t=50, b=40),
        # Give the legend an opaque panel + explicit font colour so it stays
        # readable when it sits over map tiles (map legends are otherwise
        # transparent and the basemap shows through the text). Merges with any
        # per-figure legend position/orientation set by the page.
        legend=dict(
            bgcolor="rgba(22,28,38,0.85)" if dark else "rgba(255,255,255,0.88)",
            bordercolor="rgba(255,255,255,0.18)" if dark else "rgba(0,0,0,0.15)",
            borderwidth=1,
            font=dict(color="#e8eaed" if dark else "#202124", size=11),
        ),
    )
    return fig


def thin_history(df, points=1200, keep=pd.Timedelta(days=1)):
    """A trend chart's history, small enough to send on every refresh: the last
    `keep` in full, everything older as the PEAK of each of about `points` equal
    time buckets (a chart is ~1,000 px wide). A row per 3-minute cycle for months
    was a 13 MB response per viewer per minute. `df` needs a `timestamp` column;
    the other columns must be numeric."""
    if len(df) <= points:
        return df
    df = df.dropna(subset=["timestamp"]).sort_values("timestamp")
    recent = df["timestamp"] > df["timestamp"].iloc[-1] - keep
    old = df[~recent]
    if len(old) <= points:
        return df
    start = old["timestamp"].iloc[0]
    width = (old["timestamp"].iloc[-1] - start) / points
    peaks = old.groupby((old["timestamp"] - start) // width).max()
    return pd.concat([peaks, df[recent]], ignore_index=True)


def kpi_card(label, value, accent=None):
    style = {"borderTop": f"4px solid {accent}"} if accent else {}
    return html.Div([
        html.Div(label, className="kpi-label"),
        html.Div(value, className="kpi-value"),
    ], className="kpi-card", style=style)


def table_styles(dark):
    base = {
        "style_table": {"overflowX": "auto"},
        "style_cell": {
            "fontFamily": "Segoe UI, sans-serif",
            "fontSize": "13px",
            "padding": "6px 10px",
            "textAlign": "left",
        },
    }
    # CSS variables rather than hex, so tables follow the active colour scheme
    # (app/shell.py SCHEMES) without the callback needing to know which it is.
    if dark:
        base["style_header"] = {"backgroundColor": "var(--bg-sidebar)",
                                "color": "var(--text)", "fontWeight": "bold",
                                "border": "1px solid var(--border)"}
        base["style_data"] = {"backgroundColor": "var(--bg-panel)",
                              "color": "var(--text)",
                              "border": "1px solid var(--border)"}
        base["style_filter"] = {"backgroundColor": "var(--bg-sidebar)",
                                "color": "var(--text)"}
    else:
        base["style_header"] = {"backgroundColor": "var(--bg-sidebar)",
                                "color": "var(--text)", "fontWeight": "bold"}
        base["style_data"] = {"backgroundColor": "var(--bg-panel)",
                              "color": "var(--text)"}
    return base


def status_pill(running, text_on="Running", text_off="Stopped"):
    return html.Span(
        ("● " + text_on) if running else ("● " + text_off),
        className="status-pill " + ("status-on" if running else "status-off"))
