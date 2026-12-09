"""Whole-recording sonar processing with bounded working chunks."""
from __future__ import annotations

import gzip
import json
import shutil
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
import shapely
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .core import MAX_POINTS, AnalysisError
from .sonar_bed import swath_strips
from .swath import SwathTiles
from .sonar_cloud import PREVIEW_POINTS, SECOND, VERTEX_TYPE, _build_cloud, index_parts, ply_header

MAX_VERTICES = 15_000_000
CHUNK_S = 20
BED_HEADER = "x,y,z,sonar_ping,sonar_beam,sonar_elapsed_s,sample_index,range_m"


class BedRunSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    excluded_pings: list[int] = Field(default_factory=list, max_length=50_000)
    excluded_picks: list[tuple[int, int]] = Field(default_factory=list, max_length=50_000)
    spacing_m: float = Field(default=.05, ge=.01, le=5)
    max_edge_m: float = Field(default=3, gt=0, le=10_000)
    nap_offset_m: float | None = None


class AcousticWriter:
    def __init__(self, path):
        self.path = path
        self.stream = gzip.open(path, "wb", compresslevel=1)
        self.count = 0
        self.stride = 1
        self.sample = np.empty(0, dtype=VERTEX_TYPE)

    def push(self, block):
        end = self.count + len(block)
        if end > MAX_VERTICES:
            raise AnalysisError("cloud_whole_size")
        while (end + self.stride - 1) // self.stride > PREVIEW_POINTS:
            self.stride *= 2
            self.sample = self.sample[::2]
        self.sample = np.concatenate((self.sample, block[-self.count % self.stride::self.stride]))
        self.stream.write(block.tobytes())
        self.count = end

    def finish(self, path, report):
        self.stream.close()
        if not self.count:
            return
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            with gzip.open(self.path, "rb") as source, archive.open("returns.ply", "w", force_zip64=True) as ply:
                ply.write(ply_header(self.count, report))
                shutil.copyfileobj(source, ply, length=1024**2)
            archive.writestr("provenance.json", json.dumps(report, allow_nan=False))
        self.path.unlink()


def write_page(folder, index, review):
    with gzip.open(folder / f"page-{index}.json.gz", "wt", compresslevel=2) as stream:
        json.dump(review, stream, separators=(",", ":"), allow_nan=False)


def read_page(folder, index):
    with gzip.open(folder / f"page-{index}.json.gz", "rt") as stream:
        return json.load(stream)


