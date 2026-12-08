"""Bounded acoustic-return previews and calibrated PLY exports from ROS 2 bags."""
from __future__ import annotations

import base64
import io
import json
import sqlite3
import struct
import zipfile
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from rosbags.serde import SerdeError
from scipy.spatial.transform import Rotation, Slerp

from .core import AnalysisError
from .rosbag import MAX_IMAGE_BYTES, ODOMETRY, SONAR, frame_array, open_part, recording_order, review_types

SECOND = 10**9
MAX_PINGS = 128
MAX_POINTS = 250_000
PREVIEW_POINTS = 15_000
Vector = tuple[float, float, float]


class CloudModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PoseCalibration(CloudModel):
    source: str = Field(min_length=1, max_length=400)
    sonar_offset_frd_m: Vector
    gps_offset_frd_m: Vector
    sonar_to_body_frd: tuple[Vector, Vector, Vector]
    odometry_origin: Literal["pixhawk", "gps_antenna"]
    sonar_header_to_pose_s: float = Field(ge=-10, le=10)
    max_pose_gap_s: float = Field(gt=0, le=1)


class CloudCalibration(CloudModel):
    recording: str
    source: str = Field(min_length=1, max_length=400)
    operating_mode: str = Field(min_length=1, max_length=100)
    configured_range_m: float = Field(gt=0, le=200)
    row_ranges_m: list[Annotated[float, Field(ge=0, le=200)]] = Field(min_length=1, max_length=8192)
    beam_angles_deg: list[Annotated[float, Field(ge=-90, le=90)]] = Field(min_length=1, max_length=1024)
    verified: Literal[True]
    pose: PoseCalibration | None = None


class CloudRequest(CloudModel):
    mode: Literal["index", "sonar", "survey"] = "index"
    start_s: float = Field(ge=0, le=86400)
    duration_s: float = Field(default=1, gt=0, le=10)
    min_intensity: int = Field(default=8, ge=0, le=255)
    sample_stride: int = Field(default=1, ge=1, le=64)
    calibration: CloudCalibration | None = None


@dataclass(frozen=True)
class BagPart:
    path: Path
    first_ns: int
    last_ns: int


@dataclass(frozen=True)
class Odometry:
    sample_ns: int
    position_ned_m: np.ndarray
    body_to_ned: Rotation
    reset_counter: int


