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
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError
from pyproj import Transformer
from rosbags.serde import SerdeError
from scipy.spatial.transform import Rotation, Slerp

from .core import AnalysisError
from .rosbag import GPS, MAX_IMAGE_BYTES, ODOMETRY, SONAR, frame_array, open_part, recording_order, review_types, sample_frame
from .sonar_bed import BedPicker, continuous_echoes, ned_basis, pick_echoes, project_rd_new

SECOND = 10**9
MAX_PINGS = 128
MAX_POINTS = 250_000
MAX_BED_PINGS = 160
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
    acquisition_latency_s: float | None = Field(default=None, ge=0, le=5)
    max_pose_gap_s: float = Field(gt=0, le=1)
    position_source: Literal["vehicle_odometry", "gnss_utc"] = "vehicle_odometry"
    max_gnss_gap_s: float = Field(default=0.5, gt=0, le=2)


class UniformFan(CloudModel):
    rows: int = Field(ge=1, le=8192)
    columns: int = Field(ge=1, le=1024)
    near_range_m: float = Field(default=0, ge=0, lt=200)
    row_offset_bins: float = Field(default=0, ge=0, le=1)
    horizontal_fov_deg: float = Field(gt=0, le=180)
    reverse_columns: StrictBool = False


class CloudCalibration(CloudModel):
    recording: str
    source: str = Field(min_length=1, max_length=400)
    operating_mode: str = Field(min_length=1, max_length=100)
    configured_range_m: float = Field(gt=0, le=200)
    row_ranges_m: list[Annotated[float, Field(ge=0, le=200)]] | None = Field(default=None, min_length=1, max_length=8192)
    beam_angles_deg: list[Annotated[float, Field(ge=-90, le=90)]] | None = Field(default=None, min_length=1, max_length=1024)
    uniform_fan: UniformFan | None = None
    assumed_elevation_deg: float = Field(default=0, ge=-90, le=90)
    nominal_vertical_fov_deg: float | None = Field(default=None, gt=0, le=180)
    verified: StrictBool
    pose: PoseCalibration | None = None


class CloudRequest(CloudModel):
    mode: Literal["index", "sonar", "survey"] = "index"
    start_s: float = Field(default=0, ge=0, le=86400)
    duration_s: float = Field(default=1, gt=0, le=30)
    min_intensity: int = Field(default=8, ge=0, le=255)
    sample_stride: int = Field(default=1, ge=1, le=64)
    allow_experimental: StrictBool = False
    calibration_preset: Literal["ease_echo_6m"] | None = None
    calibration: CloudCalibration | None = None
    bed_picker: BedPicker | None = None
    whole_run: StrictBool = False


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


def ease_echo_calibration(recording: str) -> CloudCalibration:
    return CloudCalibration(
        recording=recording, verified=False,
        source="EASE boat launch requests 6 m and Sonoptix ECHO mode 1. Uniform bins, column order and zero elevation are assumptions.",
        operating_mode="1 (high frequency, nominal 700 kHz)", configured_range_m=6,
        uniform_fan=UniformFan(rows=404, columns=256, horizontal_fov_deg=120), nominal_vertical_fov_deg=20,
        pose=PoseCalibration(
            source="Measured EASE mount. Nominal -90 degree pitch and positive fan angles to starboard. Use RTK receiver UTC and PX4 attitude. Zero acquisition latency is an assumption.",
            sonar_offset_frd_m=(0.245, 0.0275, 0.265), gps_offset_frd_m=(-0.080, 0.0275, -0.035),
            sonar_to_body_frd=((0, 0, -1), (0, 1, 0), (1, 0, 0)), odometry_origin="gps_antenna",
            position_source="gnss_utc", max_gnss_gap_s=0.35, max_pose_gap_s=0.05,
            sonar_header_to_pose_s=0, acquisition_latency_s=0,
        ),
    )


