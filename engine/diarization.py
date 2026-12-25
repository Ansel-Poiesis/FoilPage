# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Lightweight offline speaker diarization using pure NumPy + stdlib wave.

Zero extra ML weights or external packages. Extracts compact log-Mel + spectral
voiceprint embeddings per ASR segment and performs conservative agglomerative
cosine clustering so monologues stay single-speaker (``speaker_count == 1``)
while multi-speaker podcasts/interviews get labeled ``说话人 A / B / ...``.
"""
from __future__ import annotations

import math
import subprocess
import wave
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np

_MIN_AUDIO_SECONDS = 15.0
_MIN_SEGMENTS_FOR_DIARIZATION = 4
_MIN_VOICED_SEG_SECONDS = 0.6
_MAX_CLUSTER_SEGMENTS = 400
_SPEAKER_LABELS = ("说话人 A", "说话人 B", "说话人 C", "说话人 D")


def _decode_audio_via_ffmpeg(audio_path: Path) -> tuple[np.ndarray, int] | None:
    """Decode compressed audio (.m4a/.mp3/.opus/...) to mono 16kHz float32 via FFmpeg."""
    if not audio_path.is_file():
        return None
    try:
        from .audio import get_ffmpeg
        ffmpeg = get_ffmpeg()
    except Exception:
        return None
    cmd = [
        ffmpeg,
        "-hide_banner", "-loglevel", "error",
        "-i", str(audio_path),
        "-vn", "-ac", "1", "-ar", "16000",
        "-f", "s16le", "pipe:1",
    ]
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60.0,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0 or not completed.stdout:
        return None
    usable = (len(completed.stdout) // 2) * 2
    if usable <= 0:
        return None
    data = np.frombuffer(completed.stdout[:usable], dtype=np.int16)
    if (data.size / 16000.0) < _MIN_AUDIO_SECONDS:
        return None
    return data, 16000


def _read_mono_wav(wav_path: Path) -> tuple[np.ndarray, int] | None:
    """Read PCM WAV (or decode compressed podcast audio via FFmpeg) compactly."""
    if wav_path.suffix.casefold() != ".wav":
        return _decode_audio_via_ffmpeg(wav_path)
    try:
        with wave.open(str(wav_path), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sr = wf.getframerate()
            nframes = wf.getnframes()
            if channels <= 0 or sr <= 0 or nframes <= 0 or sample_width not in (1, 2, 4):
                return None
            if (nframes / float(sr)) < _MIN_AUDIO_SECONDS:
                return None
            raw = wf.readframes(nframes)
    except (OSError, wave.Error, EOFError):
        return None

    if sample_width == 2 and channels == 1:
        data: np.ndarray = np.frombuffer(raw, dtype=np.int16)
    else:
        if sample_width == 2:
            data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sample_width == 1:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0

        if channels > 1:
            usable = (data.size // channels) * channels
            data = data[:usable].reshape(-1, channels).mean(axis=1)

    # Decimate high sample rates cleanly to <= 16 kHz for fast Mel extraction.
    if sr > 16000:
        stride = max(1, int(round(sr / 16000.0)))
        data = data[::stride]
        sr = max(1, sr // stride)
    return data, sr


def _mel_filterbank(n_fft: int, sr: int, n_mels: int = 16) -> np.ndarray:
    """Construct a triangular Mel filterbank matrix of shape ``(n_mels, n_fft//2+1)``."""
    def hz_to_mel(hz: float) -> float:
        return 2595.0 * math.log10(1.0 + hz / 700.0)

    def mel_to_hz(mel: float) -> float:
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)

    low_mel = hz_to_mel(80.0)
    high_mel = hz_to_mel(min(7600.0, sr * 0.48))
    mel_points = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_points = np.array([mel_to_hz(m) for m in mel_points])
    bins = np.floor((n_fft + 1) * hz_points / float(sr)).astype(int)
    n_bins = n_fft // 2 + 1
    fb = np.zeros((n_mels, n_bins), dtype=np.float32)
    for m in range(1, n_mels + 1):
        left = max(0, min(n_bins - 1, int(bins[m - 1])))
        center = max(left + 1, min(n_bins - 1, int(bins[m])))
        right = max(center + 1, min(n_bins, int(bins[m + 1])))
        for k in range(left, center):
            fb[m - 1, k] = (k - left) / float(max(1, center - left))
        for k in range(center, right):
            fb[m - 1, k] = (right - k) / float(max(1, right - center))
    return fb


