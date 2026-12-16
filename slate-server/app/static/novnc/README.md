# noVNC 1.7.0

The remote desktop viewer in the Slate Server dashboard. Copied unchanged from the `@novnc/novnc`
npm package (`core/` and `vendor/`), licensed under MPL-2.0 (see `LICENSE.txt`; pako in `vendor/`
is MIT). Bundled so the dashboard works on a server with no internet access.

To update: `npm pack @novnc/novnc`, then replace `core/` and `vendor/` with the package's.
