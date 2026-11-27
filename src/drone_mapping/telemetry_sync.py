"""Synchronize local DJI flight records with video seek times."""
from __future__ import annotations

import argparse
from bisect import bisect_left
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
import json
import math
from pathlib import Path
import re
from statistics import median
import subprocess
from tempfile import TemporaryDirectory

from .frame_extract import _probe, planned_positions


FIELDS = {
    "latitude": "OSD.latitude", "longitude": "OSD.longitude",
    "relative_height": "OSD.height", "altitude": "OSD.altitude",
    **{f"{group}_{axis}": f"{prefix}.{axis}"
       for group, prefix in (("aircraft", "OSD"), ("gimbal", "GIMBAL"))
       for axis in ("yaw", "pitch", "roll")},
}
ANGLES = {field for field in FIELDS if field.startswith(("aircraft_", "gimbal_"))}
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
CUE_TIME = r"\d{2,}:\d{2}:\d{2}[,.]\d{3}"
CUE = re.compile(rf"(?m)^\s*(\d+)[ \t]*\n({CUE_TIME})[ \t]+-->[ \t]+({CUE_TIME})[^\n]*$")
GPS = re.compile(rf"GPS\s*\(\s*({NUMBER})\s*,\s*({NUMBER})(?:\s*,[^)]*)?\)", re.I)
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Sample:
    time: datetime
    raw_time: str
    line: int
    recording: bool | None
    values: dict[str, float | None]
    fly_time: float | None


@dataclass(frozen=True)
class Cue:
    index: int
    start: float
    end: float
    raw_start: str
    raw_end: str
    raw_time: str | None
    latitude: float | None
    longitude: float | None
    relative_height: float | None


@dataclass(frozen=True)
class Interval:
    start: int
    stop: int
    complete: bool


def number(value: str | None) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def coordinates(lat: float | None, lon: float | None) -> tuple[float | None, float | None]:
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        if (lat, lon) != (0, 0):
            return lat, lon
    return None, None


def zoned(value: str) -> datetime:
    time = datetime.fromisoformat(value)
    if time.utcoffset() is None:
        raise ValueError("Timestamp requires a UTC offset")
    return time


def read_flight_record(path: Path) -> tuple[list[Sample], dict]:
    samples = []
    discarded_epoch = 0
    missing = dict.fromkeys(FIELDS, 0)
    unknown_recording = 0
    clock_reversals = 0
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        headers = reader.fieldnames or []
        required = {"CUSTOM.dateTime", "CAMERA.isVideo", *FIELDS.values()}
        if not required.issubset(headers) or len(set(headers)) != len(headers):
            raise ValueError("Flight CSV is missing required columns or has duplicate headers")
        for row in reader:
            line = reader.line_num
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Flight CSV row has an invalid column count at line {line}")
            raw_time = row["CUSTOM.dateTime"].strip()
            try:
                time = zoned(raw_time)
            except ValueError:
                raise ValueError(f"Invalid Flight CSV timestamp at line {line}") from None
            if time <= EPOCH:
                discarded_epoch += 1
                continue
            if samples and time < samples[-1].time:
                clock_reversals += 1
            values = {key: number(row[column]) for key, column in FIELDS.items()}
            values["latitude"], values["longitude"] = coordinates(
                values["latitude"], values["longitude"]
            )
            for key, value in values.items():
                missing[key] += value is None
            recording = {"true": True, "false": False, "1": True, "0": False}.get(
                row["CAMERA.isVideo"].strip().lower()
            )
            unknown_recording += recording is None
            samples.append(Sample(time, raw_time, line, recording, values, number(row.get("OSD.flyTime"))))
    if not samples:
        raise ValueError("Flight CSV contains no usable timestamps")
    return samples, {"sample_count": len(samples), "discarded_epoch_rows": discarded_epoch,
                     "missing_or_invalid_fields": missing, "unknown_recording_rows": unknown_recording,
                     "timestamp_reversals": clock_reversals}


def flight_clock(samples: list[Sample], quality: dict) -> tuple[list[float], str]:
    elapsed = [sample.fly_time for sample in samples if sample.fly_time is not None]
    if (len(elapsed) == len(samples) and elapsed[-1] > elapsed[0]
            and all(start <= end for start, end in zip(elapsed, elapsed[1:]))):
        return [round(value - elapsed[0], 6) for value in elapsed], "OSD.flyTime"
    if quality["timestamp_reversals"]:
        raise ValueError("Flight timestamps decrease and no usable monotonic OSD.flyTime is available")
    return [(sample.time - samples[0].time).total_seconds() for sample in samples], "CUSTOM.dateTime"


