import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path, PureWindowsPath
import sys

import pytest

from drone_mapping import telemetry_sync as sync


START = datetime(2000, 1, 1, tzinfo=timezone.utc)
HEADERS = ["CUSTOM.dateTime", "CAMERA.isVideo", *sync.FIELDS.values(),
           "RECOVER.rcSerial", "DJI_API_KEY", "private_address"]


def write_flight(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADERS)
        for seconds, recording, height, yaw in rows:
            stamp = (START + timedelta(seconds=seconds)).isoformat() if seconds is not None else (
                "1970-01-01T00:00:00+00:00")
            writer.writerow([stamp, recording, "10.1", "20.2", height, 100, yaw, 0, 0,
                             0, 0, -90, "SERIAL_SENTINEL", "KEY_SENTINEL", "ADDRESS_SENTINEL"])


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    folder = tmp_path / "rogan pilot"
    folder.mkdir()
    video = folder / "clip with spaces.MP4"
    video.touch()
    srt = folder / "clip info.srt"
    srt.write_text(
        "7\n00:00:00,000 --> 00:00:01,000\n[latitude: 10.1] [longitude: 20.2] [rel_alt: 12]\n\n"
        "25\n00:00:01.000 --> 00:00:02.000\nGPS (20.2, 10.1, 0), H 12m, H.S 3m/s\n",
        encoding="utf-8-sig",
    )
    flight = folder / "flight report.csv"
    rows = [(None, True, 77, 0), (0, False, 55, 0), (1, True, 55, 0),
            (2, True, 55, 0), (3, False, 55, 0), (4, True, 12, -179),
            (5, True, 12, 179), (6, False, 12, 177)]
    write_flight(flight, rows)
    monkeypatch.setattr(sync, "probe_video", lambda *_: (2.0, 29.97))
    return video, srt, flight


def test_windows_ffprobe_args_preserve_spaces(monkeypatch):
    video = PureWindowsPath(r"H:\private folder\video file.MP4")
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return type("Result", (), {"stdout": '{"format":{"duration":"2"},'
                     '"streams":[{"avg_frame_rate":"30000/1001"}]}'})()

    monkeypatch.setattr(sync.subprocess, "run", fake_run)
    assert sync.probe_video(video, r"C:\My Tools\ffprobe.exe") == (2, 30000 / 1001)
    assert calls[0][0] == r"C:\My Tools\ffprobe.exe"
    assert calls[0][-1] == str(video)


def test_rank_intervals_and_interpolate_seek_time(inputs):
    manifest, report = sync.synchronize(*inputs, every_seconds=1, max_gap=1)
    best, wrong = report["ranked_candidates"]
    assert best["start_offset_seconds"] == 4
    assert best["residuals"]["relative_height_meters"]["median_signed"] == 0
    assert best["residuals"]["relative_height_meters"]["count"] == 2
    assert wrong["residuals"]["relative_height_meters"]["median_signed"] == 43
    assert report["flight_csv_quality"]["discarded_epoch_rows"] == 1
    assert report["warnings"] == []
    assert [cue["index"] for cue in report["srt_cue_checks"]] == [7, 25]
    first = manifest["frames"][0]
    assert first["requested_seek_seconds"] == 0.5
    assert first["flight_sample"]["bracket_gap_seconds"] == 1
    assert abs(first["flight_sample"]["values"]["aircraft_yaw"]) == 180
    assert manifest["average_fps"] == 29.97


def test_timestamp_hypothesis_remains_provisional_when_wrong(inputs):
    manifest, report = sync.synchronize(*inputs, max_gap=1,
                                        recording_start=START + timedelta(seconds=90))
    assert "TIMESTAMP_MISMATCH" in report["warnings"]
    assert manifest["alignment_status"] == "PROVISIONAL_WITH_WARNINGS"


def test_timestamps_distinguish_same_duration_recordings(inputs):
    _, srt, flight = inputs
    write_flight(flight, [(0, False, 12, 0), (1, True, 12, 0), (2, True, 12, 0),
                          (3, False, 12, 0), (4, True, 12, 0), (5, True, 12, 0),
                          (6, False, 12, 0)])
    srt.write_text("8\n00:00:00,000 --> 00:00:02,000\n2000-01-01T00:00:04Z\n",
                   encoding="utf-8")
    _, report = sync.synchronize(*inputs)
    assert report["ranked_candidates"][0]["start_offset_seconds"] == 4
    assert report["srt_cue_checks"][0]["recorded_timestamp"] == "2000-01-01T00:00:04Z"


