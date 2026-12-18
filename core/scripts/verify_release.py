"""Check both distributions and exercise them outside the source tree."""
from __future__ import annotations

import base64
import configparser
import csv
from email.parser import BytesParser
import hashlib
import io
import os
from pathlib import Path
import sqlite3
import sys
import tarfile
import tempfile
import zipfile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from smoke_support import install, require, run

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.4.0rc1"


def verify_metadata(data):
    meta = BytesParser().parsebytes(data)
    require(canonicalize_name(meta["Name"]) == "pulsecli" and meta["Version"] == VERSION, "Wrong release")
    require(meta["Requires-Python"] == ">=3.10", "Wrong Python range")
    require(meta["License-Expression"] == "MIT" and "LICENSE" in meta.get_all("License-File", []),
            "Wrong license")
    require(meta["Description-Content-Type"] == "text/markdown", "README type")
    body = data.replace(b"\r\n", b"\n").split(b"\n\n", 1)[1].strip()
    require(body == (ROOT / "README.md").read_bytes().replace(b"\r\n", b"\n").strip(), "README mismatch")
    expected = {Requirement(line) for line in (ROOT / "requirements.txt").read_text().splitlines() if line}
    actual = {Requirement(line) for line in meta.get_all("Requires-Dist", [])}
    require(actual == expected and {r.name for r in actual} == {"click", "rich", "typer"}
            and all(r.marker is None and not r.url for r in actual), "Dependency mismatch")
    print("Metadata", meta["Name"], VERSION, meta["Requires-Python"], meta.get_all("Requires-Dist"))


def verify_files(files):
    sources = {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in (ROOT / "pulsecli").glob("*.py")}
    require({n for n in files if n.startswith("pulsecli/")} == set(sources), "Unexpected production files")
    for name, content in sources.items():
        require(files[name] == content, f"Source mismatch: {name}")
    print("Matching production modules", len(sources))


def verify_wheel(path):
    with zipfile.ZipFile(path) as z:
        require(z.testzip() is None and len(set(z.namelist())) == len(z.namelist()), "Wheel integrity")
        files = {n: z.read(n) for n in z.namelist()}
    base = f"pulsecli-{VERSION}.dist-info/"
    record = base + "RECORD"
    rows = list(csv.reader(io.StringIO(files[record].decode())))
    require(len(rows) == len(files) and {r[0] for r in rows} == set(files), "RECORD coverage")
    for name, digest, size in rows:
        if name == record:
            require(not digest and not size, "Self hash")
            continue
        data = files[name]
        h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        require(digest == "sha256=" + h and size == str(len(data)), f"RECORD mismatch: {name}")
    print("RECORD hashes verified", len(rows) - 1)
    verify_files(files)
    verify_metadata(files[base + "METADATA"])
    require(files[base + "licenses/LICENSE"] == (ROOT / "LICENSE").read_bytes(), "License text")
    require(b"Tag: py3-none-any" in files[base + "WHEEL"], "Wheel tag")
    config = configparser.ConfigParser()
    config.read_string(files[base + "entry_points.txt"].decode())
    require(dict(config["console_scripts"]) == {"pulse": "pulsecli.cli:app"}, "Console entry")
    require(all(n.startswith(("pulsecli/", base)) for n in files), "Unexpected wheel contents")


def verify_sdist(path):
    prefix = f"pulsecli-{VERSION}/"
    files = {}
    with tarfile.open(path, "r:gz") as archive:
        for item in archive:
            if item.isdir():
                continue
            require(item.isfile() and item.name.startswith(prefix), "Bad source member")
            name = item.name[len(prefix):]
            require(name not in files and ".." not in name.split("/") and "\\" not in name
                    and not name.startswith("/") and ":" not in name, "Unsafe member")
            files[name] = archive.extractfile(item).read()
    verify_files(files)
    verify_metadata(files["PKG-INFO"])
    for name in ("README.md", "LICENSE", "pyproject.toml", "requirements.txt", "verification.txt"):
        require(files[name] == (ROOT / name).read_bytes(), f"Source distribution mismatch: {name}")
    for name in files:
        if name.startswith("pulsecli.egg-info/") or name in {"PKG-INFO", "setup.cfg"}:
            continue
        require(name.endswith((".py", ".md", ".sh", ".ps1", ".toml", ".txt", ".in")) or name == "LICENSE",
                f"Unexpected member: {name}")
        require(files[name] == (ROOT / name).read_bytes(), name)
    print("Source distribution files verified", len(files))


def smoke(path):
    with tempfile.TemporaryDirectory(prefix="rc1-") as folder:
        area = Path(folder).resolve()
        require(ROOT not in area.parents, "Select a temp directory outside the checkout")
        home = area / "home"
        home.mkdir()
        os.environ.update(HOME=str(home), USERPROFILE=str(home), PULSECLI_DB=str(home / "synthetic.db"),
                          PYTHONNOUSERSITE="1", PYTHONUTF8="1")
        os.environ.pop("PYTHONPATH", None)
        python, pulse = install(path, area)
        for cmd in ([python, "-I", "-m", "pulsecli", "--help"], [pulse, "--help"], [pulse, "init"],
                    [pulse, "subject", "add", "Fictional Algebra"], [pulse, "attendance", "report"]):
            run(cmd, area, os.environ.copy())
        require((home / "synthetic.db").is_file(), "Missing temporary database")
    print("Installation and cleanup PASS", path.name)


if __name__ == "__main__":
    print(sys.version, sys.platform, "SQLite", sqlite3.sqlite_version)
    for arg in sys.argv[1:]:
        path = Path(arg).resolve(strict=True)
        print(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        if path.suffix == ".whl":
            verify_wheel(path)
        else:
            verify_sdist(path)
        smoke(path)
    require(len(sys.argv) > 1, "Pass the candidate distribution files")
