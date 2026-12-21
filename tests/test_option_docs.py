"""Every option and result field is explained, from one source (deforestation_engine/optiondocs.py), and the page, docs, OpenAPI, llms.txt and README agree."""
import os
import re
from html import escape
from pathlib import Path

from fastapi.testclient import TestClient

from deforestation_engine import apidocs, optiondocs
from deforestation_engine.main import BatchRequest, CheckRequest, app

client = TestClient(app)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def fields():
    return {**BatchRequest.model_fields, **CheckRequest.model_fields}


def test_every_real_option_has_an_explanation_and_none_is_invented():
    real = set(fields())
    assert set(optiondocs.OPTIONS) <= real, set(optiondocs.OPTIONS) - real
    missing = real - set(optiondocs.OPTIONS)
    assert missing == set(), f"options without an explanation: {sorted(missing)}"


def test_each_option_says_what_when_and_what_it_changes():
    for name, (what, when, changes) in optiondocs.OPTIONS.items():
        assert what.strip().endswith((".", ")")) and len(what) > 30, name
        if name != "min_canopy":  # its long text already carries all three parts
            assert when and changes, name
    for name, what, when, changes in optiondocs.rows():
        assert what and when and changes, name


def test_request_models_use_the_shared_wording_so_openapi_cannot_drift():
    spec = client.get("/openapi.json").json()["components"]["schemas"]
    for model, schema in (("CheckRequest", CheckRequest), ("BatchRequest", BatchRequest)):
        for name in schema.model_fields:
            if name in optiondocs.OPTIONS:
                assert spec[model]["properties"][name]["description"] == optiondocs.text(name), (model, name)


def test_api_docs_has_the_option_and_result_tables():
    html = client.get("/api-docs").text
    assert 'id="options-explained"' in html and 'id="result-fields"' in html
    opts = html.split('id="options-explained"')[1].split('id="result-fields"')[0]
    for name, what, when, changes in optiondocs.rows():
        assert f'<code class="field">{name}</code>' in opts, name
        assert escape(what) in opts and escape(changes) in opts, name
    res = html.split('id="result-fields"')[1].split('id="reading-results"')[0]
    for name, means, no in optiondocs.RESULT_MEANINGS:
        assert f'<code class="field">{name}</code>' in res, name
        assert escape(no) in res, name
    assert 'href="#options-explained"' in html and 'href="#result-fields"' in html


def test_every_result_field_explained_is_a_real_response_field():
    known = {f[0].split(".")[0] for f in apidocs.CHECK_FIELDS}
    for name, _, _ in optiondocs.RESULT_MEANINGS:
        assert name in known, name


def test_the_meanings_say_what_the_numbers_are_not():
    d = {n: (m, no) for n, m, no in optiondocs.RESULT_MEANINGS}
    assert "Proven deforestation" in d["loss_ha_between"][1] and "plantation harvest" in d["loss_ha_between"][1]
    assert "years before from_year" in d["loss_ha_by_year"][0]
    assert "starting forest" in d["forest_ha_2000"][0] and "minus the loss" in d["forest_ha_at_from_year"][0]
    assert "hint" in d["recent_activity"][1] and "unknown, not clean" in d["recent_activity"][1]
    assert "rough indication" in d["sub_pixel_plot"][1]
    assert "Evidence" in d["imagery"][1] and "Hansen" in d["imagery"][1]
    assert "verdict" in d["datasets_disagree"][1]


def test_llms_txt_and_readme_carry_every_option_and_field():
    llms = client.get("/llms.txt").text
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    for name, what, _, changes in optiondocs.rows():
        assert f"`{name}`: {what}" in llms, name
        assert f"| `{name}` | {what.replace('|', chr(92) + '|')} |" in readme, name
    for name, means, no in optiondocs.RESULT_MEANINGS:
        assert f"`{name}`: {means} It does NOT mean: {no}" in llms, name
        assert f"| `{name}` | {means} | {no} |" in readme, name


def test_web_page_explains_every_option_without_javascript():
    raw = open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8").read()
    assert "<!--options-->" in raw and "<!--what:from_year-->" in raw  # the markers are in the source file
    page = client.get("/").text
    assert not re.search(r"<!--(what|web|options)", page)  # and every one is filled when served
    block = page.split('id="optionshelp"')[1].split("</details>")[0]
    for name, what, _, changes in optiondocs.rows():
        assert f"<code>{name}</code>" in block and escape(what) in block and escape(changes) in block, name
    assert "<summary>Explain every option</summary>" in page and "<script>" not in page
    assert escape(optiondocs.what("from_year")) in page.split('id="yearshelp"')[1].split("</p>")[0]
    assert escape(optiondocs.MIN_CANOPY_FIELD) in page.split('id="canopyhelp"')[1].split("</p>")[0]


def test_worked_example_on_the_page_is_real_and_adds_up():
    page = client.get("/").text
    block = page.split('id="readresult"')[1].split("</section>")[0]
    assert "Example from a real check, run on 2026-12-14" in block and "Your plot will give different numbers" in block
    for number in ("121.961", "25.993", "25.612", "6.174", "5.793", "32.2", "24.1 percent"):
        assert number in block, number
    # the figures come from one real /v1/check run; they must still add up
    assert round(25.993 - (0.152 + 0.229), 3) == 25.612
    assert round(0.076 + 5.793 + 0.305, 3) == 6.174
    assert round(100 * 6.174 / 25.612, 1) == 24.1
    for denied in ("proof of deforestation", "hint, not proof", "not none happened"):
        assert denied in block, denied


def test_small_plot_guidance_is_in_llms_apidocs_and_readme_from_one_source():
    from deforestation_engine.summary import SMALL_PLOT_GUIDE

    assert "## Plots under 1 ha\n\n" + SMALL_PLOT_GUIDE in client.get("/llms.txt").text
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    assert "### Plots under 1 ha\n\n" + SMALL_PLOT_GUIDE in readme
    html = client.get("/api-docs").text
    assert 'id="small-plots"' in html and "a flag to look at, not a measurement" in html
    assert chr(0x2014) not in SMALL_PLOT_GUIDE and not re.search(r"deforestation[- ]free|compliant", SMALL_PLOT_GUIDE, re.I)


def test_small_plot_guide_only_claims_the_jrc_reason_names_the_cause():
    from deforestation_engine.summary import SMALL_PLOT_GUIDE

    assert "EU JRC comparison block" in SMALL_PLOT_GUIDE and "that block's `reason` names the cause" in SMALL_PLOT_GUIDE
    assert "A comparison block such as" not in SMALL_PLOT_GUIDE
