import json
from zipfile import ZipFile

import numpy as np
import pytest
import shapely

from ease_volume import sonar_run
from ease_volume.core import AnalysisConfig, analyze
from ease_volume.sonar_bed import LOCAL_HEIGHT
from ease_volume.sonar_cloud import VERTEX_TYPE, cloud_request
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


def test_whole_run_volume_keeps_all_pages_and_does_not_span_excluded_pings(tmp_path, monkeypatch):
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
    assert shapely.from_geojson(reduced["coverage"]).geom_type == "MultiPolygon"
    survey = job / "survey.csv"
    survey.write_text(reduced["csv"])
    support = job / "support.geojson"
    support.write_text(reduced["coverage"])
    config = AnalysisConfig.parse(dict(reference_elevation=-1, vertical_datum=LOCAL_HEIGHT, cell_size=.1,
        ros_bed=dict(recording="synthetic", reviewed=True, origin={}, calibration={}, picker={}, whole_recording=True)))
    summary = analyze(survey, None, None, config, job / "results", sonar_support_path=support)["summary"]
    assert summary["reference_note"] == ""
    assert summary["valid_area_m2"] <= reduced["swath_area_m2"] + 1e-8
    assert summary["positive_volume_m3"] / summary["valid_area_m2"] == pytest.approx(.28, abs=.008)
