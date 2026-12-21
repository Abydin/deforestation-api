"""EU JRC GFC2020 baseline: overlap maths, resolution handling, failure paths, opt-out, wording, escaping. No network.

Live reads against the real file live in test_jrc_live.py and run only with JRC_LIVE=1.
"""
import json
import re

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from deforestation_engine import agent_tools as tools
from deforestation_engine import batch, hansen, jrc, main, report
from deforestation_engine.main import app
from deforestation_engine.summary import CAVEAT, summarize_check
from test_api import SQUARE, fake_read
from test_summary import BANNED

client = TestClient(app)
ONES = np.ones((1, 4), dtype=bool)
REAL_READ = jrc.read_forest_fraction  # conftest replaces the module attribute for every test


def frac_all(value, decimated=False):
    return lambda x, y, r, c: (np.full((r, c), value, dtype=np.float32), decimated)


# ---- overlap maths ------------------------------------------------------------------------

def test_summarize_overlap_and_loss_split():
    # 4 Hansen pixels of 1 ha. p0 forest both, p1 forest both + lost 2022, p2 Hansen only + lost 2022,
    # p3 JRC only (canopy too low in Hansen).
    tc = np.array([[80, 80, 80, 10]])
    loss = np.array([[0, 22, 22, 0]])
    frac = np.array([[1.0, 1.0, 4 / 9, 1.0]], dtype=np.float32)  # p2 is a 4-of-9 minority: NOT jrc forest
    r = jrc.summarize(loss, tc, frac, ONES, np.array([1.0]), 30, 2025)
    assert r["hansen_forest_ha_2020"] == 3.0
    assert abs(r["jrc_forest_ha_2020"] - (1 + 1 + 4 / 9 + 1)) < 1e-6   # exact fraction, not the majority count
    assert r["both_forest_ha_2020"] == 2.0                              # p0, p1
    assert r["hansen_only_forest_ha_2020"] == 1.0                       # p2
    assert r["jrc_only_forest_ha_2020"] == 1.0                          # p3
    assert r["loss_ha_after_2020_on_jrc_forest"] == 1.0                 # p1 only
    assert r["loss_ha_after_2020_outside_jrc_forest"] == 1.0            # p2 (minority JRC)
    # the identity the EUDR reader relies on: on + outside = all Hansen loss after 2020
    assert r["loss_ha_after_2020_on_jrc_forest"] + r["loss_ha_after_2020_outside_jrc_forest"] == 2.0
    assert r["both_forest_ha_2020"] + r["hansen_only_forest_ha_2020"] == r["hansen_forest_ha_2020"]


def test_majority_is_five_of_nine_inclusive():
    tc, loss, mask = np.full((1, 2), 80), np.full((1, 2), 22), np.ones((1, 2), dtype=bool)
    frac = np.array([[5 / 9, 4 / 9]], dtype=np.float32)
    r = jrc.summarize(loss, tc, frac, mask, np.array([1.0]), 30, 2025)
    assert r["loss_ha_after_2020_on_jrc_forest"] == 1.0 and r["loss_ha_after_2020_outside_jrc_forest"] == 1.0


def test_loss_in_2020_or_earlier_and_after_to_year_is_not_counted_after_2020():
    tc, mask = np.full((1, 3), 80), np.ones((1, 3), dtype=bool)
    loss = np.array([[20, 21, 25]])  # 2020, 2021, 2025
    frac = np.ones((1, 3), dtype=np.float32)
    r = jrc.summarize(loss, tc, frac, mask, np.array([1.0]), 30, 2023)
    assert r["loss_ha_after_2020_on_jrc_forest"] == 1.0   # only 2021; 2020 is before the cut-off, 2025 is after to_year
    assert r["hansen_forest_ha_2020"] == 2.0              # 2020 loss is not forest at 2020


def test_pixels_outside_polygon_never_count():
    tc, loss = np.full((1, 2), 80), np.full((1, 2), 22)
    mask = np.array([[True, False]])
    r = jrc.summarize(loss, tc, np.ones((1, 2), dtype=np.float32), mask, np.array([2.0]), 30, 2025)
    assert r["jrc_forest_ha_2020"] == 2.0 and r["loss_ha_after_2020_on_jrc_forest"] == 2.0


