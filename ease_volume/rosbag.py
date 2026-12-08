"""Read-only inspection of ROS 2 SQLite recordings from the EASE sonar boat."""
from __future__ import annotations

import base64
import hashlib
import math
import re
import sqlite3
import struct
from collections import Counter
from contextlib import closing
from pathlib import Path

import numpy as np
from pyproj import Transformer
from rosbags.serde import SerdeError
from rosbags.typesys import Stores, get_types_from_msg, get_typestore
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .core import AnalysisError

MAX_PARTS = 32
MAX_BYTES = 1024**3
MAX_METADATA_BYTES = 1024**2
MAX_IMAGE_BYTES = 4 * 1024**2
PX4_REVISION = "86d8239e962f6939e05c3737784f60c02fa884db"
SONAR = "sensor_msgs/msg/Image"
GPS = "px4_msgs/msg/SensorGps"
ATTITUDE = "px4_msgs/msg/VehicleAttitude"
POSITION = "px4_msgs/msg/VehicleLocalPosition"
ODOMETRY = "px4_msgs/msg/VehicleOdometry"
SYNC = "px4_msgs/msg/TimesyncStatus"
LOG = "rcl_interfaces/msg/Log"
REVIEW_TOPICS = {
    "/sonar_raw": SONAR,
    "/fmu/out/vehicle_gps_position": GPS,
    "/fmu/out/vehicle_attitude": ATTITUDE,
    "/fmu/out/vehicle_local_position_v1": POSITION,
    "/fmu/out/vehicle_odometry": ODOMETRY,
    "/fmu/out/timesync_status": SYNC,
    "/rosout": LOG,
}
PART_NAME = re.compile(r"([A-Za-z0-9._-]{1,160})_(0|[1-9][0-9]?)\.db3", re.ASCII)


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest()


def recording_order(files: list[Path]) -> tuple[list[Path], dict | None]:
    by_name = {path.name: path for path in files}
    parts = {name: PART_NAME.fullmatch(name) for name in by_name if name != "metadata.yaml"}
    if (len(by_name) != len(files) or not parts or len(parts) > MAX_PARTS
            or not all(parts.values())):
        raise AnalysisError("rosbag_files")
    if sum(path.stat().st_size for path in files) > MAX_BYTES:
        raise AnalysisError("rosbag_limit")
    metadata = None
    if manifest := by_name.get("metadata.yaml"):
        if manifest.stat().st_size > MAX_METADATA_BYTES:
            raise AnalysisError("rosbag_metadata")
        try:
            metadata = YAML(typ="safe").load(manifest.read_text(encoding="utf-8"))["rosbag2_bagfile_information"]
            listed = metadata["relative_file_paths"]
            if (not isinstance(listed, list) or not all(isinstance(name, str) for name in listed)
                    or len(listed) != len(parts) or set(listed) != set(parts)
                    or type(metadata["message_count"]) is not int):
                raise ValueError("metadata")
            if metadata["storage_identifier"] != "sqlite3" or metadata.get("compression_mode"):
                raise AnalysisError("rosbag_storage")
        except (ValueError, KeyError, TypeError, YAMLError, RecursionError) as exc:
            raise AnalysisError("rosbag_metadata") from exc
    else:
        listed = sorted(parts, key=lambda name: int(parts[name][2]))
    if (len({parts[name][1] for name in listed}) != 1
            or any(int(parts[name][2]) != index for index, name in enumerate(listed))):
        raise AnalysisError("rosbag_sequence")
    return [by_name[name] for name in listed], metadata


def open_part(path: Path):
    # The inspection only accepts completed database files. Connect in
    # read-only mode and disallow schema objects from invoking SQL functions.
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA trusted_schema = OFF")
    return closing(db)


def part_info(path: Path) -> dict:
    with open_part(path) as db:
        tables = {name for name, kind in db.execute("SELECT name, type FROM sqlite_master") if kind == "table"}
        if not {"schema", "topics", "messages"} <= tables:
            raise AnalysisError("rosbag_storage")
        schema, distro = db.execute("SELECT schema_version, ros_distro FROM schema").fetchone()
        if schema != 3 or distro != "humble":
            raise AnalysisError("rosbag_storage")
        if db.execute("SELECT 1 FROM messages WHERE topic_id NOT IN (SELECT id FROM topics) LIMIT 1").fetchone():
            raise AnalysisError("rosbag_storage")
        rows = db.execute(
            "SELECT name, type, serialization_format, COUNT(messages.id), "
            "MIN(timestamp), MAX(timestamp) FROM topics LEFT JOIN messages ON topics.id = messages.topic_id "
            "GROUP BY topics.id"
        ).fetchall()
        counts = [{"name": name, "type": kind, "encoding": encoding, "count": count}
                  for name, kind, encoding, count, _, _ in rows]
        populated = [(start, stop) for *_, start, stop in rows if start is not None]
        if not populated or len({topic["name"] for topic in counts}) != len(counts):
            raise AnalysisError("rosbag_storage")
        start = min(a for a, _ in populated)
        stop = max(b for _, b in populated)
        if start <= 0 or stop < start:
            raise AnalysisError("rosbag_storage")
        return {"file": path.name, "bytes": path.stat().st_size, "sha256": file_digest(path),
                "start_ns": start, "end_ns": stop,
                "messages": sum(t["count"] for t in counts), "topics": counts}


