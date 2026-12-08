# ROS bag acoustic point clouds

Open **Review a ROS bag recording**, select one bag folder and inspect it. Expand **Acoustic point cloud**. Use the selected frame time or enter seconds from the first recorded message. **Sample and beam indices** displays the closest ping within half a second. It needs no calibration and has no metric export.

**Sonar fan, metres** produces one calibrated ping. **Local survey window, metres** combines pings from the requested interval, up to 10 seconds. Choose a verified calibration JSON for that recording, then build the cloud. Each export contains a binary PLY and provenance JSON. The app samples plotted points independently of the export. Colour uses a fixed logarithmic scale to reveal faint echoes. Hover to read original intensity. Adjust minimum intensity or the sample row stride to manage density.

## Calibration JSON

Supply these fields using measurements or verified device calibration for the actual recording.

| Key | Meaning |
| --- | --- |
| recording | The recording prefix displayed in EASE, such as the folder name without the numbered split suffix |
| verified | Set to true once the recording's active settings and mapping have been checked |
| source | Where the calibration and corresponding active settings were obtained |
| operating_mode | Verified sonar mode |
| configured_range_m | Active sonar range in metres |
| row_ranges_m | One nonnegative slant range per original image row, in recorded row order |
| beam_angles_deg | One signed beam angle per original image column, in recorded column order |
| pose | Additional input for a merged survey window |

The sonar axes are +X along the centre beam, +Y toward the positive angle side of the fan, and +Z given by the right-hand rule. Angles start from +X toward +Y. Confirm which physical side of the boat corresponds to increasing column index. A number of rows or a nominal field of view alone does not establish a bin mapping.

### Pose for a merged window

Give pose as an object with the following keys.

| Key | Meaning |
| --- | --- |
| source | Provenance for measured mounting geometry, pose origin and verified timing |
| sonar_offset_frd_m | Pixhawk to sonar acoustic origin in metres, with positive axes forward, right and down |
| gps_offset_frd_m | Pixhawk to GNSS antenna reference point in the same frame and units |
| sonar_to_body_frd | Proper 3×3 rotation matrix that maps sonar axes into boat forward, right and down. Its columns are the sonar's +X, +Y, +Z directions expressed in boat coordinates. |
| odometry_origin | pixhawk if positions already refer to the Pixhawk, or gps_antenna if the positions refer to the antenna |
| sonar_header_to_pose_s | Verified offset added to the sonar header stamp to match acquisition time on the VehicleOdometry timestamp_sample clock |
| max_pose_gap_s | Maximum accepted interval between samples used to interpolate position and attitude, up to 1 s |

EASE uses NED VehicleOdometry and outputs local east, north and up relative to the PX4 origin. It interpolates position linearly and attitude using quaternion SLERP. It subtracts the antenna lever arm only when the position refers to that antenna. It requires time-bracketing poses, rejects gaps above the configured limit, and avoids joining across PX4 origin or attitude resets. The receipt-time query includes two seconds of padding for matching poses. At most 128 pings and 250,000 accepted points may be processed per request. Thresholding and row sampling are recorded.

The reconstruction places returns in the nominal fan plane. A return can originate out of that plane, and echoes may come from vegetation, banks or objects. The export can support inspection and calibration. Bed selection and checking against independent depth measurements are later steps. A local height has no NAP datum.

## Export and command line

The binary little-endian PLY contains x, y, z, range in metres, zero-based beam and sample indices, original uint8 intensity and exact original header seconds and nanoseconds. The sidecar includes the recording, source part and SQLite row IDs, bag receipt and sonar header stamps, calibration, assumptions and rejected-ping counts.

From the repo root, after ./setup.sh:

    PYTHONPATH=. .venv/bin/python scripts/rosbag_cloud.py /path/to/recording --config /path/to/request.json --output /path/to/returns.zip

The request JSON contains mode (index, sonar or survey), start_s, and optionally duration_s, min_intensity, sample_stride and calibration. Use a .json output for an unscaled preview. Use a .zip output for a calibrated cloud. The application preserves the input bags.

Run python scripts/make_browser_fixtures.py to generate a synthetic ROS bag and the matching calibration JSON under qa/pages/fixtures. The synthetic files provide a complete example and only apply to that fixture.

[Sonoptix ECHO integration guide](https://bluerobotics.com/wp-content/uploads/2025/05/SONOPTIX_ECHO_SDK_Integration_Guide_v1.pdf) · [PX4 frame conventions](https://docs.px4.io/main/en/ros2/user_guide#ros-2-px4-frame-conventions)
