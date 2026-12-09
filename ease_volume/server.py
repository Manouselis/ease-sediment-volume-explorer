"""Analysis API and localhost static application."""
from __future__ import annotations

import json
import logging
import shutil
import uuid
import zipfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .core import (MAX_SURVEY_MB, MAX_UPLOAD_MB, MIB, AnalysisConfig, AnalysisError,
                   analyze, canonical_datum, inspect_survey, validate_crs)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RUNS = ROOT / "runs"
SONAR_RUNS = RUNS / "sonar"
app = FastAPI(title="EASE bathymetric surface comparison", version="0.2.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.exception_handler(AnalysisError)
async def analysis_error_handler(request, exc: AnalysisError):
    return JSONResponse(status_code=422, content={"error": {"code": exc.code, "params": exc.params}})


@app.exception_handler(RequestValidationError)
async def request_error_handler(request, exc):
    return JSONResponse(status_code=422, content={"error": {"code": "invalid_config", "params": {}}})


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/health")
def health():
    import geoutils
    return {"status": "ok", "version": "0.2.0", "foundation": "GeoUtils", "foundation_source": str(Path(geoutils.__file__).resolve())}


@app.get("/api/demo")
def demo_info():
    metadata = json.loads((DATA / "demo_metadata.json").read_text())
    metadata["vertical_datum"] = "NAP"
    metadata["defaults"]["filter_k"] = metadata["defaults"].get("filter_k", metadata["defaults"].get("mad_k", 4.5))
    metadata["defaults"]["filter_floor"] = metadata["defaults"].get("filter_floor", metadata["defaults"].get("mad_floor", 0.25))
    metadata["files"] = {"survey": "/api/demo/survey", "reference": "/api/demo/reference", "boundary": "/api/demo/boundary"}
    return metadata


@app.get("/api/demo/{kind}")
def demo_file(kind: str):
    names = {"survey": "demo_current.csv", "reference": "demo_reference.csv", "boundary": "demo_boundary.geojson", "metadata": "demo_metadata.json"}
    if kind not in names:
        return JSONResponse(status_code=404, content={"error": {"code": "not_found", "params": {}}})
    return FileResponse(DATA / names[kind], filename=names[kind])


def save_upload(upload: UploadFile, folder: Path, stem: str, *, limit_mb: int = MAX_UPLOAD_MB) -> Path:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in {".csv", ".txt", ".xyz", ".tif", ".tiff", ".zip", ".json", ".geojson"}:
        raise AnalysisError("unsupported_format")
    upload.file.seek(0, 2)
    if upload.file.tell() > limit_mb * MIB:
        raise AnalysisError("file_too_large", limit_mb=limit_mb)
    upload.file.seek(0)
    path = folder / (stem + suffix)
    with path.open("wb") as stream:
        shutil.copyfileobj(upload.file, stream, length=MIB)
    return path


def save_sounding(upload: UploadFile | None, folder: Path) -> Path | None:
    if upload is None:
        return None
    content = upload.file.read(MAX_UPLOAD_MB * MIB + 1)
    if len(content) > MAX_UPLOAD_MB * MIB:
        raise AnalysisError("file_too_large", limit_mb=MAX_UPLOAD_MB)
    path = folder / "input_sounding"
    path.write_bytes(content)
    return path


def check_demo_coordinates(crs: str, datum: str, convention: str, expected_crs: str):
    if not validate_crs(crs).equals(validate_crs(expected_crs)):
        raise AnalysisError("crs_mismatch")
    if canonical_datum(datum) != "NAP":
        raise AnalysisError("datum_mismatch")
    if convention != "elevation":
        raise AnalysisError("invalid_config", fields=["z_convention"])


@app.post("/api/inspect")
def inspect_upload(survey: UploadFile | None = File(None), crs: str = Form("EPSG:28992"),
                   vertical_datum: str = Form("NAP"), z_convention: str = Form("elevation"),
                   sounding: UploadFile | None = File(None), demo: bool = Form(False)):
    if demo:
        if sounding is not None:
            raise AnalysisError("preprocess_coordinates")
        check_demo_coordinates(crs, vertical_datum, z_convention, demo_info()["crs"])
        return inspect_survey(DATA / "demo_current.csv", crs, z_convention, vertical_datum)
    if survey is None:
        raise AnalysisError("invalid_config")
    RUNS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="inspect-", dir=RUNS) as folder:
        path = save_upload(survey, Path(folder), "input_survey", limit_mb=MAX_SURVEY_MB)
        return inspect_survey(path, crs, z_convention, vertical_datum, save_sounding(sounding, Path(folder)))


