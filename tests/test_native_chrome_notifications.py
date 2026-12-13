# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
from xml.etree.ElementTree import fromstring

from app.native_notifications import APP_NAME, toast_xml
from app.window_chrome import NativeDragController, RESIZE_EDGE_HITS, begin_window_resize, dpi_pixels, resize_hit
from types import SimpleNamespace
from unittest import mock


def test_notification_xml_keeps_title_and_original_caption_as_separate_plain_text():
    root = fromstring(toast_xml("下载成功", "原视频 <script> & ' $() 标题"))
    texts = root.findall("./visual/binding/text")
    assert [node.text for node in texts] == ["下载成功", "原视频 <script> & ' $() 标题"]
    assert root.find("audio").get("silent") == "true"
    assert APP_NAME == "FoilPage"


def test_frame_resizes_edges_corners_but_not_content():
    assert resize_hit(1, 1, 1280, 800) == 13
    assert resize_hit(1279, 1, 1280, 800) == 14
    assert resize_hit(1, 799, 1280, 800) == 16
    assert resize_hit(1279, 799, 1280, 800) == 17
    assert resize_hit(640, 1, 1280, 800) == 12
    assert resize_hit(640, 799, 1280, 800) == 15
    assert resize_hit(1, 400, 1280, 800) == 10
    assert resize_hit(1279, 400, 1280, 800) == 11
    assert resize_hit(640, 52, 1280, 800) == 1


class InitializationEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


def test_native_drag_enables_after_initialization_before_navigation():
    event = InitializationEvent()
    control = SimpleNamespace(CoreWebView2=None, CoreWebView2InitializationCompleted=event)
    drag = NativeDragController(control)
    assert not drag.enabled and len(event.handlers) == 1
    core = SimpleNamespace(Settings=SimpleNamespace(IsNonClientRegionSupportEnabled=False))
    control.CoreWebView2 = core
    event.handlers[0](control, SimpleNamespace(IsSuccess=False))
    assert not drag.enabled and not core.Settings.IsNonClientRegionSupportEnabled
    event.handlers[0](control, SimpleNamespace(IsSuccess=True))
    assert drag.enabled and core.Settings.IsNonClientRegionSupportEnabled


def test_native_drag_unsupported_runtime_keeps_fallback(caplog):
    class OldSettings:
        __slots__ = ()
    drag = NativeDragController(SimpleNamespace(CoreWebView2=SimpleNamespace(Settings=OldSettings())))
    assert not drag.enabled
    assert "using fallback" in caplog.text


def test_native_frame_dimensions_scale_with_window_dpi():
    assert dpi_pixels(560, 144) == 840
    assert dpi_pixels(500, 144) == 750
    assert dpi_pixels(8, 192) == 16
    assert dpi_pixels(8, 0) == 8


def test_begin_window_resize_validates_edges_and_posts_nclbuttondown():
    assert RESIZE_EDGE_HITS == {"w": 10, "e": 11, "n": 12, "nw": 13, "ne": 14, "s": 15, "sw": 16, "se": 17}
    assert begin_window_resize(0, "se") is False
    assert begin_window_resize(1234, "center") is False

    fake_user = mock.MagicMock()
    fake_user.IsZoomed.return_value = 0
    fake_user.GetCursorPos.return_value = 1
    fake_user.PostMessageW.return_value = 1
    with mock.patch("app.window_chrome.os.name", "nt"), mock.patch("app.window_chrome.ctypes.WinDLL", return_value=fake_user):
        assert begin_window_resize(1234, "se") is True
        fake_user.ReleaseCapture.assert_called_once_with()
        fake_user.PostMessageW.assert_called_once_with(1234, 0x00A1, 17, 0)

    fake_user.reset_mock()
    fake_user.IsZoomed.return_value = 1
    with mock.patch("app.window_chrome.os.name", "nt"), mock.patch("app.window_chrome.ctypes.WinDLL", return_value=fake_user):
        assert begin_window_resize(1234, "se") is False
        fake_user.PostMessageW.assert_not_called()


def test_notification_xml_strips_illegal_control_chars_and_curb_shuts_down_notifier():
    from app.resource_guard import ResourceGuard

    xml_str = toast_xml("标\x00题\x0b测\x1f试", "内\x08容\t保留\n换行")
    root = fromstring(xml_str)
    texts = [node.text for node in root.findall("./visual/binding/text")]
    assert texts == ["标题测试", "内容\t保留\n换行"]

    with mock.patch("app.native_notifications.shutdown_notifier") as shut:
        guard = ResourceGuard(
            settings_provider=lambda: {"idle_curb_minutes": 5, "idle_curb_mode": "standard"},
            busy_probe=lambda: (False, []),
            pending_transcription_probe=lambda: False,
            worker_running_probe=lambda: False,
            stop_worker=lambda: None,
            start_worker=lambda: None,
            local_api_running_probe=lambda: True,
            stop_local_api=lambda: None,
            start_local_api=lambda: True,
            set_download_standby=lambda _v: None,
            media_preview_running_probe=lambda: False,
            close_media_preview=lambda: None,
            reclaim_memory=lambda: None,
            suspend_hidden_webview=lambda: False,
        )
        res = guard.curb_now(mode="standard")
        assert res["ok"] is True
        shut.assert_called_once()
