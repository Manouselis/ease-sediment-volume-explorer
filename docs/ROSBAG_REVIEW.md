# Review a ROS bag recording

1. Open EASE and expand **Review a ROS bag recording** under **Measured waterbed**.
2. Select one recording folder. You can also select its numbered .db3 files and optional metadata.yaml together.
3. Click **Inspect recording**. Review the split gaps, decoded frame count, sonar intensity images and GPS track. Download the JSON report for file hashes, topic counts, timestamp diagnostics and exclusions.
4. When you have calibrated, georeferenced bed elevations, upload the XYZ through **Measured waterbed**. Select a reference that uses the same height datum and choose the matching track or area workflow.

The reviewer accepts completed, uncompressed ROS 2 Humble SQLite3 bags with CDR messages. It supports up to 32 numbered parts and 1 GiB per recording. A new numbered recording directory belongs to a separate recording even when it came from the same field test. With metadata, EASE checks the exact file list and total message count. Without metadata, it checks that the files share a recording prefix, start with part 0 and are contiguous in chronological order. Bring metadata when available to catch missing final parts.

The web explorer reads the files in its local browser worker. The localhost app temporarily copies the selected files while reading them and removes those copies after the request. The JSON report can contain coordinates and sonar images. Keep survey reports in your local project data folder.

## What the recording can establish

The EASE boat publishes Sonoptix ECHO return strength as a ROS Image. Under the reviewed wrapper layout, a frame with blank encoding describes one byte per sample. Columns are beam indices and rows are sample indices. The viewer samples up to three recorded frames from the beginning, middle and end. Its fixed logarithmic colour scale reveals faint echoes. Hover to see the recorded intensity on the original 0–255 scale. A brightness maximum can describe a strong echo from several kinds of target.

The GPS preview projects reported navigation fixes into RD New (EPSG:28992) and draws up to 2,500 samples. It preserves receipt time for review and keeps receiver MSL and ellipsoidal height statistics separate. It does not merge receiver fixes with sonar returns or assign NAP heights. The JSON distinguishes bag receipt timestamps, image header timestamps, PX4 publication and sample timestamps, and receiver UTC. The offsets are diagnostic observations. A timestamp numerically close to the receipt time does not establish hardware synchronisation.

A bed reconstruction needs a calibrated method for selecting bed returns and resolving their elevation angles, a measured sonar-to-navigation transform, trustworthy ping timing, and a traceable vertical datum. The ECHO's vertical beam width alone supplies a range of possible directions. Its RTSP image does not identify the elevation direction of each return. Obtain independently checked bed elevations before using the existing volume calculation.

A standard design profile needs a profile code, signed design water level and an alignment in the same CRS. Use corrected data across the canal for an area calculation. EASE can compare a single track along the design but needs cross-canal coverage for volume. Results above a design describe potential dredging material.

## Command line

From the repository root, after running ./setup.sh:

    PYTHONPATH=. .venv/bin/python scripts/inspect_rosbag.py /path/to/recording --output /path/to/review.json

No ROS daemon or live boat connection is needed. The reviewer uses the CDR/type parts of the [rosbags library](https://pypi.org/project/rosbags/) and the public [PX4 message definitions](https://github.com/PX4/px4_msgs/tree/86d8239e962f6939e05c3737784f60c02fa884db). The bundled files retain the PX4 BSD 3-Clause licence. For the image geometry and stream format, see the [Sonoptix ECHO integration guide](https://bluerobotics.com/wp-content/uploads/2025/05/SONOPTIX_ECHO_SDK_Integration_Guide_v1.pdf) and [sensor specifications](https://sonoptix.com/specifications).