@contextmanager
def uploaded_recording(recording: list[UploadFile]):
    from .rosbag import MAX_BYTES, MAX_METADATA_BYTES, MAX_PARTS, PART_NAME

    names = [entry.filename or "" for entry in recording]
    if (len(names) > MAX_PARTS + 1 or len(names) != len(set(names))
            or any(name != "metadata.yaml" and not PART_NAME.fullmatch(name) for name in names)):
        raise AnalysisError("rosbag_files")
    if sum(entry.size for entry in recording) > MAX_BYTES:
        raise AnalysisError("rosbag_limit")
    with tempfile.TemporaryDirectory(prefix="ease-rosbag-") as directory:
        paths = []
        for entry, name in zip(recording, names):
            if name == "metadata.yaml" and entry.size > MAX_METADATA_BYTES:
                raise AnalysisError("rosbag_metadata")
            path = Path(directory) / name
            with path.open("wb") as target:
                shutil.copyfileobj(entry.file, target, length=MIB)
            paths.append(path)
        yield paths


@app.post("/api/rosbag/inspect")
def inspect_rosbag_upload(recording: list[UploadFile] = File(...)):
    from .rosbag import inspect_recording

    with uploaded_recording(recording) as paths:
        return inspect_recording(paths)


@app.post("/api/rosbag/cloud")
def rosbag_cloud_upload(recording: list[UploadFile] = File(...), config: str = Form(...)):
    with uploaded_recording(recording) as paths:
        return rosbag_cloud(paths, config)


def rosbag_cloud(paths, config):
    from .sonar_cloud import build_cloud, cloud_request
    from .sonar_run import process_run
    import sys

    settings = cloud_request(config)
    if not settings.whole_run:
        return build_cloud(paths, settings)
    if sys.platform == "emscripten" and SONAR_RUNS.exists():
        shutil.rmtree(SONAR_RUNS)
    run_id = uuid.uuid4().hex
    folder = SONAR_RUNS / run_id
    folder.mkdir(parents=True)
    try:
        return process_run(paths, settings, folder) | {"run_id": run_id}
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def sonar_run_folder(run_id):
    if len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
        raise AnalysisError("bed_review_required")
    return SONAR_RUNS / run_id


@app.get("/api/rosrun/{run_id}/page/{page}")
def rosrun_page(run_id: str, page: int):
    from .sonar_run import read_page
    try:
        return read_page(sonar_run_folder(run_id), page)
    except (OSError, ValueError) as error:
        raise AnalysisError("bed_review_required") from error


@app.get("/api/rosrun/{run_id}/cloud")
def rosrun_cloud(run_id: str):
    path = sonar_run_folder(run_id) / "whole-recording-ply.zip"
    if not path.is_file():
        raise AnalysisError("cloud_window")
    return FileResponse(path, filename=path.name)


@app.post("/api/rosrun/{run_id}/bed")
def rosrun_bed(run_id: str, selection: str = Form(...)):
    from .sonar_run import prepare_run
    return prepare_run(sonar_run_folder(run_id), selection)


@app.delete("/api/rosrun/{run_id}")
def rosrun_remove(run_id: str):
    shutil.rmtree(sonar_run_folder(run_id), ignore_errors=True)
    return {"removed": True}