def test_missing_cues_and_wide_sample_gaps(inputs):
    inputs[1].write_text("", encoding="utf-8")
    manifest, report = sync.synchronize(*inputs, every_seconds=1, max_gap=0.5)
    assert {"SRT_CUES_MISSING", "AMBIGUOUS_RECORDING_INTERVAL", "FRAME_TELEMETRY_GAPS"} <= set(
        report["warnings"])
    assert all(frame["flight_sample"] is None for frame in manifest["frames"])


def test_noncontiguous_srt_has_warning(inputs):
    inputs[1].write_text("8\n00:00:01,000 --> 00:00:02,000\n[rel_alt: 12]\n", encoding="utf-8")
    _, report = sync.synchronize(*inputs)
    assert "SRT_TIMELINE_GAPS" in report["warnings"]


def test_flight_clock_handles_wall_clock_reversal(inputs):
    flight = inputs[2]
    with flight.open(encoding="utf-8-sig", newline="") as stream:
        headers, *rows = list(csv.reader(stream))
    rows[3][0] = START.isoformat()
    with flight.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([*headers, "OSD.flyTime"])
        writer.writerows([*row, index / 2] for index, row in enumerate(rows))
    samples, quality = sync.read_flight_record(flight)
    times, source = sync.flight_clock(samples, quality)
    assert source == "OSD.flyTime"
    assert quality["timestamp_reversals"] == 1
    assert times[:3] == [0, 0.5, 1]
    _, report = sync.synchronize(*inputs)
    selected = report["ranked_candidates"][report["selected_candidate_index"]]
    assert "FLIGHT_TIMESTAMP_REVERSALS" in report["warnings"]
    previous, current = samples[1:3]
    assert report["timestamp_reversal_details"] == [{
        "source_lines": [previous.line, current.line],
        "flight_elapsed_seconds": [0.5, 1],
        "wall_clock_delta_seconds": (current.time - previous.time).total_seconds(),
        "selected_interval_relation": "BEFORE",
    }]
    assert current.line < selected["start_source_line"]


def test_empty_invalid_fields_and_bad_csv(inputs):
    flight = inputs[2]
    write_flight(flight, [(0, False, "", "NaN"), (1, "", "bad", 9)])
    contents = flight.read_text(encoding="utf-8-sig").replace("10.1", "91")
    flight.write_text(contents, encoding="utf-8")
    rows, quality = sync.read_flight_record(flight)
    assert rows[0].values["latitude"] is None
    assert rows[0].values["aircraft_yaw"] is None
    assert quality["missing_or_invalid_fields"]["relative_height"] == 2
    assert quality["unknown_recording_rows"] == 1
    with flight.open("a", encoding="utf-8") as output:
        output.write("bad,incomplete\n")
    with pytest.raises(ValueError, match="column count"):
        sync.read_flight_record(flight)
    flight.write_text("CUSTOM.dateTime,CAMERA.isVideo\n", encoding="utf-8")
    with pytest.raises(ValueError, match="required columns"):
        sync.read_flight_record(flight)


def test_manifest_link_is_read_only_and_cli_displays_no_private_values(inputs, monkeypatch, capsys):
    video, srt, flight = inputs
    root = video.parent
    (root / ".git").mkdir()
    existing = root / "manifest.json"
    legacy = {"source_filename": video.name, "source_size_bytes": 0, "source_duration_seconds": 2,
              "frames": [{"filename": "frame.jpg", "requested_seek_seconds": 1,
                          "manual_kml_match": "ADDRESS_SENTINEL"}]}
    existing.write_text(json.dumps(legacy), encoding="utf-8")
    output = root / "outputs" / "private" / "clip result"
    monkeypatch.setattr(sys, "argv", ["tool", "--video", str(video), "--srt", str(srt),
                                    "--flight-csv", str(flight), "--frames-manifest", str(existing),
                                    "--output", str(output)])
    sync.main()
    console = capsys.readouterr().out
    telemetry = (output / "telemetry_manifest.json").read_text(encoding="utf-8")
    report = (output / "sync_report.json").read_text(encoding="utf-8")
    assert json.loads(telemetry)["frames"][0]["filename"] == "frame.jpg"
    assert json.loads(existing.read_text(encoding="utf-8")) == legacy
    for secret in ("SERIAL_SENTINEL", "KEY_SENTINEL", "ADDRESS_SENTINEL"):
        assert secret not in telemetry + report + console
    assert "10.1" not in console and "20.2" not in console and video.name not in console
    with pytest.raises(ValueError, match="outputs/private"):
        sync.validate_output(root / "public")
    with pytest.raises(FileExistsError):
        sync.validate_output(output)