VERTEX_TYPE = np.dtype([
    ("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("range_m", "<f4"),
    ("beam_index", "<u4"), ("sample_index", "<u4"), ("intensity", "u1"),
    ("ping_sec", "<u4"), ("ping_nsec", "<u4"),
])


def cloud_request(raw: str) -> CloudRequest:
    try:
        return CloudRequest.model_validate_json(raw)
    except ValidationError as exc:
        fields = [".".join(map(str, error["loc"])) for error in exc.errors()[:4]]
        raise AnalysisError("cloud_settings", cloud_fields=fields) from exc


def index_parts(files: list[Path]) -> list[BagPart]:
    logical, _ = recording_order(files)
    parts = []
    for path in logical:
        with open_part(path) as db:
            if db.execute("SELECT schema_version, ros_distro FROM schema").fetchone() != (3, "humble"):
                raise AnalysisError("rosbag_storage")
            first = db.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
            last = db.execute("SELECT MAX(timestamp) FROM messages").fetchone()[0]
        if first is None or first <= 0 or first > last:
            raise AnalysisError("rosbag_storage")
        if parts and first < parts[-1].last_ns:
            raise AnalysisError("rosbag_sequence")
        parts.append(BagPart(path, first, last))
    return parts


def window_messages(parts, name: str, kind: str, first: int, last: int):
    for part in parts:
        if part.last_ns < first or part.first_ns > last:
            continue
        with open_part(part.path) as db:
            types = db.execute("SELECT id, type, serialization_format FROM topics WHERE name = ?", (name,)).fetchall()
            if not types:
                continue
            if len(types) != 1 or types[0][1:] != (kind, "cdr"):
                raise AnalysisError("cloud_layout")
            topic = types[0][0]
            yield from (
                (part.path.name, row, timestamp, payload)
                for row, timestamp, payload in db.execute(
                    "SELECT id, timestamp, CASE WHEN length(data) <= ? THEN data END "
                    "FROM messages WHERE topic_id = ? AND timestamp BETWEEN ? AND ? ORDER BY timestamp, id",
                    (MAX_IMAGE_BYTES, topic, first, last),
                )
            )


def ping_stamp(msg) -> tuple[int, int]:
    sec, nano = msg.header.stamp.sec, msg.header.stamp.nanosec
    if sec < 0 or not 0 <= nano < SECOND:
        raise ValueError("invalid sonar header timestamp")
    return sec, nano


def require_calibration(settings: CloudRequest, recording: str):
    calibration = settings.calibration
    if settings.mode == "index":
        return None
    if (calibration is None or calibration.recording != recording
            or not calibration.source.strip() or not calibration.operating_mode.strip()):
        raise AnalysisError("cloud_calibration")
    ranges = np.asarray(calibration.row_ranges_m)
    angles = np.asarray(calibration.beam_angles_deg)
    diffs = np.diff(angles)
    dr = np.diff(ranges)
    if (not (np.all(dr > 0) or np.all(dr < 0))
            or not (np.all(diffs > 0) or np.all(diffs < 0))):
        raise AnalysisError("cloud_calibration")
    if settings.mode == "survey":
        pose = calibration.pose
        if pose is None or not pose.source.strip():
            raise AnalysisError("cloud_pose_calibration")
        matrix = np.asarray(pose.sonar_to_body_frd)
        if not np.allclose(matrix.T @ matrix, np.eye(3), atol=1e-5, rtol=0) or abs(np.linalg.det(matrix) - 1) > 1e-5:
            raise AnalysisError("cloud_pose_calibration")
    return calibration


def return_coordinates(rows, beams, calibration) -> tuple[np.ndarray, np.ndarray]:
    """The sonar frame has +X down the centre beam and +Y across the fan."""
    if calibration is None:
        return np.column_stack((rows, beams, np.zeros(len(rows)))), np.zeros(len(rows))
    ranges = np.asarray(calibration.row_ranges_m)[rows]
    angle = np.deg2rad(np.asarray(calibration.beam_angles_deg)[beams])
    return np.column_stack((ranges * np.cos(angle), ranges * np.sin(angle), np.zeros(len(rows)))), ranges


def decode_poses(parts, store, first: int, last: int) -> list[Odometry]:
    # The caller supplies verified alignment to timestamp_sample. Receipt
    # time only bounds the database read and is never used for interpolation.
    poses = {}
    for _, _, _, raw in window_messages(parts, "/fmu/out/vehicle_odometry", ODOMETRY, first, last):
        try:
            if raw is None:
                continue
            msg = store.deserialize_cdr(raw, ODOMETRY)
            if (msg.pose_frame != 1 or not msg.timestamp_sample or not np.isfinite(msg.position).all()
                    or abs(np.linalg.norm(msg.q) - 1) > .02 or not np.isfinite(msg.q).all()):
                continue
            stamp = msg.timestamp_sample * 1000
            rotation = Rotation.from_quat(msg.q, scalar_first=True)
            data = Odometry(stamp, msg.position, rotation, msg.reset_counter)
            if stamp in poses:
                # A timestamp shared by two records cannot establish a unique pose.
                poses[stamp] = None
            else:
                poses[stamp] = data
        except (ValueError, AssertionError, IndexError, struct.error, SerdeError):
            continue
    return [pose for _, pose in sorted(poses.items()) if pose is not None]


def pose_at(pose_times, poses, target: int, max_gap_ns: int) -> Odometry | None:
    idx = bisect_left(pose_times, target)
    if idx < len(poses) and target == pose_times[idx]:
        return poses[idx]
    if idx in (0, len(poses)):
        return None
    before, after = poses[idx - 1], poses[idx]
    gap = after.sample_ns - before.sample_ns
    if gap > max_gap_ns or before.reset_counter != after.reset_counter:
        return None
    fraction = (target - before.sample_ns) / gap
    attitude = Slerp([0, 1], Rotation.concatenate([before.body_to_ned, after.body_to_ned]))(fraction)
    position = (1 - fraction) * before.position_ned_m + fraction * after.position_ned_m
    return Odometry(target, position, attitude, before.reset_counter)


def survey_coordinates(points, pose: Odometry, setup: PoseCalibration) -> np.ndarray:
    offset = np.asarray(setup.sonar_offset_frd_m)
    if setup.odometry_origin == "gps_antenna":
        offset = offset - np.asarray(setup.gps_offset_frd_m)
    body = points @ np.asarray(setup.sonar_to_body_frd).T + offset
    ned = pose.body_to_ned.apply(body) + pose.position_ned_m
    return ned[:, [1, 0, 2]] * [1, 1, -1]


def make_bundle(points, report: dict) -> str:
    fields = {"f": "float", "u": "uint"}
    properties = [
        f"property {('uchar' if kind.itemsize == 1 else fields[kind.kind])} {name}"
        for name, (kind, _) in VERTEX_TYPE.fields.items()
    ]
    header = "\n".join(["ply", "format binary_little_endian 1.0", "comment Acoustic returns in metres",
                        f"comment frame {report['frame']}", f"element vertex {len(points)}",
                        *properties, "end_header", ""])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("returns.ply", header.encode("ascii") + points.tobytes())
        bundle.writestr("provenance.json", json.dumps(report, indent=2, allow_nan=False) + "\n")
    return base64.b64encode(output.getvalue()).decode("ascii")


def build_cloud(files: list[Path], settings: CloudRequest) -> dict:
    try:
        return _build_cloud(index_parts(files), settings)
    except (sqlite3.Error, TypeError, OverflowError) as exc:
        raise AnalysisError("rosbag_storage") from exc


def _build_cloud(parts: list[BagPart], settings: CloudRequest) -> dict:
    start = parts[0].first_ns
    recording = parts[0].path.stem.rsplit("_", 1)[0]
    calibration = require_calibration(settings, recording)
    selected = start + round(settings.start_s * SECOND)
    if selected > parts[-1].last_ns:
        raise AnalysisError("cloud_window")
    store = review_types()
    if settings.mode == "survey":
        end = selected + round(settings.duration_s * SECOND)
        images = window_messages(parts, "/sonar_raw", SONAR, selected, end)
        poses = decode_poses(parts, store, selected - 2 * SECOND, end + 2 * SECOND)
        pose_times = [pose.sample_ns for pose in poses]
    else:
        images = window_messages(parts, "/sonar_raw", SONAR, selected - SECOND // 2, selected + SECOND // 2)
        nearest = min(images, default=None, key=lambda row: abs(row[2] - selected))
        images = [nearest] if nearest is not None else []

    blocks, pings = [], []
    exclusions = {"unreadable_frame": 0, "missing_or_unreliable_pose": 0, "different_pose_origin": 0}
    samples = point_count = 0
    reference_reset = None
    for part, row, receipt_ns, payload in images:
        samples += 1
        if samples > MAX_PINGS:
            raise AnalysisError("cloud_size")
        try:
            if payload is None:
                raise ValueError("missing image")
            msg = store.deserialize_cdr(payload, SONAR)
            image, encoding = frame_array(msg)
            sec, nano = ping_stamp(msg)
        except (ValueError, AssertionError, IndexError, struct.error, SerdeError):
            exclusions["unreadable_frame"] += 1
            continue
        if calibration and image.shape != (len(calibration.row_ranges_m), len(calibration.beam_angles_deg)):
            raise AnalysisError("cloud_dimensions")
        if settings.mode == "survey":
            setup = calibration.pose
            target = sec * SECOND + nano + round(setup.sonar_header_to_pose_s * SECOND)
            pose = pose_at(pose_times, poses, target, round(setup.max_pose_gap_s * SECOND)) if sec or nano else None
            if pose is None:
                exclusions["missing_or_unreliable_pose"] += 1
                continue
            if reference_reset is None:
                reference_reset = pose.reset_counter
            if pose.reset_counter != reference_reset:
                exclusions["different_pose_origin"] += 1
                continue

        stride = settings.sample_stride
        selected_rows, beams = np.nonzero(image[::stride] >= settings.min_intensity)
        rows = selected_rows * stride
        points, ranges = return_coordinates(rows, beams, calibration)
        if settings.mode == "survey":
            points = survey_coordinates(points, pose, setup)
        point_count += len(points)
        if point_count > MAX_POINTS:
            raise AnalysisError("cloud_size")
        block = np.empty(len(points), dtype=VERTEX_TYPE)
        block["x"], block["y"], block["z"] = points.T
        block["intensity"] = image[rows, beams]
        block["beam_index"], block["sample_index"], block["range_m"] = beams, rows, ranges
        block["ping_sec"], block["ping_nsec"] = sec, nano
        blocks.append(block)
        pings.append({"part": part, "row": row, "bag_receipt_ns": str(receipt_ns),
                      "sonar_header_ns": str(sec * SECOND + nano), "frame_id": msg.header.frame_id,
                      "encoding": encoding, "count": len(points)})

    points = np.concatenate(blocks) if blocks else np.empty(0, dtype=VERTEX_TYPE)
    sample = points[np.linspace(0, len(points) - 1, min(len(points), PREVIEW_POINTS), dtype=int)]
    frame = {"index": "sonar_sample_indices", "sonar": "sonar_fan", "survey": "px4_survey_local_enu"}[settings.mode]
    report = {
        "recording": recording, "kind": "acoustic_returns", "mode": settings.mode, "frame": frame,
        "timestamp_basis": "Original ROS image header and bag receipt timestamps. The ECHO wrapper stamps after reading the RTSP frame.",
        "units": "m" if calibration else "index", "height_reference": (
            "PX4 odometry origin, local up" if settings.mode == "survey" else None
        ),
        "assumption": "Returns lie in the nominal fan plane. The recording does not resolve out-of-plane angle."
        if calibration else "Sample and beam indices with a zero plotting coordinate. Metric calibration is unavailable.",
        "requested": settings.model_dump(exclude={"calibration"}),
        "calibration": calibration.model_dump() if calibration else None,
        "considered_pings": samples, "accepted_pings": len(pings), "pings": pings,
        "rejected_pings": exclusions, "px4_reset_counter": reference_reset,
        "point_count": len(points), "preview_point_count": len(sample),
    }
    preview = {key: sample[key].tolist() for key in ("x", "y", "z", "intensity")}
    return {"report": report, "preview": preview,
            "bundle": make_bundle(points, report) if calibration and len(points) else None}
