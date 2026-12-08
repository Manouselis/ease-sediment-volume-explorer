import base64
import csv
import io
import json
from zipfile import ZipFile

import numpy as np
import pytest

from ease_volume.core import AnalysisConfig, AnalysisError, analyze, load_points
from ease_volume.sonar_bed import BedPicker, LOCAL_HEIGHT, continuous_echoes, pick_echoes
from ease_volume.sonar_cloud import VERTEX_TYPE, build_cloud, cloud_request
from scripts.make_rosbag_fixture import cloud_calibration, write_rosbag_fixture


def test_picker_rejects_an_ambiguous_peak_and_unconnected_samples():
    image = np.zeros((20, 6), dtype=np.uint8)
    image[7] = 50
    image[13, 3] = 49
    ranges = np.arange(20) * .02
    settings = BedPicker(near_m=.04, far_m=.38)
    rows = pick_echoes(image, ranges, settings)
    np.testing.assert_array_equal(rows, [7, 7, 7, -1, 7, 7])
    trials = np.stack((rows, rows, rows))
    keep = continuous_echoes(trials, ranges, [0, 1, 3], [0, .2, .4], .08)
    assert keep[:2].sum() == 10 and not keep[2].any()


def test_acoustic_xyz_matches_ply_and_has_an_explicit_tag(tmp_path):
    parts = write_rosbag_fixture(tmp_path)
    request = cloud_request(json.dumps(dict(mode="sonar", start_s=0, calibration=cloud_calibration())))
    cloud = build_cloud(parts, request)
    with ZipFile(io.BytesIO(base64.b64decode(cloud["bundle"]))) as export:
        csv_file = tmp_path / "returns.csv"
        csv_file.write_bytes(export.read("acoustic_returns_xyz.csv"))
        vertices = np.frombuffer(export.read("returns.ply").split(b"end_header\n", 1)[1], dtype=VERTEX_TYPE)
        xyz = np.loadtxt(csv_file, delimiter=",", skiprows=1, usecols=(0, 1, 2), dtype=np.float32)
    np.testing.assert_array_equal(xyz, np.column_stack([vertices[k] for k in "xyz"]))
    with pytest.raises(AnalysisError, match="acoustic_returns_only"):
        load_points(csv_file, "EPSG:28992")


def test_synthetic_bag_finds_the_known_bed_and_keeps_projection_separate(tmp_path):
    parts = write_rosbag_fixture(tmp_path, with_odometry=True, image_shape=(404, 256),
                                 pose_bracket_ms=12, bed_echoes=True)
    request = {"mode":"survey", "start_s":0, "duration_s":15, "allow_experimental":True,
               "calibration_preset":"ease_echo_6m"}
    with pytest.raises(AnalysisError, match="cloud_window"):
        build_cloud(parts, cloud_request(json.dumps(request)))
    result = build_cloud(parts, cloud_request(json.dumps(request | {"bed_picker":{}})))
    assert result["report"]["accepted_pings"] == 10
    assert result["report"]["validated_bathymetry"] is False
    review = result["bed_review"]
    assert review["candidates"] > 1500
    assert review["rejected_echoes"] > 0
    for frame in review["frames"]:
        np.testing.assert_allclose(np.array(frame["picks"])[:, 5], -.72, atol=.008)
        assert np.all(np.asarray(frame["rd_xy"])[:, 0] > 100_000)


def ros_review():
    return dict(recording="synthetic", reviewed=True, origin={"method": "test"}, calibration={},
                picker={}, nap_offset_m=None, nap_control="")


def test_reviewed_xyz_flat_and_l8_use_only_recorded_swaths(tmp_path):
    xyz = tmp_path / "reviewed.csv"
    with xyz.open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow("x,y,z,sonar_ping,sonar_beam,sonar_elapsed_s".split(","))
        for ping in (0, 1, 3, 4):
            for beam in (0, 1, 2):
                writer.writerow((200_000 + beam - 1, 450_000 + ping, 1, ping, beam, ping * .2))
    review = ros_review()
    common = dict(reference_note="Synthetic unit geometry", reference_elevation=0, cell_size=.5, max_edge=3)
    flat = AnalysisConfig.parse(common | dict(vertical_datum=LOCAL_HEIGHT, ros_bed=review))
    result = analyze(xyz, None, None, flat, tmp_path / "flat")
    assert result["summary"]["valid_area_m2"] == pytest.approx(4)
    assert result["summary"]["positive_volume_m3"] == pytest.approx(4)
    assert result["summary"]["source_kind"] == "reviewed_ros_bed"
    assert any(w["code"] == "ros_bed_scenario" for w in result["warnings"])
    profile = dict(reference_mode="profile", design_profile=dict(
        code="L8", coverage="area", water_level_m_nap=1.2, survey_nap_confirmed=True,
        endpoints=(200_000, 450_000, 200_000, 450_004)))
    with pytest.raises(AnalysisError, match="bed_reference_datum"):
        AnalysisConfig.parse(common | profile | dict(vertical_datum=LOCAL_HEIGHT, ros_bed=review))
    profile_config = AnalysisConfig.parse(common | profile | dict(ros_bed=review | dict(
        nap_offset_m=0, nap_control="Synthetic bed in NAP")))
    result = analyze(xyz, None, None, profile_config, tmp_path / "profile")
    assert result["summary"]["valid_area_m2"] == pytest.approx(4)
    assert result["summary"]["positive_volume_m3"] == pytest.approx(4)
    assert result["profile"]["metadata"]["provisional"] is True
    with pytest.raises(AnalysisError, match="bed_review_required"):
        analyze(xyz, None, None, AnalysisConfig.parse(common), tmp_path / "unreviewed")
