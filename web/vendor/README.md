# Vendored browser libraries

Served from this server so the page makes no request to a third-party script host at run time.

| Library | Version | Licence | Source |
|---|---|---|---|
| Leaflet | 1.9.4 | BSD-2-Clause (`leaflet/LICENSE`) | npm `leaflet@1.9.4`, `dist/` |
| Leaflet.draw | 1.0.4 | MIT (`leaflet-draw/LICENSE`) | npm `leaflet-draw@1.0.4`, `dist/` |

The files are byte for byte the published ones: both tarballs were fetched with `npm pack` and their sha512 matched the registry
(`dist.integrity` of leaflet@1.9.4 is `sha512-nxS1ynzJOmOlHp+iL3FyWqK89GtNL8U8rvlMOsQdTTssxZwCXh8N2NB3GDQOL+YR3XnWyZAxwQixURb+FA74PA==`,
of leaflet-draw@1.0.4 `sha512-rsQ6saQO5ST5Aj6XRFylr5zvarWgzWnrg46zQ1MEOEIHsppdC/8hnN8qMoFvACsPvTioAuysya/TVtog15tyAQ==`).
`SHA256SUMS` lists the files as vendored, and `tests/test_web_security.py` checks them. To upgrade, repeat `npm pack`, compare the
integrity value with the registry, replace the files and regenerate `SHA256SUMS`. The `.map` files are not shipped, so a browser's
developer tools may note a missing source map; nothing else depends on them.
