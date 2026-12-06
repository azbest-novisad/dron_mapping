# DJI telemetry synchronization

Run with the package installed and FFprobe on PATH. Supply the original MP4,
its SRT sidecar, and an already decrypted UTF-8 Flight Record CSV.

```powershell
python -m drone_mapping.telemetry_sync `
  --video 'path/to/recording.mp4' `
  --srt 'path/to/recording.srt' `
  --flight-csv 'path/to/flight.csv' `
  --output 'outputs/private/clip-sync'
```

Use a new output directory. Inside a repository it must be a subdirectory of
`outputs/private/`. Keep original files outside the repository or in
`data/raw/`. Both reports are private. They contain timing and location
information. The command works offline with an already decrypted file and
requires FFprobe as its only external executable.

Pass `--frames-manifest 'outputs/clip/manifest.json'` to use the extraction
manifest's filenames and requested seek times. Source filename, byte size, and
duration must match the video. The command reads the extraction manifest and
writes a separate `telemetry_manifest.json`. Without an extraction manifest,
`--every-seconds` and `--max-frames` use the same seek planner as extraction.
Average FPS is descriptive metadata, and all targets use seconds on the MP4
timeline. Actual decoded presentation timestamps can differ from seek times.

## Alignment and quality

The CSV requires `CUSTOM.dateTime`, `CAMERA.isVideo`, the OSD position and
height columns, and OSD and GIMBAL yaw, pitch, and roll. Telemetry cells can be
empty. Missing, nonfinite, or invalid measurements are recorded as unavailable.
The epoch placeholder is discarded. A complete monotonic `OSD.flyTime` series
is preferred when present. Otherwise the tool uses ordered zoned timestamps.
The original CSV timestamps and SRT timecodes are retained.

Each run of `CAMERA.isVideo=true` proposes a start. Incomplete boundary
transitions are retained and penalized. Candidate scores sum duration error,
available time, GPS and relative-height comparisons, and coverage penalties.
`--recording-start` adds a zoned timestamp as evidence for ranking. SRT
timestamps with a timezone also contribute. A timezone-free SRT timestamp
is preserved in the report and excluded from time comparisons. The scores and
warning thresholds are heuristics. Even the best candidate remains provisional.

`sync_report.json` includes the ranked intervals, measurement counts, median
absolute and maximum errors, and GPS and height differences by SRT cue.
Signed height differences are CSV minus SRT. The SRT parser supports both DJI
GPS tuples with an `H …m` field and labeled latitude, longitude and relative
altitude. SRT coordinates rounded to four decimal places are coarse comparison
measurements. Clock reversals, missing SRT coverage, ambiguous candidates and
poor agreement are reported as warnings.

New reports include the CSV line pairs, elapsed times, wall-clock delta and
relation to the selected recording interval for each timestamp reversal.

The telemetry manifest records the CSV samples bracketing each seek time.
`--max-gap` limits the full bracket width (default 0.5 s). Missing brackets
produce a null flight sample. Individual missing values remain null. Angular
fields use shortest-arc interpolation. The coordinates describe the aircraft.
Camera pose and observed object location remain unset. The tool preserves DJI
gimbal angles in their source convention, including roll near −90°.

To validate camera orientation, use frames with independently measured control
points and camera calibration. Verify the axes, signs, reference frames and
mount rotation by comparing projected control points across several frames.

## Local camera GIS preview

For editing roof outlines and saving GIS links, see the
[Drone Annotation Workspace v3 operator guide](DRONE_ANNOTATION_WORKSPACE.md).

```powershell
python -m drone_mapping.camera_gis_preview `
  --manifest 'outputs/private/flight/telemetry_manifest.json' `
  --video 'data/raw/DJI_0001.MP4' `
  --objects 'data/raw/buildings.geojson'
```

Open the URL printed by the server (default `http://127.0.0.1:8766/`). Stop
with Ctrl+C. The preview loads an adjacent `sync_report.json` automatically.
Use `--report` to specify another report. Omit `--video` or `--objects` for a
telemetry-only preview. All file arguments accept quoted Windows paths.

Click a time point or use the slider, **Previous**, or **Next** to update
the synchronized telemetry and frame. FFmpeg on PATH decodes a JPEG at the
requested seek time from the original MP4. Actual frame timing is limited by
the video's frame timestamps and the accuracy of the DJI synchronization.
Missing GPS leaves a break in the path while the video time remains selectable.
Keep private layers, videos and sync output under ignored paths such as
`data/raw/` and `outputs/private/`.

Repeat `--objects` for multiple GeoJSON FeatureCollections. The preview
draws Polygon and MultiPolygon features with holes. Select a building by
clicking it or focusing it and pressing Enter or Space. Coordinates default
to WGS 84 longitude/latitude. A legacy named GeoJSON CRS is reprojected
automatically. Use `--objects-crs EPSG:32634` to override the source CRS for
all layers. Pan by dragging, zoom around the cursor with the mouse wheel,
and use **Fit all** to include the flight, buildings and any loaded imagery.
The north-up local equirectangular map approximation is suited to short
flights. See the [workspace guide](DRONE_ANNOTATION_WORKSPACE.md) for local
orthophoto formats and launch commands.

The aircraft yaw arrow assumes clockwise yaw from north. DJI gimbal angles
retain the source convention and can be interpolated by synchronization.
The separate experimental heading assumes gimbal yaw is absolute and
clockwise from true north. Verify the reference frame, axes and signs, mount
alignment, and camera calibration against independently surveyed control
points before using the orientation for geographic projection.

The server listens on `127.0.0.1` and serves a fixed set of UI routes and
numbered JPEG frames. The source files stay on disk and no JPEG files are
written. Older synchronization reports may lack row-level reversal details.
