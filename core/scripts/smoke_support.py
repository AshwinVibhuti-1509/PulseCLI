"""Offline installation and Windows acceptance checks, outside the installed package."""
from __future__ import annotations

import hashlib
import os
import platform
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(args, cwd, env, expected=0, timeout=45):
    """Capture both streams, including expected native parser failures."""
    print("+", subprocess.list2cmdline(list(map(str, args))), flush=True)
    with subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8") as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # On Windows pip and console launchers can own a child interpreter.
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                                   timeout=10, check=False)
            finally:
                proc.kill()
                proc.wait(timeout=10)
            raise
    print(out, err, f"[exit {proc.returncode}, expected {expected}]", sep="\n", flush=True)
    require(proc.returncode == expected, f"Unexpected exit for {args}")
    return out + err


def check_roots(site, roots):
    site = Path(site).resolve()
    for root in roots:
        require(Path(root).resolve() == site, f"Unexpected dependency directory: {root}")


PROBE = """
import importlib.metadata as m, pathlib, sys, sysconfig
import pulsecli, pulsecli.cli, typer, rich, click
site = pathlib.Path(sysconfig.get_path('purelib')).resolve()
prefix = pathlib.Path(sys.prefix).resolve(strict=True)
if site != pathlib.Path(sys.argv[1]).resolve() or prefix not in site.parents:
    raise RuntimeError('Incorrect virtual environment')
if prefix == pathlib.Path(sys.base_prefix).resolve(strict=True) or any(site.glob('*.pth')):
    raise RuntimeError("Expected an isolated environment without path injection")
info = m.distribution("pulsecli")
print("Requires-Python", info.metadata["Requires-Python"], "Requires-Dist", info.requires)
if not any(r.lower().startswith("click") for r in info.requires):
    raise RuntimeError("Missing direct Click requirement")
if not any(e.group == "console_scripts" and e.name == "pulse" and e.value == "pulsecli.cli:app"
           for e in info.entry_points):
    raise RuntimeError("Wrong entry point")
for dist in sorted(m.distributions(), key=lambda d: d.name):
    print("Distribution root", pathlib.Path(dist.locate_file("")).resolve())
    print("Installed", dist.name, dist.version)
for mod in (pulsecli, typer, rich, click):
    name = mod.__name__
    path = pathlib.Path(mod.__file__).resolve()
    dist = m.distribution(name)
    if path != pathlib.Path(dist.locate_file(name + '/__init__.py')).resolve():
        raise RuntimeError('Import does not match installed metadata: ' + str(path))
    if site not in path.parents:
        raise RuntimeError('Import outside temporary purelib: ' + str(path))
    print(name, dist.version, path)
if m.version('pulsecli') != '1.4.0rc1' or pulsecli.__version__ != '1.4.0rc1':
    raise RuntimeError('Incorrect PulseCLI version')
"""


