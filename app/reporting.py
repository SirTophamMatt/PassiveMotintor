# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""Overview PDF report for briefings.

Renders the current Overview — headline KPIs, power trend, outage map and
flooding-station graphs — into a single branded PDF that can be dropped into a
briefing pack or copied into other products.

Plotly figures are rendered to PNG via kaleido (bundled with the app) and laid
out with reportlab (pure Python — no system libraries needed on the server).
Both imports are done lazily so the rest of the app still runs if they are not
installed in a given environment.
"""
import io
import logging
import os
from datetime import datetime

import pandas as pd

from app.config import BUNDLE_DIR, load_config
from app.modules.fire import data as fire_data
from app.modules.flood import data as flood_data
from app.modules.power import data as power_data
from app.modules.weather import data as weather_data

log = logging.getLogger(__name__)

# Print-friendly: light theme, fixed size.
_FIG_W, _FIG_H = 1000, 420

# ---- Watchdesk branding (see the brand spec in the Obsidian vault) ----------
# reportlab cannot read SVG, so the logos are pre-rendered PNGs; regenerate them
# with seed/brand_png_tool.py if the brand art changes.
_BRAND_NAVY = "#1B2A41"
_BRAND_GOLD = "#C9A24B"
_BRAND_SLATE = "#5C6E8C"
_LOCKUP_PNG = os.path.join(BUNDLE_DIR, "assets", "watchdesk-lockup-print.png")
_MARK_PNG = os.path.join(BUNDLE_DIR, "assets", "watchdesk-mark-print.png")
_LOCKUP_RATIO = 64 / 270  # height/width of the lockup art


class ReportingUnavailable(RuntimeError):
    """Raised when kaleido/reportlab are not installed."""


def _masthead(title, subtitle=None, lockup_mm=52, width_mm=180):
    """Flowables for the branded block at the top of page 1: the Watchdesk
    lockup on the left, report title and timestamp right-aligned, over a gold
    rule. A missing logo file degrades to a plain text masthead rather than
    failing the whole report."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (HRFlowable, Image, Paragraph, Spacer,
                                    Table, TableStyle)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "wd-title", parent=styles["Title"], alignment=TA_RIGHT, fontSize=17,
        leading=20, spaceAfter=0, textColor=colors.HexColor(_BRAND_NAVY))
    sub_style = ParagraphStyle(
        "wd-sub", parent=styles["Normal"], alignment=TA_RIGHT, fontSize=8.5,
        leading=11, textColor=colors.HexColor(_BRAND_SLATE))

    right = [Paragraph(title, title_style)]
    if subtitle:
        right.append(Spacer(1, 1.5 * mm))
        right.append(Paragraph(subtitle, sub_style))

    if os.path.exists(_LOCKUP_PNG):
        left = Image(_LOCKUP_PNG, width=lockup_mm * mm,
                     height=lockup_mm * _LOCKUP_RATIO * mm)
    else:
        log.warning("Report lockup missing at %s — text masthead", _LOCKUP_PNG)
        left = Paragraph("watchdesk", ParagraphStyle(
            "wd-word", parent=styles["Normal"], fontName="Courier-Bold",
            fontSize=17, textColor=colors.HexColor(_BRAND_NAVY)))

    # Title column takes whatever the lockup column does not, so the
    # right-aligned title always lands flush with the rule beneath it.
    left_mm = lockup_mm + 10
    head = Table([[left, right]],
                 colWidths=[left_mm * mm, (width_mm - left_mm) * mm])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (0, 0), "MIDDLE"),
        ("VALIGN", (1, 0), (1, 0), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [
        head,
        Spacer(1, 3 * mm),
        HRFlowable(width="100%", thickness=1.2,
                   color=colors.HexColor(_BRAND_GOLD), spaceAfter=0),
        Spacer(1, 6 * mm),
    ]


def _page_furniture(report_name):
    """Return an onPage callback drawing the running header (small mark +
    report name, page 2 onward) and the footer (page number, every page).

    reportlab calls this for each page with the canvas mid-build, so it draws
    directly rather than appending flowables."""
    from reportlab.lib import colors
    from reportlab.lib.units import mm

    def draw(canvas, doc):
        # Align to the document's own margins so this works for the station
        # briefing's tighter 13/14 mm page as well as the standard 15 mm one.
        page_w, page_h = doc.pagesize
        left = doc.leftMargin
        right = page_w - doc.rightMargin
        canvas.saveState()

        # Running header: page 1 already carries the full masthead.
        if canvas.getPageNumber() > 1:
            y = page_h - 11 * mm
            text_x = left
            if os.path.exists(_MARK_PNG):
                canvas.drawImage(_MARK_PNG, left, y - 1.5 * mm,
                                 width=5 * mm, height=5 * mm, mask="auto")
                text_x = left + 7 * mm
            canvas.setFont("Helvetica-Bold", 8.5)
            canvas.setFillColor(colors.HexColor(_BRAND_NAVY))
            canvas.drawString(text_x, y, "Watchdesk")
            canvas.setFont("Helvetica", 8.5)
            canvas.setFillColor(colors.HexColor(_BRAND_SLATE))
            canvas.drawString(text_x + 21 * mm, y, report_name)
            canvas.setStrokeColor(colors.HexColor(_BRAND_GOLD))
            canvas.setLineWidth(0.6)
            canvas.line(left, y - 3 * mm, right, y - 3 * mm)

        # Footer on every page.
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor(_BRAND_SLATE))
        canvas.drawString(left, 10 * mm, "Watchdesk")
        canvas.drawRightString(right, 10 * mm,
                               f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    return draw


def _simple_table(header, rows, widths):
    """The standard bordered table used across every Watchdesk report.

    Lifted out of build_overview_pdf when the briefing report needed it too —
    one definition means the reports cannot drift into two table styles. A cell
    may be a pre-built Paragraph (for coloured text) or any value.
    """
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, Table, TableStyle

    cell = getSampleStyleSheet()["Normal"]

    def mk(c):
        return c if hasattr(c, "wrapOn") else Paragraph(str(c), cell)

    data = [[Paragraph(f"<b>{h}</b>", cell) for h in header]]
    data += [[mk(c) for c in r] for r in rows]
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _fig_png(fig, width=_FIG_W, height=_FIG_H):
    # Map icons are registered by a browser script kaleido never runs, and an
    # unregistered icon draws nothing — so a PDF map gets plain dots.
    from app import map_icons
    map_icons.static_figure(fig)
    try:
        return fig.to_image(format="png", width=width, height=height, scale=2)
    except Exception as e:  # kaleido missing or render failure
        raise ReportingUnavailable(
            "Could not render a chart to image. Ensure 'kaleido' is installed "
            f"(pip install kaleido). Underlying error: {e}") from e


def build_overview_pdf():
    """Return (filename, bytes) for a PDF snapshot of the Overview."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)
    except ImportError as e:
        raise ReportingUnavailable(
            "The 'reportlab' package is required for PDF reports "
            "(pip install reportlab).") from e

    # Import figure builders here to avoid a circular import at module load.
    from app.pages import flood as flood_page
    from app.pages import power as power_page

    cfg = load_config()
    styles = getSampleStyleSheet()
    story = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    story.extend(_masthead("Overview Briefing", f"Generated {now}"))

    # --- KPIs -----------------------------------------------------------------
    totals = power_data.latest_totals() or {}
    flooding = flood_data.flooding_station_count()

    def fmt(v):
        return f"{int(v):,}" if v is not None else "—"

    off = totals.get("customers_off")
    high = cfg["alerts"]["high_customers_off"]
    low = cfg["alerts"]["low_customers_off"]
    if off is not None and off > high:
        alert = "HIGH ALERT"
    elif off is not None and off > low:
        alert = "Low alert"
    else:
        alert = "Normal"

    fire_counts = fire_data.latest_counts()
    wcounts = weather_data.warning_counts()
    rain_n, rain_name, rain_mm = weather_data.aws_summary()
    wettest = (f"{rain_name} ({rain_mm:.0f} mm)"
               if rain_name and pd.notna(rain_mm) else "—")
    kpi_rows = [
        ["Customers Off", fmt(off), "Alert Level", alert],
        ["Power Dependant Off", fmt(totals.get("power_dependant_off")),
         "Stations Flooding", str(flooding)],
        ["Planned", fmt(totals.get("planned")),
         "Unplanned", fmt(totals.get("unplanned"))],
        # One row per warning level rather than a combined Emergency/Watch & Act
        # figure — the two levels ask for different actions, so a total lets
        # either one over-represent the other.
        ["Active Fires", str(fire_counts["active_fires"]),
         "Emergency Warnings", str(fire_counts["emergency"])],
        ["Watch & Act", str(fire_counts["watch_act"]),
         "Advice", str(fire_counts["advice"])],
        ["BoM Warnings (VIC)", str(wcounts["total"]),
         "Flood Warnings", str(wcounts["flood"])],
        ["AWS Rain Stations", str(rain_n), "Wettest since 9am", wettest],
    ]
    kpi_table = Table(kpi_rows, colWidths=[45 * mm, 40 * mm, 45 * mm, 40 * mm])
    kpi_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(kpi_table)
    story.append(Spacer(1, 6 * mm))

    def add_fig(fig, caption, optional=False):
        # Maps are best-effort, as on the fire sitrep: they need map tiles
        # fetched over the network at render time, and a report missing its
        # map beats no report at all. Line charts stay mandatory.
        try:
            png = _fig_png(fig)
        except ReportingUnavailable as e:
            if not optional:
                raise
            log.info("Overview PDF: %s skipped (%s)", caption, e)
            story.append(Paragraph(caption, styles["Heading3"]))
            story.append(Paragraph("Map could not be rendered for this report.",
                                   styles["Normal"]))
            story.append(Spacer(1, 5 * mm))
            return
        story.append(Paragraph(caption, styles["Heading3"]))
        story.append(Image(io.BytesIO(png), width=180 * mm, height=75 * mm))
        story.append(Spacer(1, 5 * mm))

    # --- Power trend + map ----------------------------------------------------
    df = power_data.load_timeseries(
        last=pd.Timedelta(days=1))
    if not df.empty:
        now_ts = df["timestamp"].max()
        window = next((w for t, w in power_page.TREND_WINDOWS if t == "Past 24 Hours"),
                      None)
        trend_df = df[df["timestamp"] >= now_ts - window] if window is not None else df
        add_fig(power_page._trend_figure(trend_df, "Power — Past 24 Hours", dark=False),
                "Power Outage Trend")

    outages = power_data.map_outages(include_planned=True)
    add_fig(power_page._map_figure(outages, dark=False), "Active Outages Map",
            optional=True)

    # --- Flooding stations ----------------------------------------------------
    flooding_stations = flood_data.current_flooding_stations(max_stations=6)
    if flooding_stations:
        story.append(Paragraph("Flooding Stations", styles["Heading2"]))
        for station, hist, label, colour, levels in flooding_stations:
            add_fig(flood_page._station_figure(hist, station, label, levels, dark=False),
                    f"{station} — {label}")
    else:
        story.append(Paragraph("No stations currently at or above flood level.",
                               styles["Italic"]))

    # --- BoM warnings ---------------------------------------------------------
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Active BoM Warnings (VIC)", styles["Heading2"]))
    wdf = weather_data.active_warnings()
    if wdf.empty:
        story.append(Paragraph("No active BoM warnings.", styles["Italic"]))
    else:
        rows = [[r["type_label"], r["title"],
                 r["issue_time"].strftime("%d %b %H:%M")
                 if pd.notna(r["issue_time"]) else "—"]
                for _, r in wdf.head(15).iterrows()]
        story.append(_simple_table(["Type", "Warning", "Issued"],
                                   rows, [38 * mm, 112 * mm, 30 * mm]))

    # --- Fire warnings (separate from incidents) ------------------------------
    fdf = fire_data.active_incidents()
    wdf = fdf[fdf["feed_type"] == "warning"] if not fdf.empty else fdf
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Active Fire Warnings", styles["Heading2"]))
    if wdf is None or wdf.empty:
        story.append(Paragraph("No active community warnings.", styles["Italic"]))
    else:
        wrows = []
        for _, r in wdf.iterrows():
            lvl = r["warning_level"] or "Advice"
            colour = fire_data.classify(lvl)[1]
            wrows.append([
                Paragraph(f'<font color="{colour}"><b>{lvl}</b></font>',
                          styles["Normal"]),
                r["location"] or "—", r["event"] or "—"])
        story.append(_simple_table(["Level", "Location", "Event"],
                                   wrows, [34 * mm, 76 * mm, 70 * mm]))

    # --- Fire incidents (real incidents; weather/Met excluded) ----------------
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Active Fire Incidents", styles["Heading2"]))

    def _is_met(r):
        return (str(r.get("category1") or "").strip().lower() == "met"
                or str(r.get("category2") or "").strip().lower() == "met")

    idf = fdf[fdf["feed_type"] != "warning"].copy() if not fdf.empty else fdf
    if not idf.empty:
        idf = idf[~idf.apply(_is_met, axis=1)]
    if idf is None or idf.empty:
        story.append(Paragraph("No active incidents.", styles["Italic"]))
    else:
        idf = idf.assign(_fire=(idf["category1"].fillna("").str.lower() != "fire"))
        idf = idf.sort_values(["_fire", "category1"]).head(20)
        rows = [[r["category1"] or "—", r["location"] or "—", r["status"] or "—"]
                for _, r in idf.iterrows()]
        story.append(_simple_table(["Category", "Location", "Status"],
                                   rows, [42 * mm, 100 * mm, 38 * mm]))

    # --- AWS rainfall (wettest stations) -------------------------------------
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("AWS Rainfall — wettest stations (since 9am)",
                           styles["Heading2"]))
    rdf = weather_data.latest_aws_rainfall()
    if rdf.empty:
        story.append(Paragraph("No AWS rainfall recorded yet.", styles["Italic"]))
    else:
        rows = [[r["name"] or "—",
                 f"{r['rain_since_9am_mm']:.1f}"
                 if pd.notna(r["rain_since_9am_mm"]) else "—",
                 str(r["obs_time"])] for _, r in rdf.head(12).iterrows()]
        story.append(_simple_table(["Station", "Rain since 9am (mm)", "Observed"],
                                   rows, [78 * mm, 42 * mm, 40 * mm]))

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                            topMargin=15 * mm, bottomMargin=15 * mm,
                            leftMargin=15 * mm, rightMargin=15 * mm,
                            title="Watchdesk Overview")
    _furniture = _page_furniture("Overview Briefing")
    doc.build(story, onFirstPage=_furniture, onLaterPages=_furniture)
    buffer.seek(0)

    filename = f"watchdesk_overview_{datetime.now():%Y%m%d_%H%M}.pdf"
    return filename, buffer.getvalue()


def build_briefing_pdf(snapshot=None, window_minutes=None):
    """Return (filename, bytes) for the operational briefing.

    Renders the SAME `app.briefing` snapshot the `/briefing` screen renders —
    pass the one already on screen so the pack and the page cannot disagree, or
    omit it to build a fresh one. Deliberately concise: an operational briefing,
    not a dump of every table.

    Every section degrades on its own. A missing section prints its "nothing to
    report" line rather than being silently dropped, because on a briefing sheet
    an absent heading and an empty one mean very different things.
    """
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (PageBreak, Paragraph,
                                        SimpleDocTemplate, Spacer, Table,
                                        TableStyle)
    except ImportError as e:
        raise ReportingUnavailable(
            "The 'reportlab' package is required for PDF reports "
            "(pip install reportlab).") from e

    from app import briefing as briefing_model

    if snapshot is None:
        snapshot = briefing_model.build_briefing_snapshot(
            window_minutes=window_minutes
            or briefing_model.DEFAULT_WINDOW_MINUTES)

    styles = getSampleStyleSheet()
    story = []

    def heading(text):
        story.append(Spacer(1, 4 * mm))
        story.append(Paragraph(text, styles["Heading2"]))

    def note(text):
        story.append(Paragraph(text, styles["Italic"]))

    # ---- Page 1: masthead, current situation, significant changes -----------
    story.extend(_masthead(
        "Operational Briefing",
        f"Generated {snapshot.generated_label} · "
        f"changes since last {snapshot.window_label}"))

    stale = snapshot.stale_sources
    if stale:
        # Straight under the masthead on purpose. If a source is dead, that has
        # to be known before anything below is read, not discovered on page 3.
        story.append(Paragraph(
            '<font color="#d62728"><b>Data warning:</b></font> '
            "%d source(s) stale or not reporting — %s. Figures drawn from them "
            "may be out of date." % (len(stale),
                                     ", ".join(s.name for s in stale)),
            styles["Normal"]))
        story.append(Spacer(1, 3 * mm))

    heading("Current Situation")
    if snapshot.situation:
        kpi_rows, pair = [], []
        for kpi in snapshot.situation:
            pair += [kpi.label, kpi.full_value]
            if len(pair) == 4:
                kpi_rows.append(pair)
                pair = []
        if pair:
            kpi_rows.append(pair + [""] * (4 - len(pair)))
        table = Table(kpi_rows, colWidths=[50 * mm, 35 * mm, 50 * mm, 35 * mm])
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
            ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(table)
    else:
        note("No module data available.")

    heading("Significant Changes — last %s" % snapshot.window_label)
    if snapshot.changes:
        rows = []
        for change in snapshot.changes[:18]:
            colour = {3: "#d62728", 2: "#ff7f0e"}.get(change.severity, "#8a7c1f")
            body = "<b>%s</b>" % _escape(change.headline)
            for line in change.lines[:3]:
                body += "<br/><font size=8 color='#5C6E8C'>%s</font>" % _escape(line)
            rows.append([
                change.time,
                Paragraph('<font color="%s"><b>%s</b></font>'
                          % (colour, change.severity_label), styles["Normal"]),
                Paragraph(body, styles["Normal"])])
        story.append(_simple_table(["Time", "Level", "Change"], rows,
                                   [16 * mm, 20 * mm, 144 * mm]))
    else:
        note("No significant changes detected in this period.")

    # ---- Page 2: warnings, consequences, watch points -----------------------
    story.append(PageBreak())

    heading("Active Warnings — VicEmergency")
    vic = snapshot.warnings_from("VicEmergency")
    if vic:
        rows = []
        for w in vic:
            colour = {"Emergency Warning": "#d62728",
                      "Watch and Act": "#ff7f0e"}.get(w.level, "#8a7c1f")
            rows.append([
                Paragraph('<font color="%s"><b>%s</b></font>'
                          % (colour, _escape(w.level or "")), styles["Normal"]),
                _escape(w.kind or "—"),
                _escape(w.title or "—"),
                w.issued.strftime("%d %b %H:%M") if w.issued else "—"])
        story.append(_simple_table(["Level", "Event", "Location", "Issued"],
                                   rows, [30 * mm, 34 * mm, 86 * mm, 30 * mm]))
        if snapshot.omitted_advice:
            note("... and %d further Advice warning(s) not listed."
                 % snapshot.omitted_advice)
    else:
        note("No active VicEmergency community warnings.")

    heading("Active Warnings — Bureau of Meteorology")
    bom = snapshot.warnings_from("BoM")
    if bom:
        rows = [[_escape(w.kind or "—"), _escape(w.title or "—"),
                 w.issued.strftime("%d %b %H:%M") if w.issued else "—",
                 w.expires.strftime("%d %b %H:%M") if w.expires else "—"]
                for w in bom[:15]]
        story.append(_simple_table(["Type", "Warning", "Issued", "Expires"],
                                   rows, [34 * mm, 96 * mm, 25 * mm, 25 * mm]))
    else:
        note("No active BoM warnings.")

    heading("Emerging Consequences")
    if snapshot.consequences:
        for c in snapshot.consequences:
            story.append(Paragraph("<b>%s</b>" % _escape(c.title),
                                   styles["Normal"]))
            for line in c.lines:
                story.append(Paragraph("• %s" % _escape(line), styles["Normal"]))
            story.append(Spacer(1, 2 * mm))
    else:
        note("No significant cross-layer consequences currently identified.")

    heading("Watch Points")
    if snapshot.watch_points:
        for w in snapshot.watch_points:
            tag = ("Trend projection" if w.kind == briefing_model.PROJECTION
                   else "Observed")
            colour = "#5b8def" if w.kind == briefing_model.PROJECTION else "#2ca02c"
            story.append(Paragraph(
                '<font color="%s"><b>[%s]</b></font> <b>%s</b>'
                % (colour, tag, _escape(w.title)), styles["Normal"]))
            for line in w.lines:
                story.append(Paragraph("• %s" % _escape(line), styles["Normal"]))
            story.append(Spacer(1, 2 * mm))
    else:
        note("Nothing currently approaching a threshold.")

    # ---- Page 3: weather observations + data freshness ----------------------
    story.append(PageBreak())

    heading("Weather Observations")
    if snapshot.weather:
        story.append(_simple_table(
            ["Observation", "Station"],
            [[k.label, k.full_value] for k in snapshot.weather],
            [70 * mm, 110 * mm]))
    else:
        note("No AWS observations available.")
    note("Raw Bureau of Meteorology automatic weather station observations — "
         "not quality-controlled, and not an official warning product.")

    heading("Data Freshness")
    rows = []
    for s in snapshot.sources:
        colour = {"ok": "#2ca02c", "stale": "#ff7f0e"}.get(s.state, "#d62728")
        label = briefing_model.describe_age(s.age_minutes)
        if s.detail:
            label += " (%s)" % s.detail
        rows.append([s.name,
                     Paragraph('<font color="%s">%s</font>'
                               % (colour, _escape(label)), styles["Normal"])])
    if rows:
        story.append(_simple_table(["Source", "Last update"], rows,
                                   [50 * mm, 130 * mm]))
    else:
        note("No collector status available.")

    story.append(Spacer(1, 4 * mm))
    note("Passive Monitor aggregates public data sources. Trend projections "
         "are straight-line extrapolations of recent observations, not "
         "official forecasts. For official warnings see the Bureau of "
         "Meteorology, VICSES and VicEmergency.")

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                            topMargin=15 * mm, bottomMargin=15 * mm,
                            leftMargin=15 * mm, rightMargin=15 * mm,
                            title="Watchdesk Operational Briefing")
    furniture = _page_furniture("Operational Briefing")
    doc.build(story, onFirstPage=furniture, onLaterPages=furniture)
    buffer.seek(0)
    filename = f"watchdesk_briefing_{snapshot.generated_at:%Y%m%d_%H%M}.pdf"
    return filename, buffer.getvalue()


def _escape(text):
    """reportlab Paragraphs parse a mini-HTML, so raw & < > in feed text (BoM
    titles carry them) would raise a parse error mid-report."""
    return (str(text or "").replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def build_fire_pdf():
    """Return (filename, bytes) for a Fire / Incidents situation report: headline
    counts, the active community warnings (worst first), and active incidents
    (fires first). The state map is included when kaleido can render it, but its
    absence never blocks the report — the tables are the substance."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)
    except ImportError as e:
        raise ReportingUnavailable(
            "The 'reportlab' package is required for PDF reports "
            "(pip install reportlab).") from e

    styles = getSampleStyleSheet()
    cell = ParagraphStyle("fire", parent=styles["Normal"], fontSize=9, leading=11.5)
    story = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    story.extend(_masthead("Fire / Incidents Situation Report",
                           f"Generated {now}"))

    # --- Headline counts ------------------------------------------------------
    c = fire_data.latest_counts()
    kpi_rows = [
        ["Active Fires", str(c["active_fires"]), "Emergency Warnings", str(c["emergency"])],
        ["Watch & Act", str(c["watch_act"]), "Advice", str(c["advice"])],
        ["Active Incidents", str(c["incidents"]), "", ""],
    ]
    kpi = Table(kpi_rows, colWidths=[45 * mm, 40 * mm, 45 * mm, 40 * mm])
    kpi.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(kpi)
    story.append(Spacer(1, 5 * mm))

    df = fire_data.active_incidents()
    warnings = df[df["feed_type"] == "warning"].copy() if not df.empty else df
    incidents = df[df["feed_type"] != "warning"].copy() if not df.empty else df
    if not incidents.empty:  # weather/Met items belong with warnings, not here
        met = (incidents["category1"].fillna("").str.lower().eq("met")
               | incidents["category2"].fillna("").str.lower().eq("met"))
        incidents = incidents[~met]

    def _table(rows, widths):
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return t

    # --- Community warnings (worst first) -------------------------------------
    story.append(Paragraph("Community warnings", styles["Heading2"]))
    if warnings is None or warnings.empty:
        story.append(Paragraph("No active community warnings.", styles["Italic"]))
    else:
        warnings["_prio"] = warnings["warning_level"].map(
            lambda lv: fire_data.classify(lv)[0])
        warnings = warnings.sort_values(["_prio", "location"])
        header = [Paragraph(f"<b>{h}</b>", cell) for h in
                  ("Level", "Location", "Event", "Action")]
        rows = [header]
        row_styles = []
        for i, (_, r) in enumerate(warnings.iterrows(), start=1):
            colour = fire_data.classify(r["warning_level"])[1]
            rows.append([
                Paragraph(str(r["warning_level"] or "—"), cell),
                Paragraph(str(r["location"] or "—"), cell),
                Paragraph(str(r["event"] or "—"), cell),
                Paragraph(str(r["action"] or "—"), cell),
            ])
            row_styles.append(
                ("TEXTCOLOR", (0, i), (0, i), colors.HexColor(colour)))
            row_styles.append(("FONTNAME", (0, i), (0, i), "Helvetica-Bold"))
        t = _table(rows, [30 * mm, 62 * mm, 45 * mm, 45 * mm])
        t.setStyle(TableStyle(row_styles))
        story.append(t)
    story.append(Spacer(1, 5 * mm))

    # --- Active incidents (fires first) ---------------------------------------
    story.append(Paragraph("Active incidents", styles["Heading2"]))
    if incidents is None or incidents.empty:
        story.append(Paragraph("No active incidents.", styles["Italic"]))
    else:
        incidents["_fire"] = (incidents["category1"].fillna("").str.lower()
                              != "fire")  # False (fires) sort first
        incidents = incidents.sort_values(["_fire", "category1", "location"]).head(50)
        header = [Paragraph(f"<b>{h}</b>", cell) for h in
                  ("Category", "Location", "Status", "Size")]
        rows = [header]
        for _, r in incidents.iterrows():
            rows.append([
                Paragraph(str(r["category1"] or "—"), cell),
                Paragraph(str(r["location"] or "—"), cell),
                Paragraph(str(r["status"] or "—"), cell),
                Paragraph(str(r["size"] or "—"), cell),
            ])
        story.append(_table(rows, [40 * mm, 70 * mm, 42 * mm, 30 * mm]))
    story.append(Spacer(1, 5 * mm))

    # --- State map (best-effort; omitted if kaleido can't render) --------------
    if not df.empty and df[["latitude", "longitude"]].dropna().shape[0]:
        try:
            from app.pages import fire as fire_page
            png = _fig_png(fire_page._map_figure(df, dark=False))
            story.append(Paragraph("Active incidents & warnings map", styles["Heading3"]))
            story.append(Image(io.BytesIO(png), width=180 * mm, height=110 * mm))
        except ReportingUnavailable as e:
            log.info("Fire sitrep map skipped (%s)", e)

    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph(
        "Source: VicEmergency public feed. Situational awareness only — always "
        "act on official warnings at emergency.vic.gov.au.",
        ParagraphStyle("src", parent=styles["Normal"], fontSize=7.5,
                       textColor=colors.HexColor("#5f6368"))))

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                            topMargin=15 * mm, bottomMargin=15 * mm,
                            leftMargin=15 * mm, rightMargin=15 * mm,
                            title="Watchdesk Fire Situation Report")
    _furniture = _page_furniture("Fire / Incidents Situation Report")
    doc.build(story, onFirstPage=_furniture, onLaterPages=_furniture)
    buffer.seek(0)
    filename = f"fire_situation_report_{datetime.now():%Y%m%d_%H%M}.pdf"
    return filename, buffer.getvalue()


