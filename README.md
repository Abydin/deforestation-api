# Deforestation check API

Give it a plot polygon and two years. It returns the forest at the first year and the forest lost between the years, plus loss by year.

Data: UMD/Hansen Global Forest Change v1.13 (2000 to 2025), 30 m, read straight from the public tiles. No key and no cost.

## Run

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
    .venv/bin/uvicorn app.main:app --port 8099
    .venv/bin/python -m pytest

## Use

    POST /v1/check
    {"geometry": {GeoJSON Polygon or MultiPolygon, lon/lat},
     "from_year": 2020, "to_year": 2025, "min_canopy": 30}

Returns `area_ha`, `forest_ha_2000`, `forest_ha_at_from_year`, `loss_ha_between`, `loss_ha_by_year` and a `method` block.

## What it measures

Tree cover loss, not legal deforestation. Plantation harvest and fire count as loss, and tree cover gain after 2000 is ignored. It is not enough on its own for EUDR due diligence, which uses the FAO forest definition and the EU JRC 2020 forest map.

## Known limits

- Reading live from the tiles is slow: about 9 s for a 1 km plot, about 100 s for a 2 km plot over two tiles on a slow connection. Plan: cache the tiles for the regions served, or convert them to cloud-optimised files.
- Hansen is weaker in dry savanna and cocoa agroforestry. Check known plots before trusting it for Nigeria.
- Polygons are limited to a 1 degree bounding box.