def install(wheel, area, wheelhouse=None):
    """Use host pip to target a fresh pip-free venv, including on minimal Linux."""
    wheelhouse = Path(wheelhouse or os.environ["PULSECLI_WHEELHOUSE"]).resolve()
    require(wheelhouse.is_dir(), f"Missing local wheelhouse: {wheelhouse}")
    venv = area.resolve(strict=True) / "venv"
    require(not venv.exists(), "Refusing to reuse an existing target environment")
    bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    pulse = bin_dir / ("pulse.exe" if os.name == "nt" else "pulse")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONNOUSERSITE="1", PIP_CONFIG_FILE=os.devnull,
               PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_CACHE_DIR="1")
    env.pop("PYTHONPATH", None)
    run([sys.executable, "-m", "venv", "--without-pip", venv], area, env, timeout=120)
    site = Path(subprocess.check_output(
        [python, "-I", "-X", "utf8", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        cwd=area, env=env, encoding="utf-8", timeout=20).strip()).resolve()
    require(venv.resolve() in site.parents and site.is_dir(), f"Unexpected purelib {site}")
    pip = [sys.executable, "-m", "pip", "--isolated", "--python", python]
    print("Offline wheelhouse:", wheelhouse)
    # Only the candidate is requested. No dependency name or host path is injected.
    run(pip + ["install", "--no-index", "--find-links", wheelhouse, wheel.resolve()],
        area, env, timeout=180)
    run(pip + ["check"], area, env)
    output = run([python, "-I", "-X", "utf8", "-c", PROBE, site], area, env)
    roots = [line.removeprefix("Distribution root ") for line in output.splitlines()
             if line.startswith("Distribution root ")]
    require(bool(roots), "No installed distributions found")
    check_roots(site, roots)
    return python, pulse


def windows_smoke(wheel, area, wheelhouse):
    require(os.name == "nt", "Native Windows required")
    print(platform.platform(), sys.version, "SQLite", sqlite3.sqlite_version)
    # Child commands inherit only the disposable profile and database.
    home = area / "temporary home"
    home.mkdir()
    os.environ.update(HOME=str(home), USERPROFILE=str(home))
    python, pulse = install(wheel, area, wheelhouse)
    db = area / "College Ω records.db"
    cwd = area / "working directory Ω"
    cwd.mkdir()
    env = dict(os.environ, PULSECLI_DB=str(db), PYTHONUTF8="1", COLUMNS="80",
               PYTHONNOUSERSITE="1", PYTHONWARNINGS="default")
    for key in ("NO_COLOR", "FORCE_COLOR", "TERM", "PYTHONPATH"):
        env.pop(key, None)

    def cli(*args, code=0, **extra):
        return run([pulse, *args], cwd, env | extra, code)

    def fingerprint():
        digest = hashlib.sha256(db.read_bytes()).hexdigest()
        print("Database SHA-256", digest)
        return digest

    def query(path, sql, params=()):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
            return con.execute(sql, params).fetchall()

    day = date.today()
    today, through = day.isoformat(), (day + timedelta(days=35)).isoformat()
    semester, subject = "Smoke Semester Ω", "Mathematics Ω"
    cli("init")
    cli("semester", "add", semester, "--start-date", today, "--end-date", through, "--current")
    cli("subject", "add", subject, "--code", "M04-SMOKE", "--semester", semester)
    cli("timetable", "rule", "add", subject, "--weekday", str(day.isoweekday()),
        "--start", "09:00", "--end", "10:00", "--semester", semester,
        "--active-from", today, "--active-through", through, "--room", "Lab Ω")
    cli("timetable", "generate", "--semester", semester)
    before = fingerprint()
    cli("timetable", "calendar", "--month", today[:7], "--semester", semester)
    [(occ,)] = query(db, "SELECT id FROM scheduled_sessions WHERE scheduled_on=?", (today,))

    def check_day(record=None):
        for width in ("80", "40"):
            print("Terminal columns", width)
            text = " ".join(cli("today", "--date", today, COLUMNS=width).split())
            require(subject in text and f"Occurrence #{occ} " in text, "Missing subject or occurrence")
            require("SKIPPED" not in text, "Inferred absence")
            if record is None:
                require("PENDING" in text and "not treated as skipped" in text, "Expected PENDING")
            else:
                require(f"ATTENDED (attendance #{record})" in text and "PENDING" not in text,
                        "Expected linked ATTENDED")

    check_day()
    require(not query(db, "SELECT id FROM attendance") and before == fingerprint(), "Pending read changed data")
    cli("attendance", "log", subject, "attended", "--date", today,
        "--scheduled-session", str(occ), "--note", "=SUM(A1:A2)")
    before = fingerprint()
    rows = query(db, "SELECT id,scheduled_session_id,status FROM attendance")
    [(record, link, outcome)] = rows
    require((link, outcome) == (occ, "attended"), "Incorrect attendance link")
    check_day(record)
    require(before == fingerprint(), "Linked read changed database")
    cli("attendance", "edit", str(record), "--status", "skipped", "--note", "Correction exercise")
    require(query(db, "SELECT id,scheduled_session_id,status FROM attendance")
            == [(record, occ, "skipped")], "Correction lost link or changed ID")
    cli("attendance", "edit", str(record), "--status", "attended", "--note", "Verified in class")
    require(query(db, "SELECT id,scheduled_session_id,status FROM attendance") == rows,
            "Corrected attendance did not round trip")
    cli("study", "log", "Smoke topic Ω", "20", "--date", today)
    before = fingerprint()
    cli("attendance", "report")
    cli("stats", "--days", "7")
    cli("forecast")
    cli("forecast", "scenario", subject, "--attend", "1", "--skip", "0", "--semester", semester)
    cli("analytics", "semester", semester)
    for period in ("weekly", "monthly"):
        cli("analytics", period, "--semester", semester)
    cli("study", "history")
    cli("study", "report", "--days", "7")
    for fmt, ext in (("csv", "zip"), ("json", "json")):
        target = area / f"analytics Ω.{ext}"
        cli("export", fmt, target, "--semester", semester, "--include-notes")
        require(target.stat().st_size, "Empty export")
    require(before == fingerprint(), "Reports changed database")
    cli("export", "json", db, "--semester", semester, "--overwrite", code=2)
    require(before == fingerprint(), "Unsafe export changed database")
    raw, portable = area / "raw Ω.db", area / "portable Ω.pulsebackup"
    cli("backup", raw)
    cli("portable-backup", "create", portable)
    cli("portable-backup", "inspect", portable)
    cli("portable-backup", "restore-preview", portable)
    first, second = area / "raw restored Ω.db", area / "portable restored Ω.db"
    cli("--db", first, "restore", raw, "--yes")
    cli("--db", second, "portable-backup", "restore", portable, "--confirm")
    for restored in (first, second):
        require(query(restored, "PRAGMA integrity_check") == [("ok",)]
                and query(restored, "PRAGMA user_version") == [(5,)]
                and query(restored, "SELECT id,scheduled_session_id,status FROM attendance") == rows,
                f"Invalid restore: {restored}")
    print("Both restores passed integrity, schema 5 and linked attendance equality")
    for flag in ("--no-color", "--ascii"):
        for args, code in [(("--help",), 0), (("today", "--help"), 0),
                           (("attendance", "report", "--help"), 0), (("today", "--bogus"), 2),
                           (("attendance", "log"), 2), (("command-that-does-not-exist",), 2)]:
            text = cli(flag, *args, code=code, FORCE_COLOR="1", TERM="xterm-256color")
            require(text.strip(), "Empty parser output")
            if flag == "--no-color":
                require("\x1b[" not in text, "ANSI leaked")
            else:
                require(not any(0x2500 <= ord(c) <= 0x257F for c in text), "Box drawing leaked")
    cli("--ascii", "--no-color", "today", "--date", today)
    override = area / "--db override Ω.db"
    cli("--db", override, "init")
    require(override.is_file(), "Missing --db override")
    cli("today", "--date", "2026-02-30", code=1)
    invalid, dest = area / "invalid.pulsebackup", area / "must not exist Ω.db"
    invalid.write_bytes(b"not a portable backup")
    cli("--db", dest, "portable-backup", "restore", invalid, "--confirm", code=2)
    require(not dest.exists() and before == fingerprint(), "Unexpected destination or database change")

    run([sys.executable, "-m", "pip", "--isolated", "--python", python,
         "uninstall", "-y", "pulsecli"], cwd, env)
    require(not pulse.exists(), "Launcher survived uninstall")
    run([python, "-I", "-c", "import importlib.util as u; raise SystemExit(int(u.find_spec('pulsecli') is not None))"], cwd, env)
    require(before == fingerprint(), "Uninstall changed database")
    print("Uninstall verified. Synthetic records remained intact.")


if __name__ == "__main__":
    mode, wheel_path, workspace, *options = sys.argv[1:]
    action = {"windows": windows_smoke, "install": install}[mode]
    action(Path(wheel_path).resolve(), Path(workspace).resolve(), Path(options[0]).resolve() if options else None)
