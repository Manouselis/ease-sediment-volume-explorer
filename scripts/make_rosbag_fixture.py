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
EPOCH_NS = 1_800_000_000_000_000_000


def write_rosbag_fixture(output: Path) -> list[Path]:
    output.mkdir(parents=True, exist_ok=True)
    store = get_typestore(Stores.ROS2_HUMBLE)
    definition = Path(__file__).resolve().parents[1] / "ease_volume/px4/SensorGps.msg"
    store.register(get_types_from_msg(definition.read_text(), GPS_TYPE))
    image_cls = store.types[SONAR_TYPE]
    gps_cls = store.types[GPS_TYPE]
    header_cls = store.types["std_msgs/msg/Header"]
    time_cls = store.types["builtin_interfaces/msg/Time"]
    parts = []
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
            stamp = EPOCH_NS + split * 2 * 10**9
            gps = dict.fromkeys((field.name for field in fields(gps_cls)), 0)
            gps.update(latitude_deg=52.0 + split * .0001, longitude_deg=5.0, altitude_ellipsoid_m=45.0,
                       altitude_msl_m=8.0, fix_type=6, timestamp_sample=stamp // 1000)
            image = image_cls(header_cls(time_cls(stamp // 10**9, 0), "sonar_link"), 32, 24, "", 0, 0,
                              np.arange(32 * 24, dtype=np.uint8))
            db.executemany("INSERT INTO messages(topic_id, timestamp, data) VALUES (?, ?, ?)", [
                (1, stamp + 20_000_000, bytes(store.serialize_cdr(image, SONAR_TYPE))),
                (2, stamp + 40_000_000, bytes(store.serialize_cdr(gps_cls(**gps), GPS_TYPE))),
            ])
            db.commit()
        parts.append(part)
    manifest = output / "metadata.yaml"
    manifest.write_text(json.dumps({"rosbag2_bagfile_information": {
        "storage_identifier": "sqlite3", "relative_file_paths": [p.name for p in parts],
        "message_count": 4,
    }}))
    return [*parts, manifest]
