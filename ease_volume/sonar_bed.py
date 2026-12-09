"""Conservative echo picking, review coordinates and recorded swath support."""
from __future__ import annotations

import numpy as np
import shapely
from pyproj import Transformer
from pydantic import BaseModel, ConfigDict, Field

MAX_PING_GAP_S = 0.6
LOCAL_HEIGHT = "ROS bag local up"


class BedPicker(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    near_m: float = Field(default=0.08, ge=0, le=200)
    far_m: float = Field(default=0.60, gt=0, le=200)
    min_intensity: int = Field(default=8, ge=1, le=255)
    continuity_m: float = Field(default=0.08, gt=0, le=2)


def pick_echoes(image, ranges, settings):
    """Find a distinct brightness peak in the gate for each beam."""
    gate = np.flatnonzero((ranges >= settings.near_m) & (ranges <= settings.far_m))
    if len(gate) < 3:
        return np.full(image.shape[1], -1, dtype=int)
    values = image[gate].astype(float)
    cols = np.arange(image.shape[1])
    peaks = values.argmax(axis=0)
    strength = values[peaks, cols]
    separate = abs(gate[:, None] - gate[peaks]) > 2
    alternative = np.max(np.where(separate, values, 0), axis=0)
    accepted = ((strength >= settings.min_intensity) & (strength - np.median(values, axis=0) >= 3)
                & (alternative < 0.9 * strength) & (peaks > 0) & (peaks < len(gate) - 1))
    return np.where(accepted, gate[peaks], -1)


def continuous_echoes(rows, ranges, ping_numbers, ping_seconds, tolerance, resets=None):
    """Retain peaks with support from an adjacent beam and an adjacent ping."""
    distance = np.where(rows >= 0, ranges[np.maximum(rows, 0)], np.nan)
    across = np.zeros(rows.shape, dtype=bool)
    near = abs(np.diff(distance, axis=1)) <= tolerance
    across[:, :-1] |= near
    across[:, 1:] |= near
    along = np.zeros(rows.shape, dtype=bool)
    gaps = (np.diff(ping_numbers) != 1) | (np.diff(ping_seconds) > MAX_PING_GAP_S)
    if resets is not None:
        gaps |= np.diff(resets) != 0
    near = (abs(np.diff(distance, axis=0)) <= tolerance) & ~gaps[:, None]
    along[:-1] |= near
    along[1:] |= near
    return (rows >= 0) & across & along


def ned_basis(longitude, latitude):
    lon, lat = np.deg2rad([longitude, latitude])
    east = [-np.sin(lon), np.cos(lon), 0]
    north = [-np.sin(lat) * np.cos(lon), -np.sin(lat) * np.sin(lon), np.cos(lat)]
    down = [-np.cos(lat) * np.cos(lon), -np.cos(lat) * np.sin(lon), -np.sin(lat)]
    return np.array([north, east, down])


def project_rd_new(enu, origin):
    """Project horizontal coordinates. Keep local up separate from NAP."""
    lon, lat = origin["longitude_deg"], origin["latitude_deg"]
    base = Transformer.from_crs(4979, 4978, always_xy=True).transform(lon, lat, origin["ellipsoid_height_m"])
    ned = enu[:, [1, 0, 2]] * [1, 1, -1]
    ecef = ned @ ned_basis(lon, lat) + base
    easting, northing, _ = Transformer.from_crs(4978, 28992, always_xy=True).transform(*ecef.T)
    return np.column_stack((easting, northing))


def swath_strips(xyz, sonar_index, accepted, max_edge):
    """Use only the four observed corners of each consecutive ping/beam patch."""
    accepted_xy = {tuple(point) for point in accepted[:, :2]}
    points = {}
    for (ping, beam, elapsed), point in zip(sonar_index, xyz):
        if tuple(point[:2]) in accepted_xy:
            points[int(ping), int(beam)] = (point[:2], elapsed)
    patches, indices = [], []
    for ping, beam in sorted(points):
        corners = [(ping, beam), (ping, beam + 1), (ping + 1, beam + 1), (ping + 1, beam)]
        if not all(corner in points for corner in corners):
            continue
        a, b, c, d = [points[corner] for corner in corners]
        if not 0 < c[1] - a[1] <= MAX_PING_GAP_S:
            continue
        patches.append([a[0], b[0], c[0], d[0]])
        indices.append((ping, beam))
    if not patches:
        return np.empty(0, dtype=object)
    coords = np.asarray(patches)
    edges = np.linalg.norm(np.roll(coords, -1, axis=1) - coords, axis=2)
    within = (edges <= max_edge).all(axis=1)
    coords = coords[within]
    indices = np.asarray(indices)[within]
    polygons = shapely.polygons(coords)
    areas = shapely.area(polygons)
    valid = shapely.is_valid(polygons) & (areas > 1e-10)
    coords, indices, areas, polygons = coords[valid], indices[valid], areas[valid], polygons[valid]
    if not len(polygons):
        return polygons
    # Collapse adjacent quads into one strip when the outline is simple and
    # preserves the summed quad area. Folded swaths retain their original quads.
    breaks = np.flatnonzero(np.any(np.diff(indices, axis=0) != [0, 1], axis=1)) + 1
    strips = []
    for first, last in zip(np.r_[0, breaks], np.r_[breaks, len(polygons)]):
        section = coords[first:last]
        ring = np.vstack((section[:, 0], section[-1, 1], section[-1, 2], section[::-1, 3]))
        strip = shapely.Polygon(ring)
        if strip.is_valid and np.isclose(strip.area, areas[first:last].sum(), rtol=1e-8, atol=1e-10):
            strips.append(strip)
        else:
            strips.extend(polygons[first:last])
    return np.asarray(strips, dtype=object)


def recorded_swath(xyz, sonar_index, accepted, max_edge):
    return shapely.union_all(swath_strips(xyz, sonar_index, accepted, max_edge))
