"""Offline checks for native heights, profile validation and model labeling."""
from datetime import datetime, timezone
from urllib.error import HTTPError
import unittest

import numpy as np
from unittest.mock import patch

from extract_icon_d2 import select_run, validate_levels
from icon_d2_native import (add_native_heights, dwd_model_level_url, dwd_pressure_level_url,
                            fetch_json, fetch_one_dwd_value, _nearest_grid_index)
from render_ljlm import _nominal_title


class ModelSoundingTests(unittest.TestCase):
    def test_shared_json_fetch(self):
        with patch('icon_d2_native.fetch_bytes', return_value=b'{"ok": true}'):
            self.assertEqual(fetch_json('https://example.test'), {'ok': True})

    def test_native_height_midpoint_and_terrain(self):
        grid = ("uuid", "section", 42)
        profile = dict(run_time='2026-12-10T12:00:00Z', grid_index=10,
                       grid_signature=grid, levels=[{'model_level': 65}])
        def fetch(url, index, signature, run, lead, var, level):
            self.assertEqual((index, signature, lead, var), (10, grid, 0, "hhl"))
            self.assertIn(f"/HHL/lvt1/150/lv1/{level}/r/", url)
            return (350 if level == 65 else 300), {'units': 'm'}, 1
        with patch('icon_d2_native.fetch_one_dwd_value', side_effect=fetch):
            add_native_heights(profile, 1)
        self.assertEqual(profile['levels'][0]['height_m'], 325)
        self.assertEqual(profile['grid_surface_height_m'], 300)

    def test_v1_urls_and_cycle_search(self):
        run = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        path = "/r/2026-12-10T12%3A00/s/PT012H00M.grib2"
        self.assertTrue(dwd_model_level_url(run, 12, "p", 65).endswith("/P/lvt1/150/lv1/65" + path))
        self.assertTrue(dwd_pressure_level_url(run, 12, "fi", 500).endswith("/FI/lvt1/100/lv1/50000" + path))
        with patch("extract_icon_d2.datetime") as dt, patch("extract_icon_d2.fetch_bytes") as fetch:
            dt.now.return_value = run
            fetch.side_effect = [HTTPError("test", 404, "not found", {}, None), b"GRIB"]
            self.assertEqual(select_run(12).hour, 9)
        self.assertIn("T09%3A00", fetch.call_args.args[0])

    def test_nearest_native_cell_handles_antimeridian(self):
        self.assertEqual(_nearest_grid_index(np.array([0., 0.]),
                                             np.array([-179.9, 179.0]), 0., 179.8), 0)

    def test_field_date_grid_and_bitmap(self):
        run = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        meta = dict(gridType="unstructured_grid", uuidOfHGrid="uuid", md5Section3="section",
                    numberOfDataPoints=2, dataDate=20261210, dataTime=1200,
                    validityDate=20261211, validityTime=0, shortName="pres",
                    level=65, units="Pa")
        grid = ("uuid", "section", 2)
        with patch("icon_d2_native.fetch_bytes", return_value=b"GRIB"), \
             patch("icon_d2_native.codes_new_from_message", return_value=1), \
             patch("icon_d2_native._header", return_value=meta), \
             patch("icon_d2_native.codes_get", return_value=1), \
             patch("icon_d2_native.codes_get_array", return_value=[0, 1]), \
             patch("icon_d2_native.codes_release") as release:
            self.assertIsNone(fetch_one_dwd_value("test", 0, grid, run, 12, "p", 65)[0])
            with self.assertRaisesRegex(RuntimeError, "grid mismatch"):
                fetch_one_dwd_value("test", 0, ("other", "section", 2), run, 12, "p", 65)
            with self.assertRaisesRegex(RuntimeError, "Unexpected DWD GRIB metadata"):
                fetch_one_dwd_value("test", 0, grid, run, 9, "p", 65)
            self.assertEqual(release.call_count, 3)

    def test_reject_inverted_height_profile(self):
        rows = [dict(model_level=65-i, pressure_hpa=1000-i*10, height_m=i*100,
                     temperature_c=10, dewpoint_c=5, wind_speed_ms=5,
                     wind_direction_deg=180) for i in range(10)]
        validate_levels(rows)
        rows[5]['height_m'] = 0
        with self.assertRaisesRegex(ValueError, 'ordering'):
            validate_levels(rows)

    def test_titles_distinguish_forecast_without_changing_observed(self):
        self.assertEqual(_nominal_title(dict(nominal_date='2026-09-30', term='00')),
                         '30 Sep 2026 · 00 UTC')
        title = _nominal_title(dict(profile_type='model', model='ICON-D2',
                                   run_time='2026-09-30T09:00:00Z',
                                   valid_time='2026-09-30T12:00:00Z', lead_hours=3))
        self.assertIn('+003h', title)
        self.assertIn('valid 30 Sep 12 UTC', title)


if __name__ == '__main__':
    unittest.main()
