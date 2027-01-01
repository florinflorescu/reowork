import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def windows_search_path() -> str:
    import winreg

    paths = [os.environ.get("PATH", "")]
    for hive, key in (
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                value, _ = winreg.QueryValueEx(handle, "Path")
        except FileNotFoundError:
            continue
        paths.append(winreg.ExpandEnvironmentStrings(value))
    for variable, relative in (
        ("LOCALAPPDATA", ("Microsoft", "WinGet", "Links")),
        ("ProgramFiles", ("WinGet", "Links")),
    ):
        if root := os.environ.get(variable):
            paths.append(str(Path(root).joinpath(*relative)))
    return os.pathsep.join(paths)


def find_ffmpeg() -> str:
    configured = os.environ.get("REOWORK_FFMPEG")
    if configured:
        executable = shutil.which(os.path.expandvars(os.path.expanduser(configured)))
        if executable is None:
            raise RuntimeError(
                "REOWORK_FFMPEG does not point to an executable. "
                "Set it to the full path of ffmpeg.exe (without surrounding quotes)."
            )
        return executable
    executable = shutil.which("ffmpeg")
    if executable is None and sys.platform == "win32":
        executable = shutil.which("ffmpeg", path=windows_search_path())
    if executable is None:
        raise RuntimeError(
            "FFmpeg is required for video analysis and snapshot clips. On Windows run: "
            "winget install --id Gyan.FFmpeg --exact --source winget. "
            "Then restart ReoWork. For a portable installation, set REOWORK_FFMPEG "
            "to the full path of ffmpeg.exe. On macOS: brew install ffmpeg."
        )
    return executable


def encoder_command(
    executable: str,
    width: int,
    height: int,
    fps: float,
    destination: Path,
    *,
    image_sequence: Path | None = None,
    crf: int = 23,
    encoder: str = "libx264",
) -> list[str]:
    inputs = (
        ["-framerate", str(fps), "-start_number", "0", "-i", str(image_sequence)]
        if image_sequence is not None
        else [
            "-f",
            "rawvideo",
            "-pixel_format",
            "bgr24",
            "-video_size",
            f"{width}x{height}",
            "-framerate",
            str(fps),
            "-i",
            "-",
        ]
    )
    resize = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2:out_range=tv,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        if image_sequence is not None
        else "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    )
    if encoder == "h264_nvenc":
        codec_args = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf)]
    else:
        codec_args = ["-c:v", "libx264", "-preset", "fast", "-crf", str(crf)]
    return [
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *inputs,
        "-an",
        *codec_args,
        "-vf",
        resize,
        "-pix_fmt",
        "yuv420p",
        *(["-color_range", "tv"] if image_sequence is not None else []),
        "-movflags",
        "+faststart",
        str(destination),
    ]


def encoding_error(diagnostics: bytes, code: int | None) -> str:
    detail = diagnostics.decode(errors="replace").strip() or "Encoder closed without diagnostics."
    return (
        f"FFmpeg H.264 encoding failed (exit code {code}): {detail}\n"
        "Use an FFmpeg build with libx264. On Windows: "
        "winget install --id Gyan.FFmpeg --exact --source winget. "
        "Restart ReoWork after installing or changing REOWORK_FFMPEG."
    )


def _test_encode(executable: str, encoder: str) -> None:
    # NVENC has minimum frame dimensions that exceed the tiny software-encoder probe.
    size = 256 if encoder == "h264_nvenc" else 16
    with tempfile.TemporaryDirectory(prefix="reowork-ffmpeg-") as temporary:
        destination = Path(temporary) / "encoding-test.mp4"
        try:
            result = subprocess.run(
                encoder_command(executable, size, size, 1, destination, encoder=encoder),
                input=bytes(size * size * 3),
                capture_output=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"FFmpeg {encoder} encoding check timed out after 30 seconds"
            ) from exc
        except OSError as exc:
            raise RuntimeError(f"Unable to run FFmpeg at {executable}: {exc}") from exc
        if result.returncode:
            raise RuntimeError(encoding_error(result.stderr, result.returncode))
        if not destination.is_file() or destination.stat().st_size == 0:
            raise RuntimeError(f"FFmpeg did not produce the {encoder} test video")


def resolve_video_encoder(preference: str = "libx264", executable: str | None = None) -> str:
    if preference == "libx264":
        return "libx264"
    ffmpeg_bin = executable or find_ffmpeg()
    if preference == "nvenc":
        _test_encode(ffmpeg_bin, "h264_nvenc")
        return "h264_nvenc"
    if preference == "auto":
        try:
            _test_encode(ffmpeg_bin, "h264_nvenc")
            return "h264_nvenc"
        except RuntimeError:
            return "libx264"
    return "libx264"


def check_ffmpeg() -> str:
    executable = find_ffmpeg()
    _test_encode(executable, "libx264")
    return executable


def probe_encoder(executable: str, encoder: str) -> None:
    """Probe one frame without writing a video or loading the detection model."""
    size = 256
    command = [
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pixel_format",
        "bgr24",
        "-video_size",
        f"{size}x{size}",
        "-framerate",
        "1",
        "-i",
        "-",
        "-frames:v",
        "1",
        "-an",
        "-c:v",
        encoder,
        "-pix_fmt",
        "yuv420p",
        "-f",
        "null",
        "-",
    ]
    try:
        result = subprocess.run(
            command, input=bytes(size * size * 3), capture_output=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"FFmpeg {encoder} check failed: {exc}") from exc
    if result.returncode:
        raise RuntimeError(encoding_error(result.stderr, result.returncode))


def main() -> int:
    try:
        executable = check_ffmpeg()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Video encoding ready: {executable} (libx264 / H.264 MP4)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
