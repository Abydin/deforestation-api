"""The "For larger datasets" link: shown only when LARGER_DATASETS_URL is set, served through /v1/web-config, with the CSP left strict."""
import re

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import config
from deforestation_engine.main import create_app
from webpage import WEB, page_source


@pytest.fixture
def c(monkeypatch):
    monkeypatch.delenv("LARGER_DATASETS_URL", raising=False)
    return TestClient(create_app())


def test_the_page_has_a_plain_hidden_link_with_the_agreed_wording_and_no_buy_wording(c):
    html = c.get("/").text
    link = re.search(r'<a [^>]*id="largerlink"[^>]*>([^<]*)</a>', html)
    assert link and link.group(1) == "For larger datasets"
    assert " hidden" in link.group(0) and 'rel="noopener"' in link.group(0)
    assert "buy credits" not in page_source().lower() and "buylink" not in html and "/buy.html" not in html


def test_the_script_sets_the_link_from_web_config_and_only_for_http_urls():
    js = open(f"{WEB}/app.js", encoding="utf-8").read()
    assert "cfg.larger_datasets_url" in js and "$('largerlink')" in js
    assert re.search(r"https\?:", js)  # a non-http value from the server is ignored by the page too


def test_web_config_carries_the_link_only_when_set(c, monkeypatch):
    assert c.get("/v1/web-config").json()["larger_datasets_url"] is None
    monkeypatch.setenv("LARGER_DATASETS_URL", "https://larger.example/")
    assert c.get("/v1/web-config").json()["larger_datasets_url"] == "https://larger.example/"
    monkeypatch.setenv("LARGER_DATASETS_URL", "javascript:alert(1)")
    assert c.get("/v1/web-config").json()["larger_datasets_url"] is None


def test_the_csp_of_the_page_is_unchanged_and_strict_whatever_the_link(c, monkeypatch):
    before = c.get("/").headers["content-security-policy"]
    monkeypatch.setenv("LARGER_DATASETS_URL", "https://larger.example/")
    after = c.get("/").headers["content-security-policy"]
    assert before == after == config.page_csp()
    assert "larger.example" not in after  # an anchor is not fetched: no CSP source is needed or added
    script = re.search(r"script-src ([^;]+)", after).group(1)
    assert script == "'self'" and "unsafe-inline" not in script and "unsafe-eval" not in after
    assert "connect-src 'self'" in after and "form-action 'self'" in after and "frame-ancestors 'none'" in after


def test_the_page_batch_note_says_how_many_plots_this_server_takes(c):
    assert 'id="batchcap"' in c.get("/").text and "cfg.max_batch_plots" in open(f"{WEB}/app.js", encoding="utf-8").read()
