from __future__ import annotations

import os
import sys

if sys.platform.startswith("win"):
    os.environ.setdefault("QT_MEDIA_BACKEND", "windows")

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer


class AudioPlayer(QObject):
    stateChanged = Signal(bool, bool)
    positionChanged = Signal(float, float)
    finished = Signal()
    errorOccurred = Signal(str)
    lyricLineChanged = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._audio_output = QAudioOutput(self)
        self._audio_output.setVolume(0.8)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio_output)

        self._manual_stop = False
        self._last_playing_state = False
        self._last_paused_state = False
        self._playback_timeout_ms = 25000
        self._play_seq = 0
        self._active_url = ""
        self._has_started_playback = False
        self._pause_requested = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(500)
        self._poll_timer.timeout.connect(self._emit_position)

        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.setSingleShot(True)
        self._watchdog_timer.timeout.connect(self._on_watchdog_timeout)

        self._player.playbackStateChanged.connect(self._on_playback_state_changed)
        self._player.errorOccurred.connect(self._on_error_occurred)

    def play_url(self, url: str, duration_hint: float = 0) -> None:
        self._play_seq += 1
        seq = self._play_seq
        # 切源前先标记为手动停止，防止旧媒体 StoppedState 触发误报播完
        self._manual_stop = True
        self._pause_requested = False
        self._watchdog_timer.stop()
        self._player.stop()
        self._player.setSource(QUrl())

        self._manual_stop = False
        self._active_url = url
        self._has_started_playback = False
        self._player.setSource(QUrl(url))
        self._player.play()
        self._poll_timer.start()
        QTimer.singleShot(0, lambda s=seq: self._start_watchdog(s))
        QTimer.singleShot(200, lambda s=seq: self._enforce_pause_intent(s))

    def _enforce_pause_intent(self, seq: int | None = None) -> None:
        if not self._pause_requested:
            return
        if seq is not None and seq != self._play_seq:
            return
        if self._manual_stop and not self._active_url:
            return
        if self._player.playbackState() != QMediaPlayer.PlaybackState.PausedState:
            self._player.pause()

    def _start_watchdog(self, seq: int) -> None:
        if seq == self._play_seq and not self._manual_stop and not self._has_started_playback:
            self._watchdog_timer.start(self._playback_timeout_ms)

    def pause(self) -> None:
        self._pause_requested = True
        self._player.pause()
        seq = self._play_seq
        # 若流仍在加载/缓冲，延迟再次确认暂停，避免加载完成后自动开播
        QTimer.singleShot(120, lambda s=seq: self._enforce_pause_intent(s))
        QTimer.singleShot(500, lambda s=seq: self._enforce_pause_intent(s))

    def resume(self) -> None:
        self._pause_requested = False
        if not self._active_url or self._manual_stop:
            return
        if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self._player.play()

    def stop(self) -> None:
        self._play_seq += 1
        self._manual_stop = True
        self._pause_requested = False
        self._has_started_playback = False
        self._active_url = ""
        self._watchdog_timer.stop()
        self._poll_timer.stop()
        self._player.stop()
        self._player.setSource(QUrl())
        self._emit_state()

    def close(self) -> None:
        """彻底释放媒体资源与音频会话（退出程序时调用）。"""
        self.stop()
        try:
            self._player.setAudioOutput(None)
        except Exception:
            pass
        self._audio_output.setVolume(0.0)

    def seek(self, position_sec: float) -> None:
        self._player.setPosition(max(0, int(position_sec * 1000)))

    def set_volume(self, volume: int) -> None:
        value = max(0, min(100, int(volume))) / 100.0
        self._audio_output.setVolume(value)

    def volume(self) -> int:
        return int(round(self._audio_output.volume() * 100))

    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def is_paused(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PausedState

    def position_sec(self) -> float:
        return max(0.0, self._player.position() / 1000.0)

    def duration_sec(self) -> float:
        return max(0.0, self._player.duration() / 1000.0)

    def _on_watchdog_timeout(self) -> None:
        if (
            not self._manual_stop
            and not self._has_started_playback
            and self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
        ):
            self.errorOccurred.emit("音频加载超时，自动尝试下一首")

    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        self._emit_state()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._has_started_playback = True
            self._watchdog_timer.stop()
            if self._pause_requested:
                self._player.pause()
            else:
                self._poll_timer.start()
        elif state == QMediaPlayer.PlaybackState.StoppedState:
            self._poll_timer.stop()
            self._watchdog_timer.stop()
            if not self._manual_stop:
                self._manual_stop = True
                # 只有已真正开始播放过、且非人为切源导致的停止，才在下一拍确认是否自然结束
                seq = self._play_seq
                had_played = self._has_started_playback
                url = self._active_url
                QTimer.singleShot(0, lambda s=seq, u=url, h=had_played: self._emit_finished_if_current(s, u, h))
        self._emit_position()

    def _emit_finished_if_current(self, seq: int, url: str, had_played: bool) -> None:
        # 若期间已切歌或重新播放（seq/url 变化），或尚未真正开播，则忽略过期停止事件
        if seq != self._play_seq or url != self._active_url:
            return
        if not had_played:
            return
        if self._player.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
            return
        self.finished.emit()

    def _on_error_occurred(self, error, error_string: str) -> None:
        if error != QMediaPlayer.Error.NoError:
            self._watchdog_timer.stop()
            self.errorOccurred.emit(error_string or "音频解码或网络播放错误")

    def _emit_state(self) -> None:
        playing = self._player.playbackState() != QMediaPlayer.PlaybackState.StoppedState
        paused = self._player.playbackState() == QMediaPlayer.PlaybackState.PausedState
        if playing != self._last_playing_state or paused != self._last_paused_state:
            self._last_playing_state = playing
            self._last_paused_state = paused
            self.stateChanged.emit(playing, paused)

    def _emit_position(self) -> None:
        duration = self.duration_sec()
        self.positionChanged.emit(self.position_sec(), duration)
