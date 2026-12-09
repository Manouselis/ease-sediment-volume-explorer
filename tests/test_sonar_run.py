import csv
import json
from zipfile import ZipFile

import numpy as np
import pytest
import shapely

from ease_volume import sonar_run
from ease_volume.core import AnalysisConfig, analyze
from ease_volume.sonar_bed import LOCAL_HEIGHT, recorded_swath
from ease_volume.sonar_cloud import VERTEX_TYPE, cloud_request
from ease_volume.swath import SwathTiles, clip_polygons
from scripts.make_rosbag_fixture import write_rosbag_fixture


def test_whole_recording_ply_matches_every_ping_and_keeps_one_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(sonar_run, "CHUNK_S", 1)
    monkeypatch.setattr(sonar_run, "PREVIEW_POINTS", 100)
    files = write_rosbag_fixture(tmp_path / "input", with_odometry=True, image_shape=(404, 256),
                                 pose_bracket_ms=12, bed_echoes=True)
    job = tmp_path / "cloud"
    job.mkdir()
    request = cloud_request('{"mode":"survey","whole_run":true,"calibration_preset":"ease_echo_6m","allow_experimental":true}')
    result = sonar_run.process_run(files, request, job)
    assert result["report"]["accepted_pings"] == 10
    assert result["report"]["requested"]["duration_s"] > 1
    assert len(result["preview"]["x"]) <= 100
    with ZipFile(job / "whole-recording-ply.zip") as archive:
        header, payload = archive.read("returns.ply").split(b"end_header\n")
        report = json.loads(archive.read("provenance.json"))
    points = np.frombuffer(payload, dtype=VERTEX_TYPE)
    assert len(points) == 2560 == report["point_count"]
    assert b"element vertex 2560" in header
    assert points["y"][-256:].mean() - points["y"][:256].mean() == pytest.approx(1.502, abs=.005)
    assert len({ping["sonar_header_ns"] for ping in report["pings"]}) == 10


@pytest.mark.parametrize("method", ["tin", "kriging"])
def test_whole_run_volume_keeps_all_pages_and_does_not_span_excluded_pings(tmp_path, monkeypatch, method):
    monkeypatch.setattr(sonar_run, "CHUNK_S", 1)
    files = write_rosbag_fixture(tmp_path / "input", with_odometry=True, image_shape=(404, 256),
                                 pose_bracket_ms=12, bed_echoes=True)
    job = tmp_path / "bed"
    job.mkdir()
    request = cloud_request('{"mode":"survey","whole_run":true,"calibration_preset":"ease_echo_6m","allow_experimental":true,"bed_picker":{}}')
    result = sonar_run.process_run(files, request, job)
    assert result["report"]["accepted_pings"] == 10
    assert len(result["bed_index"]["pages"]) == 2
    assert sonar_run.read_page(job, 0)["frames"][-1]["index"] + 1 == sonar_run.read_page(job, 1)["frames"][0]["index"]
    full = sonar_run.prepare_run(job, '{}')
    reduced = sonar_run.prepare_run(job, '{"excluded_pings":[4,5],"spacing_m":0.08}')
    assert full["kept"] == result["bed_index"]["candidates"]
    assert reduced["point_count"] < reduced["kept"] < full["kept"]
    assert 0 < reduced["swath_area_m2"] < full["swath_area_m2"]
    split_union = shapely.union_all(shapely.get_parts(shapely.from_geojson(reduced["coverage"])))
    assert split_union.geom_type == "MultiPolygon"
    all_frames = [frame for page in range(2) for frame in sonar_run.read_page(job, page)["frames"]]
    original_xyz = np.array([(x, y, pick[5]) for frame in all_frames
                            for pick, (x, y) in zip(frame["picks"], frame["rd_xy"])])
    original_index = np.array([(frame["index"], pick[0], frame["elapsed_s"]) for frame in all_frames
                              for pick in frame["picks"]])
    # Tiling and processing chunks preserve the same swath as one continuous read.
    original = recorded_swath(original_xyz, original_index, original_xyz, 3)
    assert full["swath_area_m2"] == pytest.approx(original.area, abs=1e-8)
    assert len(shapely.get_parts(split_union)) >= 2
    survey = job / "survey.csv"
    survey.write_text(reduced["csv"])
    support = job / "support.geojson"
    support.write_text(reduced["coverage"])
    config = AnalysisConfig.parse(dict(reference_elevation=-1, vertical_datum=LOCAL_HEIGHT, cell_size=.1,
        surface_method=method, kriging_fit="manual",
        ros_bed=dict(recording="synthetic", reviewed=True, origin={}, calibration={}, picker={}, whole_recording=True)))
    summary = analyze(survey, None, None, config, job / "results", sonar_support_path=support)["summary"]
    assert summary["reference_note"] == ""
    assert summary["valid_area_m2"] <= reduced["swath_area_m2"] + 1e-8
    assert summary["positive_volume_m3"] / summary["valid_area_m2"] == pytest.approx(.28, abs=.008)


