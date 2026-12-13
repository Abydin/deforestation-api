"""The deployment files are code too: pinned dependencies, a pinned base image, what ships in the image, what git and docker ignore.
No Docker daemon is needed (or used); these read the files."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(name):
    return open(os.path.join(ROOT, name)).read()


def lines(name):
    return [l.strip() for l in read(name).splitlines() if l.strip() and not l.strip().startswith("#")]


def test_base_image_is_pinned_by_patch_tag_and_digest():
    froms = [l for l in lines("Dockerfile") if l.startswith("FROM ")]
    assert len(froms) == 1
    assert re.fullmatch(r"FROM python:3\.12\.\d+-slim@sha256:[0-9a-f]{64}", froms[0]), froms[0]


def test_docker_requirements_are_a_complete_hash_locked_set():
    text = read("requirements-docker.txt")
    reqs = re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\\]+) \\\n((?:\s+--hash=sha256:[0-9a-f]{64}(?: \\)?\n?)+)", text, re.M)
    names = {n.lower() for n, _, _ in reqs}
    assert {"fastapi", "uvicorn", "pydantic", "starlette", "shapely", "rasterio", "numpy"} <= names
    # every requirement line has an exact version and at least one hash, and nothing else slipped in unpinned
    pinned = [l for l in lines("requirements-docker.txt") if not l.startswith(("--hash", "via", "-r"))]
    assert len(reqs) == len(pinned), "an unpinned or hashless requirement is present"
    assert all(h.count("--hash=") >= 1 for _, _, h in reqs)
    assert "--require-hashes" in read("Dockerfile")


def test_docker_top_level_pins_are_exact():
    for l in lines("requirements-docker.in"):
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==\d[\w.]*", l), l


def test_image_ships_the_licences_and_the_code_is_not_writable_by_the_app_user():
    docker = read("Dockerfile")
    assert "COPY LICENSE DATA-LICENCES.md" in docker
    app_copies = [l for l in docker.splitlines() if l.startswith("COPY app") or l.startswith("COPY web")]
    assert len(app_copies) == 2 and not any("--chown" in l for l in app_copies)
    chowns = [l for l in docker.splitlines() if "chown" in l]
    assert len(chowns) == 1 and "/app/data" in chowns[0] and "-R app:app /app/data" in chowns[0]
    assert docker.index("USER app") > docker.index("COPY LICENSE")


def test_dockerignore_matches_at_any_depth_and_keeps_the_licences():
    ign = lines(".dockerignore")
    assert "**/__pycache__" in ign and "**/*.pyc" in ign
    assert "**/.env" in ign and "**/.env.*" in ign and "**/*.pem" in ign
    assert "LICENSE" not in ign
    assert "*.md" in ign and ign.index("!DATA-LICENCES.md") > ign.index("*.md")  # the exception comes after the exclusion


def test_gitignore_covers_env_variants_keys_and_finder_files():
    ign = lines(".gitignore")
    for pattern in (".env", ".env.*", "*.pem", ".DS_Store"):
        assert pattern in ign, pattern
    assert "!.env.example" in ign