@app.post("/api/analyze")
def run_analysis(request: Request, config: str = Form("{}"), demo: bool = Form(False), survey: UploadFile | None = File(None),
                 reference: UploadFile | None = File(None), boundary: UploadFile | None = File(None),
                 sounding: UploadFile | None = File(None), sonar_support: UploadFile | None = File(None)):
    try:
        config_data = json.loads(config)
        if not isinstance(config_data, dict):
            raise ValueError("config")
    except (json.JSONDecodeError, ValueError) as exc:
        raise AnalysisError("invalid_config") from exc
    metadata = None
    if demo:
        info = demo_info()
        defaults = {key: value for key, value in info["defaults"].items() if key in AnalysisConfig.model_fields}
        defaults.update(crs=info["crs"], vertical_datum="NAP", reference_elevation=info["reference_elevation"],
                        reference_note=info["reference_status"])
        defaults.update(config_data)
        config_data = defaults
        metadata = json.loads((DATA / "demo_metadata.json").read_text())
        metadata["source_kind"] = "raster_cell_centres"
    settings = AnalysisConfig.parse(config_data)
    if settings.reference_mode == "profile" and demo:
        raise AnalysisError("profile_points_required")
    if demo and sounding is not None:
        raise AnalysisError("preprocess_coordinates")
    if demo:
        # Validate types first, then prevent relabelling authoritative metadata.
        check_demo_coordinates(settings.crs, settings.vertical_datum, settings.z_convention, info["crs"])
    result_id = uuid.uuid4().hex
    folder = RUNS / result_id
    folder.mkdir(parents=True)
    owner = getattr(request.state, "result_owner", None)
    input_dir = folder / "inputs" if owner else folder
    try:
        input_dir.mkdir(exist_ok=True)
        if demo:
            survey_path = DATA / "demo_current.csv"
        elif survey is not None:
            survey_path = save_upload(survey, input_dir, "input_survey", limit_mb=MAX_SURVEY_MB)
        else:
            raise AnalysisError("invalid_csv")
        reference_path = save_upload(reference, input_dir, "input_reference") if reference else None
        if demo and reference_path is None and settings.reference_mode == "file":
            if settings.reference_type != "design":
                raise AnalysisError("invalid_reference")
            reference_path = DATA / "demo_reference.csv"
        boundary_path = save_upload(boundary, input_dir, "input_boundary") if boundary else (DATA / "demo_boundary.geojson" if demo else None)
        sounding_path = save_sounding(sounding, input_dir)
        sonar_path = save_upload(sonar_support, input_dir, "sonar_support") if sonar_support else None
        result = analyze(survey_path, reference_path, boundary_path, settings, folder, metadata, sounding_path, sonar_path)
        exports = {"summary": "summary.json", "bundle": "bundle.zip"}
        names = ["summary.json"]
        if "summary" in result:
            names += ["cells.csv", "points.csv", "bed.tif", "reference.tif", "difference.tif"]
            exports.update(cells="cells.csv", points="points.csv", geotiff="difference.tif")
            if (folder / "fragments.csv").is_file():
                names.append("fragments.csv")
                exports["fragments"] = "fragments.csv"
        if "profile" in result:
            names += ["comparison.csv", "reference_xyz.csv"]
            exports.update(comparison="comparison.csv", design="reference_xyz.csv")
        with zipfile.ZipFile(folder / "bundle.zip", "w", zipfile.ZIP_DEFLATED) as bundle:
            for name in names:
                bundle.write(folder / name, arcname=name)
            if sonar_path is not None:
                bundle.write(sonar_path, arcname="observed-swath.geojson")
            for path in sorted(folder.glob("*_kriging_*.tif")):
                bundle.write(path, arcname=path.name)
        result["id"] = result_id
        result["exports"] = {key: f"/api/results/{result_id}/{name}" for key, name in exports.items()}
        if owner:
            (folder / ".owner").write_text(owner)
        return result
    except AnalysisError:
        if owner:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception:
        if owner:
            shutil.rmtree(folder, ignore_errors=True)
            logging.error("Hosted analysis failed")
        else:
            logging.exception("Analysis failed")
        return JSONResponse(status_code=500, content={"error": {"code": "processing_failed", "params": {}}})
    finally:
        if owner:
            shutil.rmtree(input_dir, ignore_errors=True)



@app.get("/api/results/{result_id}/{filename}")
def export_result(request: Request, result_id: str, filename: str):
    allowed = {"summary.json", "cells.csv", "points.csv", "bed.tif", "reference.tif", "difference.tif",
               "comparison.csv", "reference_xyz.csv", "fragments.csv", "bundle.zip"}
    allowed.update(f"{role}_kriging_{kind}.tif" for role in ["bed", "reference"] for kind in ["variance", "standard_error"])
    if len(result_id) != 32 or any(c not in "0123456789abcdef" for c in result_id) or filename not in allowed:
        return JSONResponse(status_code=404, content={"error": {"code": "not_found", "params": {}}})
    path = RUNS / result_id / filename
    owner = getattr(request.state, "result_owner", None)
    owned = path.parent / ".owner"
    if not path.is_file() or (owner and (not owned.is_file() or owned.read_text() != owner)):
        return JSONResponse(status_code=404, content={"error": {"code": "not_found", "params": {}}})
    return FileResponse(path, filename=filename)