# ---- resolution handling against a local file on the real 1/12000 degree grid -----------------

@pytest.fixture
def local_map(tmp_path, monkeypatch):
    """A 60x60 JRC-pixel file (20x20 Hansen pixels) whose upper-left corner is declared the map origin."""
    x0, y0 = 7.0, 6.01
    path = str(tmp_path / "gfc.tif")

    def make(arr):
        with rasterio.open(path, "w", driver="GTiff", height=arr.shape[0], width=arr.shape[1], count=1, dtype="uint8",
                           crs="EPSG:4326", transform=from_origin(x0, y0, jrc.PIXEL_DEG, jrc.PIXEL_DEG)) as ds:
            ds.write(arr, 1)

    monkeypatch.setattr(jrc, "JRC_URL", path)
    monkeypatch.setattr(jrc, "ORIGIN_X", x0)
    monkeypatch.setattr(jrc, "ORIGIN_Y", y0)
    return make, x0, y0


def test_read_fraction_counts_three_by_three_blocks(local_map):
    make, x0, y0 = local_map
    arr = np.zeros((60, 60), dtype=np.uint8)
    arr[0:3, 0:3] = 1            # Hansen pixel (0,0): 9 of 9
    arr[0:2, 3:6] = 1            # (0,1): 6 of 9
    arr[3, 6:9] = 1              # (1,2): 3 of 9
    make(arr)
    frac, decimated = REAL_READ(x0, y0, 20, 20)
    assert decimated is False and frac.shape == (20, 20) and frac.dtype == np.float32
    assert frac[0, 0] == 1.0 and abs(frac[0, 1] - 6 / 9) < 1e-6 and abs(frac[1, 2] - 3 / 9) < 1e-6
    assert frac.sum() == pytest.approx(1 + 6 / 9 + 3 / 9, abs=1e-5)


def test_read_fraction_orientation_is_not_mixed_across_blocks(local_map):
    # trees only in the top row of every 3x3 block: 3 of 9 everywhere. A wrong reshape would pool rows into a false majority.
    make, x0, y0 = local_map
    arr = np.zeros((60, 60), dtype=np.uint8)
    arr[0::3, :] = 1
    make(arr)
    frac, _ = REAL_READ(x0, y0, 20, 20)
    assert np.allclose(frac, 1 / 3)


def test_read_fraction_window_offset_and_outside_extent(local_map):
    make, x0, y0 = local_map
    arr = np.ones((60, 60), dtype=np.uint8)
    make(arr)
    # window starts 2 Hansen pixels right of / below the file corner and runs 18 pixels past the file edge
    frac, _ = REAL_READ(x0 + 2 * hansen.PIXEL_DEG, y0 - 2 * hansen.PIXEL_DEG, 20, 20)
    assert frac[:18, :18].min() == 1.0 and frac[18:, :].max() == 0.0 and frac[:, 18:].max() == 0.0
    # a window entirely outside the map is "no forest", not an error
    frac, _ = REAL_READ(x0 - 1.0, y0 + 1.0, 4, 4)
    assert frac.max() == 0.0


def test_large_window_uses_decimated_area_average(local_map, monkeypatch):
    make, x0, y0 = local_map
    arr = np.zeros((60, 60), dtype=np.uint8)
    arr[:, :30] = 1  # left half forest
    make(arr)
    monkeypatch.setattr(jrc, "FULL_RES_MAX_HANSEN_PX", 10)
    frac, decimated = REAL_READ(x0, y0, 20, 20)
    assert decimated is True and frac.shape == (20, 20)
    assert frac.dtype == np.float32 and 0.0 <= frac.min() and frac.max() <= 1.0
    assert abs(frac.mean() - 0.5) < 0.05


def test_unreadable_source_raises_unavailable_never_a_zero_map(tmp_path, monkeypatch):
    monkeypatch.setattr(jrc, "JRC_URL", str(tmp_path / "missing.tif"))
    with pytest.raises(jrc.JrcUnavailable) as e:
        REAL_READ(7.0, 6.01, 4, 4)
    assert "could not be read" in str(e.value) and str(tmp_path) not in str(e.value)  # no path leak


