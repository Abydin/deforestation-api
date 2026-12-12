# Data licences and attribution

The code is MIT (see LICENSE). The data it reads is not covered by that licence. Each dataset keeps its own terms.
Checked on 2026-12-12 against the official pages named below. "Verified" means I read the text on the cited page or in the provider's own metadata that day. "Not verified" means the page could not be read or I did not check, so treat it as a to-do before commercial use. This is not legal advice.

## Hansen Global Forest Change v1.13 (2000 to 2025)

- Licence: Creative Commons Attribution 4.0 International (CC BY 4.0). Commercial use is allowed. You must give credit, link the licence and indicate changes. **Verified**, text on the official download page: https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13/download.html
- Credit when displayed: "Source: Hansen/UMD/Google/USGS/NASA". **Verified**, same page.
- Citation: Hansen, M. C., et al. 2013. High-Resolution Global Maps of 21st-Century Forest Cover Change. Science 342 (15 November): 850-53. Data: https://glad.earthengine.app/view/global-forest-change. **Verified**, same page.
- Changes made here: pixel counts converted to hectares, restricted to a polygon and a canopy threshold, and the tiles are re-encoded as Cloud Optimized GeoTIFFs (values unchanged).

## ESA WorldCover 2020 v100 (baseline, on by default in /v1/check)

- Licence: CC BY 4.0, "free of charge, without restriction of use". **Verified**, https://esa-worldcover.org/en/data-access
- Attribution for a published map: "© ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium". **Verified**, same page.
- Citation: Zanaga, D., et al., 2021. ESA WorldCover 10 m 2020 v100. https://doi.org/10.5281/zenodo.5571936. **Verified**, same page.
- Tiles are read from the public AWS bucket esa-worldcover (eu-central-1). The bucket path pattern was checked by reading real tiles; the bucket terms page was not read separately. **Not verified.**

## Copernicus Sentinel data (inside WorldCover and DIST-ALERT)

- EU law gives free, full and open access to Copernicus Sentinel data and service information without warranty. Where you communicate or distribute it, you must name the source: "Contains modified Copernicus Sentinel data [Year]". **Verified**, European Commission legal notice: https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice (published 2016, the page itself is old; I did not check for a newer notice).
- OPERA DIST-ALERT metadata says the product "contains modified Copernicus Sentinel data (2020-2025)". **Verified**, NASA CMR collection record.

## NASA FIRMS active fires

- Provider metadata for the related VIIRS NRT fire collections (NASA CMR, e.g. VJ214IMGTDL_NRT) says use constraints "None", free and open data, with a pointer to the LANCE disclaimer. **Verified** from CMR (https://cmr.earthdata.nasa.gov/search/collections.umm_json?keyword=VIIRS%20active%20fire%20NRT).
- The LANCE disclaimer page and NASA's Earthdata data-use policy page both returned HTTP 403 to this machine. **Not verified**: the exact citation wording NASA requests. Until read, credit it as "NASA FIRMS" with a link to https://firms.modaps.eosdis.nasa.gov/ and cite the specific VIIRS product used.
- The MAP_KEY is free but personal. Do not publish it, and do not hand it to third parties. The server keeps it in an env var or a gitignored .env.
- Source default is VIIRS_NOAA21_NRT. VIIRS_SNPP_NRT stopped updating on 2026-11-02 in the FIRMS data_availability API.

## OPERA DIST-ALERT (HLS)

- Provider metadata lists the licence link as NASA's Earthdata data use policy, and says extra usage constraints are in Section 5 of the product ATBD. **Verified** from CMR that these pointers exist. **Not verified**: the text of either (the Earthdata page returned 403 and I did not read the ATBD).
- DOI: 10.5067/SNWG/OPERA_L3_DIST-ALERT-HLS_V1.001, publisher NASA LP DAAC (from CMR).
- Data files need an Earthdata login. Search (CMR) is public. Verified by an anonymous request, which was redirected to urs.earthdata.nasa.gov.
- `/v1/check` now queries FIRMS and DIST-ALERT on every call unless `recent_activity` is false, so one server key and one Earthdata token serve all callers. That is the shared-account case below, and it is **not verified** as allowed.
- Each person who uses the integration should use their own Earthdata account and token. Do not share one account behind a public service without checking NASA's terms. **Not verified.**

## OpenStreetMap basemap (drawing page)

- Data licence ODbL; the page shows "© OpenStreetMap contributors" bottom right. **Verified**, https://operations.osmfoundation.org/policies/tiles/
- The tile server is for light use. Heavy use, bulk download and missing attribution can get you blocked. If this page gets real traffic, switch to a hosted tile provider or self-hosted tiles. **Verified**, same page.
