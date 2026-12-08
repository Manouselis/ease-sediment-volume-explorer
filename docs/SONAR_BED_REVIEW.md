# From ROS bag to a bed-volume scenario

1. Inspect one recording under **Review a ROS bag recording**. In the point-cloud controls select **Local survey window, metres**, the start time, and the calibration for this rig.
2. Expand **Review candidate bed returns**. Set a window up to 30 seconds. Set the near and far distance from the sonar and the maximum range change allowed between neighbours. Click **Find candidate bed returns**.
3. Use **Review ping** to inspect the marks on the intensity image and the same points in 3D. Click a pick or use the beam selector to exclude or restore it. Use the ping button to remove or restore an entire frame. Confirm the review, then download the reviewed XYZ and its report or choose **Use reviewed bed for analysis**.
4. Enter a flat reference elevation in the displayed height datum and describe its source. For a standard design profile, supply a surveyed NAP tie and the source of the independent depth check in bed review first. Then choose the applicable profile, its signed design water level and its alignment. Select **Survey across the canal** with supplied endpoints for a profile volume, or **Single survey track** with that coverage. Run the existing TIN or Kriging calculation.

## Picker and coordinates

The picker searches the original image, one range trace per beam. It takes the strongest peak within the gate if its intensity is sufficient and at least three digital counts above the gate median. A peak at the gate edge or a second peak more than two bins away at 90% or more of the main peak is excluded. A candidate needs range agreement with an adjacent beam and an adjacent ping. A skipped ping or a receipt-time gap over 0.6 seconds breaks continuity. A rejected observation is left unpicked.

The defaults of 0.08 to 0.60 m for range and 0.08 m for continuity target the short, shallow Volkspark segment. The strong band in that recording is a candidate acoustic interface. The picker cannot identify material or measure its underside. The known mounting, navigation and timing assumptions in the [point-cloud guide](SONAR_CLOUD.md) still apply. The out-of-plane angle remains an assumption.

For volume handoff, the GNSS anchor and local ENU coordinates are converted through WGS84 geocentric coordinates to RD New horizontally with PROJ. The flat local-height option preserves the original local up. The height tie adds a user-supplied NAP elevation for the local zero of the **current window**. This assumes a constant vertical tie over that short reach. It supplies neither a geoid transformation nor an independent check. Without the GNSS anchor the app can review and export local points for inspection. The CSV and report identify the coordinate frame, height reference, ranges, beam and ping IDs, operator exclusions and calibration. The calculation bundle records the handoff settings.

## Volume and coverage

Each swath patch requires four accepted points in neighbouring beams of consecutive pings less than or equal to 0.6 seconds apart. Invalid patches and excessive edges are discarded. The volume engine intersects this footprint with its existing coverage and reference limits. Missing pings and missing beams create gaps. The computation can report insufficient coverage even when individual bed points are present. An available track comparison is an elevation profile.

Results from candidate bed picks are scenarios. Above-design material is potential dredging material. The actual sediment layer requires an identified underside. Use independent depth observations to check the selected interface and the survey geometry before treating the output as bathymetry. [SIKB dredging volume guidance](https://www.sikb.nl/documenten/richtlijn-baggervolumebepalingen-v2-1/download/bestand/14896/)

The bed-review window is capped at 30 seconds and 160 pings. It processes picked returns directly without building the raw echo cloud. Whole-recording acoustic cloud export remains a separate future option. It would need a stable origin across chunks and bounded browser writes.

## Reproduce the checks

Run `python -m pytest -q tests/test_sonar_bed.py`. The tests compare the acoustic CSV to the binary PLY, exercise the synthetic bag picker and check a 4 m² swath with a 1 m difference against both a flat reference and the flat bed of L8. An intentional ping gap is outside the swath. The reference checks keep local up distinct from NAP. The Pages browser smoke test finishes both synthetic reference routes using the same UI.
