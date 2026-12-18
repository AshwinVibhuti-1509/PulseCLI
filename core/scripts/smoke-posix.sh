#!/bin/sh
# Offline installed-wheel smoke test for Linux/macOS POSIX shells.
set -eu
[ "$#" -ge 1 ] || { echo "Usage: $0 /path/to/PulseCLI-1.4.0rc1-py3-none-any.whl" >&2; exit 2; }
WHEEL=$(python -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$1")
[ -f "$WHEEL" ] || { echo "Wheel not found: $WHEEL" >&2; exit 2; }
case "$WHEEL" in *1.4.0rc1-py3-none-any.whl) ;; *) echo "Expected the 1.4.0rc1 wheel." >&2; exit 2 ;; esac
WORK=$(mktemp -d "${TMPDIR:-/tmp}/PulseCLI M05 Ω.XXXXXX")
cleanup() { if [ "${PULSECLI_KEEP_SMOKE:-0}" = "1" ]; then echo "Smoke workspace retained: $WORK"; else rm -rf "$WORK"; fi; }
trap cleanup EXIT HUP INT TERM
mkdir -p "$WORK/home" "$WORK/cwd"
# The installer resolves dependencies from metadata using --no-index.
: "${PULSECLI_WHEELHOUSE:?Set PULSECLI_WHEELHOUSE to your offline wheel directory}"
unset PYTHONPATH NO_COLOR FORCE_COLOR
export HOME="$WORK/home" PULSECLI_DB="$WORK/College Ω records.db"
python -B "$(dirname "$0")/smoke_support.py" install "$WHEEL" "$WORK" "$PULSECLI_WHEELHOUSE"
PY="$WORK/venv/bin/python"
PULSE="$WORK/venv/bin/pulse"
cd "$WORK/cwd"
"$PULSE" init
DATE_INFO=$("$PY" -c 'from datetime import date,timedelta; d=date.today(); print(d.isoformat(),d.isoweekday(),(d+timedelta(days=35)).isoformat())')
TODAY=$(printf '%s\n' "$DATE_INFO" | awk '{print $1}')
WEEKDAY=$(printf '%s\n' "$DATE_INFO" | awk '{print $2}')
THROUGH=$(printf '%s\n' "$DATE_INFO" | awk '{print $3}')
"$PULSE" semester add "Smoke Semester Ω" --start-date "$TODAY" --end-date "$THROUGH" --current
"$PULSE" subject add "Mathematics Ω" --code M05-SMOKE --semester "Smoke Semester Ω"
"$PULSE" timetable rule add "Mathematics Ω" --weekday "$WEEKDAY" --start 09:00 --end 10:00 --semester "Smoke Semester Ω" --active-from "$TODAY" --active-through "$THROUGH" --room "Lab Ω"
"$PULSE" timetable generate --semester "Smoke Semester Ω"
"$PULSE" timetable calendar --month "${TODAY%???}" --semester "Smoke Semester Ω"
BEFORE=$("$PY" -c 'import hashlib,sys,pathlib; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$PULSECLI_DB")
TODAY_OUTPUT=$("$PULSE" today --date "$TODAY")
printf '%s\n' "$TODAY_OUTPUT"
printf '%s' "$TODAY_OUTPUT" | grep -q PENDING
AFTER=$("$PY" -c 'import hashlib,sys,pathlib; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$PULSECLI_DB")
[ "$BEFORE" = "$AFTER" ] || { echo "pulse today changed the database bytes." >&2; exit 1; }
OCCURRENCE=$("$PY" -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); r=c.execute("select id from scheduled_sessions where scheduled_on=? order by id limit 1",(sys.argv[2],)).fetchone(); c.close(); print(r[0] if r else "")' "$PULSECLI_DB" "$TODAY")
[ -n "$OCCURRENCE" ] || { echo "No scheduled occurrence for $TODAY." >&2; exit 1; }
"$PULSE" attendance log "Mathematics Ω" attended --date "$TODAY" --scheduled-session "$OCCURRENCE" --note '=SUM(A1:A2)'
LINKED=$("$PULSE" today --date "$TODAY")
printf '%s\n' "$LINKED"
printf '%s' "$LINKED" | grep -q ATTENDED
"$PULSE" study log "Smoke topic Ω" 20 --date "$TODAY"
READ_HASH=$("$PY" -c 'import hashlib,sys,pathlib; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$PULSECLI_DB")
"$PULSE" attendance report
"$PULSE" stats --days 7
"$PULSE" forecast
"$PULSE" forecast scenario "Mathematics Ω" --attend 1 --skip 0 --semester "Smoke Semester Ω"
"$PULSE" analytics semester "Smoke Semester Ω"
"$PULSE" analytics weekly --semester "Smoke Semester Ω"
"$PULSE" analytics monthly --semester "Smoke Semester Ω"
"$PULSE" study history
"$PULSE" study report --days 7
"$PULSE" export csv "$WORK/analytics Ω.zip" --semester "Smoke Semester Ω" --include-notes
"$PULSE" export json "$WORK/analytics Ω.json" --semester "Smoke Semester Ω" --include-notes
POST_READ_HASH=$("$PY" -c 'import hashlib,sys,pathlib; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$PULSECLI_DB")
[ "$READ_HASH" = "$POST_READ_HASH" ] || { echo "Read-only report/export changed the database bytes." >&2; exit 1; }
# The export publisher must refuse to overwrite the active SQLite database.
UNSAFE_BEFORE=$("$PY" -c 'import hashlib,sys,pathlib; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$PULSECLI_DB")
if "$PULSE" export json "$PULSECLI_DB" --semester "Smoke Semester Ω" --overwrite >"$WORK/unsafe-destination.out" 2>"$WORK/unsafe-destination.err"; then
  echo "Export unexpectedly replaced the active database." >&2
  exit 1
else
  UNSAFE_EXIT=$?
fi
[ "$UNSAFE_EXIT" -eq 2 ] || { echo "Unsafe export expected exit 2, observed $UNSAFE_EXIT." >&2; exit 1; }
UNSAFE_AFTER=$("$PY" -c 'import hashlib,sys,pathlib; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$PULSECLI_DB")
[ "$UNSAFE_BEFORE" = "$UNSAFE_AFTER" ] || { echo "Unsafe export modified the active database." >&2; exit 1; }
"$PULSE" backup "$WORK/raw backup Ω.db"
"$PULSE" portable-backup create "$WORK/portable backup Ω.pulsebackup"
"$PULSE" portable-backup inspect "$WORK/portable backup Ω.pulsebackup"
"$PULSE" portable-backup restore-preview "$WORK/portable backup Ω.pulsebackup"
"$PULSE" --db "$WORK/raw restored Ω.db" restore "$WORK/raw backup Ω.db" --yes
"$PULSE" --db "$WORK/portable restored Ω.db" portable-backup restore "$WORK/portable backup Ω.pulsebackup" --confirm
"$PY" - "$WORK/raw restored Ω.db" "$WORK/portable restored Ω.db" <<'PY'
import sqlite3,sys
from contextlib import closing
for path in sys.argv[1:]:
    with closing(sqlite3.connect(path)) as con:
        assert con.execute("pragma integrity_check").fetchone()[0] == "ok", path
        assert con.execute("pragma user_version").fetchone()[0] == 5, path
        assert con.execute("select count(*) from attendance").fetchone()[0] == 1, path
print("Restore integrity/schema checks: PASS")
PY
# Verify eager help and usage errors under forced color, plus narrow rendering.
FORCE_COLOR=1 TERM=xterm-256color "$PULSE" --no-color --help > "$WORK/help-no-color.txt"
if grep -q "$(printf '\033')\[" "$WORK/help-no-color.txt"; then echo "Unexpected ANSI" >&2; exit 1; fi
FORCE_COLOR=1 TERM=xterm-256color "$PULSE" --no-color today --help > "$WORK/today-help-no-color.txt"
if grep -q "$(printf '\033')\[" "$WORK/today-help-no-color.txt"; then echo "Unexpected ANSI" >&2; exit 1; fi
FORCE_COLOR=1 TERM=xterm-256color "$PULSE" --ascii --help > "$WORK/help-ascii.txt"
FORCE_COLOR=1 TERM=xterm-256color "$PULSE" --ascii attendance report --help > "$WORK/nested-help-ascii.txt"
"$PY" - "$WORK/help-ascii.txt" "$WORK/nested-help-ascii.txt" <<'PY'
from pathlib import Path
import sys
for name in sys.argv[1:]:
    text = Path(name).read_text(encoding="utf-8")
    if any(0x2500 <= ord(char) <= 0x257F for char in text):
        raise SystemExit(f"ASCII help contains Unicode box drawing: {name}")
PY
# Parser failures must use the plain ASCII formatter and retain Click exit code 2.
for CASE in today-bogus attendance-missing unknown-command; do
  case "$CASE" in
    today-bogus) set -- --ascii today --bogus ;;
    attendance-missing) set -- --ascii attendance log ;;
    unknown-command) set -- --ascii command-that-does-not-exist ;;
  esac
  if FORCE_COLOR=1 TERM=xterm-256color "$PULSE" "$@" > "$WORK/$CASE.txt" 2>&1; then
    echo "Expected parser failure for $CASE." >&2; exit 1
  else
    ERROR_EXIT=$?
  fi
  [ "$ERROR_EXIT" -eq 2 ] || { echo "$CASE expected exit 2, observed $ERROR_EXIT." >&2; exit 1; }
  "$PY" - "$WORK/$CASE.txt" <<'PY'
from pathlib import Path
import sys
text = Path(sys.argv[1]).read_text(encoding="utf-8")
if any(0x2500 <= ord(char) <= 0x257F for char in text):
    raise SystemExit("ASCII usage-error output contains Unicode box drawing.")
PY
done
if FORCE_COLOR=1 TERM=xterm-256color "$PULSE" --no-color today --bogus > "$WORK/no-color-error.txt" 2>&1; then
  echo 'Expected --no-color parser error.' >&2; exit 1
else
  ERROR_EXIT=$?
fi
[ "$ERROR_EXIT" -eq 2 ] || { echo "--no-color parser error expected exit 2, observed $ERROR_EXIT." >&2; exit 1; }
if grep -q "$(printf '\033')\[" "$WORK/no-color-error.txt"; then echo "Unexpected ANSI" >&2; exit 1; fi
COLUMNS=40 "$PULSE" --ascii --no-color today --date "$TODAY" > "$WORK/today-narrow.txt"
grep -q 'Mathematics Ω' "$WORK/today-narrow.txt"
grep -q 'ATTENDED' "$WORK/today-narrow.txt"
"$PULSE" --ascii --no-color today --date "$TODAY"
ALT_DB="$WORK/--db override Ω.db"
"$PULSE" --db "$ALT_DB" init
[ -f "$ALT_DB" ] || { echo "--db did not override PULSECLI_DB." >&2; exit 1; }
if "$PULSE" today --date 2026-02-30; then
  echo "Invalid date unexpectedly succeeded." >&2
  exit 1
else
  INVALID_DATE_EXIT=$?
fi
[ "$INVALID_DATE_EXIT" -eq 1 ] || { echo "Invalid date expected exit 1, observed $INVALID_DATE_EXIT." >&2; exit 1; }
printf '%s' 'not a portable backup' > "$WORK/invalid.pulsebackup"
BAD_DEST="$WORK/must not be created Ω.db"
if "$PULSE" --db "$BAD_DEST" portable-backup restore "$WORK/invalid.pulsebackup" --confirm >"$WORK/invalid-package.out" 2>"$WORK/invalid-package.err"; then
  echo "Invalid portable package unexpectedly restored." >&2
  exit 1
else
  INVALID_PACKAGE_EXIT=$?
fi
[ "$INVALID_PACKAGE_EXIT" -eq 2 ] || { echo "Invalid package expected exit 2, observed $INVALID_PACKAGE_EXIT." >&2; exit 1; }
[ ! -e "$BAD_DEST" ] || { echo "Invalid package created a restore destination." >&2; exit 1; }
python -m pip --isolated --python "$PY" uninstall -y pulsecli
[ ! -e "$PULSE" ] || { echo "Launcher survived uninstall" >&2; exit 1; }
printf '\nPULSE-M05 POSIX smoke: PASS\nWheel: %s\nDatabase: %s\nSchema: 5\nRead-only fingerprint checks: PASS\nDestination/package safety checks: PASS\nBackup/restore integrity checks: PASS\n' "$WHEEL" "$PULSECLI_DB"