def build_storm_pdf():
    """Return (filename, bytes) for a Storm Cell Briefing: headline counts,
    the latest annotated radar frame per configured radar (already PNGs on
    disk, so no kaleido dependency), the tracked-cells table (severity first,
    with georeferenced positions and fitted motion), active impact areas and
    the recent alert log."""
    import os

    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (Image, KeepTogether, Paragraph,
                                        SimpleDocTemplate, Spacer, Table,
                                        TableStyle)
    except ImportError as e:
        raise ReportingUnavailable(
            "The 'reportlab' package is required for PDF reports "
            "(pip install reportlab).") from e

    from app.modules.storm import data as storm_data
    from app.modules.storm.scraper import STORM_FRAMES_DIR, radar_ids
    from app.modules.storm.tracker import bearing_to_cardinal

    styles = getSampleStyleSheet()
    cell = ParagraphStyle("storm", parent=styles["Normal"], fontSize=9,
                          leading=11.5)
    story = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    radars = radar_ids()

    story.extend(_masthead(
        "Storm Cell Briefing",
        f"Generated {now} · BoM radar(s) {', '.join(radars)}<br/>"
        "radar-indicated cells (experimental tracker)"))

    def _table(rows, widths):
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return t

    # --- Headline counts ------------------------------------------------------
    c = storm_data.latest_counts()
    fc = storm_data.impact_featurecollection()
    kpi_rows = [
        ["Active Cells", str(c["total"]), "Strong", str(c["strong"])],
        ["Moderate", str(c["moderate"]), "Max Intensity", str(c["max_intensity"])],
        ["Impact Areas", str(len(fc["features"])), "", ""],
    ]
    kpi = Table(kpi_rows, colWidths=[45 * mm, 40 * mm, 45 * mm, 40 * mm])
    kpi.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(kpi)
    story.append(Spacer(1, 5 * mm))

    # --- How to read this briefing (legend) -----------------------------------
    story.append(Paragraph("How to read this briefing", styles["Heading2"]))
    note = ParagraphStyle("legendnote", parent=styles["Normal"], fontSize=8.5,
                          leading=11, textColor=colors.HexColor("#333333"))
    white = ParagraphStyle("legwhite", parent=cell, fontSize=8.5,
                           textColor=colors.white)
    legdesc = ParagraphStyle("legdesc", parent=cell, fontSize=8.5, leading=11)
    class_rows = [[
        Paragraph("<b>Class</b>", cell),
        Paragraph("<b>Radar reflectivity</b>", cell),
        Paragraph("<b>What it means</b>", cell),
    ], [
        Paragraph("<b>STRONG</b>", white),
        Paragraph("Red or heavier core (BoM level 12+, or level 10-11 over a "
                  "large area)", legdesc),
        Paragraph("Intense cell — potential for heavy rain, hail, gusty winds. "
                  "Watch closely.", legdesc),
    ], [
        Paragraph("<b>MODERATE</b>", white),
        Paragraph("Yellow to orange (BoM level 8-11)", legdesc),
        Paragraph("Developing / active shower or storm cell worth tracking.",
                  legdesc),
    ], [
        Paragraph("<b>WEAK</b>", white),
        Paragraph("Green / blue light echo (BoM level 3-7)", legdesc),
        Paragraph("Light rain or showers; shown as outlines only, no impact "
                  "area.", legdesc),
    ]]
    class_tbl = Table(class_rows, colWidths=[24 * mm, 66 * mm, 78 * mm])
    class_tbl.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
        ("BACKGROUND", (0, 1), (0, 1), colors.HexColor("#d62728")),
        ("BACKGROUND", (0, 2), (0, 2), colors.HexColor("#ff7f0e")),
        ("BACKGROUND", (0, 3), (0, 3), colors.HexColor("#5b8def")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(class_tbl)
    story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(
        "<b>Score</b> — a relative intensity index (roughly 20-100) combining "
        "how heavy the echo is (its BoM reflectivity levels) with its size; "
        "higher = more significant. It is a tracker heuristic, not a BoM "
        "product. <b>Area km²</b> — the cell's echo footprint. <b>Movement</b> "
        "— direction and speed of the cell, fitted over its recent track "
        "(compass heading the storm is moving <i>towards</i>); shown as "
        "“quasi-stationary” below 5 km/h. <b>Position</b> — latitude "
        "/ longitude of the cell core. <b>Impact area</b> — the cell's current "
        "ellipse swept 30 minutes along its motion vector: the area it is "
        "expected to affect if it holds course and intensity.", note))
    story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(
        "Radar-indicated and automatically tracked — a decision-support aid, "
        "not an official warning. Always cross-check BoM warnings.",
        ParagraphStyle("legcaveat", parent=note, fontSize=8,
                       textColor=colors.HexColor("#8a4b08"))))
    story.append(Spacer(1, 5 * mm))

    # --- Tracked cells (severity first) ---------------------------------------
    story.append(Paragraph("Tracked cells (last "
                           f"{storm_data.ACTIVE_WINDOW_MINUTES} min)",
                           styles["Heading2"]))
    cells_df = storm_data.active_cells()
    if cells_df.empty:
        story.append(Paragraph("No radar cells currently tracked.",
                               styles["Italic"]))
    else:
        cells_df["_prio"] = cells_df["classification"].map(
            lambda cls: storm_data.classify(cls)[0])
        cells_df = cells_df.sort_values(["_prio", "intensity_score"],
                                        ascending=[True, False])
        header = [Paragraph(f"<b>{h}</b>", cell) for h in
                  ("Cell", "Radar", "Class", "Score", "Area km²",
                   "Movement", "Position", "Last seen")]
        rows = [header]
        row_styles = []
        for i, (_, r) in enumerate(cells_df.iterrows(), start=1):
            cls = str(r.get("classification") or "—")
            colour = storm_data.classify(cls)[1]
            if pd.notna(r.get("speed_kmh")) and pd.notna(r.get("bearing_deg")):
                movement = (f"{bearing_to_cardinal(r['bearing_deg'])} "
                            f"{r['speed_kmh']:.0f} km/h")
            elif pd.notna(r.get("speed_kmh")):
                movement = "quasi-stationary"
            else:
                movement = "—"
            position = (f"{r['latitude']:.3f}, {r['longitude']:.3f}"
                        if pd.notna(r.get("latitude")) else "—")
            rows.append([
                Paragraph(str(r["cell_id"]), cell),
                Paragraph(str(r.get("radar_id") or "—"), cell),
                Paragraph(cls.upper(), cell),
                Paragraph(f"{r['intensity_score']:.0f}", cell),
                Paragraph(f"{r['area_km2']:.0f}", cell),
                Paragraph(movement, cell),
                Paragraph(position, cell),
                Paragraph(str(r.get("frame_ts") or "—")[11:16], cell),
            ])
            row_styles.append(("TEXTCOLOR", (2, i), (2, i),
                               colors.HexColor(colour)))
            row_styles.append(("FONTNAME", (2, i), (2, i), "Helvetica-Bold"))
        t = _table(rows, [25 * mm, 16 * mm, 25 * mm, 14 * mm, 18 * mm,
                          27 * mm, 30 * mm, 17 * mm])
        t.setStyle(TableStyle(row_styles))
        story.append(t)
    story.append(Spacer(1, 5 * mm))

    # --- Impact areas ---------------------------------------------------------
    if fc["features"]:
        story.append(Paragraph("Impact areas (next "
                               f"{fc['features'][0]['properties'].get('projection_minutes', 30)}"
                               " min, ellipse swept along motion)",
                               styles["Heading2"]))
        header = [Paragraph(f"<b>{h}</b>", cell) for h in
                  ("Cell", "Class", "Valid from", "Vertices (lon/lat ring)")]
        rows = [header]
        for f in fc["features"]:
            p = f["properties"]
            ring = f["geometry"]["coordinates"][0]
            lats = [pt[1] for pt in ring]
            lons = [pt[0] for pt in ring]
            extent = (f"{len(ring)} pts, bounds "
                      f"{min(lats):.2f}..{max(lats):.2f} S, "
                      f"{min(lons):.2f}..{max(lons):.2f} E")
            rows.append([
                Paragraph(str(p.get("cell_id")), cell),
                Paragraph(str(p.get("classification", "")).upper(), cell),
                Paragraph(str(p.get("valid_from") or "—")[11:16], cell),
                Paragraph(extent, cell),
            ])
        story.append(_table(rows, [28 * mm, 24 * mm, 24 * mm, 96 * mm]))
        story.append(Paragraph(
            "Full polygons are exportable as GeoJSON from the Storm Tracker "
            "page (Impact areas button).", styles["Italic"]))
        story.append(Spacer(1, 5 * mm))

    # --- Latest annotated frame per radar -------------------------------------
    for radar_id in radars:
        frames = storm_data.annotated_frames(radar_id)
        if not frames:
            continue
        latest = frames[-1]
        path = os.path.join(STORM_FRAMES_DIR, latest["file"])
        if not os.path.exists(path):
            continue
        story.append(KeepTogether([
            Paragraph(f"Radar {radar_id} — {latest['label']}",
                      styles["Heading3"]),
            Image(path, width=130 * mm, height=130 * mm),
            Spacer(1, 4 * mm),
        ]))

    # --- Recent alerts --------------------------------------------------------
    alerts = storm_data.recent_alerts(limit=15)
    story.append(Paragraph("Recent alerts (change-only log)", styles["Heading2"]))
    if alerts.empty:
        story.append(Paragraph("No storm alerts recorded.", styles["Italic"]))
    else:
        header = [Paragraph(f"<b>{h}</b>", cell) for h in
                  ("Time", "Type", "Detail")]
        rows = [header]
        for _, r in alerts.iterrows():
            rows.append([
                Paragraph(str(r["timestamp"])[5:16], cell),
                Paragraph(str(r["alert_type"] or "—"), cell),
                Paragraph(str(r["message"] or "—"), cell),
            ])
        story.append(_table(rows, [28 * mm, 26 * mm, 118 * mm]))

    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph(
        "Source: Bureau of Meteorology radar imagery; cells detected and "
        "tracked by Watchdesk's experimental storm tracker. Situational "
        "awareness only — always act on official BoM warnings.",
        ParagraphStyle("src", parent=styles["Normal"], fontSize=7.5,
                       textColor=colors.HexColor("#5f6368"))))

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                            topMargin=15 * mm, bottomMargin=15 * mm,
                            leftMargin=15 * mm, rightMargin=15 * mm,
                            title="Watchdesk Storm Cell Briefing")
    _furniture = _page_furniture("Storm Cell Briefing")
    doc.build(story, onFirstPage=_furniture, onLaterPages=_furniture)
    buffer.seek(0)
    filename = f"storm_briefing_{datetime.now():%Y%m%d_%H%M}.pdf"
    return filename, buffer.getvalue()


