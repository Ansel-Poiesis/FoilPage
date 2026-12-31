# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""音频提取（冻结项 S3）。复用 video_to_article.extract_audio 的逻辑，改为可 import、惰性加载 ffmpeg。

所有失败统一抛 `EngineError`（ffmpeg_missing / corrupt_media），便于队列状态机
与 UI 做可控、可脱敏的提示，而不是把原生 RuntimeError 泄漏到上层。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .contracts import EngineError

AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac", ".webm"}

# ffmpeg 有界执行：挂死的 ffmpeg 不能永久占住 worker 槽位。提取上限默认
# 1 小时（长视频转码确实慢），探测 2 分钟；FOILPAGE_FFMPEG_TIMEOUT 可调。
FFMPEG_EXTRACT_TIMEOUT_SEC = max(
    60.0, float(os.environ.get("FOILPAGE_FFMPEG_TIMEOUT") or os.environ.get("SHENGJIAN_FFMPEG_TIMEOUT", "3600"))
)
FFMPEG_PROBE_TIMEOUT_SEC = 120.0
BROWSER_MEDIA_PROBE_TIMEOUT_SEC = 15.0


def get_ffmpeg(ffmpeg_path: str = "") -> str:
    """获取 ffmpeg 路径：优先 settings 指定，其次打包后的同级 ffmpeg.exe，
    再次 imageio-ffmpeg，最后系统 PATH。"""
    if ffmpeg_path and Path(ffmpeg_path).exists():
        return ffmpeg_path
    # 打包后：spec 把 ffmpeg 二进制附带在 EXE 同级目录，优先用这个，
    # 避免依赖 imageio_ffmpeg 在冻结环境下的路径解析。
    try:
        sibling = Path(sys.executable).parent / "ffmpeg.exe"
        if sibling.exists():
            return str(sibling)
    except Exception:
        pass
    # 打包后：worker 子目录随 imageio-ffmpeg 附带二进制，桌面端可直接复用，
    # 避免在冻结环境下重复下载或要求系统 PATH 里有 ffmpeg。
    try:
        root = Path(sys.executable).resolve().parent
        if root.name == "worker":
            root = root.parent
        worker_internal = root / "worker" / "_internal"
        for pattern in ("ffmpeg*.exe", "imageio_ffmpeg/binaries/ffmpeg*.exe"):
            for candidate in sorted(worker_internal.glob(pattern)):
                if candidate.is_file():
                    return str(candidate)
    except Exception:
        pass
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    raise EngineError(
        "ffmpeg_missing",
        "找不到 ffmpeg：请在设置中指定 ffmpeg_path，或安装 imageio-ffmpeg / 系统 ffmpeg",
    )


