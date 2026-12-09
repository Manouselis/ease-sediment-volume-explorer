"""Spatially bounded polygon operations for recorded sonar swaths."""
from collections import defaultdict
from itertools import product

import numpy as np
import shapely

TILE_M = 4
MIN_AREA = 1e-12


def polygon_parts(geometries):
    """Return polygon parts and the index of each original geometry."""
    parts, owners = shapely.get_parts(geometries, return_index=True)
    # An intersection can produce a collection with both polygons and lines.
    parts, indices = shapely.get_parts(parts, return_index=True)
    keep = (shapely.get_type_id(parts) == shapely.GeometryType.POLYGON) & (shapely.area(parts) > MIN_AREA)
    return parts[keep], owners[indices[keep]]


class SwathTiles:
    def __init__(self):
        self.tiles = defaultdict(list)

    def add(self, polygons):
        if not len(polygons):
            return
        bounds = np.floor(shapely.bounds(polygons) / TILE_M).astype(np.int64)
        keys = set()
        for xmin, ymin, xmax, ymax in np.unique(bounds, axis=0):
            keys.update(product(range(xmin, xmax + 1), range(ymin, ymax + 1)))
        keys = sorted(keys)
        xy = TILE_M * np.asarray(keys)
        boxes = shapely.box(xy[:, 0], xy[:, 1], xy[:, 0] + TILE_M, xy[:, 1] + TILE_M)
        for key, polygon in zip(keys, clip_polygons(boxes, polygons)):
            if not polygon.is_empty:
                self.tiles[key].append(polygon)

    def finish(self):
        # Tiles share edges only. Union overlaps within each tile exactly once.
        return [shapely.union_all(self.tiles[key]) for key in sorted(self.tiles)]


def clip_polygons(targets, mask):
    """Intersect each target with the union of spatially indexed mask parts."""
    result = np.full(len(targets), shapely.Polygon(), dtype=object)
    target_indices, mask_indices = shapely.STRtree(mask).query(targets, predicate="intersects")
    if not len(target_indices):
        return result
    order = np.argsort(target_indices, kind="stable")
    target_indices, mask_indices = target_indices[order], mask_indices[order]
    clipped = shapely.intersection(targets[target_indices], mask[mask_indices])
    pieces, indices = polygon_parts(clipped)
    owners = target_indices[indices]
    counts = np.bincount(owners, minlength=len(targets))
    single = counts[owners] == 1
    result[owners[single]] = pieces[single]
    multiple = owners[~single]
    if len(multiple):
        groups = np.split(pieces[~single], np.flatnonzero(np.diff(multiple)) + 1)
        result[np.unique(multiple)] = [shapely.union_all(group) for group in groups]
    return result