_BAND_COLOURS = {"major": "#d62728", "moderate": "#ff7f0e",
                 "minor": "#e6c700", "below": "#9aa0a6"}


def _stick_drawing(current, levels, impacts, width=170, height=300):
    """The linear flood-gauge stick as a reportlab vector Drawing (no kaleido:
    plotly image export hangs on some hosts, and vectors print crisper)."""
    import pandas as pd
    from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
    from reportlab.lib import colors

    lv = {k: (float(levels[k]) if levels and levels.get(k) is not None
              and pd.notna(levels.get(k)) else None)
          for k in ("minor", "moderate", "major")} if levels else {}
    heights = [v for v in lv.values() if v is not None]
    if current is not None and pd.notna(current):
        heights.append(float(current))
    if impacts is not None and not impacts.empty:
        heights += impacts["height_m"].dropna().tolist()
    if not heights:
        heights = [0.0, 1.0]
    lo, hi = min(heights), max(heights)
    span = max(hi - lo, 0.5)
    top, base = hi + span * 0.10, lo - span * 0.15

    x0, x1 = 55, 120           # stick body
    pad_bottom, pad_top = 16, 8
    plot_h = height - pad_bottom - pad_top

    def y(v):
        return pad_bottom + (v - base) / (top - base) * plot_h

    d = Drawing(width, height)

    def band(y0v, y1v, hexcolour):
        c = colors.HexColor(hexcolour)
        d.add(Rect(x0, y(y0v), x1 - x0, y(min(y1v, top)) - y(y0v),
                   fillColor=colors.Color(c.red, c.green, c.blue, alpha=0.22),
                   strokeColor=None))

    if lv.get("minor") is not None:
        band(lv["minor"], lv.get("moderate") or lv.get("major") or top,
             _BAND_COLOURS["minor"])
    if lv.get("moderate") is not None:
        band(lv["moderate"], lv.get("major") or top, _BAND_COLOURS["moderate"])
    if lv.get("major") is not None:
        band(lv["major"], top, _BAND_COLOURS["major"])

    # water column
    if current is not None and pd.notna(current) and current > base:
        d.add(Rect(x0, y(base), x1 - x0, y(min(float(current), top)) - y(base),
                   fillColor=colors.Color(0.12, 0.47, 0.71, alpha=0.55),
                   strokeColor=None))
        d.add(Line(x0 - 14, y(current), x1 + 6, y(current),
                   strokeColor=colors.HexColor("#1f77b4"), strokeWidth=2))
        d.add(String(x0 - 16, y(current) - 3, f"{current:.2f} m",
                     fontName="Helvetica-Bold", fontSize=8,
                     fillColor=colors.HexColor("#1f77b4"), textAnchor="end"))

    # stick outline
    d.add(Rect(x0, y(base), x1 - x0, y(top) - y(base),
               fillColor=None, strokeColor=colors.HexColor("#5f6368"),
               strokeWidth=1.2))

    # class level lines + labels
    for cls in ("minor", "moderate", "major"):
        v = lv.get(cls)
        if v is None:
            continue
        colour = colors.HexColor(_BAND_COLOURS[cls])
        d.add(Line(x0, y(v), x1, y(v), strokeColor=colour, strokeWidth=1.2,
                   strokeDashArray=[3, 2]))
        d.add(String(x1 + 4, y(v) - 3, f"{cls.title()} {v:g} m",
                     fontName="Helvetica", fontSize=7, fillColor=colour))

    # impact markers (heights are detailed in the table)
    if impacts is not None and not impacts.empty:
        for h in impacts["height_m"].dropna():
            d.add(Polygon([x0 - 8, y(h) - 3, x0 - 8, y(h) + 3, x0 - 2, y(h)],
                          fillColor=colors.HexColor("#1f77b4"),
                          strokeColor=None))

    # scale (base / top)
    d.add(String(x0 - 16, y(base) - 3, f"{base:.1f}", fontName="Helvetica",
                 fontSize=7, fillColor=colors.HexColor("#5f6368"),
                 textAnchor="end"))
    d.add(String(x0 - 16, y(top) - 3, f"{top:.1f}", fontName="Helvetica",
                 fontSize=7, fillColor=colors.HexColor("#5f6368"),
                 textAnchor="end"))
    return d


