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


def test_image_points_the_engine_at_its_web_folder():
    assert re.search(r"^ENV .*\bWEB_DIR=/app/web(\s|$)", read("Dockerfile"), re.M)


def test_docker_top_level_pins_are_exact():
    for l in lines("requirements-docker.in"):
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==\d[\w.]*", l), l


def test_image_ships_the_licences_and_the_code_is_not_writable_by_the_app_user():
    docker = read("Dockerfile")
    assert "COPY LICENSE DATA-LICENCES.md" in docker
    app_copies = [l for l in docker.splitlines() if l.startswith("COPY deforestation_engine") or l.startswith("COPY web")]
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


# ---- gitleaks ----

import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

GITLEAKS, GIT = shutil.which("gitleaks"), shutil.which("git")
needs_gitleaks = pytest.mark.skipif(not (GITLEAKS and GIT), reason="gitleaks or git not installed")
# Built from pieces at run time so no key-like literal sits in a tracked file (the repo scan would flag it).
_Q = chr(34)


def _assign(name, value):
    return "    secrets = {" + _Q + name + _Q + ": " + _Q + value + _Q + "}\n"


FAKE_LINE = _assign("FIRMS_MAP_KEY", "firms-" + "SECRET-" + "0001")
OTHER_LINE = _assign("FIRMS_MAP_KEY", "k9Xq2LmB7v" + "Tz4WnR8sYd" + "3HjC6pFa1GuE")


def _scan(cwd):
    r = subprocess.run([GITLEAKS, "git", "--no-banner", "--redact", cwd], capture_output=True, text=True, timeout=120)
    return r.returncode


def _repo_with(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    shutil.copy(os.path.join(ROOT, ".gitleaks.toml"), tmp_path / ".gitleaks.toml")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run([GIT, *cmd], cwd=tmp_path, env=env, check=True, capture_output=True)
    return str(tmp_path)


@needs_gitleaks
def test_gitleaks_config_allows_only_the_fake_strings_in_that_one_file(tmp_path):
    only_there = _repo_with(tmp_path / "a", {"tests/test_public_mode.py": "def t():\n" + FAKE_LINE})
    assert _scan(only_there) == 0
    elsewhere = _repo_with(tmp_path / "b", {"tests/test_other.py": "def t():\n" + FAKE_LINE})
    assert _scan(elsewhere) == 1  # the same strings in another file are still reported
    other_secret = _repo_with(tmp_path / "c", {"tests/test_public_mode.py": "def t():\n" + OTHER_LINE})
    assert _scan(other_secret) == 1  # another secret in the allowlisted file is still reported


@needs_gitleaks
def test_gitleaks_is_clean_on_this_repository():
    assert _scan(ROOT) == 0


def _env_values(name):
    """key -> value for every `- key: K` / `value: V` pair in a Render blueprint (no YAML library is installed)."""
    return dict(re.findall(r'^\s*- key: (\S+)\n\s+value: "?([^"\n]*)"?\s*$', read(name), re.M))


def test_fork_blueprint_keeps_the_licence_opt_ins_off_and_names_no_one_elses_urls():
    env = _env_values("render.fork.yaml")
    for key in ("PUBLIC_ALLOW_GFW", "PUBLIC_ALLOW_NATURAL_FOREST", "PUBLIC_ALLOW_FOREST_TYPOLOGY"):
        assert env[key] == "false", key
    assert env["PUBLIC_MODE"] == "true"
    for key in ("PUBLIC_BASE_URL", "LARGER_DATASETS_URL"):
        assert "FILL-IN" in env[key], key
    text = read("render.fork.yaml")
    hosts = set(re.findall(r"[a-z0-9-]+\.onrender\.com", text))  # generic <name>. and *. mentions do not match
    assert hosts <= {"my-copy.onrender.com"} and "railway" not in text.lower(), hosts
    assert "render.fork.yaml" in text and chr(8212) not in text


def test_the_official_blueprint_is_unchanged_in_kind_and_the_fork_one_differs_only_in_opt_ins_and_urls():
    official, fork = _env_values("render.yaml"), _env_values("render.fork.yaml")
    assert official["PUBLIC_ALLOW_GFW"] == "true"
    differing = {k for k in set(official) | set(fork) if official.get(k) != fork.get(k)}
    assert differing == {"PUBLIC_ALLOW_GFW", "PUBLIC_ALLOW_NATURAL_FOREST", "PUBLIC_ALLOW_FOREST_TYPOLOGY", "PUBLIC_BASE_URL", "LARGER_DATASETS_URL"}


def test_env_example_lists_names_only_and_env_is_ignored():
    # Only the two keys the code reads from .env (nasa._env_file_value) may be live lines, as empty KEY= lines.
    keys = [l for l in read(".env.example").splitlines() if l and not l.startswith("#")]
    assert all(re.fullmatch(r"[A-Z][A-Z0-9_]*=", l) for l in keys), keys
    assert {k[:-1] for k in keys} == {"FIRMS_MAP_KEY", "EARTHDATA_TOKEN"}, keys
    # Other settings stay as commented examples under the "NOT in .env" heading.
    text = read(".env.example")
    assert "NOT in .env" in text and "# MAX_CONCURRENT=" in text
    assert ".env" in lines(".gitignore") and "!.env.example" in lines(".gitignore")
