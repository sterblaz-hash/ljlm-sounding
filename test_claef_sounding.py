"""Offline production sounding, NetCDF validation and verification publication."""
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import claef_pressure_profile as p
import extract_claef as c
import render_ljlm as r
from claef_sounding_run import choose_run
from icon_d2_forecast import publish_latest


def product(run='2026-10-09T00:00:00Z'):
    data = json.loads((Path(__file__).parent / 'models/claef/profiles/latest/profile_f012.json').read_text())
    data['reference_time'] = run
    data['valid_time'] = (c.parse_time(run) + c.timedelta(hours=12)).isoformat().replace('+00:00', 'Z')
    data['surface'] = {'sp': 98000, 'zsurf': 2941.995, '2t': 20, '2r': 50, '10u': 3, '10v': 4}
    for row in data['levels']:
        row['omega_pa_s'] = -0.25
    return data


class RunSelectionTests(unittest.TestCase):
    def test_schedules_select_exact_cycle_and_survive_midnight_delay(self):
        for schedule, cycle, due in [
            ('35 3 * * *', 0, 3),
            ('35 4 * * *', 0, 4),
            ('35 5 * * *', 0, 5),
            ('35 15 * * *', 12, 15),
            ('35 16 * * *', 12, 16),
            ('35 17 * * *', 12, 17),
        ]:
            for hour in (due, 23):
                now = c.datetime(2026, 10, 11, hour, 35, tzinfo=c.timezone.utc)
                self.assertEqual(choose_run(schedule=schedule, now=now),
                                 now.replace(hour=cycle, minute=0))

            now = c.datetime(2026, 10, 12, 1, tzinfo=c.timezone.utc)
            self.assertEqual(choose_run(schedule=schedule, now=now),
                             c.datetime(2026, 10, 11, cycle, tzinfo=c.timezone.utc))

    def test_manual_exact_date_and_default_recent_chosen_cycle(self):
        now = c.datetime(2026, 10, 11, 7, tzinfo=c.timezone.utc)
        for cycle in ('00', '12'):
            self.assertEqual(choose_run(cycle, '2026-10-09', now=now),
                             c.datetime(2026, 10, 9, int(cycle), tzinfo=c.timezone.utc))
        self.assertEqual(choose_run('12', now=now),
                         c.datetime(2026, 10, 10, 12, tzinfo=c.timezone.utc))
        self.assertEqual(choose_run('00', now=now), now.replace(hour=0))
        for kwargs in ({'cycle': '03'}, {'cycle': '12', 'run_date': '2026-10-11'},
                       {'cycle': '00', 'run_date': '20261009'},
                       {'cycle': '00', 'run_date': '2026-02-30'},
                       {'schedule': 'unexpected'},
                       {'schedule': '5 7 * * *', 'run_date': '2026-10-09'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                choose_run(now=now, **kwargs)


class SoundingTests(unittest.TestCase):
    def test_supersaturated_pressure_and_surface_preserve_source_rh(self):
        data = product()
        data['surface']['2r'] = 100.01
        values = {'t': [-18.798294067382812], 'r': [100.01],
                  'u': [3], 'v': [4], 'z': [980.665]}
        metadata = {name: {'units': unit, 'standard_name': standard_name}
                    for name, (standard_name, unit) in p.VARIABLES.items()}
        metadata['plev'] = {'units': 'hPa'}
        data['levels'] = p.build_levels([500], values, metadata)
        data['levels'][0]['omega_pa_s'] = None
        self.assertIs(c.dew_point_c, p.dew_point_c)
        result = c.build_sounding(data)
        for row in result['levels']:
            self.assertEqual(row['relative_humidity_pct'], 100.01)
            self.assertAlmostEqual(row['dewpoint_c'], row['temperature_c'], places=7)
        self.assertEqual([row['level_type'] for row in result['levels']], ['model_surface', 'pressure'])
        self.assertEqual(data['surface']['2r'], 100.01)
        self.assertEqual(data['levels'][0]['relative_humidity'], 100.01)

    def test_exact_verification_rules(self):
        for stamp in ('2026-10-09T00:00Z', '2026-10-09T12:00Z'):
            c.validate_run(c.parse_time(stamp), 12, True)
        for stamp, lead in [('2026-10-09T03:00Z', 12), ('2026-10-09T00:01Z', 12),
                            ('2026-10-09T00:00:01Z', 12), ('2026-10-09T00:00Z', 3),
                            ('2026-10-09T00:00+02:00', 12)]:
            with self.subTest(stamp=stamp, lead=lead), self.assertRaises(ValueError):
                c.validate_run(c.parse_time(stamp), lead, True)
        with patch.object(c, 'extract_product') as fetch:
            with self.assertRaises(SystemExit): c.main(['--publish-verification'])
            fetch.assert_not_called()

    def test_surface_mapping_metadata_and_sparse_diagnostics(self):
        data = product()
        result = c.build_sounding(data)
        surface = result['levels'][0]
        self.assertEqual(surface['pressure_hpa'], 980)
        self.assertAlmostEqual(surface['height_m'], 300)
        self.assertEqual(surface['temperature_c'], 20)
        self.assertAlmostEqual(surface['dewpoint_c'], 9.2611, places=3)
        self.assertEqual(surface['relative_humidity_pct'], 50)
        self.assertEqual((surface['u_ms'], surface['v_ms'], surface['wind_speed_ms']), (3, 4, 5))
        self.assertAlmostEqual(surface['wind_direction_deg'], 216.8698976)
        self.assertEqual(surface['temperature_height_agl_m'], 2)
        self.assertEqual(surface['wind_height_agl_m'], 10)
        self.assertEqual(result['excluded_pressure_levels_hpa'], [1000])
        self.assertNotIn(1000, [row['pressure_hpa'] for row in result['levels']])
        for original, mapped in zip(data['levels'][1:], result['levels'][1:]):
            for source, target in [('temperature', 'temperature_c'), ('dew_point', 'dewpoint_c'),
                                   ('relative_humidity', 'relative_humidity_pct'), ('u', 'u_ms'),
                                   ('v', 'v_ms'), ('height_m', 'height_m'), ('omega_pa_s', 'omega_pa_s')]:
                self.assertEqual(original[source], mapped[target])
            self.assertFalse(mapped['below_model_surface'])
        self.assertEqual(result['run_time'], '2026-10-09T00:00:00Z')
        self.assertEqual(result['valid_time'], '2026-10-09T12:00:00Z')
        self.assertEqual(result['term'], '12')
        self.assertEqual(result['nominal_date'], '2026-10-09')
        self.assertEqual(result['parameters']['metpy'], {})
        self.assertFalse(result['parameters']['inversions']['available'])
        self.assertFalse(result['diagnostics_available']['parcel'])
        self.assertEqual(result['parameters']['standard_levels']['t850'], data['levels'][4]['temperature'])

    def test_lowlevel_wind_barbs_use_native_claef_levels_only(self):
        sounding = c.build_sounding(product())
        profile = r._clean_profile(sounding['levels'])
        surface_p = max(profile.p_hpa)

        claef = r._lowlevel_wind_targets(
            sounding, profile, surface_p, 700.0
        )
        self.assertEqual(
            claef,
            [980.0, 950.0, 925.0, 900.0, 850.0, 800.0, 700.0],
        )

        expected_dense = r._lowlevel_barb_pressures(surface_p, 700.0)

        obs = dict(sounding)
        obs.pop('model', None)
        self.assertEqual(
            r._lowlevel_wind_targets(obs, profile, surface_p, 700.0),
            expected_dense,
        )

        icon = dict(sounding)
        icon['model'] = 'ICON-D2'
        self.assertEqual(
            r._lowlevel_wind_targets(icon, profile, surface_p, 700.0),
            expected_dense,
        )

    def test_missing_levels_never_interpolated(self):
        data = product()
        data['levels'] = [row for row in data['levels'] if row['pressure_hpa'] != 850]
        result = c.build_sounding(data)
        self.assertIsNone(result['parameters']['standard_levels']['t850'])
        self.assertNotIn(850, [row['pressure_hpa'] for row in result['levels']])

    def test_explicit_missing_cycle_never_falls_back(self):
        client = Mock()
        discovery = ({'parameters': []}, [{'key': 'resources/nwp-v2-1h-1km/filelisting/nwp_2026100903.nc', 'bytes': 9000000000, 'etag': 'abc'}])
        with self.assertRaisesRegex(p.ProbeError, 'absent'):
            p.extract_product(client=client, discovery=discovery, reference_time='2026-10-09T00:00Z', sounding=True)
        client.get.assert_not_called()

    def test_valid_time_mismatch_refused(self):
        data = product(); data['valid_time'] = data['reference_time']
        with self.assertRaises(p.ProbeError): c.build_sounding(data)

    def test_generation_uses_in_memory_exact_run_and_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'models' / 'claef'
            with patch.object(c, 'extract_product', return_value=product()) as fetch, patch('render_ljlm.render_products', return_value={}) as render:
                output = c.generate(c.parse_time('2026-10-09T00:00Z'), root=root)
            self.assertEqual(output, root / '2026100900/ljlm_f012.json')
            fetch.assert_called_once_with(lead_hours=12, reference_time='2026-10-09T00:00:00Z', sounding=True)
            self.assertEqual(render.call_args.kwargs['diagnostics_root'], root / '2026100900/diagnostics/f012')
            self.assertEqual(json.loads(output.read_text())['model'], 'C-LAEF')

    def test_failed_or_substituted_extraction_preserves_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'models' / 'claef'
            output = root / '2026100900/ljlm_f012.json'
            c.atomic_json(output, {'previous': True})
            for extracted in (p.SafetyRefusal('transfer budget'), product('2026-10-09T03:00:00Z')):
                options = {'side_effect': extracted} if isinstance(extracted, Exception) else {'return_value': extracted}
                with patch.object(c, 'extract_product', **options), patch('render_ljlm.render_products') as render:
                    with self.assertRaises(p.ProbeError):
                        c.generate(c.parse_time('2026-10-09T00:00Z'), publish_verification=True, root=root)
                    render.assert_not_called()
                self.assertEqual(json.loads(output.read_text()), {'previous': True})
                self.assertFalse((root / 'latest').exists())

    def test_latest_slots_and_no_regression(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'models' / 'claef'
            for stamp, slot in [('2026-10-09T00:00:00Z', '12'), ('2026-10-09T12:00:00Z', '00'), ('2026-10-08T00:00:00Z', '12')]:
                profile = c.build_sounding(product(stamp))
                directory = root / c.parse_time(stamp).strftime('%Y%m%d%H')
                output = directory / 'ljlm_f012.json'
                c.atomic_json(output, profile)
                image = directory / 'skewt.png'; image.write_bytes(b'offline image')
                manifest = {key: profile[key] for key in ('model', 'run_time', 'valid_time', 'lead_hours', 'sounding_id')}
                manifest.update(latest={'skewt': str(image)}, archive={'skewt': str(image)})
                destination = publish_latest(output, manifest, root)
                self.assertEqual(destination, root / 'latest' / slot)
                saved = json.loads((destination / 'sounding.json').read_text())
                self.assertEqual(saved['run_time'], '2026-10-09T00:00:00Z' if slot == '12' else stamp)
                self.assertEqual((destination / 'skewt.png').read_bytes(), b'offline image')
                published = json.loads((destination / 'latest_products.json').read_text())
                self.assertEqual(published['verification_term'], slot)


@unittest.skipUnless(importlib.util.find_spec('h5py'), 'optional h5py is not installed')
class NetCDFTests(unittest.TestCase):
    def fixture(self):
        import h5py
        import numpy as np
        buffer = io.BytesIO()
        with h5py.File(buffer, 'w') as nc:
            nc.attrs.update(crs='EPSG:4326', date='20261009', run='00')
            coords = {'time': ([0, 12], 'hours since 2026-10-09 00:00:00'),
                      'plev': (p.EXPECTED_PRESSURES, 'hPa'),
                      'latitude': ([46.0, 46.1], 'degrees_north'), 'longitude': ([14.5, 14.6], 'degrees_east')}
            for name, (values, unit) in coords.items():
                var = nc.create_dataset(name, data=np.array(values, dtype=float))
                var.make_scale(name); var.attrs['units'] = unit
            values = {'t': 10, 'r': 50, 'u': 3, 'v': 4, 'z': 49033.25, 'w': -.2,
                      'sp': 98000, 'zsurf': 2941.995, '2t': 20, '2r': 50, '10u': 3, '10v': 4}
            for name, (standard, unit) in {**p.SOUNDING_VARIABLES, **p.SURFACE_VARIABLES}.items():
                dims = ['time', 'plev', 'latitude', 'longitude'] if name in p.SOUNDING_VARIABLES else ['time', 'latitude', 'longitude']
                shape = tuple(len(coords[d][0]) for d in dims)
                var = nc.create_dataset(name, data=np.full(shape, values[name]), chunks=(1, *shape[1:]), compression='gzip')
                var.attrs.update(units=unit, standard_name=standard)
                for i, dim in enumerate(dims): var.dims[i].attach_scale(nc[dim])
        buffer.seek(0)
        buffer.selected = {'key': 'resources/nwp-v2-1h-1km/filelisting/nwp_2026100900.nc', 'etag': 'offline'}
        buffer.size = len(buffer.getvalue()); buffer.url = 'https://example.test/offline.nc'
        return buffer

    def test_full_selected_time_extraction(self):
        import h5py
        buffer = self.fixture()
        with h5py.File(buffer, 'r+') as nc:
            nc['2t'][0, :, :] = -10
            nc['w'][0, :, :, :] = 1
        data = p.inspect_and_extract(buffer, 12, sounding=True)
        self.assertEqual(data['surface']['2t'], 20)
        self.assertEqual(data['levels'][0]['omega_pa_s'], -.2)
        self.assertEqual(data['reference_time'], '2026-10-09T00:00:00Z')
        self.assertEqual(data['valid_time'], '2026-10-09T12:00:00Z')
        self.assertEqual(data['pressure_levels_hpa'], p.EXPECTED_PRESSURES)

    def test_exact_cycle_resumes_after_failed_range_with_identical_profile(self):
        from unittest.mock import Mock, call
        from urllib.error import URLError

        raw = self.fixture().getvalue().ljust(2 * 1024 * 1024, b'\0')
        url = p.BULK + 'resources/nwp-v2-1h-1km/filelisting/nwp_2026100900.nc'
        offset = 1024 * 1024
        fail = {True}

        def fetch(request_url, start=None, end=None, total=None, etag=None, *, head=False):
            self.assertEqual(request_url, url)  # No metadata endpoint or listing.
            if head:
                return {'bytes': len(raw), 'etag': 'etag-one'}
            self.assertEqual((total, etag), (len(raw), 'etag-one'))
            if start == offset and fail:
                fail.clear()
                raise URLError('simulated interruption')
            return raw[start:end + 1]

        original = p.inspect_and_extract
        def inspect(remote, *args, **kwargs):
            remote.seek(offset)
            remote.read(16)
            remote.seek(0)
            return original(remote, *args, **kwargs)

        client = p.TransferClient()
        client.get = Mock(side_effect=fetch)
        reference = '2026-10-09T00:00:00Z'
        with tempfile.TemporaryDirectory() as temp, patch.dict('os.environ', {'CLAEF_RANGE_CACHE_DIR': temp}), \
                patch.object(p, 'inspect_and_extract', side_effect=inspect):
            with self.assertRaisesRegex(URLError, 'simulated interruption'):
                p.extract_product(client=client, reference_time=reference, sounding=True)
            client.get.reset_mock()
            resumed = p.extract_product(client=client, reference_time=reference, sounding=True)
            self.assertEqual(client.get.call_args_list, [
                call(url, head=True), call(url, offset, offset + p.METADATA_BLOCK - 1, len(raw), 'etag-one'),
            ])
            self.assertEqual(resumed['remote_access']['cache_bytes_reused'], offset)
            baseline = original(self.fixture(), 12, sounding=True)
            for key in ('levels', 'surface', 'grid_point', 'valid_time', 'reference_time'):
                self.assertEqual(resumed[key], baseline[key])

            cache = p.RangeCache(temp, url, len(raw), 'new-etag')
            changed = Mock(return_value=b'new')
            self.assertEqual(cache.read_or_fetch(0, 2, changed), b'new')
            changed.assert_called_once_with()

    def test_units_dimensions_packing_and_times_refused(self):
        import h5py
        mutations = [('w', 'units', 'm s-1'), ('sp', 'scale_factor', .01),
                     ('zsurf', 'standard_name', 'geopotential_height'), ('2t', 'units', 'K'),
                     ('2r', 'add_offset', 10), ('10u', 'scale_factor', .1), ('10v', 'units', 'knots'),
                     ('time', 'units', 'hours since 2026-10-09 03:00:00'), ('plev', 'scale_factor', 100)]
        for name, attr, value in mutations:
            buffer = self.fixture()
            with h5py.File(buffer, 'r+') as nc: nc[name].attrs[attr] = value
            with self.subTest(name=name, attr=attr), self.assertRaises(p.ProbeError):
                p.inspect_and_extract(buffer, 12, sounding=True)
        for mutation in ('dimensions', 'lead', 'levels'):
            buffer = self.fixture()
            with h5py.File(buffer, 'r+') as nc:
                if mutation == 'dimensions': nc['10v'].dims[0].detach_scale(nc['time'])
                if mutation == 'lead': nc['time'][1] = 13
                if mutation == 'levels': nc['plev'][-1] = 200
            with self.subTest(mutation=mutation), self.assertRaises(p.ProbeError):
                p.inspect_and_extract(buffer, 12, sounding=True)


if __name__ == '__main__':
    unittest.main()
