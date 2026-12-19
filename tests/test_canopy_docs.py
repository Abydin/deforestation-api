"""min_canopy is explained the same way everywhere a person or an agent reads it."""
import os

from fastapi.testclient import TestClient

from deforestation_engine import discovery
from deforestation_engine.main import app

client = TestClient(app)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_openapi_describes_min_canopy_on_check_and_batch():
    spec = client.get("/openapi.json").json()
    for name in ("CheckRequest", "BatchRequest"):
        d = spec["components"]["schemas"][name]["properties"]["min_canopy"]["description"]
        assert d == discovery.MIN_CANOPY_FIELD
        for needle in ("year 2000", "Higher is stricter", "savanna", "tree crops", "same when you compare"):
            assert needle in d, needle


def test_api_docs_has_a_canopy_subsection_with_a_curl_example():
    html = client.get("/api-docs").text
    assert 'id="opt-canopy"' in html and "Canopy threshold (min_canopy)" in html
    section = html.split('id="opt-canopy"')[1].split('id="opt-baselines"')[0]
    for needle in ("Effect on results", "How to choose", "forest_ha_2000", "489 ha at canopy 10", "not deforestation", 'curl -X POST', "min_canopy&quot;: 10"):
        assert needle in section, needle
    assert "FAO" not in section  # no legal definition is cited or applied


def test_llms_txt_and_readme_carry_the_same_paragraph():
    assert discovery.MIN_CANOPY_PARAGRAPH in client.get("/llms.txt").text
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    assert "**Canopy threshold (`min_canopy`, default 30).**" in readme
    for needle in ("Higher is stricter", "applies no legal definition", "not filtered by canopy", "489 ha at canopy 10, 402 at 30 and 12 at 50"):
        assert needle in readme, needle


def test_web_page_explains_the_field_without_javascript():
    page = client.get("/").text
    assert 'aria-describedby="canopyhelp"' in page and 'id="canopyhelp"' in page
    assert "<details" in page and "What does Min canopy % do?" in page
    block = page.split('id="canopydetails"')[1].split("</details>")[0]
    for needle in ("year 2000", "Higher", "Lower", "489 ha at canopy 10", "real", "not filtered by canopy", "not deforestation"):
        assert needle in block, needle
    assert "<script>" not in page
