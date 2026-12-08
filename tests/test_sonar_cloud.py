"""Numerical and route checks for acoustic return clouds."""
import base64
import io
import json
import zipfile

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy.spatial.transform import Rotation

from ease_volume import server
from ease_volume.core import AnalysisError
from ease_volume.sonar_cloud import Odometry, VERTEX_TYPE, build_cloud, cloud_request, pose_at
from scripts.make_rosbag_fixture import cloud_calibration, write_rosbag_fixture


def cloud(parts, **settings):
    return build_cloud(parts, cloud_request(json.dumps(settings)))


def unpack(result):
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(result["bundle"]))) as bundle:
        ply = bundle.read("returns.ply")
        provenance = json.loads(bundle.read("provenance.json"))
    header, data = ply.split(b"end_header\n", 1)
    return header, np.frombuffer(data, dtype=VERTEX_TYPE), provenance


def test_index_preview_uses_recorded_pixels_and_blocks_unverified_exports(tmp_path):
    parts = write_rosbag_fixture(tmp_path)
    result = cloud(parts, start_s=0)
    assert result["report"]["frame"] == "sonar_sample_indices"
    assert result["preview"]["x"][0] == 0
    assert result["preview"]["y"][0] == 8
    assert result["preview"]["intensity"][0] == 8
    assert result["report"]["point_count"] == 744
    assert result["bundle"] is None
    with pytest.raises(AnalysisError, match="cloud_calibration"):
        cloud(parts, start_s=0, mode="sonar")
    other = cloud_calibration() | {"recording": "unrelated"}
    with pytest.raises(AnalysisError, match="cloud_calibration"):
        cloud(parts, start_s=0, mode="sonar", calibration=other)
    wrong = cloud_calibration() | {"row_ranges_m": [.1, .2]}
    with pytest.raises(AnalysisError, match="cloud_dimensions"):
        cloud(parts, start_s=0, mode="sonar", calibration=wrong)


def test_ply_keeps_nominal_fan_geometry_and_recorded_observations(tmp_path):
    parts = write_rosbag_fixture(tmp_path)
    header, vertices, provenance = unpack(cloud(parts, start_s=0, mode="sonar", calibration=cloud_calibration()))
    point = vertices[0]
    assert b"element vertex 744" in header
    assert point["x"] == pytest.approx(.1 * np.cos(np.deg2rad(14)))
    assert point["y"] == pytest.approx(-.1 * np.sin(np.deg2rad(14)))
    assert point["z"] == 0
    assert point["range_m"] == pytest.approx(.1)
    assert point["intensity"] == 8 and point["beam_index"] == 8
    assert point["sample_index"] == 0
    assert point["ping_sec"] == 1_800_000_000 and point["ping_nsec"] == 0
    assert provenance["frame"] == "sonar_fan"
    assert provenance["pings"][0]["part"] == "synthetic_0.db3"
    assert provenance["calibration"]["source"] == "Synthetic fixture with known geometry"


def test_merged_cloud_interpolates_pose_across_splits_without_double_offset(tmp_path):
    parts = write_rosbag_fixture(tmp_path, with_odometry=True)
    params = cloud_calibration()
    _, vertices, report = unpack(cloud(parts, start_s=0, duration_s=3, mode="survey", calibration=params))
    assert report["frame"] == "px4_survey_local_enu"
    assert report["accepted_pings"] == 2
    assert [row["part"] for row in report["pings"]] == ["synthetic_0.db3", "synthetic_1.db3"]
    expected_east = 2 - .1 * np.sin(np.deg2rad(14))
    expected_up = -.2 - .1 * np.cos(np.deg2rad(14))
    np.testing.assert_allclose([vertices["x"][0], vertices["y"][0], vertices["z"][0]],
                               [expected_east, 0, expected_up], atol=1e-6)
    assert vertices["y"][744] == pytest.approx(3)
    params["pose"]["odometry_origin"] = "pixhawk"
    _, vertices, _ = unpack(cloud(parts, start_s=0, duration_s=3, mode="survey", calibration=params))
    assert vertices["y"][0] == pytest.approx(1)


def test_merge_refuses_bad_matrix_or_unreliable_time_brackets(tmp_path):
    parts = write_rosbag_fixture(tmp_path, with_odometry=True)
    params = cloud_calibration()
    params["pose"]["max_pose_gap_s"] = .01
    result = cloud(parts, start_s=0, duration_s=3, mode="survey", calibration=params)
    assert result["bundle"] is None
    assert result["report"]["rejected_pings"]["missing_or_unreliable_pose"] == 2
    params["pose"]["sonar_to_body_frd"][0][2] = 1
    with pytest.raises(AnalysisError, match="cloud_pose_calibration"):
        cloud(parts, start_s=0, duration_s=3, mode="survey", calibration=params)


def test_pose_interpolation_rotates_body_forward_and_respects_resets():
    times = [1_000, 2_000]
    zero = np.zeros(3)
    first = Odometry(times[0], zero, Rotation.identity(), 3)
    second = Odometry(times[1], np.array([4, 0, 0]), Rotation.from_euler("z", 90, degrees=True), 3)
    pose = pose_at(times, [first, second], 1_500, 1_000)
    np.testing.assert_allclose(pose.body_to_ned.apply([1, 0, 0]), [2**-.5, 2**-.5, 0], atol=1e-7)
    np.testing.assert_allclose(pose.position_ned_m, [2, 0, 0])
    reset = Odometry(times[1], second.position_ned_m, second.body_to_ned, 4)
    assert pose_at(times, [first, reset], 1_500, 1_000) is None
    assert pose_at(times, [first, second], 2_001, 1_000) is None


def test_local_upload_route(tmp_path):
    parts = write_rosbag_fixture(tmp_path)
    with TestClient(server.app) as client:
        response = client.post("/api/rosbag/cloud", data={"config": '{"start_s":0}'}, files=[
            ("recording", (file.name, file.read_bytes())) for file in parts
        ])
    assert response.status_code == 200, response.text
    assert response.json()["report"]["point_count"] == 744
