"""Write a local EASE review report for a ROS 2 recording directory."""
import argparse
import json
from pathlib import Path

from ease_volume.core import AnalysisError
from ease_volume.rosbag import inspect_recording


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path, help="Directory holding one recording's .db3 parts")
    parser.add_argument("--output", type=Path, required=True, help="Local JSON report to write")
    args = parser.parse_args()
    if not args.recording.is_dir():
        parser.error("Choose one recording directory, not the parent of several recordings.")
    files = sorted(p for p in args.recording.iterdir() if p.suffix == ".db3" or p.name == "metadata.yaml")
    try:
        report = inspect_recording(files)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, allow_nan=False, indent=2)
            output.write("\n")
    except (AnalysisError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{report['recording']}: {len(report['parts'])} parts, {report['message_count']} messages")
    print(f"Decoded sonar frames: {report['decoded_counts'].get('/sonar_raw', 0)}")
    print(f"Local report: {args.output}")


if __name__ == "__main__":
    main()