def cue_seconds(value: str) -> float:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    if int(minutes) >= 60 or float(seconds) >= 60:
        raise ValueError("Invalid SRT timecode")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def read_srt(path: Path) -> list[Cue]:
    content = path.read_text(encoding="utf-8-sig")
    headers = list(CUE.finditer(content))
    if content.strip() and (not headers or len(headers) != content.count("-->")):
        raise ValueError("Invalid SRT cue header")
    cues = []
    for index, header in enumerate(headers):
        cue_id, raw_start, raw_end = header.groups()
        start, end = cue_seconds(raw_start), cue_seconds(raw_end)
        if end <= start or (cues and start < cues[-1].start):
            raise ValueError("Invalid SRT cue order or duration")
        next_start = headers[index + 1].start() if index + 1 < len(headers) else len(content)
        body = content[header.end():next_start]
        gps = GPS.search(body)
        lat = re.search(rf"\blatitude\s*:\s*({NUMBER})", body, re.I)
        lon = re.search(rf"\blongitude\s*:\s*({NUMBER})", body, re.I)
        if gps:
            lon, lat = gps[1], gps[2]
        else:
            lat, lon = lat[1] if lat else None, lon[1] if lon else None
        lat, lon = coordinates(number(lat), number(lon))
        height = re.search(rf"\b(?:rel_alt|relative_height|relative_altitude|height)\s*:\s*({NUMBER})",
                           body, re.I)
        if height is None:
            height = re.search(rf"\bH[ \t]+({NUMBER})[ \t]*m\b(?!/)", body, re.I)
        stamp = STAMP.search(body)
        cues.append(Cue(int(cue_id), start, end, raw_start, raw_end,
                        stamp[0] if stamp else None, lat, lon, number(height[1]) if height else None))
    return cues


def probe_video(path: Path, executable: str) -> tuple[float, float]:
    payload = json.loads(_probe(path, executable, "-select_streams", "v:0", "-show_entries",
                                "format=duration:stream=avg_frame_rate", "-of", "json"))
    try:
        duration = float(payload["format"]["duration"])
        fps = float(Fraction(payload["streams"][0]["avg_frame_rate"]))
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        raise ValueError("FFprobe did not provide video duration and average FPS") from None
    if not all(math.isfinite(value) and value > 0 for value in (duration, fps)):
        raise ValueError("Invalid video duration or average FPS")
    return duration, fps


def recording_intervals(samples: list[Sample]) -> list[Interval]:
    intervals = []
    start = None
    for index, sample in enumerate(samples):
        if sample.recording is True:
            if start is None:
                start = index
        elif start is not None:
            complete = start > 0 and samples[start - 1].recording is False and sample.recording is False
            stop = index if sample.recording is False else index - 1
            intervals.append(Interval(start, stop, complete))
            start = None
    if start is not None:
        intervals.append(Interval(start, len(samples) - 1, False))
    return intervals


def timestamp_reversal_details(samples: list[Sample], times: list[float],
                               candidate: dict | None) -> list[dict]:
    details = []
    for index, (previous, current) in enumerate(zip(samples, samples[1:]), start=1):
        if current.time >= previous.time:
            continue
        relation = "NO_SELECTED_INTERVAL"
        if candidate is not None:
            first, last = candidate["start_source_line"], candidate["end_source_line"]
            if current.line < first:
                relation = "BEFORE"
            elif previous.line >= last:
                relation = "AFTER"
            elif current.line == first:
                relation = "AT_START"
            else:
                relation = "WITHIN"
        details.append({
            "source_lines": [previous.line, current.line],
            "flight_elapsed_seconds": [times[index - 1], times[index]],
            "wall_clock_delta_seconds": (current.time - previous.time).total_seconds(),
            "selected_interval_relation": relation,
        })
    return details


def interpolate(samples: list[Sample], times: list[float], target: float, max_gap: float) -> dict | None:
    right = bisect_left(times, target)
    if right < len(times) and math.isclose(times[right], target, rel_tol=0, abs_tol=1e-7):
        left = right
    elif right and math.isclose(times[right - 1], target, rel_tol=0, abs_tol=1e-7):
        left = right = right - 1
    elif 0 < right < len(times) and times[right] - times[right - 1] <= max_gap:
        left = right - 1
    else:
        return None
    gap = times[right] - times[left]
    fraction = (target - times[left]) / gap if gap else 0.0
    values = {}
    for field, a in samples[left].values.items():
        b = samples[right].values[field]
        if a is None or b is None:
            values[field] = None
        elif left == right:
            values[field] = a
        elif field in ANGLES or field == "longitude":
            delta = (b - a + 180) % 360 - 180
            values[field] = (a + fraction * delta + 180) % 360 - 180
        else:
            values[field] = (1 - fraction) * a + fraction * b
    return {"values": values, "method": "linear_shortest_arc" if gap else "exact_sample",
            "target_flight_elapsed_seconds": target,
            "source_timestamps": [samples[i].raw_time for i in (left, right)],
            "source_lines": [samples[i].line for i in (left, right)], "bracket_gap_seconds": gap}