def _segment_embedding(
    samples: np.ndarray,
    sr: int,
    fb: np.ndarray,
    n_fft: int = 512,
) -> np.ndarray | None:
    """Compute a 26-dim L2-normalized spectral voiceprint for one speech segment."""
    if samples.size < n_fft:
        return None
    if samples.dtype != np.float32:
        if np.issubdtype(samples.dtype, np.integer):
            samples = samples.astype(np.float32) / 32768.0
        else:
            samples = samples.astype(np.float32)
    rms = float(np.sqrt(np.mean(samples * samples)))
    if rms < 1e-4:
        return None
    hop = n_fft // 2
    n_frames = 1 + (samples.size - n_fft) // hop
    if n_frames <= 0:
        return None
    # Cap analyzed frames per segment to keep long monologues sub-second.
    step = max(1, n_frames // 80)
    idx = np.arange(0, n_frames, step)
    starts = idx * hop
    window = np.hanning(n_fft).astype(np.float32)
    frames = np.stack([samples[s:s + n_fft] * window for s in starts], axis=0)
    mag = np.abs(np.fft.rfft(frames, n=n_fft, axis=1)).astype(np.float32)
    power = (mag * mag) / float(n_fft)

    mel_e = np.log1p(power @ fb.T * 100.0)  # (T, 16)
    mel_mean = mel_e.mean(axis=0)
    mel_std = mel_e.std(axis=0)

    freqs = np.linspace(0.0, sr * 0.5, mag.shape[1], dtype=np.float32)
    mag_sum = mag.sum(axis=1) + 1e-7
    centroid = float(np.mean((mag @ freqs) / mag_sum)) / max(1.0, sr * 0.5)
    zcr = float(np.mean(np.abs(np.diff(np.signbit(samples).astype(np.int8)))))

    # Emphasize spectral envelope (mel_mean) + pitch/timbre center + variance.
    vec = np.concatenate([
        mel_mean * 1.4,
        mel_std[:8] * 0.6,
        np.array([centroid * 4.0, zcr * 4.0], dtype=np.float32),
    ])
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm < 1e-6:
        return None
    return (vec / norm).astype(np.float32)


def _upgma_cluster_core(
    embeddings: np.ndarray,
    durations: np.ndarray,
    max_speakers: int,
) -> tuple[list[int], int]:
    """Exact Lance-Williams UPGMA (average-linkage) clustering with monologue protection."""
    m = embeddings.shape[0]
    if m < _MIN_SEGMENTS_FOR_DIARIZATION:
        return [0] * m, 1

    dist = (1.0 - np.clip(embeddings @ embeddings.T, -1.0, 1.0)).astype(np.float32)
    d_mat = dist.copy()
    np.fill_diagonal(d_mat, np.inf)

    active = np.ones(m, dtype=bool)
    sizes = np.ones(m, dtype=np.float32)
    members: list[list[int]] = [[i] for i in range(m)]
    active_count = m
    history: list[tuple[float, list[list[int]]]] = []

    while active_count > 1:
        flat_idx = int(np.argmin(d_mat))
        a, b = divmod(flat_idx, m)
        best_d = float(d_mat[a, b])
        if not math.isfinite(best_d):
            break
        if a > b:
            a, b = b, a
        if active_count <= max_speakers:
            history.append((best_d, [list(members[k]) for k in range(m) if active[k]]))
        sa = float(sizes[a])
        sb = float(sizes[b])
        new_row = (d_mat[a] * sa + d_mat[b] * sb) / (sa + sb)
        d_mat[a, :] = new_row
        d_mat[:, a] = new_row
        d_mat[a, a] = np.inf
        d_mat[b, :] = np.inf
        d_mat[:, b] = np.inf
        members[a].extend(members[b])
        members[b] = []
        sizes[a] = sa + sb
        active[b] = False
        active_count -= 1

    if not history:
        return [0] * m, 1

    total_dur = float(durations.sum()) or 1.0
    best_choice: tuple[float, list[list[int]]] | None = None
    for merge_d, groups in history:
        # Every speaker cluster must hold >=15% of total voiced duration and >=2 segments.
        if any(len(g) < 2 or float(durations[g].sum()) / total_dur < 0.15 for g in groups):
            continue
        intra_vals = [
            float(dist[np.ix_(g, g)][np.triu_indices(len(g), k=1)].mean())
            for g in groups
            if len(g) >= 2
        ]
        intra = float(np.mean(intra_vals)) if intra_vals else 0.0
        # Strict separation threshold to avoid splitting single-speaker monologues.
        if merge_d >= max(0.06, intra * 2.2):
            score = merge_d - intra
            if best_choice is None or score > best_choice[0]:
                best_choice = (score, groups)

    if best_choice is None:
        return [0] * m, 1

    chosen_groups = best_choice[1]
    # Order clusters by earliest segment appearance for stable A/B/C naming.
    chosen_groups.sort(key=lambda g: min(g))
    labels = [0] * m
    for cid, grp in enumerate(chosen_groups):
        for idx in grp:
            labels[idx] = cid
    return labels, len(chosen_groups)


def _agglomerative_cluster(
    embeddings: np.ndarray,
    durations: np.ndarray,
    max_speakers: int,
) -> tuple[list[int], int]:
    """Conservative average-linkage cosine clustering with bounded long-audio scaling."""
    n = embeddings.shape[0]
    if n < _MIN_SEGMENTS_FOR_DIARIZATION:
        return [0] * n, 1
    if n <= _MAX_CLUSTER_SEGMENTS:
        return _upgma_cluster_core(embeddings, durations, max_speakers)

    # For very long podcasts (thousands of word-split segments), cluster the top
    # longest voiced segments via exact UPGMA and assign the rest by centroid cosine.
    sub_idx = np.sort(np.argsort(-durations)[:_MAX_CLUSTER_SEGMENTS])
    sub_labels, speaker_count = _upgma_cluster_core(
        embeddings[sub_idx], durations[sub_idx], max_speakers,
    )
    if speaker_count < 2:
        return [0] * n, 1

    centroids: list[np.ndarray] = []
    for cid in range(speaker_count):
        sel = [pos for pos, lbl in enumerate(sub_labels) if lbl == cid]
        vec = embeddings[sub_idx[sel]].mean(axis=0).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        if math.isfinite(norm) and norm > 1e-6:
            vec = vec / norm
        centroids.append(vec)
    centroid_mat = np.stack(centroids, axis=0)
    raw_labels = np.argmax(embeddings @ centroid_mat.T, axis=1).tolist()

    seen_order: dict[int, int] = {}
    for lbl in raw_labels:
        if lbl not in seen_order:
            seen_order[lbl] = len(seen_order)
    if len(seen_order) < 2:
        return [0] * n, 1
    return [seen_order[lbl] for lbl in raw_labels], len(seen_order)


def diarize_segments(
    wav_path: str | Path,
    segments: Sequence[Mapping[str, object]],
    *,
    max_speakers: int = 4,
) -> tuple[list[dict[str, object]], int]:
    """Attach ``speaker`` labels to ``segments`` when multiple distinct speakers are detected."""
    copied: list[dict[str, object]] = [dict(seg) for seg in segments if isinstance(seg, Mapping)]
    if len(copied) < _MIN_SEGMENTS_FOR_DIARIZATION:
        return copied, 1
    cap_speakers = max(2, min(int(max_speakers), len(_SPEAKER_LABELS)))
    try:
        loaded = _read_mono_wav(Path(wav_path).expanduser())
        if loaded is None:
            return copied, 1
        samples, sr = loaded
        fb = _mel_filterbank(512, sr, n_mels=16)

        voiced_indices: list[int] = []
        emb_list: list[np.ndarray] = []
        dur_list: list[float] = []
        for idx, seg in enumerate(copied):
            start = max(0.0, float(seg.get("start", 0.0) or 0.0))
            end = max(start, float(seg.get("end", start) or start))
            dur = end - start
            if dur < _MIN_VOICED_SEG_SECONDS:
                continue
            s0 = max(0, min(samples.size, int(start * sr)))
            s1 = max(s0, min(samples.size, int(end * sr)))
            emb = _segment_embedding(samples[s0:s1], sr, fb)
            if emb is not None:
                voiced_indices.append(idx)
                emb_list.append(emb)
                dur_list.append(dur)

        if len(emb_list) < _MIN_SEGMENTS_FOR_DIARIZATION:
            return copied, 1

        embeddings = np.stack(emb_list, axis=0)
        durations = np.array(dur_list, dtype=np.float32)
        voiced_labels, speaker_count = _agglomerative_cluster(embeddings, durations, cap_speakers)
        if speaker_count < 2:
            return copied, 1

        # Map labels back to all segments; short unvoiced segments inherit nearest neighbor.
        full_labels: list[int | None] = [None] * len(copied)
        for v_pos, seg_idx in enumerate(voiced_indices):
            full_labels[seg_idx] = voiced_labels[v_pos]
        for i in range(len(full_labels)):
            if full_labels[i] is not None:
                continue
            prev_lbl = next((full_labels[j] for j in range(i - 1, -1, -1) if full_labels[j] is not None), None)
            next_lbl = next((full_labels[j] for j in range(i + 1, len(full_labels)) if full_labels[j] is not None), None)
            full_labels[i] = prev_lbl if prev_lbl is not None else (next_lbl if next_lbl is not None else 0)

        # Smooth brief (<1.0s) isolated single-segment flips between identical neighbors.
        for i in range(1, len(copied) - 1):
            dur = float(copied[i].get("end", 0.0) or 0.0) - float(copied[i].get("start", 0.0) or 0.0)
            if dur < 1.0 and full_labels[i - 1] == full_labels[i + 1] and full_labels[i] != full_labels[i - 1]:
                full_labels[i] = full_labels[i - 1]

        # Re-normalize label ordering after smoothing and verify >=2 speakers survive.
        seen_order: dict[int, int] = {}
        for lbl in full_labels:
            if lbl is not None and lbl not in seen_order:
                seen_order[lbl] = len(seen_order)
        if len(seen_order) < 2:
            return copied, 1

        for idx, seg in enumerate(copied):
            cid = seen_order[int(full_labels[idx] or 0)]
            seg["speaker"] = _SPEAKER_LABELS[cid] if cid < len(_SPEAKER_LABELS) else f"说话人 {cid + 1}"
        return copied, len(seen_order)
    except Exception:
        return copied, 1