def require_calibration(settings: CloudRequest, recording: str, calibration: CloudCalibration | None):
    if settings.mode == "index":
        return None
    if (calibration is None or calibration.recording != recording
            or not calibration.source.strip() or not calibration.operating_mode.strip()):
        raise AnalysisError("cloud_calibration")
    if not calibration.verified and not settings.allow_experimental:
        raise AnalysisError("cloud_experimental_opt_in")
    fan = calibration.uniform_fan
    if fan is not None:
        if (calibration.verified or calibration.row_ranges_m is not None or calibration.beam_angles_deg is not None
                or fan.near_range_m >= calibration.configured_range_m):
            raise AnalysisError("cloud_calibration")
        span = calibration.configured_range_m - fan.near_range_m
        ranges = fan.near_range_m + (np.arange(fan.rows) + fan.row_offset_bins) * (span / fan.rows)
        angles = ((np.arange(fan.columns) + 0.5) / fan.columns - 0.5) * fan.horizontal_fov_deg
        calibration = calibration.model_copy(update={
            "row_ranges_m": ranges.tolist(), "beam_angles_deg": (angles[::-1] if fan.reverse_columns else angles).tolist(),
        })
    elif calibration.row_ranges_m is None or calibration.beam_angles_deg is None:
        raise AnalysisError("cloud_calibration")
    if calibration.verified and calibration.assumed_elevation_deg != 0:
        raise AnalysisError("cloud_calibration")
    aperture = calibration.nominal_vertical_fov_deg
    if aperture is not None and abs(calibration.assumed_elevation_deg) > aperture / 2:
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
        if pose is None or not pose.source.strip() or (not calibration.verified and pose.acquisition_latency_s is None):
            raise AnalysisError("cloud_pose_calibration")
        if pose.position_source == "gnss_utc" and (pose.odometry_origin != "gps_antenna" or calibration.verified):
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
    elevation = np.deg2rad(calibration.assumed_elevation_deg)
    projected = ranges * np.cos(elevation)
    return np.column_stack((projected * np.cos(angle), projected * np.sin(angle), ranges * np.sin(elevation))), ranges


def decode_poses(parts, store, first: int, last: int, *, require_position: bool = True) -> list[Odometry]:
    # The caller specifies alignment to timestamp_sample. Receipt
    # time only bounds the database read and is never used for interpolation.
    poses = {}
    for _, _, _, raw in window_messages(parts, "/fmu/out/vehicle_odometry", ODOMETRY, first, last):
        try:
            if raw is None:
                continue
            msg = store.deserialize_cdr(raw, ODOMETRY)
            if (msg.pose_frame != 1 or not msg.timestamp_sample or (require_position and not np.isfinite(msg.position).all())
                    or abs(np.linalg.norm(msg.q) - 1) > .02 or not np.isfinite(msg.q).all()):
                continue
            stamp = msg.timestamp_sample * 1000
            rotation = Rotation.from_quat(msg.q, scalar_first=True)
            data = Odometry(stamp, msg.position if require_position else np.zeros(3), rotation, msg.reset_counter)
            if stamp in poses:
                # A timestamp shared by two records cannot establish a unique pose.
                poses[stamp] = None
            else:
                poses[stamp] = data
        except (ValueError, AssertionError, IndexError, struct.error, SerdeError):
            continue
    return [pose for _, pose in sorted(poses.items()) if pose is not None]


def decode_gnss_track(parts, store, first, last, anchor_ns, fixed_origin=None):
    """Use RTK-fixed receiver UTC, with a receipt-time check for clock plausibility."""
    fixes = {}
    for _, _, receipt, raw in window_messages(parts, "/fmu/out/vehicle_gps_position", GPS, first, last):
        if raw is None:
            continue
        try:
            msg = store.deserialize_cdr(raw, GPS)
            stamp = msg.time_utc_usec * 1000
            xyz = (msg.longitude_deg, msg.latitude_deg, msg.altitude_ellipsoid_m)
            if (msg.fix_type == 6 and abs(receipt - stamp) <= 2 * SECOND and np.isfinite(xyz).all()
                    and abs(xyz[0]) <= 180 and abs(xyz[1]) < 90 and xyz[:2] != (0, 0)):
                fixes[stamp] = None if stamp in fixes else (msg.device_id, xyz)
        except (ValueError, AssertionError, IndexError, struct.error, SerdeError):
            continue
    times = sorted(stamp for stamp, value in fixes.items() if value is not None)
    if fixed_origin is None:
        anchor = bisect_left(times, anchor_ns)
        if anchor == len(times):
            return [], np.empty((0, 3)), None
        stamp = times[anchor]
        device_id, origin = fixes[stamp]
    else:
        stamp = int(fixed_origin["receiver_utc_ns"])
        device_id = fixed_origin["device_id"]
        origin = tuple(fixed_origin[key] for key in ("longitude_deg", "latitude_deg", "ellipsoid_height_m"))
    times = [time for time in times if fixes[time][0] == device_id]
    if not times:
        return [], np.empty((0, 3)), fixed_origin
    llh = np.array([fixes[time][1] for time in times])
    transform = Transformer.from_crs(4979, 4978, always_xy=True)
    ecef = np.column_stack(transform.transform(*llh.T))
    ned = (ecef - transform.transform(*origin)) @ ned_basis(*origin[:2]).T
    return times, ned, {"longitude_deg": origin[0], "latitude_deg": origin[1], "ellipsoid_height_m": origin[2],
                        "receiver_utc_ns": str(stamp), "device_id": device_id, "rtk_fixed_samples": len(times)}


