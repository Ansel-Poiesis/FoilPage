# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Failure cleanup for cover downloads and in-memory browser sessions."""
import io
import tempfile
from unittest import mock

import pytest

from engine import downloader


@pytest.mark.parametrize("previous", [None, b"previous-cover"])
def test_partial_cover_write_preserves_destination(tmp_path, monkeypatch, previous):
    target = tmp_path / "cover.jpg"
    if previous is not None:
        target.write_bytes(previous)
    original_open = io.open

    def open_stream(file, mode="r", *args, **kwargs):
        stream = original_open(file, mode, *args, **kwargs)
        if mode == "wb":
            write = stream.write

            def write_partial(data):
                write(data[:3])
                raise OSError("simulated full disk")

            stream.write = write_partial
        return stream

    monkeypatch.setattr(io, "open", open_stream)
    monkeypatch.setattr(downloader, "_open_media", lambda *a, **kw: io.BytesIO(b"complete-cover"))
    with pytest.raises(downloader.DownloadAdapterError) as error:
        downloader.download_cover_image("https://i.ytimg.com/vi/test/cover.jpg", target)
    assert error.value.code == "cover_download_failed"
    if previous is None:
        assert list(tmp_path.iterdir()) == []
    else:
        assert list(tmp_path.iterdir()) == [target]
        assert target.read_bytes() == previous


@pytest.mark.parametrize("operation", ["resolve", "download"])
def test_invalid_cookie_erases_partial_stream(tmp_path, monkeypatch, operation):
    # The first entry has already been serialized when the second fails.
    cookies = [{"domain": ".douyin.com", "path": "/", "name": "test", "value": "sample"}, {}]
    stream = downloader._EphemeralCookieStream()
    erase = mock.Mock(wraps=stream.erase)
    monkeypatch.setattr(stream, "erase", erase)
    monkeypatch.setattr(downloader, "_EphemeralCookieStream", lambda: stream)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    adapter = downloader.YtDlpAdapter()
    url = "https://www.douyin.com/video/1234567890"
    with pytest.raises(downloader.DownloadAdapterError) as error:
        if operation == "resolve":
            adapter.resolve(url, session_cookies=cookies)
        else:
            adapter.download(
                url, tmp_path, audio_only=False, rate_limit_bps=None, session_cookies=cookies,
                progress=lambda *args: None, cancel_check=lambda: False,
            )
    assert error.value.code == "invalid_browser_session"
    erase.assert_called_once_with()
    assert stream.closed
    assert list(tmp_path.iterdir()) == []