def gps_distance(lat: float, lon: float, other_lat: float, other_lon: float) -> float:
    a, b = math.radians(lat), math.radians(other_lat)
    d = math.radians(other_lon - lon)
    term = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(d / 2) ** 2
    return 12_742_000 * math.asin(math.sqrt(min(1.0, max(0.0, term))))


def summarize(values: list[float], expected: int) -> dict:
    return {"count": len(values), "expected": expected, "median_signed": median(values) if values else None,
            "median_absolute": median(map(abs, values)) if values else None,
            "max_absolute": max(map(abs, values), default=None)}


def rank(samples: list[Sample], times: list[float], cues: list[Cue], duration: float,
         max_gap: float, hypothesis: datetime | None) -> list[dict]:
    anchors = []
    for cue in cues:
        if cue.raw_time:
            try:
                anchors.append((cue.start, zoned(cue.raw_time)))
            except ValueError:
                pass
    candidates = []
    for interval in recording_intervals(samples):
        start, stop = interval.start, interval.stop
        offset = times[start]
        duration_error = times[stop] - offset - duration
        clock = [(samples[start].time - stamp).total_seconds() + seconds for seconds, stamp in anchors]
        hypothesis_error = (samples[start].time - hypothesis).total_seconds() if hypothesis is not None else None
        if hypothesis_error is not None:
            clock.append(hypothesis_error)
        gps, heights = [], []
        for cue in cues:
            match = interpolate(samples, times, offset + cue.start, max_gap)
            if match is None or offset + cue.start > times[stop]:
                continue
            values = match["values"]
            if cue.latitude is not None and values["latitude"] is not None:
                gps.append(gps_distance(cue.latitude, cue.longitude, values["latitude"], values["longitude"]))
            if cue.relative_height is not None and values["relative_height"] is not None:
                heights.append(values["relative_height"] - cue.relative_height)
        metrics = {
            "time_seconds": summarize(clock, len(anchors) + (hypothesis is not None)),
            "gps_meters": summarize(gps, sum(cue.latitude is not None for cue in cues)),
            "relative_height_meters": summarize(heights, sum(cue.relative_height is not None for cue in cues)),
        }
        score = abs(duration_error) / 1.0 + (0 if interval.complete else 2)
        for key, scale in (("time_seconds", 2), ("gps_meters", 20), ("relative_height_meters", 2)):
            metric = metrics[key]
            if metric["expected"]:
                score += 2 * (1 - metric["count"] / metric["expected"])
            if metric["count"]:
                score += metric["median_absolute"] / scale
        candidates.append({
            "start_source_line": samples[start].line, "end_source_line": samples[stop].line,
            "start_timestamp": samples[start].raw_time, "end_timestamp": samples[stop].raw_time,
            "start_offset_seconds": offset, "end_offset_seconds": times[stop],
            "duration_seconds": times[stop] - offset,
            "wall_clock_duration_seconds": (samples[stop].time - samples[start].time).total_seconds(),
            "start_hypothesis_error_seconds": hypothesis_error,
            "duration_error_seconds": duration_error, "complete": interval.complete,
            "residuals": metrics, "score": score,
        })
    return sorted(candidates, key=lambda candidate: candidate["score"])


