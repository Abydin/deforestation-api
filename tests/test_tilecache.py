"""Cache on first use: queued in the background, bounded, and always able to fall back to HTTP."""
import importlib.util
import os

import pytest

from deforestation_engine import hansen, tilecache

NAME = "H_lossyear_10N_000E.tif"
URL = "https://example.test/h/" + NAME


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setattr(tilecache, "ENABLED", True)
    monkeypatch.setattr(tilecache, "CACHE_MAX_MB", 100)


@pytest.fixture
def hansen_cfg(tmp_path, monkeypatch):
    cache = tmp_path / "hansen"
    monkeypatch.setattr(hansen, "HANSEN_CACHE", str(cache))
    monkeypatch.setattr(hansen, "HANSEN_BASE", "https://example.test/h")
    monkeypatch.setattr(hansen, "HANSEN_NAME", "H")
    return cache


def fake_builder(size_bytes, calls=None):
    def build(url, final, raw_dir, *a, **k):
        if calls is not None:
            calls.append(url)
        with open(final, "wb") as f:
            f.write(b"x" * size_bytes)
    return build


def test_first_request_queues_a_download_and_later_requests_are_local(monkeypatch, cache_on, hansen_cfg):
    calls = []
    monkeypatch.setattr(tilecache, "size_of", lambda url: 1000)
    monkeypatch.setattr(tilecache, "build_tile", fake_builder(1000, calls))
    # first read: still served over HTTP, and the tile is queued
    assert hansen.layer_path("lossyear", "10N_000E") == URL
    hansen.layer_path("lossyear", "10N_000E")  # a repeat while queued must not queue twice
    tilecache.drain()
    assert calls == [URL]
    assert hansen.layer_path("lossyear", "10N_000E") == str(hansen_cfg / NAME)


def test_disabled_or_non_http_base_never_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(tilecache, "size_of", lambda url: pytest.fail("must not be called"))
    tilecache.request(URL, str(tmp_path), NAME)  # conftest has ENABLED False
    monkeypatch.setattr(tilecache, "ENABLED", True)
    tilecache.request("/some/local/folder/" + NAME, str(tmp_path), NAME)
    tilecache.request(URL, "", NAME)


def test_size_limit_blocks_download_and_never_evicts(tmp_path, monkeypatch, cache_on):
    (tmp_path / "old.tif").write_bytes(b"x" * 60)
    monkeypatch.setattr(tilecache, "CACHE_MAX_MB", 100 / 1024 / 1024)  # 100 bytes
    monkeypatch.setattr(tilecache, "size_of", lambda url: 50)  # 60 + 50 > 100
    monkeypatch.setattr(tilecache, "build_tile", fake_builder(50))
    assert tilecache.fetch_into_cache(URL, str(tmp_path), NAME) is False
    assert not (tmp_path / NAME).exists() and (tmp_path / "old.tif").exists()
    monkeypatch.setattr(tilecache, "size_of", lambda url: 40)  # 60 + 40 fits exactly
    assert tilecache.fetch_into_cache(URL, str(tmp_path), NAME) is True
    assert (tmp_path / NAME).exists()


def test_disk_write_failure_falls_back_to_http_and_is_not_retried_at_once(tmp_path, monkeypatch, cache_on):
    blocker = tmp_path / "not-a-folder"
    blocker.write_bytes(b"")  # makedirs under a file raises
    monkeypatch.setattr(hansen, "HANSEN_CACHE", str(blocker / "hansen"))
    monkeypatch.setattr(hansen, "HANSEN_BASE", "https://example.test/h")
    monkeypatch.setattr(hansen, "HANSEN_NAME", "H")
    monkeypatch.setattr(tilecache, "size_of", lambda url: 10)
    assert hansen.layer_path("lossyear", "10N_000E") == URL  # no exception, plain HTTP
    tilecache.drain()
    assert NAME in tilecache._failed
    heads = []
    monkeypatch.setattr(tilecache, "size_of", lambda url: heads.append(url) or 10)
    assert hansen.layer_path("lossyear", "10N_000E") == URL
    tilecache.drain()
    assert heads == []  # in the retry cooldown: not even a HEAD request


def test_failed_build_leaves_no_file_in_the_cache(tmp_path, monkeypatch, cache_on):
    monkeypatch.setattr(tilecache, "size_of", lambda url: 10)

    def broken(url, final, raw_dir, *a, **k):
        raise RuntimeError("network died")

    monkeypatch.setattr(tilecache, "build_tile", broken)
    assert tilecache.fetch_into_cache(URL, str(tmp_path), NAME) is False
    assert os.listdir(tmp_path) == []