def gnss_position_at(times, positions, target, max_gap_ns):
    idx = bisect_left(times, target)
    if idx < len(times) and target == times[idx]:
        return positions[idx]
    if idx in (0, len(times)) or times[idx] - times[idx - 1] > max_gap_ns:
        return None
    fraction = (target - times[idx - 1]) / (times[idx] - times[idx - 1])
    return positions[idx - 1] * (1 - fraction) + positions[idx] * fraction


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


def ply_header(vertex_count, report):
    fields = {"f": "float", "u": "uint"}
    properties = [
        f"property {('uchar' if kind.itemsize == 1 else fields[kind.kind])} {name}"
        for name, (kind, _) in VERTEX_TYPE.fields.items()
    ]
    return "\n".join(["ply", "format binary_little_endian 1.0", "comment Acoustic returns in metres",
                        f"comment calibration {report['calibration_status']}", "comment validated_bathymetry false",
                        f"comment frame {report['frame']}", f"element vertex {vertex_count}",
                        *properties, "end_header", ""]).encode("ascii")


def make_bundle(points, report: dict) -> str:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("returns.ply", ply_header(len(points), report) + points.tobytes())
        xyz = io.StringIO()
        np.savetxt(xyz, np.column_stack([points[axis] for axis in "xyz"]), delimiter=",",
                   header="x,y,z,acoustic_returns", comments="", fmt="%.9g,%.9g,%.9g,acoustic_return")
        bundle.writestr("acoustic_returns_xyz.csv", xyz.getvalue())
        bundle.writestr("provenance.json", json.dumps(report, indent=2, allow_nan=False) + "\n")
    return base64.b64encode(output.getvalue()).decode("ascii")


def build_cloud(files: list[Path], settings: CloudRequest) -> dict:
    if settings.whole_run:
        raise AnalysisError("cloud_window")
    try:
        return _build_cloud(index_parts(files), settings)
    except (sqlite3.Error, TypeError, OverflowError) as exc:
        raise AnalysisError("rosbag_storage") from exc


