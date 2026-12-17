"""EM-COP access switched off (config.EMCOP_ENABLED = False, 2026-12-17).

Nothing may open a browser or a session to EM-COP: the power collector does not
start (boot, Admin, watchdog), the scraper refuses even if built, the
quick-launch refuses. And with nothing collected, the last outages stored are
never shown as current. conftest's autouse `emcop_on` turns it ON for the rest
of the suite; every test here turns it OFF again.
"""
import re
from datetime import datetime
from pathlib import Path

import pytest

from app import api_intel, briefing, chrome, collector, config, database, intel_feed
from app.config import EMCOP_DISABLED_MESSAGE
from app.modules.emcop import launcher
from app.modules.power import data as power_data
from app.modules.power import outages
from app.modules.power import scraper as power_scraper
from tests.conftest import SHIPPED_EMCOP_ENABLED

T0 = datetime(2026, 11, 4, 10, 0)


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setattr(config, "EMCOP_ENABLED", False)
    # Anything that tries to start Chrome fails the test outright.
    monkeypatch.setattr(chrome, "start", lambda *a, **k: pytest.fail(
        "a browser was started while EM-COP is switched off"))
    return monkeypatch


def _cfg():
    cfg = config.load_config()
    cfg["emcop"]["username"] = "someone"
    cfg["emcop"]["password"] = "pw"
    cfg["power"]["autostart"] = True
    return cfg


def test_shipped_switch_is_off():
    assert SHIPPED_EMCOP_ENABLED is False
    source = (Path(config.__file__)).read_text(encoding="utf-8")
    assert re.search(r"^EMCOP_ENABLED = False$", source, re.M)


# --- the collector ------------------------------------------------------------
def test_start_power_refuses_before_building_a_scraper(off):
    off.setattr(collector, "credentials_set", lambda cfg=None: True)
    off.setattr(collector, "PowerScraper", lambda cfg: pytest.fail(
        "PowerScraper built while EM-COP is switched off"))
    m = collector.CollectorManager()
    ok, msg = m.start_power()
    assert not ok and msg == EMCOP_DISABLED_MESSAGE
    assert m.status()["power"]["running"] is False
    assert m.status()["power"]["disabled"] is True


def test_watchdog_never_wants_power_even_with_autostart_and_a_start_request(off):
    m = collector.CollectorManager()
    m._power_desired = True                 # as if an admin had pressed Start
    assert m.power_wanted(_cfg()) is False


def test_restart_power_still_refuses(off):
    m = collector.CollectorManager()
    ok, msg = m.restart_power()
    assert not ok and msg == EMCOP_DISABLED_MESSAGE


def test_boot_autostart_skips_power(off):
    off.setattr(collector, "load_config", _cfg)
    from app import localities
    off.setattr(localities, "autofetch", lambda *a, **k: None)
    m = collector.CollectorManager()
    started = []
    for name in dir(m):
        if name.startswith("start_"):
            off.setattr(m, name, lambda n=name: started.append(n) or (True, ""))
    m.autostart()
    assert "start_power" not in started
    assert "start_flood" in started         # the rest still boot


# --- the scraper itself -------------------------------------------------------
def test_scraper_cycle_refuses_and_opens_nothing(off):
    s = power_scraper.PowerScraper(_cfg())
    with pytest.raises(RuntimeError, match="switched off"):
        s.scrape_cycle()
    assert s.driver is None
    with pytest.raises(RuntimeError, match="switched off"):
        s._init_driver()


# --- the quick-launch ---------------------------------------------------------
def test_quick_launch_refuses(off):
    off.setattr(launcher.threading, "Thread", lambda *a, **k: pytest.fail(
        "launch thread started while EM-COP is switched off"))
    assert launcher.launch_emcop(_cfg()) == EMCOP_DISABLED_MESSAGE


def test_quick_launch_worker_refuses(off):
    off.setattr(launcher, "_drivers", [])
    launcher._launch(_cfg())
    status = launcher.get_status()
    assert status["message"] == EMCOP_DISABLED_MESSAGE
    assert not status["busy"]


# --- stored data is history, never current ------------------------------------
def _store_some_power():
    outages.sync([
        {"locations": ["BELGRAVE", "TECOMA"], "customers_off": 900,
         "type": "Unplanned", "first_seen": "2026-11-04 09:00:00",
         "cells": ["BELGRAVE, TECOMA", "", "900", "", "Unplanned", "09:00"]},
    ], now=T0)
    database.insert_rows("power_timeseries", [{
        "timestamp": "2026-11-04 09:59:00", "customers_off": 900,
        "power_dependant_off": 0, "planned": 0, "unplanned": 900}])
    database.insert_rows("geocode_cache", [
        {"location": "BELGRAVE", "latitude": -37.91, "longitude": 145.35},
        {"location": "TECOMA", "latitude": -37.91, "longitude": 145.34}])


def test_current_power_readers_return_nothing(db, monkeypatch):
    _store_some_power()
    # Sanity: with EM-COP on, the stored outage reads as current.
    assert power_data.latest_totals()["customers_off"] == 900
    assert outages.outage_count(power_data.active_outages()) == 1
    ref = power_data.outage_events().iloc[0]["outage_ref"]

    monkeypatch.setattr(config, "EMCOP_ENABLED", False)
    assert power_data.latest_totals() is None
    assert power_data.active_outages().empty
    assert power_data.map_outages() is not None and power_data.map_outages().empty
    assert power_data.outage_events().empty
    assert api_intel._power() == []
    assert intel_feed._context_sources()["outages"].empty

    # History is untouched: ranges, the outage itself, the timeseries.
    assert not power_data.outages_in_range("2026-11-04 08:00:00",
                                           "2026-11-04 11:00:00").empty
    assert power_data.outage(ref) is not None
    assert len(power_data.load_timeseries()) == 1
    assert api_intel._power(include_resolved=True)


def test_briefing_does_not_list_power_as_a_source(db, monkeypatch):
    now = datetime(2026, 12, 17, 10, 0)
    names_on = [s.name for s in briefing._sources(config.load_config(), now)]
    assert "Power" in names_on
    monkeypatch.setattr(config, "EMCOP_ENABLED", False)
    names_off = [s.name for s in briefing._sources(config.load_config(), now)]
    assert "Power" not in names_off
    assert set(names_on) - set(names_off) == {"Power"}


def test_power_page_says_it_is_switched_off(off):
    from app.pages import power as power_page
    assert EMCOP_DISABLED_MESSAGE in str(power_page.layout())
