"""Shared DWD ICON-D2 native model-level retrieval and conversions."""
from __future__ import annotations
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
import numpy as np
import metpy.calc as mpcalc
from metpy.units import units
from eccodes import codes_get, codes_get_array, codes_is_defined, codes_new_from_message, codes_release
DWD_BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon-d2"
G0 = 9.80665
EPSILON = 0.62195691
USER_AGENT = "ljlm-sounding-icon-d2/0.1"

def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str) -> datetime:
    value = value.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fetch_bytes(url: str, timeout: int = 90) -> bytes:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_json(url: str, timeout: int = 90) -> dict[str, Any]:
    return json.loads(fetch_bytes(url, timeout=timeout).decode("utf-8"))


def safe_float(value: Any) -> float | None:
    try:
        x = float(value)
        if math.isfinite(x) and abs(x) < 1e30:
            return x
    except Exception:
        pass
    return None


def round_or_none(x: Any, ndigits: int = 2) -> float | None:
    x = safe_float(x)
    return None if x is None else round(x, ndigits)


def q_from_dewpoint(p_hpa: float, td_c: float) -> float | None:
    try:
        e = float(mpcalc.saturation_vapor_pressure(td_c * units.degC).to("hPa").magnitude)
        w = EPSILON * e / (p_hpa - e)
        return w / (1.0 + w)
    except Exception:
        return None


def dewpoint_from_q(p_hpa: float, q_kgkg: float) -> float | None:
    try:
        if q_kgkg <= 0 or q_kgkg >= 1:
            return None
        w = q_kgkg / (1.0 - q_kgkg)
        e = p_hpa * w / (EPSILON + w)
        return float(mpcalc.dewpoint(e * units.hPa).to("degC").magnitude)
    except Exception:
        return None


def theta_thetae(p_hpa: float, t_c: float, td_c: float | None) -> tuple[float | None, float | None]:
    theta = thetae = None
    try:
        theta = float(
            mpcalc.potential_temperature(p_hpa * units.hPa, t_c * units.degC)
            .to("kelvin").magnitude
        )
    except Exception:
        pass

    if td_c is not None:
        try:
            thetae = float(
                mpcalc.equivalent_potential_temperature(
                    p_hpa * units.hPa,
                    t_c * units.degC,
                    td_c * units.degC,
                ).to("kelvin").magnitude
            )
        except Exception:
            pass
    return theta, thetae


def uv_from_speed_dir(speed_ms: float, direction_deg: float) -> tuple[float, float]:
    r = math.radians(direction_deg)
    return -speed_ms * math.sin(r), -speed_ms * math.cos(r)


def speed_dir_from_uv(u: float, v: float) -> tuple[float, float]:
    speed = math.hypot(u, v)
    direction = (math.degrees(math.atan2(-u, -v)) + 360.0) % 360.0
    return speed, direction


