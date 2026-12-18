# Verification guide

Use a fresh virtual environment outside the source tree with Python 3.10–3.14 and pip 26.2.2 for the reference configuration. The package accepts dependency ranges. The separate verification.txt file pins the test and build tools and the reference dependencies. Each interpreter selects its compatible annotated-doc version.

## Acquire verification wheels

Only this step needs a package index. Run it on a matching platform and Python version, or provide an existing wheelhouse.

```sh
python -m pip download --only-binary=:all: -r verification.txt -d ../wheelhouse
```

## Test and build offline

Set PULSECLI_WHEELHOUSE to an absolute local directory. In PowerShell use `$env:PULSECLI_WHEELHOUSE = (Resolve-Path ../wheelhouse).Path`. A POSIX example follows.

```sh
export PULSECLI_WHEELHOUSE="$(cd ../wheelhouse && pwd)"
python -m pip install --no-index --find-links ../wheelhouse -r verification.txt
python -m pip check
python -W default::ResourceWarning -m unittest discover -s tests -v
python -m compileall -q pulsecli tests
python -m build --no-isolation
python scripts/verify_release.py dist/pulsecli-1.4.0rc1-py3-none-any.whl dist/pulsecli-1.4.0rc1.tar.gz
```

The installed suite builds its own wheel unless PULSECLI_TEST_WHEEL points to a prior build. The verifier checks metadata, source bytes, wheel RECORD and entry point, then installs each archive in its own pip-free venv using pip's --python option. The application alone is the requested install target. Source builds need local setuptools. Keep the wheelhouse outside the repository.

## Platform checks

- Native Windows 11 uses PowerShell 7. The standalone owner procedure uses the supplied wheel and a matching local wheelhouse. No elevation is needed. Without symbolic-link privilege, only the relevant alias fixture may skip on that specific error.
- On Linux or a POSIX shell run `sh scripts/smoke-posix.sh dist/pulsecli-1.4.0rc1-py3-none-any.whl`. WSL counts as Linux.
- Native macOS has not been executed locally. It is in the proposed GitHub Actions matrix. Local runs do not establish hosted CI success or independent certification.

Use a local filesystem with locking, hard links and atomic file replacement. Run against disposable data. Review every failure, skip and ResourceWarning. Test setup must keep Python startup paths, the application database and working files separate from normal use.
