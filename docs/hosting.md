# Serve Studio independently

Studio needs a static file server. It has no backend, server database, account setup, runtime CDN or paid API. Core is a separate application.

## Choose the site files

- For the accepted prebuilt site, extract the standalone website ZIP. The root should contain index.html, sw.js, pulse.svg, assets and third-party notices.
- For a source build, run `npm ci` and `npm run build` from `studio/` with Node.js 24. The publish directory is `studio/dist/`. With a host whose base directory is already studio, set the publish directory to `dist`.

Serve only the contents of the publish directory. Keep Core, tests, the source tree and personal files outside it. Do not commit build outputs into the source repository.

## Local check

From the extracted site root, a local option with Python installed is `python -m http.server 41819 --bind 127.0.0.1`. Open `http://127.0.0.1:41819/`. The app itself requires only the browser. Alternatively, use the Windows launcher from the source tree after building.

## Hosting settings

1. Choose a dedicated HTTPS origin. Unrelated apps at other paths on the same origin share access to browser storage.
2. Place index.html and sw.js together at the site root or in the same trailing-slash project directory. Keep file names and asset paths intact.
3. Serve JavaScript, CSS, SVG and WOFF2 using their correct content types. Permit revalidation of index.html and sw.js. Avoid caching those two files indefinitely.
4. Studio uses relative assets and hash navigation. A path such as `/academic/#forecast` should load directly. No route rewrite or server function is needed.
5. Check navigation, fictional demo data, charts, backup download and reload in a clean browser profile. After the service worker finishes installing, disconnect and reload. Review the browser console for missing assets.

## Updates and privacy

Back up each workspace first. Replace the complete site together. Close older Studio tabs and reopen to let a waiting worker activate. Keep the same scheme, host and port to retain access to existing browser data. A different origin requires a matching Studio backup to move data. Browser cleanup can remove the cache and databases. Reopening offline depends on the cache being available.

The host can log ordinary file requests. Studio sends no academic records to a service. Use fictional records for public demonstrations. Preserve the license and third-party notices with distributions.