def _fail_open_with(monkeypatch, message):
    import rasterio
    from rasterio.errors import RasterioIOError

    def boom(*a, **k):
        raise RasterioIOError(message)

    monkeypatch.setattr(rasterio, "open", boom)


def test_slow_server_open_is_named_as_slow_not_generic(monkeypatch):
    # real failure seen live: the JRC host answered the file open slower than GDAL's 30 s per-request timeout
    _fail_open_with(monkeypatch, "CURL error: Operation timed out after 30005 milliseconds with 0 bytes received")
    with pytest.raises(jrc.JrcUnavailable) as e:
        REAL_READ(8.6, 5.9002, 1, 1)
    msg = str(e.value)
    assert "slow" in msg and "retry" in msg and "30005" not in msg and "CURL" not in msg


def test_server_error_open_is_named_as_server_error(monkeypatch):
    _fail_open_with(monkeypatch, "HTTP response code: 500")
    with pytest.raises(jrc.JrcUnavailable) as e:
        REAL_READ(8.6, 5.9002, 1, 1)
    assert "server" in str(e.value) and "retry" in str(e.value) and "500" not in str(e.value)


# ---- disagreement rule ---------------------------------------------------------------------

def test_disagreement_rule_matches_worldcover_shape():
    assert jrc.disagreement(100, 100, 30) == (False, None)
    assert jrc.disagreement(0, 0, 30) == (False, None)
    assert jrc.disagreement(0.1, 0.9, 30)[0] is False   # 89 percent apart but under 1 ha
    assert jrc.disagreement(100, 200, 30)[0] is False   # exactly 50 percent: "more than"
    d, note = jrc.disagreement(12, 144, 30)
    assert d is True and "The JRC map sees more forest than Hansen" in note and "neither is ground truth" in note
    d, note = jrc.disagreement(400, 100, 30)
    assert d is True and "Hansen sees more forest than the JRC map" in note


# ---- /v1/check ---------------------------------------------------------------------------

@pytest.fixture
def hansen_fake(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)


def check(**kw):
    return client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False, **kw})


def test_default_check_has_jrc_block_with_attribution_and_caveats(monkeypatch, hansen_fake):
    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(1.0))
    j = check().json()
    b = j["jrc_gfc2020"]
    assert b["available"] is True and b["datasets_disagree"] is False and b["disagreement_note"] is None
    assert b["decimated_read"] is False
    assert b["loss_ha_after_2020_on_jrc_forest"] == j["loss_ha_between"] and b["loss_ha_after_2020_outside_jrc_forest"] == 0
    assert b["attribution"] == "Bourgoin et al. (2026), Global map of forest cover 2020, version 4, European Commission JRC, doi:10.2905/JRC.3KATEH8, CC BY 4.0 per JRC copyright.txt, not independently verified"
    assert "smallholder oil palm" in b["note"]["known_issues"] and "cocoa" in b["note"]["known_issues"] and "coffee" in b["note"]["known_issues"]
    assert "not legal proof" in b["note"]["not_legal_proof"] and "does not mean a plot is compliant" in b["note"]["not_legal_proof"]
    assert "jrc_disagreement_rule" in j["method"] and "50 percent" in j["method"]["jrc_disagreement_rule"]
    assert "worldcover2020" not in j  # independent of the WorldCover switch


def test_jrc_splits_loss_on_and_outside_forest(monkeypatch, hansen_fake):
    # fake_read: all forest in Hansen, loss 2022 in the left half. JRC forest only in the left 10 columns.
    def left_quarter(x, y, r, c):
        f = np.zeros((r, c), dtype=np.float32)
        f[:, :10] = 1.0
        return f, False

    monkeypatch.setattr(jrc, "read_forest_fraction", left_quarter)
    b = check().json()["jrc_gfc2020"]
    total = b["loss_ha_after_2020_on_jrc_forest"] + b["loss_ha_after_2020_outside_jrc_forest"]
    assert b["loss_ha_after_2020_on_jrc_forest"] == pytest.approx(total / 2, rel=1e-3) and total > 0
    assert b["both_forest_ha_2020"] > 0 and b["hansen_only_forest_ha_2020"] > 0 and b["jrc_only_forest_ha_2020"] == 0


