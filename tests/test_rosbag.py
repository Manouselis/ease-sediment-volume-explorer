"""The recorded-image workflow stays separate from a bed elevation survey."""
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from ease_volume import server
from ease_volume.core import AnalysisError
from ease_volume.rosbag import inspect_recording
from scripts.make_rosbag_fixture import write_rosbag_fixture


def test_split_review_keeps_the_receipt_and_sensor_clocks_separate(tmp_path):
    files = write_rosbag_fixture(tmp_path)
    report = inspect_recording(files[::-1])
    assert [row["file"] for row in report["parts"]] == ["synthetic_0.db3", "synthetic_1.db3"]
    assert report["metadata_checked"]
    assert report["message_count"] == 4
    assert report["split_gaps_s"] == pytest.approx([1.98])
    assert report["decoded_counts"]["/sonar_raw"] == 2
    assert report["image_header_to_receipt_ms"]["median"] == pytest.approx(20)
    assert report["gps_sample_to_receipt_s"]["median"] == pytest.approx(.04)
    assert report["frame_layouts"] == {"24x32 echo_uint8_layout": 2}
    assert [row["elapsed_s"] for row in report["frames"]] == pytest.approx([0, 2])
    track = report["boat_track"]
    assert track["crs"] == "EPSG:28992"
    assert track["count"] == 2
    assert track["y"][1] - track["y"][0] == pytest.approx(11.13, abs=.05)
    assert track["ellipsoid_height_m"]["median"] == 45
    assert report["vertical_datum"] is None and report["bed_points"] is None
    assert report["volume_available"] is False
    json.dumps(report, allow_nan=False)


def test_missing_reordered_and_overlapping_parts_are_rejected(tmp_path):
    first, second, manifest = write_rosbag_fixture(tmp_path)
    with pytest.raises(AnalysisError, match="rosbag_metadata"):
        inspect_recording([first, manifest])
    report = inspect_recording([second, first])
    assert not report["metadata_checked"]
    with closing(sqlite3.connect(second)) as db:
        db.execute("UPDATE messages SET timestamp = timestamp - 2000000000")
        db.commit()
    with pytest.raises(AnalysisError, match="rosbag_sequence"):
        inspect_recording([first, second])


def test_inspection_endpoint_and_undecodable_message(tmp_path):
    files = write_rosbag_fixture(tmp_path)
    with closing(sqlite3.connect(files[0])) as db:
        db.execute("UPDATE messages SET data = X'00010000' WHERE topic_id = 1")
        db.commit()
    with TestClient(server.app) as client:
        response = client.post("/api/rosbag/inspect", files=[
            ("recording", (file.name, file.read_bytes())) for file in files
        ])
        bad = client.post("/api/rosbag/inspect", files={"recording": ("../../survey_0.db3", b"no")})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["decoded_counts"]["/sonar_raw"] == 1
    assert report["exclusions"] == [{"topic": "/sonar_raw", "reason": "message_layout", "count": 1}]
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "rosbag_files"
