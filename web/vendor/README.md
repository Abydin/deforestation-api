# Vendored browser libraries

Served from this server so the page makes no request to a third-party script host at run time.

| Library | Version | Licence | Source |
|---|---|---|---|
| Leaflet | 1.9.4 | BSD-2-Clause (`leaflet/LICENSE`) | npm `leaflet@1.9.4`, `dist/` |
| Leaflet.draw | 1.0.4 | MIT (`leaflet-draw/LICENSE`) | npm `leaflet-draw@1.0.4`, `dist/` |
| MapLibre GL JS | 5.24.1 | BSD-3-Clause (`maplibre-gl/LICENSE`) | npm `maplibre-gl@5.24.1`, `dist/maplibre-gl.js` and `dist/maplibre-gl.css` |
| @maplibre/maplibre-gl-leaflet | 0.1.4 | ISC (`maplibre-gl-leaflet/LICENSE`) | npm `@maplibre/maplibre-gl-leaflet@0.1.4`, `leaflet-maplibre-gl.js` |

The files are byte for byte the published ones: both tarballs were fetched with `npm pack` and their sha512 matched the registry
(`dist.integrity` of leaflet@1.9.4 is `sha512-nxS1ynzJOmOlHp+iL3FyWqK89GtNL8U8rvlMOsQdTTssxZwCXh8N2NB3GDQOL+YR3XnWyZAxwQixURb+FA74PA==`,
of leaflet-draw@1.0.4 `sha512-rsQ6saQO5ST5Aj6XRFylr5zvarWgzWnrg46zQ1MEOEIHsppdC/8hnN8qMoFvACsPvTioAuysya/TVtog15tyAQ==`).
`SHA256SUMS` lists the files as vendored, and `tests/test_web_security.py` checks them. To upgrade, repeat `npm pack`, compare the
integrity value with the registry, replace the files and regenerate `SHA256SUMS`. The `.map` files are not shipped, so a browser's
developer tools may note a missing source map; nothing else depends on them.

MapLibre: the two tarballs were fetched from registry.npmjs.org into separate empty directories and their sha512 matched the registry
(`dist.integrity` of maplibre-gl@5.24.1 is `sha512-HyiYBwtsbk3L1n1EPLJHWqdoyMiF80n7tEYXFZyu2m1TjvaNx6KMLiFeDdmszt1/mq2zvsR1TJuX/NMu5BonXQ==`,
of @maplibre/maplibre-gl-leaflet@0.1.4 `sha512-k57wcndZIvq3m08g2je4pjUPGr43ffNW3j+gXbymt8Vi2l1lUERUi1UmdTZcTPN8LuDDYOMWRNBaSLwpAu02ew==`); nothing from them was run. Version 5.24.1 is
the last 5.x release: the 6.x line ships ES modules only (no classic script), which the page's plain script tags and CSP do not use, and the
plugin 0.1.4 supports 5.x and 6.x. The standard (non-CSP) build is used, which starts its tile worker from a `blob:` URL, so the page CSP
allows `worker-src blob:`; it contains no `eval`. The `.map` files are not shipped.
