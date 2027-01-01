import errno
import shutil
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from reowork import ffmpeg, tracker


def test_windows_saved_paths_are_searched_after_stale_process_path(monkeypatch, tmp_path):
    monkeypatch.delenv("REOWORK_FFMPEG", raising=False)
    monkeypatch.setenv("PATH", "old-process-path")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "User AppData"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    registry = SimpleNamespace(
        HKEY_LOCAL_MACHINE="machine",
        HKEY_CURRENT_USER="user",
        OpenKey=lambda hive, key: nullcontext(hive),
        QueryValueEx=lambda hive, name: (f"saved-{hive}-path", 2),
        ExpandEnvironmentStrings=lambda value: value,
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(ffmpeg.sys, "platform", "win32")
    calls = []

    def which(command, path=None):
        calls.append((command, path))
        return "C:/FFmpeg/bin/ffmpeg.exe" if path else None

    monkeypatch.setattr(ffmpeg.shutil, "which", which)
    assert ffmpeg.find_ffmpeg() == "C:/FFmpeg/bin/ffmpeg.exe"
    assert calls[0] == ("ffmpeg", None)
    searched = calls[1][1]
    for path in (
        "old-process-path",
        "saved-machine-path",
        "saved-user-path",
        str(tmp_path / "User AppData/Microsoft/WinGet/Links"),
        str(tmp_path / "Program Files/WinGet/Links"),
    ):
        assert path in searched


def test_explicit_ffmpeg_override_wins_and_invalid_override_does_not_fall_back(monkeypatch):
    configured = "C:/Video Tools/ffmpeg.exe"
    monkeypatch.setenv("REOWORK_FFMPEG", configured)
    calls = []

    def which(command):
        calls.append(command)
        return configured

    monkeypatch.setattr(ffmpeg.shutil, "which", which)
    assert ffmpeg.find_ffmpeg() == configured
    assert calls == [configured]
    monkeypatch.setattr(ffmpeg.shutil, "which", lambda command: None)
    with pytest.raises(RuntimeError, match="REOWORK_FFMPEG does not point"):
        ffmpeg.find_ffmpeg()


def test_missing_ffmpeg_has_actionable_windows_install_instructions(monkeypatch):
    monkeypatch.delenv("REOWORK_FFMPEG", raising=False)
    monkeypatch.setattr(ffmpeg.sys, "platform", "darwin")
    monkeypatch.setattr(ffmpeg.shutil, "which", lambda command: None)
    with pytest.raises(RuntimeError, match="winget install --id Gyan.FFmpeg"):
        ffmpeg.find_ffmpeg()


def test_encoding_check_reports_missing_libx264_and_cleans_up(monkeypatch):
    monkeypatch.setattr(ffmpeg, "find_ffmpeg", lambda: "ffmpeg")
    destinations = []

    def fail(command, **kwargs):
        destinations.append(Path(command[-1]))
        assert kwargs["input"] == bytes(16 * 16 * 3)
        assert command[command.index("-c:v") + 1] == "libx264"
        return subprocess.CompletedProcess(command, 1, stderr=b"Unknown encoder 'libx264'")

    monkeypatch.setattr(ffmpeg.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="Unknown encoder 'libx264'"):
        ffmpeg.check_ffmpeg()
    assert not destinations[0].parent.exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_diagnostic_really_encodes_h264_with_explicit_executable_override(monkeypatch):
    executable = shutil.which("ffmpeg")
    monkeypatch.setenv("REOWORK_FFMPEG", executable)
    assert ffmpeg.check_ffmpeg() == executable


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_mp4_input_in_folder_with_spaces_can_be_tracked(service, settings, clip, monkeypatch):
    executable = shutil.which("ffmpeg")
    monkeypatch.setenv("REOWORK_FFMPEG", executable)
    directory = settings.workspace / "Video uploads"
    directory.mkdir()
    source = directory / "camera clip.mp4"
    subprocess.run(
        [
            executable,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(clip),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    job = service.wait(service.submit("video", source)["id"])
    assert job["result"]["frame_count"] == 10
    assert job["result"]["tracks"]
    assert (settings.output / job["id"] / "annotated.mp4").stat().st_size > 0


def test_windows_invalid_argument_pipe_failure_preserves_encoder_diagnostics(
    monkeypatch, clip, detector, tmp_path
):
    class ClosedPipe:
        closed = False

        def write(self, data):
            raise OSError(errno.EINVAL, "Invalid argument")

        def close(self):
            raise BrokenPipeError(errno.EPIPE, "Broken pipe")

    class FailedEncoder:
        def __init__(self, command, **kwargs):
            self.stdin = ClosedPipe()
            self.returncode = 1
            kwargs["stderr"].write(b"Unknown encoder 'libx264'")

        def wait(self, timeout=None):
            return self.returncode

        def poll(self):
            return self.returncode

    monkeypatch.setattr(tracker, "find_ffmpeg", lambda: "ffmpeg.exe")
    monkeypatch.setattr(tracker.subprocess, "Popen", FailedEncoder)
    destination = tmp_path / "annotated.mp4"
    with pytest.raises(RuntimeError, match="Unknown encoder 'libx264'"):
        tracker.track_video(clip, destination, detector, lambda value, stage: None)
    assert not destination.exists()
    assert not destination.with_suffix(".partial.mp4").exists()


def test_unrelated_detector_io_error_is_not_mislabeled_as_encoder_failure(
    monkeypatch, clip, detector, tmp_path
):
    class Encoder:
        stdin = SimpleNamespace(closed=True)

        def __init__(self, *args, **kwargs):
            pass

        def poll(self):
            return 0

    def fail(frame):
        raise OSError(errno.EINVAL, "detector input failed")

    monkeypatch.setattr(tracker, "find_ffmpeg", lambda: "ffmpeg.exe")
    monkeypatch.setattr(tracker.subprocess, "Popen", Encoder)
    monkeypatch.setattr(detector, "track", fail)
    with pytest.raises(OSError, match="detector input failed"):
        tracker.track_video(clip, tmp_path / "annotated.mp4", detector, lambda value, stage: None)


def test_encoder_command_supports_nvenc_and_auto_fallback(monkeypatch, tmp_path):
    cmd = ffmpeg.encoder_command("ffmpeg", 64, 64, 10, tmp_path / "out.mp4", encoder="h264_nvenc")
    assert cmd[cmd.index("-c:v") + 1] == "h264_nvenc"
    assert "-cq" in cmd

    def fail_nvenc(executable, encoder):
        if encoder == "h264_nvenc":
            raise RuntimeError("No NVENC device")

    monkeypatch.setattr(ffmpeg, "_test_encode", fail_nvenc)
    assert ffmpeg.resolve_video_encoder("libx264", "ffmpeg") == "libx264"
    assert ffmpeg.resolve_video_encoder("auto", "ffmpeg") == "libx264"
    with pytest.raises(RuntimeError, match="No NVENC device"):
        ffmpeg.resolve_video_encoder("nvenc", "ffmpeg")


@pytest.mark.parametrize("preference", ["nvenc", "auto"])
def test_nvenc_probe_uses_a_frame_large_enough_for_hardware(monkeypatch, preference):
    def encode(command, **kwargs):
        assert command[command.index("-c:v") + 1] == "h264_nvenc"
        width, height = map(int, command[command.index("-video_size") + 1].split("x"))
        assert len(kwargs["input"]) == width * height * 3
        if width < 145:
            return subprocess.CompletedProcess(
                command, 1, stderr=b"Frame Dimension less than the minimum supported value"
            )
        Path(command[-1]).write_bytes(b"encoded")
        return subprocess.CompletedProcess(command, 0, stderr=b"")

    monkeypatch.setattr(ffmpeg.subprocess, "run", encode)
    assert ffmpeg.resolve_video_encoder(preference, "ffmpeg") == "h264_nvenc"