def test_jrc_flags_disagreement_without_touching_the_worldcover_flag(monkeypatch, hansen_fake):
    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(0.0))
    j = check().json()
    assert j["jrc_gfc2020"]["datasets_disagree"] is True and "neither is ground truth" in j["jrc_gfc2020"]["disagreement_note"]
    assert j["datasets_disagree"] is None and j["disagreement_note"] is None  # top-level fields keep their meaning (baseline none)


def test_opt_out_skips_the_block_and_never_reads(monkeypatch, hansen_fake):
    calls = []  # recorded, not raised: analyse() turns any exception in the read into a soft error

    def spy(x, y, r, c):
        calls.append(1)
        return np.ones((r, c), dtype=np.float32), False

    monkeypatch.setattr(jrc, "read_forest_fraction", spy)
    j = check(jrc_baseline=False).json()
    assert calls == [] and "jrc_gfc2020" not in j and "EU JRC" not in j["summary"]
    assert check().json()["jrc_gfc2020"]["available"] is True and calls  # and the same spy is hit when it is on


def test_read_failure_is_a_soft_unavailable_and_hansen_survives(hansen_fake):
    r = check()  # conftest: the JRC read is down
    assert r.status_code == 200
    j = r.json()
    assert j["jrc_gfc2020"]["available"] is False and "blocked in tests" in j["jrc_gfc2020"]["reason"]
    assert j["jrc_gfc2020"]["attribution"].startswith("Bourgoin") and j["jrc_gfc2020"]["note"]["not_legal_proof"]
    assert j["loss_ha_between"] > 0 and "jrc_forest_ha_2020" not in j["jrc_gfc2020"]
    assert "not available" in j["summary"] and j["summary"].endswith(CAVEAT)


def test_unexpected_error_in_the_read_is_also_soft(monkeypatch, hansen_fake):
    def weird(*a, **k):
        raise ValueError("secret internal path /etc/x")

    monkeypatch.setattr(jrc, "read_forest_fraction", weird)
    j = check().json()
    assert j["jrc_gfc2020"]["available"] is False and "ValueError" in j["jrc_gfc2020"]["reason"]
    assert "/etc/x" not in json.dumps(j)


def test_jrc_skipped_when_to_year_is_not_after_2020(monkeypatch, hansen_fake):
    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(1.0))
    j = check(from_year=2010, to_year=2020).json()
    assert j["jrc_gfc2020"]["available"] is False and "to_year" in j["jrc_gfc2020"]["reason"]


def test_decimated_flag_reaches_the_response(monkeypatch, hansen_fake):
    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(1.0, decimated=True))
    assert check().json()["jrc_gfc2020"]["decimated_read"] is True


def test_combine_drops_partial_jrc_sums_when_one_tile_fails():
    ok = {"area_ha": 1, "forest_ha_2000": 1, "forest_ha_at_from_year": 1, "loss_ha_between": 0, "loss_ha_by_year": {}, "jrc": {"jrc_forest_ha_2020": 1.0}, "jrc_decimated": False}
    bad = {**ok, "jrc_error": "EU JRC GFC2020 map could not be read"}
    del bad["jrc"]
    out = hansen.combine([ok, bad])
    assert out["jrc_error"] and "jrc" not in out
    both = hansen.combine([ok, ok])
    assert both["jrc"]["jrc_forest_ha_2020"] == 2.0


# ---- summary wording ---------------------------------------------------------------------

def jrc_result(kind):
    out = {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "area_ha": 12.0, "forest_ha_at_from_year": 10.0, "loss_ha_between": 1.5,
           "datasets_disagree": None, "recent_activity": {"requested": False}}
    if kind == "ok":
        out["jrc_gfc2020"] = {"available": True, "jrc_forest_ha_2020": 9.0, "hansen_forest_ha_2020": 10.0, "loss_ha_after_2020_on_jrc_forest": 1.2, "datasets_disagree": False}
    elif kind == "disagree":
        out["jrc_gfc2020"] = {"available": True, "jrc_forest_ha_2020": 1.0, "hansen_forest_ha_2020": 10.0, "loss_ha_after_2020_on_jrc_forest": 0.0, "datasets_disagree": True}
    elif kind == "down":
        out["jrc_gfc2020"] = {"available": False, "reason": "EU JRC GFC2020 map could not be read"}
    return out


