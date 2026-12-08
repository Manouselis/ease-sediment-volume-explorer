"""Generate a small synthetic split ROS 2 recording for regression tests."""
import json
import sqlite3
from contextlib import closing
from dataclasses import fields
from pathlib import Path

import numpy as np
from rosbags.typesys import Stores, get_types_from_msg, get_typestore

SONAR_TYPE = "sensor_msgs/msg/Image"
GPS_TYPE = "px4_msgs/msg/SensorGps"
ODOM_TYPE = "px4_msgs/msg/VehicleOdometry"
EPOCH_NS = 1_800_000_000_000_000_000


def write_rosbag_fixture(output: Path, *, with_odometry: bool = False, image_shape: tuple[int, int] = (32, 24),
                         pose_bracket_ms: int = 50, bed_echoes: bool = False) -> list[Path]:
    output.mkdir(parents=True, exist_ok=True)
    store = get_typestore(Stores.ROS2_HUMBLE)
    definition = Path(__file__).resolve().parents[1] / "ease_volume/px4/SensorGps.msg"
    store.register(get_types_from_msg(definition.read_text(), GPS_TYPE))
    if with_odometry:
        store.register(get_types_from_msg(definition.with_name("VehicleOdometry.msg").read_text(), ODOM_TYPE))
    image_cls = store.types[SONAR_TYPE]
    gps_cls = store.types[GPS_TYPE]
    header_cls = store.types["std_msgs/msg/Header"]
    time_cls = store.types["builtin_interfaces/msg/Time"]
    parts = []
    pings_per_part = 5 if bed_echoes else 1
    for split in range(2):
        part = output / f"synthetic_{split}.db3"
        part.unlink(missing_ok=True)
        with closing(sqlite3.connect(part)) as db:
            db.executescript("""
                CREATE TABLE schema(schema_version INTEGER, ros_distro TEXT);
                INSERT INTO schema VALUES (3, 'humble');
                CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT, type TEXT, serialization_format TEXT);
                CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER, timestamp INTEGER, data BLOB);
                CREATE INDEX timestamp_idx ON messages(timestamp);
            """)
            db.executemany("INSERT INTO topics VALUES (?, ?, ?, 'cdr')", [
                (1, "/sonar_raw", SONAR_TYPE), (2, "/fmu/out/vehicle_gps_position", GPS_TYPE),
            ])
            rows, columns = image_shape
            pixels = np.arange(rows * columns, dtype=np.uint8)
            if bed_echoes:
                assert (rows, columns) == (404, 256)
                angles = ((np.arange(columns) + .5) / columns - .5) * np.deg2rad(120)
                echo_rows = np.rint(.42 / np.cos(angles) * rows / 6).astype(int)
                pixels = np.zeros(rows * columns, dtype=np.uint8)
                pixels[echo_rows * columns + np.arange(columns)] = 80
            if with_odometry:
                db.execute("INSERT INTO topics VALUES (3, '/fmu/out/vehicle_odometry', ?, 'cdr')", (ODOM_TYPE,))
                odometry = store.types[ODOM_TYPE]
            for ping in range(pings_per_part):
                index = split * pings_per_part + ping
                stamp = EPOCH_NS + index * (200_000_000 if bed_echoes else 2 * 10**9)
                gps = dict.fromkeys((field.name for field in fields(gps_cls)), 0)
                gps.update(latitude_deg=52.0 + index * (.0000015 if bed_echoes else .0001), longitude_deg=5.0,
                           altitude_ellipsoid_m=45.0, altitude_msl_m=8.0, fix_type=6,
                           timestamp_sample=stamp // 1000, time_utc_usec=stamp // 1000)
                image = image_cls(header_cls(time_cls(*divmod(stamp, 10**9)), "sonar_link"), rows, columns, "", 0, 0, pixels)
                db.executemany("INSERT INTO messages(topic_id, timestamp, data) VALUES (?, ?, ?)", [
                    (1, stamp + 20_000_000, bytes(store.serialize_cdr(image, SONAR_TYPE))),
                    (2, stamp + 40_000_000, bytes(store.serialize_cdr(gps_cls(**gps), GPS_TYPE))),
                ])
                if with_odometry:
                    for side in (-1, 1):
                        sample = stamp // 1000 + side * pose_bracket_ms * 1000
                        zeros = np.zeros(3, dtype=np.float32)
                        msg = odometry(sample, sample, 1, np.array([3 * split + side * .1, 2, 0], np.float32),
                                       np.array([1, 0, 0, 0], np.float32), 1,
                                       zeros, zeros, zeros, zeros, zeros, 0, 100)
                        db.execute("INSERT INTO messages(topic_id, timestamp, data) VALUES (3, ?, ?)",
                                   (sample * 1000 + 1_000_000, bytes(store.serialize_cdr(msg, ODOM_TYPE))))
            db.commit()
        parts.append(part)
    manifest = output / "metadata.yaml"
    manifest.write_text(json.dumps({"rosbag2_bagfile_information": {
        "storage_identifier": "sqlite3", "relative_file_paths": [p.name for p in parts],
        "message_count": pings_per_part * (8 if with_odometry else 4),
    }}))
    return [*parts, manifest]


def cloud_calibration() -> dict:
    return {
        "recording": "synthetic", "verified": True, "source": "Synthetic fixture with known geometry",
        "operating_mode": "synthetic", "configured_range_m": 2,
        "row_ranges_m": [.1 + i * .05 for i in range(32)],
        "beam_angles_deg": list(range(-46, 47, 4)),
        "pose": {
            "source": "Synthetic matching clocks and measured offsets",
            "sonar_offset_frd_m": [1, 0, .2], "gps_offset_frd_m": [1, 0, 0],
            "sonar_to_body_frd": [[0, 0, -1], [0, 1, 0], [1, 0, 0]],
            "odometry_origin": "gps_antenna", "sonar_header_to_pose_s": 0, "max_pose_gap_s": .2,
        },
    }