def test_build_tile_publishes_only_a_finished_cog(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    final = tmp_path / "cache" / NAME
    final.parent.mkdir()
    monkeypatch.setattr(tilecache, "download", lambda url, dest, *a, **k: open(dest, "wb").write(b"raw"))

    def bad_cog(src, dst):
        open(dst, "wb").write(b"half")
        raise RuntimeError("conversion died")

    monkeypatch.setattr(tilecache, "to_cog", bad_cog)
    with pytest.raises(RuntimeError):
        tilecache.build_tile(URL, str(final), str(raw))
    assert os.listdir(final.parent) == []  # the half-written .part is removed, nothing published
    monkeypatch.setattr(tilecache, "to_cog", lambda src, dst: open(dst, "wb").write(b"cog"))
    tilecache.build_tile(URL, str(final), str(raw))
    assert final.read_bytes() == b"cog" and not any(raw.iterdir())


def test_cache_bytes_counts_only_tifs(tmp_path):
    (tmp_path / "a.tif").write_bytes(b"x" * 7)
    (tmp_path / "b.tif.part").write_bytes(b"x" * 100)
    assert tilecache.cache_bytes(str(tmp_path)) == 7
    assert tilecache.cache_bytes(str(tmp_path / "missing")) == 0


# ---- tile selection for the pre-fetch script ------------------------------------------

def test_tiles_covering_handles_any_size_and_any_hemisphere():
    assert hansen.tiles_covering(-63, -11, -62, -10) == ["10S_070W"]
    assert hansen.tiles_covering(9, 5, 21, 15) == ["10N_000E", "10N_010E", "10N_020E", "20N_000E", "20N_010E", "20N_020E"]
    assert hansen.tiles_covering(114.0, 1.0, 114.0, 1.0) == ["10N_110E"]  # a point
    assert sorted(hansen.tiles_covering(-10, -10, 10, 10)) == sorted(["00N_010W", "00N_000E", "10N_010W", "10N_000E"])


def load_fetch_script():
    spec = importlib.util.spec_from_file_location(
        "fetch_tiles", os.path.join(os.path.dirname(__file__), "..", "scripts", "fetch_tiles.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fetch_script_resolves_tiles_from_names_and_bbox():
    mod = load_fetch_script()
    assert mod.resolve_tiles(["10S_070W"], [9, 5, 11, 7]) == ["10N_000E", "10N_010E", "10S_070W"]
    with pytest.raises(ValueError):
        mod.resolve_tiles(None, None)
    with pytest.raises(ValueError):
        mod.resolve_tiles(None, [0, 0, 5, 85])  # beyond Hansen's latitude range
    with pytest.raises(Exception):
        mod.parse_tile("nigeria")


# ---- the parallel download itself -------------------------------------------------------

def test_download_assembles_chunks_in_order_and_publishes_atomically(tmp_path, monkeypatch):
    payload = bytes(range(256)) * 40  # 10240 bytes
    monkeypatch.setattr(tilecache, "CHUNK", 1000)
    monkeypatch.setattr(tilecache, "size_of", lambda url: len(payload))

    def fake_get_chunk(url, start, end, path, tries=8):
        with open(path, "wb") as f:
            f.write(payload[start:end + 1])
        return end - start + 1

    monkeypatch.setattr(tilecache, "get_chunk", fake_get_chunk)
    dest = tmp_path / "t.tif"
    seen = []
    tilecache.download(URL, str(dest), workers=3, progress=lambda d, t: seen.append((d, t)))
    assert dest.read_bytes() == payload
    assert sorted(os.listdir(tmp_path)) == ["t.tif"]  # no .part, no chunk folder left behind


def test_download_failure_raises_and_leaves_no_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(tilecache, "CHUNK", 1000)
    monkeypatch.setattr(tilecache, "size_of", lambda url: 5000)

    def flaky(url, start, end, path, tries=8):
        if start >= 2000:
            raise RuntimeError("gave up")
        open(path, "wb").write(b"x" * (end - start + 1))
        return end - start + 1

    monkeypatch.setattr(tilecache, "get_chunk", flaky)
    with pytest.raises(RuntimeError, match="gave up"):
        tilecache.download(URL, str(tmp_path / "t.tif"), workers=2)
    assert not (tmp_path / "t.tif").exists()
