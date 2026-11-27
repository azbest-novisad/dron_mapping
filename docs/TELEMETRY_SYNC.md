# DJI telemetry synchronization

Run with the package installed and FFprobe on PATH. Supply the original MP4,
its SRT sidecar, and an already decrypted UTF-8 Flight Record CSV.

```powershell
python -m drone_mapping.telemetry_sync `
  --video 'C:\private\clip.MP4' `
  --srt 'C:\private\clip.srt' `
  --flight-csv 'C:\private\flight.csv' `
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

```powershell
python -m drone_mapping.camera_gis_preview `
  --manifest 'outputs/private/rokov_potok_0858_1s/telemetry_manifest.json' `
  --report 'outputs/private/rokov_potok_0858_1s/sync_report.json'
```

Open the URL printed by the server (default `http://127.0.0.1:8766/`). Stop
with Ctrl+C. The report flag is optional when `sync_report.json` sits next to
the manifest. Both flags accept quoted Windows paths with spaces.

Click a dot or use the timeline to inspect a requested video seek time. Pan
by dragging the map, zoom with the map buttons and use **Fit route** to reset
the view. Missing GPS leaves a break in the path, and the timeline still
includes that time. The map uses a north-up local equirectangular
approximation suited to short flights. It works without a basemap or network
services. The aircraft yaw arrow assumes clockwise yaw from north. The
gimbal values retain the source convention and can be interpolated by
synchronization. Camera heading, camera footprint and roof geometry require
validated rotation conventions and calibration.

The preview reads the two input files and serves the display data on
loopback. It does not serve the input files themselves. It preserves warnings
from older reports, which may lack row-level reversal details. Rerun
synchronization into a new private directory to add those details.