@pytest.mark.parametrize("kind", ["ok", "disagree", "down", None])
def test_summary_with_jrc_never_overclaims_and_keeps_the_caveat(kind):
    s = summarize_check(jrc_result(kind))
    for pat in BANNED:
        assert not re.search(pat, s, re.I), (pat, s)
    assert s.endswith(CAVEAT)
    if kind in ("ok", "disagree"):
        assert "EU JRC 2020 forest map" in s and "not legal proof" in s
        assert ("inspect this plot" in s) == (kind == "disagree")
    if kind == "down":
        assert "not available" in s
    if kind is None:
        assert "JRC" not in s


def test_summary_mentions_jrc_in_one_sentence():
    s = summarize_check(jrc_result("ok"))
    sentence = [x for x in s.split(". ") if "JRC" in x]
    assert len(sentence) == 1 and s.count("JRC") == 1 and len(sentence[0]) < 420  # one sentence, caution inside it


# ---- batch -------------------------------------------------------------------------------

def test_batch_summary_counts_jrc_plots():
    def item(on, disagree, avail=True):
        j = {"available": avail, "loss_ha_after_2020_on_jrc_forest": on, "datasets_disagree": disagree} if avail else {"available": False}
        return {"ok": True, "result": {"loss_ha_between": 1.0, "area_ha": 2.0, "datasets_disagree": None, "jrc_gfc2020": j}}

    t = batch.summarize([item(0.5, True), item(0.0, False), item(0, None, avail=False)])
    assert t["plots_jrc_available"] == 2 and t["plots_loss_on_jrc_forest"] == 1 and t["plots_jrc_datasets_disagree"] == 1
    text = batch.summary_text(t, 2020, 2025)
    assert "1 of 2 plots with that map" in text and "not legal proof" in text and text.endswith(CAVEAT)
    for pat in BANNED:
        assert not re.search(pat, text, re.I)
    assert "JRC" not in batch.summary_text(batch.summarize([{"ok": True, "result": {"loss_ha_between": 1.0, "area_ha": 2.0, "datasets_disagree": None}}]), 2020, 2025)


def test_batch_endpoint_applies_jrc_option_to_every_plot(monkeypatch, hansen_fake):
    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(1.0))
    body = {"csv": "a,6.0,7.0,100\nb,6.1,7.1,100", "baseline": "none", "recent_activity": False}
    j = client.post("/v1/check-batch", json=body).json()
    assert all(p["result"]["jrc_gfc2020"]["available"] for p in j["plots"]) and j["summary"]["plots_jrc_available"] == 2
    j = client.post("/v1/check-batch", json={**body, "jrc_baseline": False}).json()
    assert all("jrc_gfc2020" not in p["result"] for p in j["plots"]) and j["options"]["jrc_baseline"] is False


# ---- report ------------------------------------------------------------------------------

HOSTILE = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'


def hostile_report(**block):
    note = {k: HOSTILE for k in ("known_issues", "not_legal_proof")}
    j = {"available": True, "jrc_forest_ha_2020": 1.0, "hansen_forest_ha_2020": 2.0, "both_forest_ha_2020": 1.0, "hansen_only_forest_ha_2020": 1.0,
         "jrc_only_forest_ha_2020": 0.0, "loss_ha_after_2020_on_jrc_forest": 0.5, "loss_ha_after_2020_outside_jrc_forest": 0.1,
         "datasets_disagree": True, "disagreement_note": HOSTILE, "attribution": HOSTILE, "decimated_read": True, "note": note, **block}
    res = {"summary": HOSTILE, "from_year": 2020, "to_year": 2025, "min_canopy": 30, "area_ha": 3.0, "forest_ha_2000": 3.0, "forest_ha_at_from_year": 3.0,
           "loss_ha_between": 0.6, "loss_ha_by_year": {"2022": 0.6}, "datasets_disagree": None, "disagreement_note": None,
           "recent_activity": {"requested": False}, "jrc_gfc2020": j}
    method = {**main.METHOD, "jrc_disagreement_rule": HOSTILE}
    plots = [{"id": HOSTILE, "ok": True, "geometry": SQUARE, "input": None, "result": res}]
    return report.build("check", {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "jrc_baseline": True}, plots, method)