def _trend_drawing(hist, levels, width=330, height=300):
    """Recent height history as a reportlab vector line chart."""
    import pandas as pd
    from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
    from reportlab.lib import colors

    d = Drawing(width, height)
    pad_l, pad_r, pad_b, pad_t = 34, 8, 24, 8
    plot_w, plot_h = width - pad_l - pad_r, height - pad_b - pad_t

    ts = pd.to_datetime(hist["timestamp"])
    xs = ts.astype("int64") / 1e9
    ys = hist["height_m"].astype(float)
    lv = [float(levels[k]) for k in ("minor", "moderate", "major")
          if levels and levels.get(k) is not None and pd.notna(levels.get(k))]
    ylo = min(ys.min(), min(lv) if lv else ys.min())
    yhi = max(ys.max(), max(lv) if lv else ys.max())
    yspan = max(yhi - ylo, 0.3)
    ylo, yhi = ylo - yspan * 0.08, yhi + yspan * 0.08
    xlo, xhi = xs.min(), xs.max()
    if xhi <= xlo:
        xlo, xhi = xlo - 1800, xhi + 1800

    def X(v):
        return pad_l + (v - xlo) / (xhi - xlo) * plot_w

    def Y(v):
        return pad_b + (v - ylo) / (yhi - ylo) * plot_h

    d.add(Rect(pad_l, pad_b, plot_w, plot_h, fillColor=None,
               strokeColor=colors.HexColor("#c8d0da"), strokeWidth=0.8))

    # y gridlines + labels
    for i in range(5):
        v = ylo + (yhi - ylo) * i / 4
        d.add(Line(pad_l, Y(v), pad_l + plot_w, Y(v),
                   strokeColor=colors.HexColor("#e3e8ee"), strokeWidth=0.5))
        d.add(String(pad_l - 4, Y(v) - 3, f"{v:.2f}", fontName="Helvetica",
                     fontSize=7, fillColor=colors.HexColor("#5f6368"),
                     textAnchor="end"))

    # x tick labels
    for i in range(4):
        v = xlo + (xhi - xlo) * i / 3
        label = pd.to_datetime(v, unit="s").strftime("%d %b %H:%M")
        d.add(String(min(X(v), pad_l + plot_w - 20), pad_b - 12, label,
                     fontName="Helvetica", fontSize=7,
                     fillColor=colors.HexColor("#5f6368"),
                     textAnchor="middle" if 0 < i < 3 else
                     ("start" if i == 0 else "end")))

    # flood class levels
    for cls in ("minor", "moderate", "major"):
        v = (levels or {}).get(cls)
        if v is None or pd.isna(v) or not (ylo <= float(v) <= yhi):
            continue
        colour = colors.HexColor(_BAND_COLOURS[cls])
        d.add(Line(pad_l, Y(float(v)), pad_l + plot_w, Y(float(v)),
                   strokeColor=colour, strokeWidth=1, strokeDashArray=[3, 2]))
        d.add(String(pad_l + 2, Y(float(v)) + 2, cls.title(),
                     fontName="Helvetica", fontSize=7, fillColor=colour))

    points = []
    for xv, yv in zip(xs, ys):
        points += [X(xv), Y(yv)]
    if len(points) >= 4:
        d.add(PolyLine(points, strokeColor=colors.HexColor("#1f77b4"),
                       strokeWidth=1.4))
    elif len(points) == 2:
        d.add(Rect(points[0] - 2, points[1] - 2, 4, 4,
                   fillColor=colors.HexColor("#1f77b4"), strokeColor=None))
    return d


