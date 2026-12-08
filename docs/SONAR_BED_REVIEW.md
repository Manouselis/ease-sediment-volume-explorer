# From ROS bag to a bed-volume scenario

1. Choose one **ROS bag recording** folder. Select **Find bed returns for volume** to process the whole recording. Open **Recording, calibration and filters** for a short window or to change the distance band.
2. Use **Review section** and **Review ping** to check candidates on the sonar image and in 3D. Open **Exclude or restore returns** to remove individual beams or whole pings.
3. Select **Accept reviewed bed and set reference**. The app prepares the reviewed bed and coverage for the selected recording. The same step enables the XYZ and report downloads.
4. Enter a flat reference elevation in the displayed height datum. For a standard design, first supply a surveyed NAP height tie and its source under the bed review. Then enter the applicable profile, its signed design water level and its alignment. Select **Survey across the canal** with supplied endpoints for a profile volume, or **Single survey track** for an elevation comparison. **Processing settings** contains the surface-generation method and its controls.

## Picker and coordinates

The picker searches the original image, one range trace per beam. It takes the strongest peak within the gate if its intensity is sufficient and at least three digital counts above the gate median. A peak at the gate edge or a second peak more than two bins away at 90% or more of the main peak is excluded. A candidate needs range agreement with an adjacent beam and an adjacent ping. A skipped ping or a receipt-time gap over 0.6 seconds breaks continuity. A rejected observation is left unpicked.

The defaults of 0.08 to 0.60 m for range and 0.08 m for continuity target the short, shallow Volkspark segment. The strong band in that recording is a candidate acoustic interface. The picker cannot identify material or measure its underside. The known mounting, navigation and timing assumptions in the [point-cloud guide](SONAR_CLOUD.md) still apply. The out-of-plane angle remains an assumption.

For volume handoff, the GNSS anchor and local ENU coordinates are converted through WGS84 geocentric coordinates to RD New horizontally with PROJ. The flat local-height option preserves the original local up. The height tie adds a user-supplied NAP elevation for the local zero of the selected recording or window. This assumes a constant vertical tie over the analysed reach. It supplies neither a geoid transformation nor an independent check. Without the GNSS anchor the app can review and export local points for inspection. The CSV and report identify the coordinate frame, height reference, ranges, beam and ping IDs, operator exclusions and calibration. The calculation bundle records the handoff settings.

## Volume and coverage

Each swath patch requires four accepted points in neighbouring beams of consecutive pings less than or equal to 0.6 seconds apart. Invalid patches and excessive edges are discarded. The volume engine intersects this footprint with its existing coverage and reference limits. Missing pings and missing beams create gaps. The computation can report insufficient coverage even when individual bed points are present. An available track comparison is an elevation profile.

Results from candidate bed picks are scenarios. Above-design material is potential dredging material. The actual sediment layer requires an identified underside. Use independent depth observations to check the selected interface and the survey geometry before treating the output as bathymetry. [SIKB dredging volume guidance](https://www.sikb.nl/documenten/richtlijn-baggervolumebepalingen-v2-1/download/bestand/14896/)

Short bed-review windows are capped at 30 seconds and 160 pings. Select **Whole recording** to process all the parts of one recording with a single RTK-fixed origin. **Review section** pages through the pings. The analysis uses all retained sections. Before interpolation, it keeps one representative sounding per spacing cell, starting at the requested spacing. If the point budget is exceeded, the spacing doubles until the result fits. The swath uses 2 cm support cells fully covered by the underlying reviewed picks before thinning. This conservatively trims partial edge cells and preserves gaps. Thin strips narrower than a support cell can disappear from the reported area. EASE intersects the swath with the selected reference and the existing coverage constraints. RTK gaps and attitude resets break swath adjacency. For a profile, reference endpoints still limit the comparison to the declared straight reach.

**Describe this reference** is optional. The result still records the reference geometry, elevation or file, and the declared coordinate metadata. Use the note for any source or assumption you want in the results.

## Reproduce the checks

Run `python -m pytest -q tests/test_sonar_bed.py tests/test_sonar_run.py`. The tests compare the acoustic CSV to the binary PLY, exercise the synthetic bag picker and check a 4 m² swath with a 1 m difference against both a flat reference and the flat bed of L8. An intentional ping gap is outside the swath. The reference checks keep local up distinct from NAP. The Pages browser smoke test finishes both synthetic reference routes using the same UI.