def _build_cloud(parts: list[BagPart], settings: CloudRequest, *, section=None, fixed_origin=None, emit=None) -> dict:
    start = parts[0].first_ns
    recording = parts[0].path.stem.rsplit("_", 1)[0]
    requested_calibration = settings.calibration
    use_preset = settings.mode != "index" and settings.calibration_preset == "ease_echo_6m"
    if use_preset:
        if requested_calibration is not None:
            raise AnalysisError("cloud_calibration")
        requested_calibration = ease_echo_calibration(recording)
    calibration = require_calibration(settings, recording, requested_calibration)
    picker = settings.bed_picker
    if picker is None and settings.duration_s > 10:
        raise AnalysisError("cloud_window")
    if picker and (settings.mode != "survey" or picker.near_m >= picker.far_m):
        raise AnalysisError("bed_picker_settings")
    if section and (settings.mode != "survey" or calibration.pose.position_source != "gnss_utc"):
        raise AnalysisError("cloud_whole_navigation")
    selected = section[0] if section else start + round(settings.start_s * SECOND)
    if selected > parts[-1].last_ns:
        raise AnalysisError("cloud_window")
    store = review_types()
    gnss_origin = None
    if settings.mode == "survey":
        setup = calibration.pose
        use_gnss = setup.position_source == "gnss_utc"
        latency_ns = round((setup.acquisition_latency_s or 0) * SECOND)
        clock_offset_ns = round(setup.sonar_header_to_pose_s * SECOND)
        end = section[1] if section else selected + round(settings.duration_s * SECOND)
        images = window_messages(parts, "/sonar_raw", SONAR, selected, end)
        first_pose, last_pose = selected - latency_ns - 2 * SECOND, end - latency_ns + 2 * SECOND
        poses = decode_poses(parts, store, first_pose, last_pose, require_position=not use_gnss)
        pose_times = [pose.sample_ns for pose in poses]
        if use_gnss:
            gnss_times, gnss_positions, gnss_origin = decode_gnss_track(
                parts, store, first_pose, max(last_pose, selected + 2 * SECOND), selected, fixed_origin,
            )
    else:
        images = window_messages(parts, "/sonar_raw", SONAR, selected - SECOND // 2, selected + SECOND // 2)
        nearest = min(images, default=None, key=lambda row: abs(row[2] - selected))
        images = [nearest] if nearest is not None else []

    blocks, pings, picked = [], [], []
    ranges_table = np.asarray(calibration.row_ranges_m) if picker else None
    exclusions = {"unreadable_frame": 0, "missing_or_unreliable_pose": 0, "different_pose_origin": 0}
    if settings.mode == "survey" and use_gnss:
        exclusions["missing_or_unreliable_gnss"] = 0
    samples = point_count = 0
    reference_reset = None
    for part, row, receipt_ns, payload in images:
        samples += 1
        if samples > (MAX_BED_PINGS if picker else MAX_PINGS) and not emit:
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
            raise AnalysisError("cloud_preset_layout" if use_preset else "cloud_dimensions")
        if use_preset and msg.header.frame_id != "sonar_link":
            raise AnalysisError("cloud_preset_layout")
        if settings.mode == "survey":
            target = sec * SECOND + nano + clock_offset_ns - latency_ns
            pose = pose_at(pose_times, poses, target, round(setup.max_pose_gap_s * SECOND)) if sec or nano else None
            if pose is None:
                exclusions["missing_or_unreliable_pose"] += 1
                continue
            if use_gnss:
                # The sonar header and GNSS epoch must both represent UTC for this experimental source.
                gnss_target = sec * SECOND + nano - latency_ns
                position = gnss_position_at(gnss_times, gnss_positions, gnss_target, round(setup.max_gnss_gap_s * SECOND))
                if position is None:
                    exclusions["missing_or_unreliable_gnss"] += 1
                    continue
                pose = Odometry(target, position, pose.body_to_ned, pose.reset_counter)
            if reference_reset is None:
                reference_reset = pose.reset_counter
            if not section and pose.reset_counter != reference_reset:
                exclusions["different_pose_origin"] += 1
                continue

        if picker:
            elapsed = (receipt_ns - start) / SECOND
            picked.append((sample_frame(image, msg, samples - 1, elapsed), pose,
                           pick_echoes(image, ranges_table, picker)))
            pings.append({"part": part, "row": row, "sonar_header_ns": str(sec * SECOND + nano),
                          "bag_receipt_ns": str(receipt_ns), "pose_target_ns": str(target),
                          "reset_counter": pose.reset_counter})
            continue

        stride = settings.sample_stride
        selected_rows, beams = np.nonzero(image[::stride] >= settings.min_intensity)
        rows = selected_rows * stride
        points, ranges = return_coordinates(rows, beams, calibration)
        if settings.mode == "survey":
            points = survey_coordinates(points, pose, setup)
        point_count += len(points)
        if point_count > MAX_POINTS and not emit:
            raise AnalysisError("cloud_size")
        block = np.empty(len(points), dtype=VERTEX_TYPE)
        block["x"], block["y"], block["z"] = points.T
        block["intensity"] = image[rows, beams]
        block["beam_index"], block["sample_index"], block["range_m"] = beams, rows, ranges
        block["ping_sec"], block["ping_nsec"] = sec, nano
        if emit:
            emit(block)
        else:
            blocks.append(block)
        pings.append({"part": part, "row": row, "bag_receipt_ns": str(receipt_ns),
                      "sonar_header_ns": str(sec * SECOND + nano), "frame_id": msg.header.frame_id,
                      "encoding": encoding, "count": len(points)})
        if settings.mode == "survey":
            pings[-1]["pose_target_ns"] = str(target)
            north, east, down = pose.position_ned_m
            pings[-1]["boat_position_local_enu_m"] = [float(east), float(north), float(-down)]
            if use_gnss:
                pings[-1]["gnss_target_utc_ns"] = str(gnss_target)

    points = np.concatenate(blocks) if blocks else np.empty(0, dtype=VERTEX_TYPE)
    sample = points[np.linspace(0, len(points) - 1, min(len(points), PREVIEW_POINTS), dtype=int)]
    frame = {"index": "sonar_sample_indices", "sonar": "sonar_fan", "survey": "px4_survey_local_enu"}[settings.mode]
    height_reference = "PX4 odometry origin, local up" if settings.mode == "survey" else None
    if settings.mode == "survey" and use_gnss:
        frame = "gnss_utc_local_enu"
        height_reference = "Local up relative to the RTK-fixed GNSS anchor on the WGS84 ellipsoid"
    report = {
        "recording": recording, "kind": "acoustic_returns", "mode": settings.mode, "frame": frame,
        "calibration_status": ("verified" if calibration.verified else "experimental") if calibration else "index_only",
        "calibration_preset": settings.calibration_preset if use_preset else None,
        "validated_bathymetry": False,
        "timestamp_basis": "Original ROS image header and bag receipt timestamps. The ECHO wrapper stamps after reading the RTSP frame.",
        "units": "m" if calibration else "index", "height_reference": height_reference,
        "assumption": f"A fixed out-of-plane angle of {calibration.assumed_elevation_deg:g} degrees is assumed for every return."
        if calibration else "Sample and beam indices with a zero plotting coordinate. Metric calibration is unavailable.",
        "requested": settings.model_dump(exclude={"calibration", "calibration_preset"}),
        "calibration": requested_calibration.model_dump(exclude_none=True) if calibration else None,
        "considered_pings": samples, "accepted_pings": len(pings), "pings": pings,
        "rejected_pings": exclusions, "px4_reset_counter": reference_reset,
        "point_count": len(points), "preview_point_count": len(sample),
    }
    if settings.mode == "survey" and use_gnss:
        report["gnss_origin"] = gnss_origin
    if picker:
        return {"report": report | {"kind": "candidate_bed_returns"},
                "bed_review": review_echoes(picked, calibration, gnss_origin, picker)}
    if emit:
        return {"report": report | {"point_count": point_count}}
    preview = {key: sample[key].tolist() for key in ("x", "y", "z", "intensity")}
    return {"report": report, "preview": preview,
            "bundle": make_bundle(points, report) if calibration and len(points) else None}


def review_echoes(picked, calibration, gnss_origin, picker):
    if not picked:
        return {"frames": [], "candidates": 0, "rejected_echoes": 0}
    frames, poses, rows = zip(*picked)
    rows = np.stack(rows)
    ranges = np.asarray(calibration.row_ranges_m)
    keep = continuous_echoes(rows, ranges, [frame["index"] for frame in frames],
                             [frame["elapsed_s"] for frame in frames], picker.continuity_m,
                             [pose.reset_counter for pose in poses])
    for frame, pose, row, mask in zip(frames, poses, rows, keep):
        beams = np.flatnonzero(mask)
        points, distance = return_coordinates(row[beams], beams, calibration)
        enu = survey_coordinates(points, pose, calibration.pose)
        frame["picks"] = np.column_stack((beams, row[beams], distance, enu)).tolist()
        frame["rd_xy"] = []
        frame["reset_counter"] = pose.reset_counter
        frame["unpicked"] = {"weak_or_ambiguous_peak": int((row < 0).sum()),
                             "failed_continuity": int(((row >= 0) & ~mask).sum())}
    if gnss_origin and keep.any():
        all_enu = np.asarray([pick[3:] for frame in frames for pick in frame["picks"]])
        projected = iter(project_rd_new(all_enu, gnss_origin).tolist())
        for frame in frames:
            frame["rd_xy"] = [next(projected) for _ in frame["picks"]]
    return {"frames": frames, "candidates": int(keep.sum()), "rejected_echoes": int(keep.size - keep.sum())}