def build_station_pdf(station_key):
    """Return (filename, bytes) for a detailed one-gauge flood briefing:
    current state, the linear gauge stick, the recent trend, and the Local
    Flood Guide watch points / expected impacts. Drawn with reportlab vector
    graphics only — no kaleido/Chromium needed."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)
    except ImportError as e:
        raise ReportingUnavailable(
            "The 'reportlab' package is required for PDF reports "
            "(pip install reportlab).") from e

    import pandas as pd

    from app.pages import station as station_page

    station_key = str(station_key).strip().lower()
    latest = flood_data.station_latest(station_key)
    station_name = (latest or {}).get("station_name") or station_key.title()
    levels = flood_data.load_flood_levels().get(station_key)
    impacts = flood_data.load_gauge_impacts(station_key)
    current = latest["height_m"] if latest else None
    priority, label, colour = flood_data.classify_station(
        current if current is not None else float("nan"), levels)

    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle("impact", parent=styles["Normal"], fontSize=9,
                                leading=11.5)
    story = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    story.extend(_masthead(f"Flood Gauge Briefing<br/>{station_name}",
                           f"Generated {now}", width_mm=184))

    # --- Current state -------------------------------------------------------
    def lv(key):
        v = (levels or {}).get(key)
        return f"{v:g} m" if v is not None and pd.notna(v) else "—"

    state_rows = [
        ["Latest height",
         f"{current:.2f} m" if current is not None and pd.notna(current) else "—",
         "Classification", label],
        ["Last observation", str((latest or {}).get("timestamp") or "no data"),
         "Tendency", (latest or {}).get("tendency") or "—"],
        ["Minor level", lv("minor"), "Moderate level", lv("moderate")],
        ["Major level", lv("major"), "Catchment",
         (latest or {}).get("catchment") or "—"],
    ]
    state = Table(state_rows, colWidths=[38 * mm, 52 * mm, 38 * mm, 52 * mm])
    state.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("TEXTCOLOR", (3, 0), (3, 0), colors.HexColor(colour)),
        ("FONTNAME", (3, 0), (3, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(state)
    story.append(Spacer(1, 5 * mm))

    # --- Gauge stick + trend graph side by side (vector drawings) ------------
    stick_cell = _stick_drawing(current, levels, impacts,
                                width=185, height=310)
    hist = flood_data.station_history(station_key, days=30)
    if hist.empty:
        hist = flood_data.station_history(station_key)

    caption = ParagraphStyle("cap", parent=styles["Normal"], fontSize=9,
                             fontName="Helvetica-Bold")
    if not hist.empty:
        graph_cell = _trend_drawing(hist, levels, width=320, height=310)
        pair = Table([[Paragraph("Flood gauge", caption),
                       Paragraph("Height — last 30 days", caption)],
                      [stick_cell, graph_cell]],
                     colWidths=[68 * mm, 116 * mm])
        pair.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(pair)
    else:
        story.append(Paragraph("Flood gauge", caption))
        story.append(stick_cell)
        story.append(Paragraph("No observations recorded for this station yet.",
                               styles["Italic"]))
    story.append(Spacer(1, 5 * mm))

    # --- Rate of rise --------------------------------------------------------
    # Same numbers as the station page, including the disclaimer: a briefing
    # PDF gets forwarded and printed, so an ETA must never travel without it.
    try:
        from app.modules.flood import trend as flood_trend
        analysis = flood_trend.analyse(station_key, levels=levels,
                                       impacts=impacts)
        rainfall = flood_trend.catchment_rainfall(station_key)
        accuracy = flood_trend.accuracy_summary(station_key=station_key)
    except Exception:
        log.exception("Trend block failed for %s briefing", station_key)
        analysis, rainfall, accuracy = None, None, None

    story.append(Paragraph("Rate of rise", styles["Heading2"]))
    if not analysis or analysis.get("rate_m_hr") is None:
        story.append(Paragraph(
            "Not enough recent observations to compute a trend.",
            styles["Italic"]))
    else:
        target = str(analysis.get("target_name") or "")
        if analysis.get("eta_point"):
            eta = (f"{target.title()} potentially reached "
                   f"{analysis['eta_early']:%H:%M}–{analysis['eta_late']:%H:%M}")
        else:
            eta = analysis.get("eta_reason") or "No projection"
        trend_rows = [
            ["Rate", f"{analysis['rate_m_hr']:+.2f} m/hr",
             "Acceleration", analysis.get("accel_label") or "—"],
            ["Threshold distance",
             ("—" if analysis.get("distance_m") is None
              else f"{analysis['distance_m']:.2f} m below {target.title()}"),
             "Window", f"last {analysis['span_minutes']} min "
                       f"({analysis['reading_count']} readings)"],
        ]
        trend_table = Table(trend_rows,
                            colWidths=[38 * mm, 52 * mm, 38 * mm, 52 * mm])
        trend_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
            ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(trend_table)
        story.append(Spacer(1, 3 * mm))
        summary_line = f"<b>{analysis['headline']}</b> — {eta}"
        if rainfall and rainfall.get("max_mm"):
            where = rainfall.get("catchment") or "the surrounding catchment"
            summary_line += (f". {rainfall['max_mm']:.0f} mm rain in {where} "
                             f"({rainfall['wettest']}, last "
                             f"{rainfall['window_hours']:g} h).")
        story.append(Paragraph(summary_line, styles["Normal"]))
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph(
            f"<font color='#d62728'><b>{flood_trend.DISCLAIMER}</b></font>",
            ParagraphStyle("disc", parent=styles["Normal"], fontSize=8,
                           leading=10)))
        if accuracy and accuracy["total"]:
            hit = accuracy["hit_rate"]
            window = accuracy["within_range_rate"]
            err = accuracy["median_abs_error_minutes"]
            story.append(Spacer(1, 2 * mm))
            story.append(Paragraph(
                f"Track record at this gauge: {accuracy['total']} projections "
                f"verified, {hit * 100:.0f}% reached the threshold"
                + (f", {window * 100:.0f}% inside the quoted window"
                   if window is not None else "")
                + (f", median error {err:.0f} min." if err is not None else "."),
                ParagraphStyle("acc", parent=styles["Normal"], fontSize=8,
                               leading=10)))
        readings = analysis.get("readings") or []
        if readings:
            reading_rows = [["Time", "Height", "Change"]]
            previous = None
            for ts, height in readings[-10:]:
                change = "" if previous is None else f"{height - previous:+.2f} m"
                reading_rows.append([f"{ts:%H:%M}", f"{height:.2f} m", change])
                previous = height
            reading_table = Table(reading_rows,
                                  colWidths=[25 * mm, 25 * mm, 25 * mm])
            reading_table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c8d0da")),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph("Measurements used", caption))
            story.append(reading_table)
    story.append(Spacer(1, 5 * mm))

    # --- Watch points / impacts ----------------------------------------------
    story.append(Paragraph("Watch points and expected impacts",
                           styles["Heading2"]))
    if impacts.empty:
        story.append(Paragraph(
            "No Local Flood Guide impact information is available for this "
            "gauge.", styles["Italic"]))
    else:
        band_colours = {"major": "#d62728", "moderate": "#ff7f0e",
                        "minor": "#e6c700", "below": "#9aa0a6"}
        header = [Paragraph("<b>Height</b>", cell_style),
                  Paragraph("<b>Status</b>", cell_style),
                  Paragraph("<b>Expected impacts / previous floods</b>", cell_style)]
        rows, row_styles = [header], []
        for i, (_, r) in enumerate(impacts.iterrows(), start=1):
            h = r["height_m"]
            reached = (current is not None and pd.notna(current)
                       and current >= h)
            cls = station_page._class_of(h, levels)
            rows.append([
                Paragraph(f"<b>{h:.2f} m</b>", cell_style),
                Paragraph("reached" if reached else "", cell_style),
                Paragraph(str(r["impact"]), cell_style),
            ])
            row_styles.append(
                ("TEXTCOLOR", (0, i), (0, i), colors.HexColor(band_colours[cls])))
            if reached:
                row_styles.append(
                    ("BACKGROUND", (0, i), (-1, i), colors.HexColor("#ddeaf6")))
        imp_table = Table(rows, colWidths=[22 * mm, 18 * mm, 142 * mm],
                          repeatRows=1)
        imp_table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c8d0da")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ] + row_styles))
        story.append(imp_table)
        story.append(Spacer(1, 4 * mm))
        guides = impacts[["town", "source_pdf"]].drop_duplicates()
        source = ("Impact information extracted from VICSES Local Flood "
                  "Guide(s): " +
                  "; ".join(f"{t} ({s})" for t, s in
                            zip(guides["town"], guides["source_pdf"])) +
                  ". Impacts are indicative only — no two floods are the same.")
        story.append(Paragraph(source, ParagraphStyle(
            "src", parent=styles["Normal"], fontSize=7.5,
            textColor=colors.HexColor("#5f6368"))))

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            leftMargin=13 * mm, rightMargin=13 * mm,
                            title=f"Flood Gauge Briefing — {station_name}")
    _furniture = _page_furniture(f"Flood Gauge Briefing — {station_name}")
    doc.build(story, onFirstPage=_furniture, onLaterPages=_furniture)
    buffer.seek(0)

    safe = "".join(c if c.isalnum() or c in " -_" else "_"
                   for c in station_name)[:60].strip().replace(" ", "_")
    filename = f"gauge_briefing_{safe}_{datetime.now():%Y%m%d_%H%M}.pdf"
    return filename, buffer.getvalue()