def test_tiled_strips_retain_sub_centimetre_overlap_and_holes():
    tiles = SwathTiles()
    narrow_strip = shapely.box(3.9, .010, 4.1, .018)
    second_pass = shapely.box(4.0, .010, 4.3, .018)
    hole = shapely.box(4.3, .3, 4.5, .5)
    patch_with_hole = shapely.box(4.2, .2, 4.8, .8).difference(hole)
    for pass_polygons in ([narrow_strip, patch_with_hole], [second_pass, patch_with_hole]):
        tiles.add(np.asarray(pass_polygons, dtype=object))
    clipped = clip_polygons(np.array([shapely.box(3.95, 0, 4.5, 1)]), np.asarray(tiles.finish()))[0]
    assert clipped.area == pytest.approx(.35 * .008 + .3 * .6 - .2 * .2)
    assert not clipped.covers(shapely.Point(4.4, .4))
    assert not clipped.covers(shapely.Point(4.15, .12))
    assert clipped.covers(shapely.Point(4.0, .014))


def test_disconnected_fragments_compute_opposite_volume_signs_in_one_cell(tmp_path):
    east, north = 150_000, 450_000
    left = shapely.box(east + .1, north + .1, east + .2, north + .11)
    right = shapely.box(east + .8, north + .2, east + .9, north + .21)
    features = [{"type":"Feature", "properties":{}, "geometry":json.loads(shapely.to_geojson(fragment))}
                for fragment in (left, right)]
    support = tmp_path / "support.geojson"
    support.write_text(json.dumps({"type":"FeatureCollection", "ease_swath":"tiles", "features":features,
                                   "crs":{"type":"name", "properties":{"name":"EPSG:28992"}}}))
    survey = tmp_path / "soundings.csv"
    survey.write_text(sonar_run.BED_HEADER + "\n" + "\n".join(
        f"{east+x},{north+y},{x-.5},{i},0,0,0,0"
        for i, (x,y) in enumerate([(0,0),(0,1),(1,0),(1,1)])) + "\n")
    config = AnalysisConfig.parse(dict(reference_elevation=0, vertical_datum=LOCAL_HEIGHT, cell_size=1,
        ros_bed=dict(recording="synthetic", reviewed=True, origin={}, calibration={}, picker={}, whole_recording=True)))
    output = tmp_path / "results"
    result = analyze(survey, None, None, config, output, sonar_support_path=support)
    assert result["summary"]["valid_cells"] == 1
    assert result["summary"]["valid_area_m2"] == pytest.approx(left.area + right.area)
    assert result["summary"]["positive_volume_m3"] == pytest.approx(.35 * right.area)
    assert result["summary"]["negative_volume_m3"] == pytest.approx(.35 * left.area)
    with (output / "fragments.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2
    assert all(shapely.union_all([left, right]).covers(shapely.Point(float(row["sample_x"]), float(row["sample_y"])))
               for row in rows)
    mesh = result["bed_mesh"]
    triangles = shapely.polygons(np.column_stack([mesh["x"], mesh["y"]]).reshape(-1, 3, 2))
    assert mesh["clipped_swath"]
    assert abs(mesh["display_area_m2"] - result["summary"]["valid_area_m2"]) < 1e-9
    assert shapely.covers(shapely.union_all([left, right]), triangles).all()
