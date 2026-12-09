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

Each swath patch requires four accepted points in neighbouring beams of consecutive pings less than or equal to 0.6 seconds apart. EASE carries the final retained ping into the next processing section. Missing pings, missing beams, invalid patches, excessive edges and attitude resets break the swath. An available track comparison is an elevation profile.

For whole recordings, EASE unions overlapping patches inside 4 m tiles. Each calculation cell uses the actual polygon intersection with the swath, bed and reference limits and any study boundary. Adjacent tile pieces are rejoined within the cell. Even swaths narrower than the former 2 cm mask can contribute. A cell can contain several disconnected fragments. EASE samples each fragment at its area centroid or a point inside it, then totals positive and negative volumes separately. Volume remains a numerical approximation to the interpolated bed, especially around triangle boundaries and where the two surfaces cross.

The full result ZIP contains `observed-swath.geojson` with pre-intersection candidate coverage and `fragments.csv` with individual sample heights, geometric and accepted areas and exclusions. Use the fragment rows to reproduce above and below volumes. Each cell raster shows an area-weighted value over its accepted fragments. Complex views may display a subset of the clipped triangles and report the displayed area. The 3D scale only affects the display.

Results from candidate bed picks are scenarios. Above-design material is potential dredging material. The actual sediment layer requires an identified underside. Use independent depth observations to check the selected interface and the survey geometry before treating the output as bathymetry. [SIKB dredging volume guidance](https://www.sikb.nl/documenten/richtlijn-baggervolumebepalingen-v2-1/download/bestand/14896/)

Short bed-review windows are capped at 30 seconds and 160 pings. Select **Whole recording** to process one recording with a single RTK-fixed origin. **Review section** pages through the pings. EASE builds coverage before thinning the soundings used to interpolate heights. If the point budget is exceeded, the analysis spacing doubles until it fits. Reference endpoints still limit a profile comparison to the declared straight reach.

### Settings for shallow sonar recordings

When accepting a whole recording with a picker far range up to 0.60 m, EASE starts at a **0.20 m calculation grid** if the grid control is still at its standard default. You can edit it in **Processing settings**. In the Volkspark check, 0.20 m and 0.10 m recovered essentially the same area and gave similar volume below the flat test reference. The small volume above the reference remained grid-sensitive. At the 0.20 m grid, changing the analysis spacing from 0.05 m to 0.025 m used about 2.5 times as many points and made little difference to the tested area or volume. The 3 m triangle limit and existing picker thresholds remain available for other surveys. These values are starting settings for this recording setup, with field validation still required.

Exact polygon processing can take longer and produces larger exports. The generated swath uses the 25 MiB analysis support-file limit. Auto vertical exaggeration is capped at 5× in the clipped 3D view.

**Describe this reference** is optional. The result still records the reference geometry, elevation or file, and the declared coordinate metadata. Use the note for any source or assumption you want in the results.

## Reproduce the checks

Run `python -m pytest -q tests/test_sonar_bed.py tests/test_sonar_run.py`. The tests compare the acoustic CSV to the binary PLY, exercise the synthetic bag picker and check a 4 m² swath with a 1 m difference against both a flat reference and the flat bed of L8. An intentional ping gap is outside the swath. The reference checks keep local up distinct from NAP. The Pages browser smoke test finishes both synthetic reference routes using the same UI.
