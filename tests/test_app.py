"""
Route, database-builder, and solar system tests.
Uses a tiny catalog in a temp directory: no network, no real astronomy.db.
"""
import datetime
import sqlite3

import pytest

import app
import build_db
import solar_system as ss

# (Name, Type, RA, Dec, Const, V-Mag, M, Common names)
CATALOG = [
    ("NGC0224", "G",   "00:42:44.35", "+41:16:08.6", "And", "3.44", "031", "Andromeda Galaxy"),
    ("NGC3031", "G",   "09:55:33.17", "+69:03:55.0", "UMa", "6.94", "081", "Bode's Galaxy"),
    ("NGC1976", "Cl+N", "05:35:16.48", "-05:23:22.8", "Ori", "4.00", "042", "Orion Nebula"),
    ("NGC7023", "RfN", "21:01:35.62", "+68:10:10.4", "Cep", "7.20", "", "Iris Nebula"),
    ("IC0011",  "Dup", "00:52:59.35", "+56:37:18.8", "Cas", "", "", ""),
    ("NGC9999", "NonEx", "01:00:00.0", "+10:00:00.0", "Psc", "", "", ""),
    ("M040",    "**",  "12:22:16.1",  "+58:05:04",   "UMa", "8.00", "040", ""),
    ("Mel022",  "OCl", "03:47:28.6",  "+24:06:19",   "Tau", "1.20", "045", "Pleiades"),
    ("Mel111",  "OCl", "12:25:06.0",  "+26:06:00",   "Com", "1.80", "", "Coma Star Cluster"),
]
FIELDS = ("Name", "Type", "RA", "Dec", "Const", "V-Mag", "M", "Common names")


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "astronomy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(build_db.SCHEMA)
    records = [build_db.process_row(dict(zip(FIELDS, row))) for row in CATALOG]
    conn.executemany(build_db.INSERT_SQL, [r for r in records if r])
    conn.commit()
    conn.close()

    monkeypatch.setattr(app, "DB_PATH", str(db_path))
    monkeypatch.setattr(app, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(ss, "_get_tles", lambda: {})   # fallback TLEs, no network
    return app.app.test_client()


# ── Solar System location ─────────────────────────────────────────────────────

def test_solar_system_uses_saved_location(client, monkeypatch):
    seen = []
    real = ss.get_all_planets
    monkeypatch.setattr(ss, "get_all_planets",
                        lambda lat, lon: seen.append((lat, lon)) or real(lat, lon))
    client.post("/api/location", json={"lat": 35.8, "lon": -78.6, "name": "Raleigh"})
    html = client.get("/solar-system").get_data(as_text=True)
    assert seen == [(35.8, -78.6)]
    assert "from Raleigh" in html
    assert "set your location</a>" not in html


def test_solar_system_without_location(client):
    resp = client.get("/solar-system")
    assert resp.status_code == 200
    assert "set your location</a>" in resp.get_data(as_text=True)


# ── Constellations ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("abbr", sorted(app.CONSTELLATION_NAMES))
def test_canonical_constellation_any_case(abbr):
    for variant in (abbr, abbr.lower(), abbr.upper()):
        assert app.canonical_constellation(variant) == abbr


@pytest.mark.parametrize("url", ["/constellation/UMa", "/constellation/uma",
                                 "/search?const=UMa"])
def test_mixed_case_constellation(client, url):
    resp = client.get(url)
    assert resp.status_code == 200
    assert "NGC 3031" in resp.get_data(as_text=True)


def test_unknown_constellation_404(client):
    assert client.get("/constellation/Xyz").status_code == 404


# ── Best months ───────────────────────────────────────────────────────────────

def test_months_in_range():
    assert app.months_in_range("Oct–Dec") == ["Oct", "Nov", "Dec"]
    assert app.months_in_range("Nov–Jan") == ["Nov", "Dec", "Jan"]
    assert app.months_in_range(None) == []


@pytest.mark.parametrize("ra_hour", range(24))
def test_every_ra_spans_three_months(ra_hour):
    best = build_db.best_months(f"{ra_hour:02d}:30:00")
    months = app.months_in_range(best)
    assert len(months) == 3
    for month in months:
        assert best in app.ranges_containing(month)


def test_tonight_includes_peak_month(client, monkeypatch):
    # Orion Nebula is stored as "Nov–Jan"
    for month, expected in [("Nov", True), ("Dec", True), ("Jan", True), ("Jun", False)]:
        monkeypatch.setattr(app, "current_month", lambda: month)
        html = client.get("/browse/tonight").get_data(as_text=True)
        assert ("NGC 1976" in html) is expected, month


def test_month_follows_the_clock(client, monkeypatch):
    """The month must not be frozen at startup."""
    class Clock(datetime.datetime):
        today_ = datetime.datetime(2026, 12, 31, 23, 59)

        @classmethod
        def now(cls, tz=None):
            return cls.today_

    monkeypatch.setattr(app.datetime, "datetime", Clock)
    assert "s Sky — Dec" in client.get("/browse/tonight").get_data(as_text=True)
    Clock.today_ = datetime.datetime(2027, 1, 1, 0, 1)
    assert "s Sky — Jan" in client.get("/browse/tonight").get_data(as_text=True)


def test_home_picks_include_peak_month(client, monkeypatch):
    monkeypatch.setattr(app, "current_month", lambda: "Dec")
    assert app.enrich({"best_months": "Nov–Jan"})["in_season"] is True
    assert client.get("/").status_code == 200


# ── M40 / M45 ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("number", [40, 45])
def test_messier_only_objects(client, number):
    resp = client.get(f"/object/M{number}", follow_redirects=True)
    assert resp.status_code == 200
    assert f"M {number}" in resp.get_data(as_text=True)
    assert client.get(f"/api/autocomplete?q=M{number}").json[0]["value"] == f"M {number}"


def test_pleiades_found_by_name(client):
    assert client.get("/api/autocomplete?q=pleiades").json[0]["value"] == "M 45"


def test_other_non_ngc_entries_still_skipped():
    assert build_db.parse_name("Mel111") == (None, None)


# ── Ceres ─────────────────────────────────────────────────────────────────────

def test_ceres_matches_jpl_horizons():
    """Geocentric apparent RA/Dec and V mag from JPL Horizons, 2026-12-24 00:00 UTC."""
    pos = ss.get_planet_position("Ceres", dt=datetime.datetime(2026, 12, 24))
    assert pos["ra_deg"] == pytest.approx(113.324, abs=0.05)
    assert pos["dec_deg"] == pytest.approx(28.378, abs=0.05)
    assert pos["magnitude"] == pytest.approx(7.1, abs=0.1)
    assert pos["dist_au"] == pytest.approx(1.666, abs=0.005)


def test_ceres_listed():
    names = [p["name"] for p in ss.get_all_planets(35.8, -78.6)]
    assert "Ceres" in names


# ── Comets ────────────────────────────────────────────────────────────────────

# JPL Horizons, geocentric, 2026-12-24 00:00 UTC:
# (name, apparent RA, apparent Dec, total mag, Earth dist AU, Sun dist AU)
COMETS_JPL = [
    ("1P/Halley", 124.694, 2.443, 25.5, 34.213, 34.997),
    ("2P/Encke", 338.602, 4.455, 16.0, 0.918, 1.096),
    ("9P/Tempel 1", 149.175, 25.019, 19.9, 2.728, 3.429),
    ("17P/Holmes", 246.973, -36.885, 20.4, 4.270, 3.410),
    ("67P/Churyumov-Gerasimenko", 275.841, -26.024, 21.1, 5.127, 4.147),
    ("C/1995 O1 (Hale-Bopp)", 325.882, -83.774, 20.2, 51.858, 51.418),
    ("C/2020 F3 (NEOWISE)", 220.308, -33.769, 34.3, 19.799, 19.134),
]


def test_every_comet_has_a_reference():
    assert {row[0] for row in COMETS_JPL} == set(ss.COMETS)


@pytest.mark.parametrize("name,ra,dec,mag,earth,sun", COMETS_JPL)
def test_comet_matches_jpl_horizons(name, ra, dec, mag, earth, sun):
    pos = ss.get_comet_position(name, dt=datetime.datetime(2026, 12, 24))
    assert pos["ra_deg"] == pytest.approx(ra, abs=0.1)
    assert pos["dec_deg"] == pytest.approx(dec, abs=0.05)
    assert pos["magnitude"] == pytest.approx(mag, abs=0.2)
    assert pos["dist_au"] == pytest.approx(earth, rel=0.001)
    assert pos["sun_dist_au"] == pytest.approx(sun, rel=0.001)


# ── Reflection nebulae ────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", ["/browse/nebulae", "/search?type=nebula"])
def test_reflection_nebulae_listed(client, url):
    assert "NGC 7023" in client.get(url).get_data(as_text=True)


def test_reflection_nebula_labels(client):
    html = client.get("/object/NGC-7023").get_data(as_text=True)
    assert "Reflection Nebula" in html


# ── Search parameters, totals, coordinate rounding ────────────────────────────

@pytest.mark.parametrize("query", ["page=abc", "page=-5", "page=99999999999999999999",
                                   "diff=abc", "mag=abc", "diff=abc&mag=6"])
def test_search_tolerates_bad_params(client, query):
    assert client.get(f"/search?{query}").status_code == 200


def test_total_excludes_duplicates_and_nonexistent(client, monkeypatch):
    captured = {}
    monkeypatch.setattr(app, "render_template",
                        lambda name, **ctx: captured.update(ctx) or "")
    client.get("/")
    assert captured["stats"]["total"] == 6
    assert captured["stats"]["nebulae"] == 1


def test_coordinate_rounding_carries():
    assert app.fmt_ra("05:34:59.70") == "05h35m00s"
    assert app.fmt_ra("23:59:59.9") == "00h00m00s"
    assert app.fmt_ra("05:34:31.94") == "05h34m32s"
    assert app.fmt_dec("+22:00:59.8") == "+22°01'00\""
    assert app.fmt_dec("-00:59:59.9") == "-01°00'00\""
