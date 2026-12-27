# Ljubljana: experimental expanded bulk-shear climatology

This is a parallel research product, not the current dashboard reference. No existing climatology, observed profiles or operational workflows are changed.

- NOAA IGRA station SIM00014015, 1996–2025; ±15 calendar days; circular 10-day smoothing of percentile curves only, as in production.
- Direct observed-height wind shear takes precedence for each profile and for each day. Recovery is used only if no direct value is available for that calendar date. A direct reference day therefore cannot be displaced by reconstructed values.
- Missing wind-level heights are interpolated in log pressure between reported pressure/height anchors, at most 205 hPa and 3,500 m apart. No extrapolation; the original maximum 1,500 m wind interpolation gap remains. The current lowest-wind-level AGL convention is retained for comparability, not represented as a new ground-height correction.
- Each curve contains strict and expanded statistics, raw and smoothed percentiles, extremes, date, and counts of reconstructed days; each daily CSV contains a single selected value per date and source category. The raw daily tables allow exact empirical re-ranking without using smoothed curves.
- Absolute percentile extremes of the expanded sample are still exploratory. They should not automatically replace the existing percentiles or be interpreted as precise high-resolution-sounding records.

## Reproduce

From repository root:

```sh
python build_experimental_shear_climatology.py --archive /tmp/SIM00014015-data.txt.zip
python -m unittest -v test_experimental_shear_climatology
```

The archive is downloaded if the path does not exist; NOAA updates its ZIP over time. The SHA256 fingerprint in index.json identifies the exact input. The regression test compares every existing 366-day production shear curve (counts and P10/P25/P50/P75/P90) with the observed-only subset. Annual expanded values retain the original date deduplication semantics.

## Verification, 27 December 2026

All three production curves matched exactly over all 366 calendar days (counts and published smoothed percentiles). On December 27 the strict vs expanded counts were 303/740, 93/452, and 89/442 for 0–1, 0–3, and 0–6 km. Across the entire reference period the corresponding counts of unique days were 2,035/7,083, 678/4,447, 670/4,676.

The prior independent feasibility test took 25 dense observed Ljubljana profiles from September–December 2026 and simulated sparse observations using up to 35 historical IGRA pressure/availability patterns from the same month per dense profile, with surface pressure within 15 hPa. The large-anchor height reconstruction had an average absolute height error of 5.1 m and P90 absolute height error of 13.1 m; shear errors were larger due to sparse wind sampling. With the retained 1.5-km wind gap, mean absolute shear errors were 2.65, 2.07 and 2.62 m/s (P90 absolute errors 6.76, 5.02, 6.72 m/s). For newly recoverable profiles only, MAE was 3.19, 2.34, 2.89 m/s. Patterns repeated within the same 25 modern profiles are not separate independent observations. This was an autumn/winter sensitivity experiment, not full annual validation or a confidence interval. Review warm-season cases and sampling by year before considering operational use.

## Source

[NOAA IGRA station archive](https://www.ncei.noaa.gov/pub/data/igra/data/data-por/SIM00014015-data.txt.zip).
