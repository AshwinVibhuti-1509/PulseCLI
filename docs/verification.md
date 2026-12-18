# Verification guide

The owner reports an independent engineering PASS for Core 1.4.0rc1 and Studio 1.0.0-rc.2. The results below come from developer runs of the combined checkout. The review decisions and the developer tests are separate sources of evidence. No hosted CI or public deployment is implied.

## Local results

| Area | Environment | Result |
|---|---|---|
| Core regression tests | Windows, CPython 3.13.17 | 356 passed, 1 symlink test skipped because the account lacked Windows symlink privileges |
| Core regression tests | Ubuntu on WSL, CPython 3.14.4 | 357 passed, including the Windows-skipped coverage |
| Core packaging | Windows | Wheel and source distribution built, 21 modules matched in each, clean installs and native smoke passed |
| POSIX packaging | Ubuntu on WSL | Wheel, source distribution, isolated installs and POSIX smoke passed |
| Studio | Node 24.11.1, npm 11.6.2 | Locked install, strict TypeScript, ESLint, 1,236 Vitest checks and production build passed |
| Studio interaction | Windows, Chromium 160.0.8195.19 | 37 Playwright checks passed |
| Shared calculations | Python and TypeScript | 1,199 matching cases including 254 invalid cases |
| Browser layout | Nine routes and seven viewport sizes | No document or main-panel horizontal overflow in 63 measurements |
| Static serving | Windows loopback and nested project directory | Direct hash routing, asset paths and offline reload passed |

### Console-sensitive assertions

Core CI specifies 80 columns, the compact layout used by the default presentation tests. Long temporary paths can wrap “SQLite database” across lines and fail a literal error-message assertion. A reproduction checked the actual refusal, the unchanged file hash and schema 5. At 120 columns a separate test expected the compact empty-timetable message while the CLI displayed the wide table instead. Both are known presentation sensitivities in the accepted release. No tests or application code were changed to work around them. The existing explicit width tests are still enabled.

The fixture checks are included in the Studio unit count. The Core checks replay those same inputs separately. The table does not add them together as distinct behaviors. Both editions retain their original test files.

The Studio suite covers restore isolation, timer recovery, stale tabs, rejected imports, schedule changes, corrections, study sessions, keyboard navigation and sidebar collapse. The demo dashboard fit at 1366×768, 1440×900 and 1920×1080. Histories can scroll. Automated axe checks found no violations in the nine tested initial states. Three scans left SVG contrast checks incomplete. A separate check sampled 51 chart labels against their containing panels and measured a minimum contrast ratio of 7.08 to 1. These measurements do not certify every state, assistive technology or display.

## Reproduce Core checks

Use a fresh virtual environment. The following commands start at the repository root. Use a disposable database and keep personal records outside the checkout.

```sh
cd core
python -m pip download --only-binary=:all: -d ../wheelhouse -r verification.txt
python -m pip install --no-index --find-links ../wheelhouse -r verification.txt
python -m pip check
```

Set the directory of downloaded packages for the installed-wheel tests. In PowerShell run `$env:PULSECLI_WHEELHOUSE = (Resolve-Path ../wheelhouse).Path`. In a POSIX shell run `export PULSECLI_WHEELHOUSE="$(cd ../wheelhouse && pwd)"` and, if your ZIP extractor discarded executable bits, `chmod +x scripts/smoke-posix.sh`.

To reproduce the CI width, set `$env:COLUMNS = "80"` in PowerShell or `export COLUMNS=80` in a POSIX shell.

```sh
python -m compileall -q pulsecli tests scripts
python -W default::ResourceWarning -m unittest discover -s tests -v
python -I -B ../scripts/check_parity.py
python -m build --no-isolation
python scripts/verify_release.py dist/pulsecli-1.4.0rc1-py3-none-any.whl dist/pulsecli-1.4.0rc1.tar.gz
```

For Windows smoke checks run `./scripts/smoke-windows.ps1 -WheelPath ./dist/pulsecli-1.4.0rc1-py3-none-any.whl -Wheelhouse ../wheelhouse` in PowerShell 7. On Linux or macOS run `sh scripts/smoke-posix.sh dist/pulsecli-1.4.0rc1-py3-none-any.whl`. See [Core testing](../core/docs/TESTING.md) for details.

## Reproduce Studio checks

Start at the repository root with Node.js 24. The browser suite serves the production build on loopback. Keep ports 4282, 4283 and 41819 free for these checks.

```sh
cd studio
npm ci
npm run check
npm run lint
npm test
npm run build
npx playwright install chromium
npm run e2e
node scripts/hosting-check.mjs
node scripts/contrast.mjs
```

On a clean Linux runner use `npx playwright install --with-deps chromium` for required system libraries. Playwright writes fresh images to an ignored evidence directory. The public screenshots are the original RC2 captures.

## Parity and provenance

[The checkout replay](../scripts/check_parity.py) runs the Core functions against [the fixture](../studio/tests/parity.json) without requiring a release archive. The [TypeScript suite](../studio/tests/domain.test.ts) checks the same cases. These tests cover integer safety, forecast and scenario decisions. They do not establish database or UI equivalence.

The original generator in `studio/scripts/parity.py` requires the exact hash-verified Core reference ZIP. The optional upgrade check needs an older Studio build. Historical packages are deliberately absent from the public source tree. Neither is required by the default workflows.

## CI scope

[Core CI](../.github/workflows/core.yml) runs under core/ and [Studio CI](../.github/workflows/studio.yml) runs under studio/. Both use read-only repository permissions. They check pull requests and pushes and allow a manual run. Neither publishes a package nor deploys a site. Hosted jobs, native macOS, non-Chromium engines and manual accessibility review are outside these local results.

