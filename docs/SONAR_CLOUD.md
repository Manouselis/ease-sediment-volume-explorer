# ROS bag acoustic point clouds

Choose a folder under **ROS bag recording**. Select **Build point cloud** to process the whole recording using the EASE Sonoptix ECHO preset. Open **Recording, calibration and filters** to switch to a six-second short window or a single ping, supply a custom calibration JSON, or adjust the minimum intensity and sample stride.

**Sample and beam indices** displays the closest ping within half a second. It needs no calibration and has no metric export. **Sonar fan, metres** produces one calibrated ping. **Local survey window, metres** combines pings in the selected scope. A short point-cloud window supports up to 10 seconds. Use the start time or choose a sonar frame in **GPS track, sonar frames and recording details** and select **Use selected frame time**.

The GPS plot shows the full recording in RD New and highlights the selected time coverage. The 3D preview shows the local coordinates in metres and the boat positions of accepted pings. Colour uses a fixed logarithmic scale to reveal faint echoes. Hover to read original intensity.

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

### Experimental reconstruction

**Allow experimental calibration** is on by default in the app. It allows the preset or a custom file with `verified` set to `false`. Turn it off to require verified calibration. The preset assumes 6 m, 404 × 256 images from `sonar_link`, uniform bins and beams, 0° out of plane, the measured EASE mounting offsets, nominal −90° pitch and zero acquisition latency. Data must match the layout and frame. These checks cannot identify all changes to sonar settings. The app and PLY identify experimental results for inspection. Both calibration paths produce acoustic point clouds, with independent bed identification and validation required for bathymetry.

Provide either the explicit `row_ranges_m` and `beam_angles_deg` arrays, or a `uniform_fan` object as a compact experimental model. Keep `configured_range_m` at the outer range used in the model.

| Optional key | Meaning |
| --- | --- |
| uniform_fan.rows and .columns | Exact dimensions of the decoded image |
| uniform_fan.near_range_m | Inner edge of the range interval, default 0 m |
| uniform_fan.row_offset_bins | Fraction into each equally spaced range bin, default 0. Use 0.5 for bin centres. |
| uniform_fan.horizontal_fov_deg | Full fan width in degrees. The equally spaced beam centres are half a beam inside the edges. |
| uniform_fan.reverse_columns | Reverse beam-angle order, default false |
| assumed_elevation_deg | Fixed angle out of the fan plane toward sonar +Z, default 0°. Changing it is useful for sensitivity checks. |
| nominal_vertical_fov_deg | Optional full vertical aperture. The assumed angle must lie within half of this aperture on either side. |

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
| sonar_header_to_pose_s | Signed clock adjustment added to the sonar header stamp to align with the VehicleOdometry timestamp_sample clock. For older verified files that omit latency, this retains its original role as the complete timing correction. |
| acquisition_latency_s | Time from acoustic acquisition to the sonar header timestamp, in seconds. A positive value moves the pose query earlier. Required explicitly for experimental merging. Enter zero only as a documented assumption or verified value. |
| max_pose_gap_s | Maximum accepted interval between samples used to interpolate position and attitude, up to 1 s |
| position_source | `vehicle_odometry` uses PX4 position and attitude. Experimental `gnss_utc` uses RTK-fixed GNSS antenna positions and PX4 attitude. Select `gps_antenna` as the origin for the latter. |
| max_gnss_gap_s | Maximum gap between RTK-fixed positions, up to 2 s. Applies only to `gnss_utc`. Defaults to 0.5 s. |

EASE uses NED VehicleOdometry and outputs local east, north and up relative to the PX4 origin. It interpolates position linearly and attitude using quaternion SLERP. It subtracts the antenna lever arm only when the position refers to that antenna. It requires time-bracketing poses, rejects gaps above the configured limit, and avoids joining across PX4 origin or attitude resets. The receipt-time query includes two seconds of padding for matching poses. At most 128 pings and 250,000 accepted points may be processed per request. Thresholding and row sampling are recorded.

Use the GNSS option when the fused position is unsuitable and the recording contains RTK-fixed positions with receiver UTC. This option assumes the sonar header is on the same UTC basis. EASE converts one receiver’s WGS84 positions to local east, north and up using the first eligible fix at or after the window start as the origin. It checks UTC against bag receipt, rejects gaps or missing fixes, and applies the antenna-to-sonar lever arm using the interpolated PX4 attitude. Check the GNSS track and the boat’s orientation independently. The export records the local anchor and timing assumptions.

For the ECHO ROS wrapper, the image header is assigned after the video read. The query time is the header plus clock adjustment minus acquisition latency. The recorded receipt delay after the image header cannot establish the acquisition latency. With the default angle, returns are placed in the nominal fan plane. The original intensity image leaves each return’s out-of-plane angle unknown. Echoes may come from vegetation, banks or objects. A local height is relative to the PX4 origin. A comparison in NAP needs separate vertical control.

## Export and command line

Under **Recording scope**, choose **Whole recording** for the selected survey recording. Processing reads the numbered parts in bounded time chunks and ties them to one RTK-fixed origin. The preview samples up to 15,000 points. **Download whole-recording PLY and report** saves all retained acoustic coordinates in one PLY inside a ZIP. Short-window ZIPs also include CSV. If a cloud exceeds the 15-million-point whole-recording budget, adjust the intensity threshold or sample row stride. The original bags stay local.

The binary little-endian PLY contains x, y, z, range in metres, zero-based beam and sample indices, original uint8 intensity and exact original header seconds and nanoseconds. The short-window ZIP also includes `acoustic_returns_xyz.csv` with the original XYZ columns in metres. Its marker column tells the survey importer these rows are acoustic echoes. The sidecar includes the recording, source part and SQLite row IDs, bag receipt and sonar header stamps, calibration, assumptions and rejected-ping counts. To turn selected returns into a survey, use [bed review](SONAR_BED_REVIEW.md).

From the repo root, after ./setup.sh:

    PYTHONPATH=. .venv/bin/python scripts/rosbag_cloud.py /path/to/recording --config /path/to/request.json --output /path/to/returns.zip

The request JSON contains mode (index, sonar or survey), start_s, and optionally duration_s, min_intensity, sample_stride and calibration. Set `allow_experimental` to `true` to use provisional calibration from the command line. Use a .json output for an unscaled preview. Use a .zip output for a metric cloud. The application preserves the input bags.

Run python scripts/make_browser_fixtures.py to generate a synthetic ROS bag and the matching calibration JSON under qa/pages/fixtures. The synthetic files provide a complete example and only apply to that fixture.

[Sonoptix ECHO integration guide](https://bluerobotics.com/wp-content/uploads/2025/05/SONOPTIX_ECHO_SDK_Integration_Guide_v1.pdf) · [PX4 frame conventions](https://docs.px4.io/main/en/ros2/user_guide#ros-2-px4-frame-conventions)
