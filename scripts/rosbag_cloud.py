"""Build an EASE acoustic-return preview or calibrated export from one ROS recording."""
import argparse
import base64
import json
from pathlib import Path

from ease_volume.core import AnalysisError
from ease_volume.sonar_cloud import build_cloud, cloud_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--config", type=Path, required=True, help="Cloud request as JSON")
    parser.add_argument("--output", type=Path, required=True, help="ZIP for metric export or JSON for an index preview")
    args = parser.parse_args()
    try:
        config = cloud_request(args.config.read_text(encoding="utf-8"))
        files = [p for p in args.recording.iterdir() if p.suffix == ".db3" or p.name == "metadata.yaml"]
        result = build_cloud(files, config)
        if args.output.suffix == ".zip" and result["bundle"]:
            content = base64.b64decode(result["bundle"])
        elif args.output.suffix == ".json" and config.mode == "index":
            content = (json.dumps(result, indent=2, allow_nan=False) + "\n").encode()
        else:
            parser.error("Choose JSON for an index preview or ZIP for a calibrated cloud with accepted points.")
        with args.output.open("xb") as target:
            target.write(content)
    except (AnalysisError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{result['report']['point_count']} acoustic returns · {result['report']['frame']} · {args.output}")


if __name__ == "__main__":
    main()