def frame_targets(video: Path, duration: float, manifest_path: Path | None,
                  interval: float, maximum: int) -> list[dict]:
    if manifest_path is None:
        return [{"requested_seek_seconds": seconds}
                for seconds in planned_positions(duration, interval, maximum)]
    if manifest_path.name != "manifest.json" or manifest_path.resolve().name != "manifest.json":
        raise ValueError("Expected an extraction manifest named manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    try:
        source_duration = float(manifest["source_duration_seconds"])
        if (manifest["source_filename"] != video.name
                or manifest["source_size_bytes"] != video.stat().st_size
                or not math.isclose(source_duration, duration, rel_tol=0, abs_tol=0.05)):
            raise ValueError("Extraction manifest does not match the video")
        frames = manifest["frames"]
        if not isinstance(frames, list) or not frames:
            raise ValueError("Extraction manifest has no frames")
        targets = []
        for frame in frames:
            filename = frame["filename"]
            seconds = frame["requested_seek_seconds"]
            if (not isinstance(filename, str) or not filename.lower().endswith(".jpg")
                    or any(separator in filename for separator in ("/", "\\", ":"))
                    or isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                    or not 0 <= seconds < duration):
                raise ValueError("Invalid extraction frame entry")
            targets.append({"filename": filename, "requested_seek_seconds": seconds})
        return targets
    except (KeyError, TypeError, OverflowError):
        raise ValueError("Invalid extraction manifest") from None


def selected_match(samples: list[Sample], times: list[float], candidate: dict | None,
                   seconds: float, max_gap: float) -> dict | None:
    if candidate is None:
        return None
    target = candidate["start_offset_seconds"] + seconds
    if target > candidate["end_offset_seconds"] + 1e-7:
        return None
    return interpolate(samples, times, target, max_gap)


def reliability(candidates: list[dict], cues: list[Cue], duration: float) -> list[str]:
    warnings = []
    if not cues:
        warnings.append("SRT_CUES_MISSING")
    else:
        covered_until = 0.0
        for cue in cues:
            if cue.start > covered_until + 0.05:
                warnings.append("SRT_TIMELINE_GAPS")
                break
            covered_until = max(covered_until, cue.end)
        if covered_until < duration - 0.05 and "SRT_TIMELINE_GAPS" not in warnings:
            warnings.append("SRT_TIMELINE_GAPS")
    if not candidates:
        return warnings + ["NO_RECORDING_INTERVAL"]
    best = candidates[0]
    if not best["complete"]:
        warnings.append("INCOMPLETE_RECORDING_INTERVAL")
    if abs(best["duration_error_seconds"]) > 1:
        warnings.append("DURATION_MISMATCH")
    if len(candidates) > 1 and candidates[1]["score"] - best["score"] <= 0.5:
        warnings.append("AMBIGUOUS_RECORDING_INTERVAL")
    metrics = best["residuals"]
    if all(metrics[key]["count"] == 0 for key in ("gps_meters", "relative_height_meters")):
        warnings.append("NO_INDEPENDENT_POSITION_OR_HEIGHT_CHECK")
    for key, limit, warning in (
        ("time_seconds", 2, "TIMESTAMP_MISMATCH"),
        ("gps_meters", 20, "GPS_MISMATCH"),
        ("relative_height_meters", 2, "HEIGHT_MISMATCH"),
    ):
        metric = metrics[key]
        if metric["count"] and metric["median_absolute"] > limit:
            warnings.append(warning)
        if metric["expected"] and metric["count"] * 2 < metric["expected"]:
            warnings.append(f"LOW_{key.upper()}_COVERAGE")
    return warnings


def synchronize(video: Path, srt: Path, flight_csv: Path, *,
                frames_manifest: Path | None = None, recording_start: datetime | None = None,
                max_gap: float = 0.5, ffprobe: str = "ffprobe", every_seconds: float = 10,
                max_frames: int = 60) -> tuple[dict, dict]:
    for path, suffix in ((video, ".mp4"), (srt, ".srt"), (flight_csv, ".csv")):
        if (path.suffix.lower() != suffix or path.resolve().suffix.lower() != suffix
                or not path.is_file()):
            raise ValueError(f"Expected an existing {suffix} input file")
    if not math.isfinite(max_gap) or max_gap <= 0:
        raise ValueError("Max gap must be positive and finite")
    if recording_start is not None and recording_start.utcoffset() is None:
        raise ValueError("Recording start requires a UTC offset")
    duration, fps = probe_video(video, ffprobe)
    targets = frame_targets(video, duration, frames_manifest, every_seconds, max_frames)
    cues = read_srt(srt)
    samples, quality = read_flight_record(flight_csv)
    times, clock_source = flight_clock(samples, quality)
    usable_cues = [cue for cue in cues if cue.start < duration]
    candidates = rank(samples, times, usable_cues, duration, max_gap, recording_start)
    best = candidates[0] if candidates else None
    warnings = reliability(candidates, usable_cues, duration)
    if quality["timestamp_reversals"]:
        warnings.append("FLIGHT_TIMESTAMP_REVERSALS")
    if any(cue.end > duration + 0.05 for cue in cues):
        warnings.append("SRT_EXTENDS_BEYOND_VIDEO")
    for target in targets:
        target["flight_sample"] = selected_match(samples, times, best,
                                                 target["requested_seek_seconds"], max_gap)
    unmatched = sum(target["flight_sample"] is None for target in targets)
    if unmatched:
        warnings.append("FRAME_TELEMETRY_GAPS")
    cue_checks = []
    for cue in cues:
        match = selected_match(samples, times, best, cue.start, max_gap) if cue.start < duration else None
        values = match["values"] if match else {}
        height = values.get("relative_height")
        gps = None
        if cue.latitude is not None and values.get("latitude") is not None:
            gps = gps_distance(cue.latitude, cue.longitude, values["latitude"], values["longitude"])
        cue_checks.append({
            "index": cue.index, "start_timecode": cue.raw_start, "end_timecode": cue.raw_end,
            "recorded_timestamp": cue.raw_time, "video_seconds": cue.start,
            "source_timestamps": match["source_timestamps"] if match else [],
            "gps_difference_meters": gps,
            "relative_height_difference_meters": (
                height - cue.relative_height if height is not None and cue.relative_height is not None else None
            ),
        })
    common = {"schema_version": 1, "scope": "LOCAL_ONLY_DO_NOT_PUBLISH"}
    manifest = {
        **common, "source_filename": video.name, "video_duration_seconds": duration, "average_fps": fps,
        "alignment_status": "PROVISIONAL_WITH_WARNINGS" if warnings else "PROVISIONAL",
        "frame_time_basis": "REQUESTED_SEEK_SECONDS",
        "position_basis": "AIRCRAFT_FLIGHT_RECORD",
        "angle_basis": "DJI_FLIGHT_RECORD_CONVENTION_UNVERIFIED",
        "camera_pose": None, "observed_object_position": None, "frames": targets,
    }
    report = {
        **common, "warnings": warnings, "flight_csv_quality": quality,
        "flight_clock_origin": samples[0].raw_time,
        "flight_clock_source": clock_source,
        "timestamp_reversal_details": timestamp_reversal_details(samples, times, best),
        "recording_start_hypothesis": recording_start.isoformat() if recording_start else None,
        "max_interpolation_gap_seconds": max_gap, "unmatched_frames": unmatched,
        "selected_candidate_index": 0 if best else None, "ranked_candidates": candidates,
        "srt_cue_checks": cue_checks,
    }
    return manifest, report


def validate_output(path: Path) -> Path:
    destination = path.resolve()
    for root in destination.parents:
        if (root / ".git").exists():
            private = root / "outputs" / "private"
            if not destination.is_relative_to(private) or destination == private:
                raise ValueError("Use a new subdirectory under outputs/private or outside the repository")
            break
    if destination.exists():
        raise FileExistsError("Private output directory already exists")
    return destination


def write_results(destination: Path, manifest: dict, report: dict) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".telemetry-", dir=destination.parent) as staging:
        bundle = Path(staging) / "bundle"
        bundle.mkdir()
        for filename, payload in (("telemetry_manifest.json", manifest), ("sync_report.json", report)):
            (bundle / filename).write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n",
                                           encoding="utf-8")
        if destination.exists():
            raise FileExistsError("Private output directory already exists")
        bundle.rename(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description="Synchronize private DJI telemetry locally")
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--srt", required=True, type=Path)
    parser.add_argument("--flight-csv", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New private output directory")
    parser.add_argument("--frames-manifest", type=Path, help="Existing frame extraction manifest.json")
    parser.add_argument("--recording-start", type=zoned, help="Candidate start hypothesis with UTC offset")
    parser.add_argument("--max-gap", type=float, default=0.5)
    parser.add_argument("--every-seconds", type=float, default=10)
    parser.add_argument("--max-frames", type=int, default=60)
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    try:
        destination = validate_output(args.output)
        manifest, report = synchronize(
            args.video, args.srt, args.flight_csv, frames_manifest=args.frames_manifest,
            recording_start=args.recording_start, max_gap=args.max_gap, ffprobe=args.ffprobe,
            every_seconds=args.every_seconds, max_frames=args.max_frames,
        )
        write_results(destination, manifest, report)
    except json.JSONDecodeError:
        parser.error("Invalid JSON metadata")
    except UnicodeError:
        parser.error("Inputs must use UTF-8")
    except csv.Error:
        parser.error("Invalid Flight CSV format")
    except FileExistsError:
        parser.error("Private output directory already exists")
    except (OSError, subprocess.SubprocessError):
        parser.error("Could not read inputs, run FFprobe, or write private outputs")
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Processed {len(manifest['frames'])} frame targets. Private reports saved.")
    for warning in report["warnings"]:
        print(f"WARNING: {warning}")


if __name__ == "__main__":
    main()