def validate_media_streams(path: str, ffmpeg_path: str = "") -> None:
    """Check an audio/video stream using the Worker binary available to Desktop.

    The slim Desktop excludes PyAV. Probe container streams without decoding the
    full video; a missing tool or timeout must not masquerade as a bad download.
    """
    try:
        exe = get_ffmpeg(ffmpeg_path)
    except EngineError as exc:
        raise EngineError(exc.code, "本地媒体校验组件缺失，浏览器文件已保留，请检查 FoilPage 安装完整性。") from exc
    try:
        result = subprocess.run(
            [exe, "-nostdin", "-hide_banner", "-v", "error", "-i", str(path),
             "-map", "0:v:0?", "-map", "0:a:0?", "-t", "0", "-c", "copy", "-f", "null", "-"],
            capture_output=True, timeout=BROWSER_MEDIA_PROBE_TIMEOUT_SEC,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise EngineError("media_validation_timeout", "本地媒体校验超时，浏览器文件已保留，请稍后重试接收。") from exc
    except OSError as exc:
        raise EngineError("media_validation_unavailable", "本地媒体校验组件无法启动，浏览器文件已保留。") from exc
    if result.returncode != 0:
        raise EngineError("corrupt_media", "文件没有可读取的音频或视频流。")


@lru_cache(maxsize=256)
def _webm_probe(path: str, stamp: tuple[int, ...]) -> tuple[str, float | None]:
    """Probe the actual streams once per file identity. Packaged Desktop omits PyAV."""
    result = subprocess.run(
        [get_ffmpeg(), "-nostdin", "-hide_banner", "-protocol_whitelist", "file",
         "-f", "matroska", "-i", path, "-map", "0:V:0?", "-map", "0:a:0?",
         "-t", "0", "-c", "copy", "-f", "null", "-"],
        capture_output=True, timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    # Uppercase V excludes attached cover art. Inspect only mapped output tracks.
    report = result.stderr.decode("utf-8", errors="replace")
    output = report.partition("Output #0, null,")[2]
    tracks = re.findall(r"^\s*Stream #0:\d+[^\r\n:]*: (Video|Audio):", output, re.M)
    if result.returncode or not tracks:
        raise ValueError("无法读取 WebM 媒体轨道")
    duration = None
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", report)
    if match:
        duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    return ("video" if "Video" in tracks else "audio"), duration


def webm_info(path: Path) -> tuple[str, float | None]:
    try:
        stat = path.stat()
        return _webm_probe(str(path.absolute()), (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
    except (OSError, subprocess.TimeoutExpired, EngineError, ValueError):
        return "", None


def is_audio_file(path: str) -> bool:
    if Path(path).suffix.lower() == ".webm":
        return webm_info(Path(path))[0] == "audio"
    return Path(path).suffix.lower() in AUDIO_EXTS


def _terminate_ffmpeg_process(proc: subprocess.Popen[bytes]) -> None:
    """Terminate an ffmpeg subprocess cleanly, escalating to kill if needed."""
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


def _run_ffmpeg_cancelable(
    cmd: list[str],
    *,
    exe: str,
    timeout: float,
    cancel_check: Callable[[], bool],
    timeout_message: str,
    cleanup_path: Path | None = None,
) -> tuple[int, bytes]:
    """Run ffmpeg with Popen and poll cancel_check every 0.2s without pipe deadlock."""
    if cancel_check():
        if cleanup_path is not None:
            cleanup_path.unlink(missing_ok=True)
        raise EngineError("cancelled", "作业已取消")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryFile() as stderr_file:
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr_file,
                creationflags=creationflags,
            )
        except FileNotFoundError as e:
            raise EngineError("ffmpeg_missing", f"ffmpeg 可执行文件无效: {exe}") from e
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel_check():
                    _terminate_ffmpeg_process(proc)
                    if cleanup_path is not None:
                        cleanup_path.unlink(missing_ok=True)
                    raise EngineError("cancelled", "作业已取消")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _terminate_ffmpeg_process(proc)
                    if cleanup_path is not None:
                        cleanup_path.unlink(missing_ok=True)
                    raise EngineError("media_timeout", timeout_message)
                try:
                    returncode = proc.wait(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            if proc.poll() is None:
                _terminate_ffmpeg_process(proc)
            raise
        stderr_file.seek(0)
        stderr = stderr_file.read(4096)
        return returncode, stderr


def extract_audio(
    video_path: str,
    audio_path: str,
    ffmpeg: str = "",
    cancel_check: Callable[[], bool] | None = None,
) -> str:
    """从视频提取 16kHz 单声道 WAV。复用原逻辑，失败统一抛 EngineError。"""
    # 始终经过 get_ffmpeg 校验（即使调用方传入了路径也重新确认其存在）。
    exe = get_ffmpeg(ffmpeg)

    if not Path(video_path).exists():
        raise EngineError("corrupt_media", f"源文件不存在: {video_path}")

    if cancel_check is not None and cancel_check():
        raise EngineError("cancelled", "作业已取消")

    # A valid silent video makes ffmpeg fail with an unhelpful output error.
    # -select_streams is an ffprobe option, so probe with ffmpeg's own map
    # failure instead of relying on a bundled ffprobe binary.
    probe = [
        exe, "-nostdin", "-hide_banner", "-v", "error", "-i", video_path,
        "-map", "0:a:0", "-t", "0", "-f", "null", "-",
    ]
    probe_timeout_msg = f"ffmpeg 探测音轨超时（>{FFMPEG_PROBE_TIMEOUT_SEC:.0f}s），已中止"
    if cancel_check is not None:
        probe_rc, probe_stderr_bytes = _run_ffmpeg_cancelable(
            probe,
            exe=exe,
            timeout=FFMPEG_PROBE_TIMEOUT_SEC,
            cancel_check=cancel_check,
            timeout_message=probe_timeout_msg,
        )
    else:
        try:
            probe_result = subprocess.run(
                probe, capture_output=True, timeout=FFMPEG_PROBE_TIMEOUT_SEC,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            probe_rc = probe_result.returncode
            probe_stderr_bytes = probe_result.stderr
        except FileNotFoundError as e:
            raise EngineError("ffmpeg_missing", f"ffmpeg 可执行文件无效: {exe}") from e
        except subprocess.TimeoutExpired as e:
            raise EngineError("media_timeout", probe_timeout_msg) from e
    if probe_rc != 0:
        stderr = probe_stderr_bytes.decode("utf-8", errors="replace")
        if "matches no streams" in stderr or "does not contain any stream" in stderr:
            raise EngineError("no_audio_stream", "视频没有音轨，无法进行语音转写")

    cmd = [
        exe,
        "-nostdin",
        "-hide_banner",
        "-loglevel", "error",
        "-i", video_path,
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        "-y",
        audio_path,
    ]
    extract_timeout_msg = (
        f"ffmpeg 音频提取超时（>{FFMPEG_EXTRACT_TIMEOUT_SEC:.0f}s），已中止；"
        "可调环境变量 FOILPAGE_FFMPEG_TIMEOUT 提高上限"
    )
    out_file = Path(audio_path)
    if cancel_check is not None:
        rc, stderr_bytes = _run_ffmpeg_cancelable(
            cmd,
            exe=exe,
            timeout=FFMPEG_EXTRACT_TIMEOUT_SEC,
            cancel_check=cancel_check,
            timeout_message=extract_timeout_msg,
            cleanup_path=out_file,
        )
    else:
        try:
            result = subprocess.run(
                cmd, capture_output=True, timeout=FFMPEG_EXTRACT_TIMEOUT_SEC,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            rc = result.returncode
            stderr_bytes = result.stderr
        except FileNotFoundError as e:
            raise EngineError("ffmpeg_missing", f"ffmpeg 可执行文件无效: {exe}") from e
        except subprocess.TimeoutExpired as e:
            out_file.unlink(missing_ok=True)
            raise EngineError("media_timeout", extract_timeout_msg) from e

    if rc != 0:
        out_file.unlink(missing_ok=True)
        stderr = stderr_bytes.decode("utf-8", errors="replace")[:300]
        raise EngineError("corrupt_media", f"ffmpeg 音频提取失败: {stderr}")
    return audio_path