def process_run(files, settings, folder):
    parts = index_parts(files)
    first, last = parts[0].first_ns, parts[-1].last_ns
    acoustic = None if settings.bed_picker else AcousticWriter(folder / "points.gz")
    report = origin = None
    considered = accepted = candidates = unpicked = 0
    rejects = Counter()
    pages, pings = [], []
    try:
        # Exact integer limits avoid gaps or double-counting between chunks.
        for start in range(first, last + 1, CHUNK_S * SECOND):
            end = min(last, start + CHUNK_S * SECOND - 1)
            result = _build_cloud(parts, settings, section=(start, end), fixed_origin=origin,
                                  emit=acoustic.push if acoustic else None)
            report = result["report"]
            if origin is None:
                origin = report.get("gnss_origin")
            pings.extend(report["pings"])
            if "bed_review" in result:
                review = result["bed_review"]
                frames = review["frames"]
                for frame in frames:
                    frame["index"] += considered
                if frames:
                    write_page(folder, len(pages), review)
                    pages.append({"start_s": frames[0]["elapsed_s"], "end_s": frames[-1]["elapsed_s"],
                                  "frames": len(frames)})
                candidates += review["candidates"]
                unpicked += review["rejected_echoes"]
            considered += report["considered_pings"]
            accepted += report["accepted_pings"]
            rejects.update(report["rejected_pings"])
        report.update(requested=report["requested"] | {"start_s": 0, "duration_s": (last-first)/SECOND},
                      gnss_origin=origin, considered_pings=considered, accepted_pings=accepted,
                      rejected_pings=dict(rejects), pings=pings,
                      px4_reset_counter=None, full_recording=True)
        if acoustic:
            report.update(point_count=acoustic.count, preview_point_count=len(acoustic.sample))
            acoustic.finish(folder / "whole-recording-ply.zip", report)
            preview = {key: acoustic.sample[key].tolist() for key in ("x", "y", "z", "intensity")}
            # Full ping provenance lives in the archive. Keep the plot route bounded.
            keep = max(1, len(pings) // 1500)
            report["pings"] = pings[::keep]
            return {"report": report, "preview": preview, "whole_ply": bool(acoustic.count)}
        index = {"pages": pages, "candidates": candidates, "rejected_echoes": unpicked}
        (folder / "report.json").write_text(json.dumps(report | {"bed_index":index}, allow_nan=False))
        first_page = read_page(folder, 0) if pages else {"frames": [], "candidates":0, "rejected_echoes":0}
        return {"report": report | {"pings": []}, "bed_review": first_page, "bed_index": index}
    finally:
        if acoustic:
            acoustic.stream.close()


def prepare_run(folder: Path, raw: str):
    try:
        options = BedRunSelection.model_validate_json(raw)
        report = json.loads((folder / "report.json").read_text())
    except (OSError, ValueError, ValidationError) as exc:
        raise AnalysisError("bed_review_required") from exc
    if not report["gnss_origin"]:
        raise AnalysisError("cloud_whole_navigation")
    excluded_frames = set(options.excluded_pings)
    excluded_points = set(options.excluded_picks)
    # Combine only observed neighbouring beams and pings. Thinning affects the
    # interpolation input, while the independent swath retains the observed gaps.
    buckets = {}
    spacing = options.spacing_m
    swath = SwathTiles()
    previous = None
    previous_reset = None
    reset_gaps = kept = 0
    offset = options.nap_offset_m or 0
    for page in range(len(report["bed_index"]["pages"])):
        rows, indices = [], []
        if previous is not None:
            rows.extend(previous[0])
            indices.extend(previous[1])
        new = []
        for frame in read_page(folder, page)["frames"]:
            reset = frame["reset_counter"]
            if previous_reset is not None and reset != previous_reset:
                reset_gaps += 1
            previous_reset = reset
            ping = frame["index"]
            points, topology = [], []
            if ping not in excluded_frames:
                for pick, (x, y) in zip(frame["picks"], frame["rd_xy"]):
                    beam, sample, distance, _, _, z = pick
                    beam = int(beam)
                    if (ping, beam) in excluded_points:
                        continue
                    points.append((x, y, z + offset))
                    topology.append((ping + reset_gaps, beam, frame["elapsed_s"]))
                    new.append((x, y, z + offset, ping + reset_gaps, beam, frame["elapsed_s"], int(sample), distance))
            previous = (points, topology)
            rows.extend(points)
            indices.extend(topology)
        kept += len(new)
        if rows:
            xyz = np.asarray(rows)
            swath.add(swath_strips(xyz, np.asarray(indices), xyz, options.max_edge_m))
        for point in new:
            cell = tuple(np.floor(np.asarray(point[:2]) / spacing).astype(np.int64))
            buckets.setdefault(cell, point)
        while len(buckets) > MAX_POINTS:
            spacing *= 2
            rebinned = {}
            for point in buckets.values():
                cell = tuple(np.floor(np.asarray(point[:2]) / spacing).astype(np.int64))
                rebinned.setdefault(cell, point)
            buckets = rebinned
    if not buckets:
        raise AnalysisError("too_few_points")
    tiles = swath.finish()
    area = float(shapely.area(tiles).sum())
    coverage = None
    if tiles:
        features = (f'{{"type":"Feature","properties":{{}},"geometry":{shapely.to_geojson(tile)}}}' for tile in tiles)
        coverage = ('{"type":"FeatureCollection","ease_swath":"tiles",'
                    '"crs":{"type":"name","properties":{"name":"EPSG:28992"}},"features":[' +
                    ",".join(features) + "]}")
    xyz_csv = BED_HEADER + "\n" + "\n".join(",".join(map(str, point)) for point in buckets.values()) + "\n"
    return {"csv": xyz_csv, "coverage": coverage, "point_count": len(buckets), "kept": kept,
            "spacing_m": spacing, "swath_area_m2": area}