def test_html_report_escapes_every_jrc_string():
    h = report.render_html(hostile_report())
    assert "<script" not in h and "<img" not in h and "onerror=alert(2)>" not in h.replace("&gt;", "")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in h
    assert "JRC forest 2020 (ha)" in h and "Hansen loss after 2020 on JRC forest (ha)" in h


def test_html_report_escapes_unavailable_reason_too():
    h = report.render_html(hostile_report(available=False, reason=HOSTILE))
    assert "<script" not in h and "<img" not in h and "&lt;script&gt;" in h and "Not available" in h


def test_report_lists_jrc_in_data_used_with_exact_attribution_only_when_used():
    rep = hostile_report()
    used = {d["id"]: d for d in rep["data_used"]}
    assert used["jrc_gfc2020"]["attribution"] == jrc.ATTRIBUTION and used["jrc_gfc2020"]["licence"] == jrc.LICENCE == "CC BY 4.0 per JRC copyright.txt, not independently verified"
    rep = hostile_report(available=False)
    assert "jrc_gfc2020" not in {d["id"] for d in rep["data_used"]}
    assert any("EU JRC" in c and "not legal proof" in c for c in rep["caveats"])


def test_report_endpoint_echoes_jrc_option_and_block(monkeypatch, hansen_fake):
    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(1.0))
    j = client.post("/v1/report", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False}).json()
    assert j["request"]["jrc_baseline"] is True and j["plots"][0]["result"]["jrc_gfc2020"]["available"] is True
    h = client.post("/v1/report", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False, "format": "html"}).text
    assert "EU JRC Global Forest Cover 2020" in h and "doi:10.2905/JRC.3KATEH8" in h and "<script" not in h


# ---- agent tool (MCP output) ---------------------------------------------------------------

def test_agent_tool_output_has_jrc_and_fits_the_cap(monkeypatch, hansen_fake):
    import asyncio

    monkeypatch.setattr(jrc, "read_forest_fraction", frac_all(1.0))
    out = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False))
    assert out["jrc_gfc2020"]["available"] is True and "note" not in out["jrc_gfc2020"]
    assert "smallholder oil palm" in out["jrc_gfc2020"]["known_issues"] and "not legal proof" in out["jrc_gfc2020"]["not_legal_proof"]
    assert "doi:10.2905/JRC.3KATEH8" in out["attribution"]
    assert len(json.dumps(out, indent=2)) <= tools.MAX_OUTPUT_CHARS
    off = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False, include_jrc=False))
    assert "jrc_gfc2020" not in off


def test_cap_output_trims_jrc_detail_but_keeps_honesty_fields():
    obj = {"summary": "s", "loss_ha_by_year": {"2022": 1.0}, "recent_activity": {},
           "jrc_gfc2020": {"available": True, "jrc_forest_ha_2020": 1.0, "both_forest_ha_2020": 1.0, "hansen_only_forest_ha_2020": 0.0, "jrc_only_forest_ha_2020": 0.0,
                           "known_issues": "k" * 50, "not_legal_proof": "n" * 50, "decimated_read": False, "padding": "p" * 3000}}
    out = tools.cap_output(obj, limit=800)
    assert out["truncated"] and "jrc detail" in out["truncated_note"]
    assert out["jrc_gfc2020"]["known_issues"] and out["jrc_gfc2020"]["not_legal_proof"] and "padding" not in out["jrc_gfc2020"]


# ---- discovery docs ----------------------------------------------------------------------

def test_llms_txt_openapi_and_licences_document_the_jrc_block():
    txt = client.get("/llms.txt").text
    assert "jrc_gfc2020" in txt and "doi:10.2905/JRC.3KATEH8" in txt and "jrc_baseline" in txt and "this API uses neither" not in txt
    spec = client.get("/openapi.json").json()
    props = spec["components"]["schemas"]["CheckRequest"]["properties"]
    assert props["jrc_baseline"]["default"] is True
    assert "jrc_gfc2020" in client.get("/openapi.json").text
    import pathlib

    lic = (pathlib.Path(__file__).parent.parent / "DATA-LICENCES.md").read_text()
    assert jrc.ATTRIBUTION in lic