def _dwd_url(run: datetime, lead_hours: int, var: str, level_path: str = "") -> str:
    stamp = quote(run.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M"), safe="-T")
    param = var if var == "{variable}" else var.upper()
    return f"{DWD_BASE}/p/{param}{level_path}/r/{stamp}/s/PT{lead_hours:03d}H00M.grib2"


def dwd_model_level_url(run: datetime, lead_hours: int, var: str, level: int | str) -> str:
    return _dwd_url(run, lead_hours, var, f"/lvt1/150/lv1/{level}")


def dwd_pressure_level_url(run: datetime, lead_hours: int, var: str, pressure_hpa: int) -> str:
    return _dwd_url(run, lead_hours, var, f"/lvt1/100/lv1/{pressure_hpa * 100}")


_FIELD_NAMES = {"p": "pres", "qv": "q", "t": "t", "u": "u", "v": "v",
                "hhl": "HHL", "fi": "z", "clat": "tlat", "clon": "tlon"}


def _header(gid: Any) -> dict[str, Any]:
    keys = ("gridType", "uuidOfHGrid", "md5Section3", "numberOfDataPoints", "dataDate",
            "dataTime", "validityDate", "validityTime", "shortName", "level", "units")
    return {key: codes_get(gid, key) for key in keys}


def _grid_signature(meta: dict[str, Any]) -> tuple[str, str, int]:
    return meta["uuidOfHGrid"], meta["md5Section3"], meta["numberOfDataPoints"]


def _check_field(meta: dict[str, Any], run: datetime, lead: int, var: str, level: int) -> None:
    valid = run + timedelta(hours=lead)
    actual = (meta["dataDate"], meta["dataTime"], meta["validityDate"], meta["validityTime"],
              meta["shortName"], meta["level"])
    expected = (int(run.strftime("%Y%m%d")), int(run.strftime("%H%M")),
                int(valid.strftime("%Y%m%d")), int(valid.strftime("%H%M")),
                _FIELD_NAMES[var], level)
    if actual != expected:
        raise RuntimeError(f"Unexpected DWD GRIB metadata: {actual}; expected {expected}")
    if meta["gridType"] != "unstructured_grid" or not meta["uuidOfHGrid"]:
        raise RuntimeError("DWD field does not identify a native grid")


def _nearest_grid_index(lats: np.ndarray, lons: np.ndarray, latitude: float, longitude: float) -> int:
    distance = (np.sin(np.radians(lats - latitude) / 2) ** 2
                + np.cos(np.radians(lats)) * math.cos(math.radians(latitude))
                * np.sin(np.radians(lons - longitude) / 2) ** 2)
    return int(np.argmin(distance))


def _grid_coordinates(run: datetime, latitude: float, longitude: float):
    axes = []
    grids = []
    nbytes = 0
    for var, unit in (("clat", "Degree N"), ("clon", "Degree E")):
        payload = fetch_bytes(_dwd_url(run, 0, var), timeout=120)
        gid = codes_new_from_message(payload)
        try:
            meta = _header(gid)
            _check_field(meta, run, 0, var, 0)
            values = np.asarray(codes_get_array(gid, "values"), dtype=float)
            limit = 90 if var == "clat" else 360
            if (meta["units"] != unit or values.size != meta["numberOfDataPoints"]
                    or codes_get(gid, "numberOfMissing") != 0
                    or not np.all(np.isfinite(values)) or np.any(np.abs(values) > limit)):
                raise RuntimeError(f"Invalid native grid coordinates: {var}")
            axes.append(values)
            grids.append(_grid_signature(meta))
            nbytes += len(payload)
        finally:
            codes_release(gid)
    if grids[0] != grids[1]:
        raise RuntimeError("CLAT and CLON grid definitions differ")
    lats, lons = axes
    index = _nearest_grid_index(lats, lons, latitude, longitude)
    return index, float(lats[index]), float(lons[index]), grids[0], nbytes


def fetch_one_dwd_value(url: str, grid_index: int, grid_signature: tuple[str, str, int],
                        run: datetime, lead: int, var: str, level: int):
    payload = fetch_bytes(url, timeout=120)
    gid = codes_new_from_message(payload)
    try:
        meta = _header(gid)
        _check_field(meta, run, lead, var, level)
        if _grid_signature(meta) != grid_signature:
            raise RuntimeError(f"Native grid mismatch: {url}")
        # ICON-D2 U/V are geographical components at cell centers. Reject an
        # explicitly grid-relative message if DWD adds the component flag.
        if var in ("u", "v") and codes_is_defined(gid, "uvRelativeToGrid") and codes_get(gid, "uvRelativeToGrid"):
            raise RuntimeError(f"Unexpected grid-relative wind: {url}")
        if codes_get(gid, "bitmapPresent") and not codes_get_array(gid, "bitmap")[grid_index]:
            return None, meta, len(payload)
        value = safe_float(codes_get_array(gid, "values")[grid_index])
        return value, meta, len(payload)
    finally:
        codes_release(gid)


def fetch_dwd_native_profile(
    latitude: float,
    longitude: float,
    run: datetime,
    valid_time: datetime,
    top_hpa: float,
    workers: int,
) -> dict[str, Any]:
    lead_hours = int((valid_time - run).total_seconds() / 3600)
    if lead_hours < 0:
        raise ValueError("lead_hours cannot be negative")

    t_start = time.perf_counter()
    grid_index, grid_lat, grid_lon, grid_signature, download_bytes = _grid_coordinates(
        run, latitude, longitude)

    pressure_by_level: dict[int, float] = {}

    def get_p(level: int):
        url = dwd_model_level_url(run, lead_hours, "p", level)
        value, meta, nbytes = fetch_one_dwd_value(
            url, grid_index, grid_signature, run, lead_hours, "p", level)
        if value is None or value <= 0 or meta["units"] != "Pa":
            raise RuntimeError(f"Missing or invalid native pressure at model level {level}")
        return level, value, nbytes

    # Check the exact requested cycle and lead before launching other requests.
    level, value, nbytes = get_p(65)
    pressure_by_level[level] = value
    download_bytes += nbytes

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futures = [ex.submit(get_p, level) for level in range(1, 65)]
        for fut in as_completed(futures):
            level, value, nbytes = fut.result()
            pressure_by_level[level] = value
            download_bytes += nbytes

    p_hpa_by_level = {level: value / 100.0 for level, value in pressure_by_level.items()}

    # Include one level above the requested top where possible to support interpolation.
    selected = sorted(
        [lvl for lvl, p in p_hpa_by_level.items() if p >= max(10.0, top_hpa - 40.0)]
    )
    if not selected:
        raise RuntimeError(f"No DWD model levels found below {top_hpa} hPa top")

    # Fetch native thermodynamic/wind variables only on selected levels.
    raw: dict[int, dict[str, float | None]] = {
        lvl: {"p_hpa": p_hpa_by_level[lvl]} for lvl in selected
    }

    tasks = []
    for level in selected:
        for var in ("t", "qv", "u", "v"):
            tasks.append((level, var))

    def get_var(level: int, var: str):
        url = dwd_model_level_url(run, lead_hours, var, level)
        v, meta, nbytes = fetch_one_dwd_value(
            url, grid_index, grid_signature, run, lead_hours, var, level)
        if v is None or meta["units"] != {"t": "K", "qv": "kg kg**-1", "u": "m s**-1", "v": "m s**-1"}[var]:
            raise RuntimeError(f"Missing or invalid {var} at model level {level}")
        return level, var, v, nbytes

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futures = [ex.submit(get_var, level, var) for level, var in tasks]
        for fut in as_completed(futures):
            level, var, value, nbytes = fut.result()
            download_bytes += nbytes
            raw[level][var] = value

    levels = []
    for model_level in selected:
        item = raw[model_level]
        p_hpa = item.get("p_hpa")
        t = item.get("t")
        qv = item.get("qv")
        u = item.get("u")
        v = item.get("v")

        if p_hpa is None or t is None:
            continue

        t_c = float(t) - 273.15
        q = safe_float(qv)

        td_c = dewpoint_from_q(p_hpa, q) if q is not None else None
        theta, thetae = theta_thetae(p_hpa, t_c, td_c)

        ws = wd = None
        if u is not None and v is not None:
            ws, wd = speed_dir_from_uv(float(u), float(v))

        levels.append({
            "model_level": model_level,
            "pressure_hpa": round(p_hpa, 3),
            "temperature_c": round_or_none(t_c, 3),
            "dewpoint_c": round_or_none(td_c, 3),
            "specific_humidity_gkg": round_or_none(q * 1000.0 if q is not None else None, 4),
            "potential_temperature_k": round_or_none(theta, 3),
            "equivalent_potential_temperature_k": round_or_none(thetae, 3),
            "u_ms": round_or_none(u, 3),
            "v_ms": round_or_none(v, 3),
            "wind_speed_ms": round_or_none(ws, 3),
            "wind_direction_deg": round_or_none(wd, 2),
        })

    levels.sort(key=lambda x: x["pressure_hpa"], reverse=True)

    # Synoptic fields requested for the project: Z500 and 1000-500 hPa thickness.
    # FI is geopotential; convert to geopotential height by dividing by g0.
    synoptic = {}
    for pressure in (1000, 500):
        url = dwd_pressure_level_url(run, lead_hours, "fi", pressure)
        try:
            fi, meta, nbytes = fetch_one_dwd_value(
                url, grid_index, grid_signature, run, lead_hours, "fi", pressure)
            download_bytes += nbytes
            if meta["units"] != "m**2 s**-2":
                raise RuntimeError(f"Unexpected FI units: {meta['units']}")
            z = fi / G0 if fi is not None else None
            synoptic[f"z{pressure}_m"] = round_or_none(z, 1)
        except HTTPError as exc:
            if exc.code == 404:
                synoptic[f"z{pressure}_m"] = None
            else:
                raise

    z500 = synoptic.get("z500_m")
    z1000 = synoptic.get("z1000_m")
    thickness = z500 - z1000 if z500 is not None and z1000 is not None else None

    elapsed = time.perf_counter() - t_start
    return {
        "source": "dwd-open-data-native",
        "model": "icon_d2",
        "run_time": utc_iso(run),
        "valid_time": utc_iso(valid_time),
        "lead_hours": lead_hours,
        "requested_latitude": latitude,
        "requested_longitude": longitude,
        "grid_latitude": round(grid_lat, 5),
        "grid_longitude": round(grid_lon, 5),
        "grid_index": grid_index,
        "grid_signature": grid_signature,
        "grid_type": "unstructured_grid",
        "native_levels_count": len(levels),
        "native_levels_selected": selected,
        "top_pressure_requested_hpa": top_hpa,
        "compressed_download_mb": round(download_bytes / 1024 / 1024, 2),
        "fetch_seconds": round(elapsed, 2),
        "z500_m": round_or_none(z500, 1),
        "thickness_1000_500_m": round_or_none(thickness, 1),
        "levels": levels,
    }



def add_native_heights(profile: dict[str, Any], workers: int = 4) -> None:
    """Attach full-level midpoint heights from adjacent DWD HHL interfaces."""
    run = parse_utc(profile['run_time'])
    needed = {i for row in profile['levels'] for i in (row['model_level'], row['model_level'] + 1)}
    urls = {k: dwd_model_level_url(run, 0, "hhl", k) for k in sorted(needed)}

    def get_height(level):
        value, meta, _ = fetch_one_dwd_value(
            urls[level], profile['grid_index'], tuple(profile['grid_signature']),
            run, 0, "hhl", level)
        if value is None or meta["units"] != "m":
            raise RuntimeError(f'Invalid native HHL interface {level}: {meta}')
        return level, value

    with ThreadPoolExecutor(max_workers=workers) as executor:
        heights = dict(executor.map(get_height, sorted(needed)))
    for row in profile['levels']:
        k = row['model_level']
        if heights[k] <= heights[k + 1]:
            raise RuntimeError('HHL interfaces are not ordered vertically')
        row['height_m'] = round((heights[k] + heights[k + 1]) / 2, 2)
    profile['height_method'] = 'Midpoint of adjacent native HHL interfaces, metres above mean sea level'
    profile['grid_surface_height_m'] = round(heights[66], 2)
    profile['height_source_urls'] = list(urls.values())
