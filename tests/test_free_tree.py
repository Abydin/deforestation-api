"""What the free repository may and may not contain.

The free engine is anonymous-only. Paid keys, credits and checkout run in a separate hosted service, so no trace of them (and no data
file) belongs in this tree. These tests read the files; they need no network."""
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", ".venv", ".venv-mcp", "__pycache__", ".pytest_cache", "node_modules", "data", "tiles", "build", "dist"}
BINARY = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".pyc", ".whl")

# Words that mean the paid service has leaked back into the free tree. Matched case-insensitively.
FORBIDDEN = ("buy.html", "credits_exhausted", "paystack", "psycopg", "Buy credits")

# Data files: nothing but tests/fixtures may hold one. The two index files are package data and are named here on purpose.
DATA_SUFFIXES = (".geojson", ".csv", ".kml", ".kmz", ".zip", ".gpkg", ".shp", ".tif", ".tiff", ".xlsx", ".xls", ".parquet", ".sqlite", ".db", ".jsonl", ".json", ".tsv", ".gz")
ALLOWED_DATA = {"deforestation_engine/forest_typology_index.json", "deforestation_engine/natural_forest_index.json"}
MAX_BYTES = 1024 * 1024
VENDORED = "web/vendor/"


def tracked_files(root=ROOT):
    """Relative paths of the files that ship: `git ls-files` when the root is a git checkout, else a walk that skips tool folders."""
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, check=True).stdout
        paths = [p for p in out.decode().split("\0") if p]
        return [p for p in paths if os.path.isfile(os.path.join(root, p))]
    except (OSError, subprocess.CalledProcessError):
        found = []
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            found += [os.path.relpath(os.path.join(base, n), root) for n in names]
        return found


def forbidden_hits(root=ROOT):
    """(path, word) for every forbidden word in a file outside tests/ (and .git), compared without regard to case."""
    hits = []
    for rel in tracked_files(root):
        if rel.startswith("tests/") or rel.lower().endswith(BINARY):
            continue
        with open(os.path.join(root, rel), "rb") as f:
            text = f.read().decode("utf-8", "ignore").lower()
        hits += [(rel, word) for word in FORBIDDEN if word.lower() in text]
    return hits


def stray_data_files(root=ROOT):
    """Files that look like data (or are over 1 MB) outside tests/fixtures. Vendored browser libraries are exempt from the size rule only."""
    bad = []
    for rel in tracked_files(root):
        if rel.startswith("tests/fixtures/") or rel in ALLOWED_DATA:
            continue
        if rel.lower().endswith(DATA_SUFFIXES):
            bad.append((rel, "data file outside tests/fixtures"))
        elif not rel.startswith(VENDORED) and os.path.getsize(os.path.join(root, rel)) > MAX_BYTES:
            bad.append((rel, "over 1 MB"))
    return bad


def test_the_free_tree_has_no_trace_of_the_paid_service():
    assert forbidden_hits() == []


def test_the_grep_trips_on_each_forbidden_word_and_ignores_tests(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text("buy.html credits_exhausted Paystack psycopg Buy credits")
    assert forbidden_hits(str(tmp_path)) == []  # tests may name them: this very file does
    for word in ("BUY.HTML", "Credits_Exhausted", "PayStack", "Psycopg", "buy CREDITS"):
        (tmp_path / "README.md").write_text(f"see {word} here")
        assert forbidden_hits(str(tmp_path)) == [("README.md", {"BUY.HTML": "buy.html", "Credits_Exhausted": "credits_exhausted", "PayStack": "paystack", "Psycopg": "psycopg", "buy CREDITS": "Buy credits"}[word])]


def test_no_data_file_sits_outside_the_test_fixtures():
    assert stray_data_files() == []


def test_the_data_guard_trips_on_a_planted_plots_file_and_on_a_big_file(tmp_path):
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    (tmp_path / "tests" / "fixtures" / "ok.geojson").write_text("{}")  # fixtures are allowed
    (tmp_path / "web" / "vendor").mkdir(parents=True)
    (tmp_path / "web" / "vendor" / "lib.js").write_bytes(b"x" * (MAX_BYTES + 1))  # a vendored library may be big
    assert stray_data_files(str(tmp_path)) == []
    (tmp_path / "plots.geojson").write_text("{}")
    (tmp_path / "farms.CSV").write_text("id,lat,lon")
    (tmp_path / "notes.txt").write_bytes(b"x" * (MAX_BYTES + 1))
    assert sorted(stray_data_files(str(tmp_path))) == [
        ("farms.CSV", "data file outside tests/fixtures"), ("notes.txt", "over 1 MB"), ("plots.geojson", "data file outside tests/fixtures"),
    ]


def test_gitignore_keeps_plot_data_out_of_the_repository_except_fixtures():
    lines = [l.strip() for l in open(os.path.join(ROOT, ".gitignore")).read().splitlines() if l.strip() and not l.startswith("#")]
    for pattern in ("*.geojson", "*.csv", "*.kml", "*.zip"):
        assert pattern in lines, pattern
    assert "!tests/fixtures/**" in lines and lines.index("!tests/fixtures/**") > lines.index("*.zip")


def test_no_em_dash_in_what_this_work_added():
    names = [
        "README.md", "CONTRIBUTING.md", "render.yaml", "deforestation_engine/metering.py", "deforestation_engine/limits.py",
        "deforestation_engine/config.py", "deforestation_engine/errors.py", "deforestation_engine/__init__.py", "web/app.js", "web/index.html",
        "tests/test_daily_cap.py", "tests/test_wrong_host.py", "tests/test_meter_contract.py", "tests/test_engine_surface.py", "tests/test_free_tree.py",
    ]
    dash = chr(8212)
    assert [n for n in names if dash in open(os.path.join(ROOT, n), encoding="utf-8").read()] == []


def test_the_requirements_name_no_postgres_driver():
    for name in ("requirements.txt", "requirements-docker.in", "requirements-docker.txt", "pyproject.toml"):
        assert "psycopg" not in open(os.path.join(ROOT, name)).read().lower(), name