def review_types():
    store = get_typestore(Stores.ROS2_HUMBLE)
    types = {}
    for kind in (GPS, ATTITUDE, POSITION, ODOMETRY, SYNC):
        definition = Path(__file__).with_name("px4") / (kind.rsplit("/", 1)[1] + ".msg")
        types.update(get_types_from_msg(definition.read_text(encoding="utf-8"), kind))
    store.register(types)
    return store


def frame_array(msg) -> tuple[np.ndarray, str]:
    encoding = msg.encoding.lower()
    if not encoding and len(msg.data) == msg.height * msg.width and msg.step in (0, msg.width):
        # The reviewed ECHO wrapper publishes one decoded uint8 channel
        # and leaves both the encoding and step unset.
        encoding = "echo_uint8_layout"
    if encoding not in {"echo_uint8_layout", "mono8", "8uc1"}:
        raise ValueError("unsupported intensity encoding")
    stride = msg.step or msg.width
    if not (0 < msg.width <= stride and msg.height > 0 and len(msg.data) == stride * msg.height):
        raise ValueError("invalid image dimensions or stride")
    return msg.data.reshape(msg.height, stride)[:, :msg.width], encoding


def sample_frame(image, msg, index: int, elapsed: float) -> dict:
    row_step = math.ceil(image.shape[0] / 256)
    col_step = math.ceil(image.shape[1] / 256)
    sample = image[::row_step, ::col_step]
    return {"index": index, "elapsed_s": elapsed, "frame_id": msg.header.frame_id,
            "rows": int(image.shape[0]), "columns": int(image.shape[1]),
            "preview_rows": sample.shape[0], "preview_columns": sample.shape[1],
            "row_step": row_step, "column_step": col_step,
            "intensity": base64.b64encode(sample.tobytes()).decode("ascii")}


def describe(values) -> dict | None:
    if len(values) == 0:
        return None
    low, middle, high = np.percentile(values, [0, 50, 100])
    return {"min": float(low), "median": float(middle), "max": float(high)}


def read_recording(parts: list[Path], start: int, frame_count: int) -> dict:
    store = review_types()
    image_indices = {0, frame_count // 2, frame_count - 1}
    frames, gps, sonar_delay, sync_rtt = [], [], [], []
    gps_sample_offset, gps_publish_offset, gps_utc_offset, attitude_sample_offset = [], [], [], []
    counts, rejected, layouts, fix_types, pos_sources, odometry_frames, frame_ids = (
        Counter() for _ in range(7)
    )
    ranges = set()
    image_index = 0
    for part in parts:
        with open_part(part) as db:
            relevant = [(tid, name, kind, wire) for tid, name, kind, wire in db.execute(
                "SELECT id, name, type, serialization_format FROM topics") if name in REVIEW_TOPICS]
            topics = {tid: (name, kind, wire) for tid, name, kind, wire in relevant}
            if not topics:
                continue
            marks = ",".join("?" for _ in topics)
            # Check the on-disk blob length before handing allocations to CDR.
            for tid, timestamp, payload in db.execute(
                f"SELECT topic_id, timestamp, CASE WHEN length(data) <= ? THEN data END "
                f"FROM messages WHERE topic_id IN ({marks}) ORDER BY timestamp, id",
                (MAX_IMAGE_BYTES, *topics),
            ):
                name, kind, wire = topics[tid]
                index = image_index
                if name == "/sonar_raw":
                    image_index += 1
                reason = "message_layout"
                if wire != "cdr" or kind != REVIEW_TOPICS[name] or payload is None:
                    rejected[name, reason] += 1
                    continue
                try:
                    msg = store.deserialize_cdr(payload, kind)
                    if kind == SONAR:
                        image, encoding = frame_array(msg)
                except (AssertionError, ValueError, IndexError, OverflowError, struct.error, SerdeError):
                    rejected[name, reason] += 1
                    continue
                elapsed = (timestamp - start) / 1e9
                counts[name] += 1
                if kind == SONAR:
                    layouts[f"{msg.width}x{msg.height} {encoding}"] += 1
                    frame_ids[msg.header.frame_id] += 1
                    stamp = msg.header.stamp.sec * 10**9 + msg.header.stamp.nanosec
                    if stamp:
                        sonar_delay.append((timestamp - stamp) / 1e6)
                    if index in image_indices:
                        frames.append(sample_frame(image, msg, index, elapsed))
                elif kind == GPS:
                    fix_types[msg.fix_type] += 1
                    if msg.timestamp_sample:
                        gps_sample_offset.append((timestamp - msg.timestamp_sample * 1000) / 1e9)
                    if msg.timestamp:
                        gps_publish_offset.append((timestamp - msg.timestamp * 1000) / 1e9)
                    if msg.time_utc_usec:
                        gps_utc_offset.append((timestamp - msg.time_utc_usec * 1000) / 1e9)
                    if (2 <= msg.fix_type <= 6 and abs(msg.longitude_deg) <= 180 and abs(msg.latitude_deg) < 90
                            and (msg.longitude_deg, msg.latitude_deg) != (0, 0)):
                        gps.append((msg.longitude_deg, msg.latitude_deg, elapsed, msg.fix_type,
                                    msg.altitude_msl_m, msg.altitude_ellipsoid_m, msg.eph, msg.epv))
                    else:
                        rejected[name, "no_measured_fix"] += 1
                elif kind == ATTITUDE and msg.timestamp_sample:
                    attitude_sample_offset.append((timestamp - msg.timestamp_sample * 1000) / 1e9)
                elif kind == POSITION and msg.dist_bottom_valid:
                    pos_sources[msg.dist_bottom_sensor_bitfield] += 1
                elif kind == ODOMETRY:
                    odometry_frames[msg.pose_frame] += 1
                elif kind == SYNC:
                    sync_rtt.append(msg.round_trip_time / 1000)
                elif kind == LOG and msg.name == "sonar_publisher":
                    match = re.search(r"\brange (\d+(?:\.\d+)?)m\b", msg.msg)
                    if match:
                        ranges.add(float(match[1]))
    track = None
    if gps:
        a = np.asarray(gps)
        x, y = Transformer.from_crs(4326, 28992, always_xy=True).transform(a[:, 0], a[:, 1])
        selection = np.linspace(0, len(gps) - 1, min(len(gps), 2500), dtype=int)
        track = {"crs": "EPSG:28992", "count": len(gps), "x": x[selection].tolist(),
                 "y": y[selection].tolist(), "elapsed_s": a[selection, 2].tolist(),
                 "fix_type": a[selection, 3].astype(int).tolist(),
                 "receiver_msl_height_m": describe(a[np.isfinite(a[:, 4]), 4]),
                 "ellipsoid_height_m": describe(a[np.isfinite(a[:, 5]), 5]),
                 "eph_m": describe(a[np.isfinite(a[:, 6]), 6]),
                 "epv_m": describe(a[np.isfinite(a[:, 7]), 7])}
    return {"decoded_counts": dict(counts), "frame_layouts": dict(layouts), "frame_ids": dict(frame_ids),
            "frames": frames, "boat_track": track, "gps_fixes": dict(fix_types), "logged_sonar_ranges_m": sorted(ranges),
            "local_position_bottom_flags": dict(pos_sources), "odometry_pose_frames": dict(odometry_frames),
            "image_header_to_receipt_ms": describe(sonar_delay),
            "gps_sample_to_receipt_s": describe(gps_sample_offset),
            "gps_publish_to_receipt_s": describe(gps_publish_offset),
            "gps_utc_to_receipt_s": describe(gps_utc_offset),
            "attitude_sample_to_receipt_s": describe(attitude_sample_offset),
            "timesync_rtt_ms": describe(sync_rtt),
            "exclusions": [{"topic": name, "reason": reason, "count": count}
                           for (name, reason), count in sorted(rejected.items())]}


def inspect_recording(files: list[Path]) -> dict:
    parts, metadata = recording_order(files)
    try:
        split = [part_info(path) for path in parts]
        gaps = [b["start_ns"] - a["end_ns"] for a, b in zip(split, split[1:])]
        if any(gap < 0 for gap in gaps):
            raise AnalysisError("rosbag_sequence")
        total = sum(row["messages"] for row in split)
        if metadata and metadata["message_count"] != total:
            raise AnalysisError("rosbag_metadata")
        topics = Counter()
        for part in split:
            topics.update({(t["name"], t["type"], t["encoding"]): t["count"] for t in part.pop("topics")})
        frame_count = sum(count for (name, _, _), count in topics.items() if name == "/sonar_raw")
        start = split[0]["start_ns"]
        review = read_recording(parts, start, frame_count)
    except (sqlite3.Error, TypeError, OverflowError) as exc:
        raise AnalysisError("rosbag_storage") from exc
    for part in split:
        # Keep the original integer timestamps exact through JSON/JavaScript.
        for key in ("start_ns", "end_ns"):
            part[key] = str(part[key])
    manifest = next((path for path in files if path.name == "metadata.yaml"), None)
    return {
        "recording": parts[0].stem.rsplit("_", 1)[0], "storage": "ROS 2 Humble / SQLite3 / CDR",
        "duration_s": (int(split[-1]["end_ns"]) - start) / 1e9,
        "message_count": total, "parts": split, "split_gaps_s": [gap / 1e9 for gap in gaps],
        "metadata_checked": metadata is not None, "metadata_sha256": file_digest(manifest) if manifest else None,
        "px4_definitions": PX4_REVISION, "vertical_datum": None, "bed_points": None,
        "stage": "recording_review", "volume_available": False,
        "topics": [{"name": name, "type": kind, "serialization": wire, "count": count}
                   for (name, kind, wire), count in sorted(topics.items())],
        **review,
    }
