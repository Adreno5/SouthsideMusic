from __future__ import annotations

import base64
import hashlib
import logging
import os
import subprocess
import tempfile
import threading
import time as timeLib
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, TypedDict

import numpy as np
import requests
import sounddevice as sd
from pydub.utils import get_prober_name
from PySide6.QtCore import QObject, QSize, QTimer
from PySide6.QtGui import QImage

from core.audio_decode import FileAudioSegment
from core.audio_player import (
    AudioPlayer,
    PreparedAudioBuffer,
    cacheDecodedAudio,
    decodeAudioWithSidecar,
    getCachedAudio,
)
from core.audio_player import (
    PatchedAudioSegment as AudioSegment_,
)
from core.backend import getBackend
from core.beat_this import (
    BeatThisResult,
    analyzeBeatThis,
    getBeatThisModel,
    isBeatThisReady,
    shutdownBeatThisWorker,
    warmBeatThisWorker,
)
from core.config import cfg
from core.compute_worker import callCompute
from core.crossfade import BeatGrid, CrossFadeInfo, crossfadeWindow, getCrossfade
from core.downloader import asyncTask, downloadBytes, throttledProgress
from core.favorites import scheduleFavoritesSave
from core.free_threaded_worker import FreeThreadedJsonSender
from core.i18n import tr
from core.image import encodePng, getAverageColorFromBytes, loadImageFromBytes
from core.loudness import getAdjustedGainFactor
from core.lyric_sources import LyricCandidate, iterLyricUpdates
from core.models import (
    IMAGE_DATA_DIR,
    MUSIC_DATA_DIR,
    SongStorable,
    commitCacheFile,
    storeCacheFile,
)
from core.rediscovery import recordListening
from core.weighted_random import AdvancedRandom
from core.whisper_lyrics import (
    getWhisperModel,
    hasWhisperLyrics,
    isWhisperReady,
    transcribeWhisper,
)
from services.events import Events, event_bus

if TYPE_CHECKING:
    from core.app_context import AppContext


PlayMode = Literal['Repeat one', 'Repeat list', 'Shuffle', 'Play in order']

_AUDIO_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 Edg/144.0.0.0',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
}
_STREAM_CHANNELS = 2
_STREAM_PLAY_MIN_SECONDS = 5.0
_STREAM_ANALYSIS_SECONDS = 30
# Keep the queued crossfade PCM out of the way while the user is seeking.
_SEEK_CROSSFADE_DEBOUNCE_SECONDS = 1.0


@dataclass(frozen=True)
class PlaySelection:
    index: int
    song: SongStorable
    mode: PlayMode
    by_user: bool
    base_index: int


class PlayingManager(QObject):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.playlist: list[SongStorable] = []
        self.heart_mode = False
        self._heart_mode_playlist_id: str | None = None
        self._heart_mode_loading = False
        self.personal_fm = False
        self._personal_fm_loading = False
        self._private_radar_loading = False
        self._similar_songs_loading = False
        self.current_index = -1
        self.total_length = 0.0
        self.preloaded = False

        self._logger = logging.getLogger(__name__)
        self._randomer = AdvancedRandom[SongStorable]()
        self._reserved_next: PlaySelection | None = None
        self._preload_triggered = False
        self.next_song_audio: AudioSegment_ | None = None
        self.next_song_gain: float | None = None
        self.crossfade_info: CrossFadeInfo | None = None
        self.next_song_selection: PlaySelection | None = None
        self.current_song_audio: AudioSegment_ | None = None
        self.current_song: SongStorable | None = None
        self._request_br = 3200 * 1000
        self._next_song_buffer: PreparedAudioBuffer | None = None
        self._queued_selection: PlaySelection | None = None
        self._queued_boundary: tuple[int, int] | None = None
        self._queued_frames = 0
        self._queued_crossfade_enabled = False
        self._transition_end: int | None = None
        self._gain_cache: dict[str, float] = {}
        self._play_seq = 0
        self._preload_download_seq = 0
        self._preload_download_song_id: str | None = None
        self._lyric_preview_seq = 0
        self._lyrics_parse_seq = 0
        self._lyric_preview_selection: PlaySelection | None = None
        self._pending_play_selection: PlaySelection | None = None
        self._pending_crossfade_selection: PlaySelection | None = None
        self._crossfade_debounce_timer = QTimer()
        self._crossfade_debounce_timer.setSingleShot(True)
        self._crossfade_debounce_timer.setInterval(
            int(_SEEK_CROSSFADE_DEBOUNCE_SECONDS * 1000)
        )
        self._crossfade_debounce_timer.timeout.connect(self._flushDeferredCrossfade)
        self._ft_worker = FreeThreadedJsonSender(logger=self._logger)
        self._stream_processes: set[subprocess.Popen[bytes]] = set()
        self._stream_process_lock = threading.Lock()
        self._stream_analysis_tail: np.ndarray | None = None
        self._workers_shutdown = False
        self._whisper_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='southside-whisper'
        )
        self._whisper_jobs: dict[tuple[str, int], Future[dict[str, str] | None]] = {}
        self._whisper_generation = 0
        self._whisper_next_song: SongStorable | None = None
        self._beat_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='southside-beat-this'
        )
        self._beat_jobs: dict[tuple[str, str], Future[BeatThisResult | None]] = {}
        self._beat_generation = 0
        self._beat_result: BeatThisResult | None = None
        self.crossfading = False
        self._play_storable_time: float = timeLib.time()
        self._last_storable: SongStorable | None = None
        self._listening_play_seq = -1
        self._listening_seconds = 0.0
        self._listening_tick = timeLib.monotonic()
        self._listening_recorded = False
        self._listening_active = False

        if ctx is not None:
            self._bindEvents()
            ctx.player.seekRequested.connect(self._seekQueuedPlayback)
            ctx.app.aboutToQuit.connect(self.shutdownWorkers)
            threading.Thread(
                target=self._warmFreeThreadedWorker,
                daemon=True,
                name='southside-ft-worker-warmup',
            ).start()
            threading.Thread(
                target=self._warmBeatThisWorker,
                daemon=True,
                name='southside-beat-this-warmup',
            ).start()

    @property
    def _app(self):
        return self.ctx.app if self.ctx is not None else None

    @property
    def _player(self):
        return self.ctx.player if self.ctx is not None else None

    @property
    def beatThisResult(self) -> BeatThisResult | None:
        return self._beat_result

    @property
    def _mwindow_obj(self):
        return self.ctx.main_window if self.ctx is not None else None

    @property
    def _fp(self):
        return self.ctx.favorites_page if self.ctx is not None else None

    @property
    def _lock(self):
        return self.ctx.lock if self.ctx is not None else None

    @property
    def _favs_ref(self):
        return self.ctx.favs if self.ctx is not None else []

    @property
    def play_mode(self) -> PlayMode:
        if self.ctx is not None and self.ctx.setting_page:
            mode = self.ctx.setting_page.play_method_box.currentData()
            if mode in ('Repeat one', 'Repeat list', 'Shuffle', 'Play in order'):
                return mode
        return cfg.play_method

    def _bindEvents(self) -> None:
        event_bus.subscribe(Events.SONG_CHANGED, self._onSongChangedEvent)
        event_bus.subscribe(Events.SONG_FINISH, self.onSongFinish)
        event_bus.subscribe(Events.PLAY_NEXT, lambda: self.playNext(True))
        event_bus.subscribe(Events.PLAY_LAST, self.playLast)
        event_bus.subscribe(Events.PLAY_STORABLE, self.playStorable)
        event_bus.subscribe(Events.PLAY_PLAYLIST_STORABLE, self.playPlaylistStorable)
        event_bus.subscribe(Events.PLAY_SONG_AT_INDEX, self.playSongAtIndex)
        event_bus.subscribe(Events.PLAY_START_PLAYLIST, self.startPlaylist)
        event_bus.subscribe(Events.PLAY_CONTINUE_LAST_SONG, self.continueLastSong)
        event_bus.subscribe(Events.PLAYLIST_CHANGED, self.playlistChanged)
        event_bus.subscribe(Events.SECOND_TICK, self._recordListening)

    def _recordListening(self) -> None:
        now = timeLib.monotonic()
        elapsed = max(0.0, min(2.0, now - self._listening_tick))
        self._listening_tick = now
        player = self._player
        song = self.current_song
        was_active = self._listening_active
        self._listening_active = bool(
            song is not None
            and player is not None
            and not player.is_paused
            and player.isPlaying()
        )
        if self._listening_play_seq != self._play_seq:
            self._listening_play_seq = self._play_seq
            self._listening_seconds = 0.0
            self._listening_recorded = False
            return
        if (
            self._listening_recorded
            or song is None
            or not self._listening_active
            or not was_active
        ):
            return
        self._listening_seconds += elapsed
        threshold = min(30.0, self.total_length / 2) if self.total_length > 0 else 30.0
        if self._listening_seconds >= threshold:
            recordListening(song)
            self._listening_recorded = True

    def emitDebugInfo(self):
        crossfade_info = self.crossfade_info
        event_bus.emit(
            Events.EMIT_DEBUG_INFO,
            'PlayingManager',
            [
                f'playlist_size={len(self.playlist)}',
                f'current_index={self.current_index}',
                f'total_length={self.total_length:.1f}',
                f'preloaded={self.preloaded}',
                f'current_song={self.current_song.name if self.current_song else None}',
                f'gain_cache={len(self._gain_cache)}',
                f'play_mode={self.play_mode}',
                f'heart_mode={self.heart_mode}',
                f'personal_fm={self.personal_fm}',
                f'private_radar_loading={self._private_radar_loading}',
                f'similar_songs_loading={self._similar_songs_loading}',
                f'reserved_next={self._reserved_next is not None}',
                f'preload_triggered={self._preload_triggered}',
                f'next_song_audio={self.next_song_audio is not None}',
                f'crossfade_enabled={cfg.enable_crossfade}',
                f'crossfading={self.crossfading}',
                f'crossfade_info={crossfade_info is not None}',
                f'queued_selection={self._queued_selection is not None}',
                f'queued_boundary={self._queued_boundary}',
                f'pending_play={self._pending_play_selection is not None}',
                f'last_play={self._play_storable_time}',
            ],
        )
        event_bus.emit(
            Events.EMIT_DEBUG_INFO,
            'Crossfade',
            crossfade_info.debugInfo()
            if crossfade_info is not None
            else ['crossfade_info=None'],
        )

    def playlistChanged(self) -> None:
        self.refreshRandom()
        self.clearReservedNext()
        self.clearPreload()
        self.refreshLyricPreview()

    def updateLyricHandoff(self) -> None:
        self._lyric_preview_seq += 1
        sequence = self._lyric_preview_seq
        self._lyric_preview_selection = None
        song = self.current_song
        if song is None:
            return
        self.ctx.lyrics_manager.startSong(song, self.total_length, False)
        result: dict[str, object] = {}

        def _load() -> None:
            try:
                lyrics = song.getLyrics()
                result['payload'] = callCompute(
                    'parse_lyrics',
                    {
                        'lyric': lyrics['lyric'],
                        'yrc_lyric': lyrics['yrc_lyric'],
                        'translated_lyric': lyrics['translated_lyric'],
                    },
                )
            except Exception as error:
                self._logger.exception(error)

        def _apply() -> None:
            payload = result.get('payload')
            if (
                sequence != self._lyric_preview_seq
                or self.current_song is not song
                or not isinstance(payload, dict)
            ):
                return
            self.ctx.lyrics_manager.applyParsedLyrics(payload, self.total_length)
            self.refreshLyricPreview()

        asyncTask(_load, (), self._mwindow_obj, _apply)

    def _startLyricSong(self, song: SongStorable, restart: bool = False) -> None:
        self._whisper_next_song = None
        self._lyric_preview_seq += 1
        self._lyric_preview_selection = None
        self.ctx.lyrics_manager.startSong(
            song, self.total_length, cfg.enable_lyric_handoff, restart
        )

    def refreshLyricPreview(self) -> None:
        if cfg.whisper_enabled and self.current_song is not None:
            self._whisper_next_song = self.getNextSong(self.play_mode, reserve=True)
            if self._whisper_next_song is not None:
                self._queueWhisperLyrics(self._whisper_next_song)
        else:
            self._whisper_next_song = None
        if not cfg.enable_lyric_handoff or self.current_song is None:
            self._lyric_preview_seq += 1
            self._lyric_preview_selection = None
            self.ctx.lyrics_manager.setPreview(None, 0, {})
            return
        selection = self.getNextSelection(self.play_mode, reserve=True)
        if selection is not None and selection == self._lyric_preview_selection:
            return
        self._lyric_preview_seq += 1
        self._lyric_preview_selection = selection
        if selection is None:
            self.ctx.lyrics_manager.setPreview(None, 0, {})
            return
        song = selection.song
        duration = self._storableDuration(song)
        play_seq = self._play_seq
        preview_seq = self._lyric_preview_seq
        result: dict[str, object] = {}

        def _load() -> None:
            try:
                lyrics = song.getLyrics()
                result['lyrics'] = lyrics
                result['payload'] = callCompute(
                    'parse_lyrics',
                    {
                        'lyric': lyrics['lyric'],
                        'yrc_lyric': lyrics['yrc_lyric'],
                        'translated_lyric': lyrics['translated_lyric'],
                    },
                )
            except Exception as error:
                self._logger.exception(error)

        def _downloadPrepared(lyrics: dict[str, str]) -> None:
            def _download() -> None:
                try:
                    for candidate in iterLyricUpdates(
                        song.name,
                        [artist.name for artist in song.artists],
                        song.id,
                        song.duration,
                        cached=lyrics,
                    ):
                        if (
                            not cfg.enable_lyric_handoff
                            or play_seq != self._play_seq
                            or preview_seq != self._lyric_preview_seq
                        ):
                            return
                        self._schedule(
                            self._applyPreviewLyrics,
                            selection,
                            play_seq,
                            preview_seq,
                            candidate,
                        )
                except Exception:
                    self._logger.exception('failed to load next-song lyrics')

            asyncTask(_download, (), self._mwindow_obj)

        def _apply() -> None:
            if (
                not cfg.enable_lyric_handoff
                or play_seq != self._play_seq
                or preview_seq != self._lyric_preview_seq
                or selection != self._lyric_preview_selection
                or selection.mode != self.play_mode
                or not self.isSelectionCurrent(selection)
            ):
                return
            payload = result.get('payload')
            if isinstance(payload, dict):
                self.ctx.lyrics_manager.applyPreviewParsed(song, duration, payload)
            if cfg.whisper_enabled:
                return
            lyrics = result.get('lyrics')
            if not isinstance(lyrics, dict):
                return
            if lyrics['yrc_lyric'].strip() and lyrics['translated_lyric'].strip():
                return
            _downloadPrepared(lyrics)

        asyncTask(_load, (), self._mwindow_obj, _apply)

    def _applyPreviewLyrics(
        self,
        selection: PlaySelection,
        play_seq: int,
        preview_seq: int,
        candidate: LyricCandidate,
    ) -> None:
        def _current() -> bool:
            return not (
                cfg.whisper_enabled
                or not cfg.enable_lyric_handoff
                or play_seq != self._play_seq
                or preview_seq != self._lyric_preview_seq
                or selection != self._lyric_preview_selection
                or selection.mode != self.play_mode
                or not self.isSelectionCurrent(selection)
            )

        if not _current():
            return
        song = selection.song
        duration = self._storableDuration(song)
        result: dict[str, object] = {}

        def _load() -> None:
            try:
                song.writeLyrics(
                    candidate.lyric,
                    candidate.translated_lyric,
                    candidate.yrc_lyric,
                )
                result['payload'] = callCompute(
                    'parse_lyrics',
                    {
                        'lyric': candidate.lyric,
                        'yrc_lyric': candidate.yrc_lyric,
                        'translated_lyric': candidate.translated_lyric,
                    },
                )
            except Exception as error:
                self._logger.exception(error)

        def _finish() -> None:
            payload = result.get('payload')
            if not _current() or not isinstance(payload, dict):
                return
            scheduleFavoritesSave()
            self.ctx.lyrics_manager.applyPreviewParsed(song, duration, payload)

        asyncTask(_load, (), self._mwindow_obj, _finish)

    def _emitError(self, title: str, message: str) -> None:
        event_bus.emit(Events.PLAYBACK_ERROR, title, message)

    def onSongFinish(self) -> None:
        if self.crossfading:
            return
        self.playNext(False)

    def _schedule(self, func: Callable, *args) -> None:
        self.ctx.addScheduledTask(func, *args)  # type: ignore

    def shutdownWorkers(self) -> None:
        if self._workers_shutdown:
            return
        self._workers_shutdown = True
        self._whisper_generation += 1
        self._whisper_executor.shutdown(wait=False, cancel_futures=True)
        self._resetBeatThis()
        self._beat_executor.shutdown(wait=False, cancel_futures=True)
        shutdownBeatThisWorker()
        self._logger.info('shutting down workers')
        self._play_seq += 1
        self._preload_download_seq += 1
        self._pending_play_selection = None
        self.current_song = None
        self.current_song_audio = None
        self.clearPreload()
        self._terminateStreamProcesses()
        self._ft_worker.shutdown()

    def stopPlaybackForShutdown(self) -> None:
        player = self._player
        if player is not None:
            player.stop()

    def _registerStreamProcess(self, process: subprocess.Popen[bytes]) -> None:
        with self._stream_process_lock:
            self._stream_processes.add(process)

    def _unregisterStreamProcess(self, process: subprocess.Popen[bytes]) -> None:
        with self._stream_process_lock:
            self._stream_processes.discard(process)

    def _terminateStreamProcesses(self) -> None:
        with self._stream_process_lock:
            processes = list(self._stream_processes)
            self._stream_processes.clear()
        for process in processes:
            if self._workers_shutdown:
                self._terminateProcess(process)
            else:
                threading.Thread(
                    target=self._terminateProcess, args=(process,), daemon=True
                ).start()

    @staticmethod
    def _terminateProcess(
        process: subprocess.Popen[bytes],
        timeout: float = 0.5,
    ) -> None:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=timeout)
                except Exception:
                    pass
            except Exception:
                pass
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except Exception:
                pass

    def _warmFreeThreadedWorker(self) -> None:
        self._callFreeThreadedWorker('base64_decode', {'data': ''}, timeout=10.0)

    def _warmBeatThisWorker(self) -> None:
        if self._workers_shutdown:
            return
        try:
            warmBeatThisWorker()
        except Exception as e:
            self._logger.debug('Beat This worker warmup failed: %s', e)

    def _callFreeThreadedWorker(
        self,
        op: str,
        payload: dict[str, object],
        timeout: float,
    ) -> object | None:
        try:
            return self._ft_worker.call(op, payload, timeout=timeout)
        except Exception as e:
            self._logger.debug('free-threaded worker %s failed: %s', op, e)
            return None

    def _averageColorFromBytes(self, image_bytes: bytes) -> list[float]:
        allow_local_fallback = threading.current_thread() is not threading.main_thread()
        timeout = 1.5 if allow_local_fallback else 0.1
        if allow_local_fallback or self._ft_worker.is_running():
            result = self._callFreeThreadedWorker(
                'average_color',
                {'image': image_bytes},
                timeout=timeout,
            )
            if isinstance(result, (list, tuple)) and len(result) >= 3:
                return [float(result[0]), float(result[1]), float(result[2])]
        if allow_local_fallback:
            return getAverageColorFromBytes(image_bytes)
        return [128, 128, 128]

    def _computeLoudnessGain(
        self,
        target_lufs: float,
        audio: AudioSegment_,
    ) -> float:
        if isinstance(audio, FileAudioSegment):
            return getAdjustedGainFactor(target_lufs, audio)
        try:
            result = self._callFreeThreadedWorker(
                'loudness_gain',
                {
                    'target_lufs': float(target_lufs),
                    'samples': audio.raw_data,
                    'sample_width': int(audio.sample_width),
                    'frame_rate': int(audio.frame_rate),
                    'channels': int(audio.channels),
                },
                timeout=30.0,
            )
            if isinstance(result, (int, float)) and np.isfinite(result):
                return float(result)
        except Exception as e:
            self._logger.debug('free-threaded loudness payload failed: %s', e)
        return getAdjustedGainFactor(target_lufs, audio)

    def _decodeBase64(self, data: str) -> bytes:
        result = self._callFreeThreadedWorker(
            'base64_decode',
            {'data': data},
            timeout=10.0,
        )
        if isinstance(result, bytes):
            return result
        return base64.b64decode(data)

    def setPlaylist(self, playlist: list[SongStorable]) -> None:
        current_song = self.current_song
        self.heart_mode = False
        self._heart_mode_playlist_id = None
        self._heart_mode_loading = False
        self.personal_fm = False
        self._personal_fm_loading = False
        self._private_radar_loading = False
        self._similar_songs_loading = False
        self._cancelCrossfadePlayback()
        self.clearPreload()
        self.playlist = playlist
        self.refreshRandom()
        self.clearReservedNext()
        if current_song not in playlist:
            self.current_index = -1
            self.current_song = None
            self.current_song_audio = None
            self._resetBeatThis()
        event_bus.emit(Events.PLAYLIST_CHANGED)

    def refreshRandom(self) -> None:
        self._randomer.init(self.playlist)

    def setCurrentIndex(self, index: int) -> None:
        self.current_index = index
        self.clearReservedNext()

    def getCurrentRequestBr(self) -> int:
        return self._request_br

    def setRequestBr(self, br: int) -> None:
        if br == self._request_br:
            return
        self._request_br = br
        if self._workers_shutdown:
            return

        self._play_seq += 1
        play_seq = self._play_seq
        song = self.current_song
        self._resetBeatThis()
        player = self._player
        position = player.getPosition() if player is not None else 0.0
        pause_after_load = player.is_paused if player is not None else False
        self._cancelCrossfadePlayback()
        self.clearPreload()
        self.preloaded = False
        self.current_song_audio = None
        self._stream_analysis_tail = None
        if player is not None and song is not None:
            player.loadPrepared(
                PreparedAudioBuffer(
                    np.zeros((0, player.channels), dtype=np.float32),
                    player.sample_rate,
                    player.channels,
                )
            )
        self._terminateStreamProcesses()
        if song is None or player is None:
            return

        song.content_cache_hash = ''
        song.loaded_loudness_gain = False
        player.setVolume(1.0)
        self.total_length = self._storableDuration(song)
        self._startLyricSong(song, True)
        event_bus.emit(Events.STOP_PROGRESS_LOADING)
        event_bus.emit(Events.PLAYBACK_SONG_LOADING, song)
        self._playDownloadingStorable(
            song,
            not song.imageCached(),
            play_seq,
            False,
            position,
            pause_after_load,
        )
        event_bus.emit(Events.REQUEST_BR_CHANGED, br)

    def clearReservedNext(self) -> None:
        self._reserved_next = None

    def clearPreload(self) -> None:
        self._preload_triggered = False
        self.next_song_audio = None
        self.next_song_gain = None
        self.crossfade_info = None
        self.next_song_selection = None
        self._next_song_buffer = None
        self._crossfade_debounce_timer.stop()
        self._pending_crossfade_selection = None
        if self._queued_selection is not None and self._player is not None:
            self._player.cancelQueuedTrack()
        self._queued_selection = None
        self._queued_boundary = None
        self._preload_download_seq += 1
        self._preload_download_song_id = None
        self._pending_play_selection = None

    def _cancelCrossfadePlayback(self) -> None:
        if self._player is not None:
            self._player.cancelQueuedTrack()
        self._queued_selection = None
        self._queued_boundary = None
        self._transition_end = None
        self.crossfading = False
        event_bus.emit(Events.FINISH_CROSSFADE)

    def _seekQueuedPlayback(self, seconds: float) -> None:
        player = self._player
        audio = self.current_song_audio
        if player is None or not isinstance(audio, AudioSegment_):
            return
        was_playing = player.isPlaying()
        gain = player.loudness_gain
        # Restoring the pre-splice PCM keeps the live timeline usable, so the
        # seek can reuse it instead of reloading the track and tearing the
        # output stream down.
        reusable = player.cancelQueuedTrack()
        self._cancelCrossfadePlayback()
        self.clearPreload()
        position = max(0.0, min(seconds, player.getLength()))
        if reusable and player.seekTimeline(position):
            self._preload_triggered = True
            self.preloadNextSong()
            return
        play_seq = self._play_seq
        seek_at = player.getLastSeekTime()

        def _prepareSeek() -> None:
            try:
                prepared = AudioPlayer.prepareBuffer(audio)
            except Exception as e:
                self._logger.exception(e)
                return

            def _applySeek() -> None:
                if (
                    self._play_seq != play_seq
                    or self.current_song_audio is not audio
                    or self._player is not player
                    or player.getLastSeekTime() != seek_at
                ):
                    return
                if not player.replacePreparedForSeek(prepared, position, was_playing):
                    player.loadPrepared(prepared)
                    player.setGain(gain)
                    if was_playing:
                        threading.Thread(
                            target=player.playFromPosition,
                            args=(position,),
                            daemon=True,
                        ).start()
                    else:
                        player.setPosition(position)
                        player.is_paused = True
                self._preload_triggered = True
                self.preloadNextSong()

            self._schedule(_applySeek)

        threading.Thread(target=_prepareSeek, daemon=True).start()

    def isSelectionCurrent(self, selection: PlaySelection | None) -> bool:
        if selection is None:
            return False
        if self.current_index != selection.base_index:
            return False
        if selection.index < 0 or selection.index >= len(self.playlist):
            return False
        return self.playlist[selection.index] is selection.song

    def getNextSelection(
        self,
        mode: PlayMode,
        by_user: bool = False,
        reserve: bool = False,
    ) -> PlaySelection | None:
        if (
            self._reserved_next is not None
            and self._reserved_next.mode == mode
            and self._reserved_next.by_user == by_user
            and self.isSelectionCurrent(self._reserved_next)
        ):
            return self._reserved_next

        selection = self._buildNextSelection(mode, by_user)
        if reserve:
            self._reserved_next = selection
        return selection

    def getNextSong(
        self,
        mode: PlayMode,
        by_user: bool = False,
        reserve: bool = False,
    ) -> SongStorable | None:
        selection = self.getNextSelection(mode, by_user, reserve)
        return selection.song if selection is not None else None

    def consumeNextSelection(
        self,
        mode: PlayMode,
        by_user: bool = False,
    ) -> PlaySelection | None:
        selection = self.getNextSelection(mode, by_user)
        if selection is None:
            return None

        self.current_index = selection.index
        self.clearReservedNext()
        return selection

    def getPreviousSelection(self, mode: PlayMode) -> PlaySelection | None:
        if not self.playlist or self.current_index < 0:
            return None

        if self.current_index > 0:
            index = self.current_index - 1
        elif mode == 'Repeat list':
            index = len(self.playlist) - 1
        else:
            return None

        return PlaySelection(
            index=index,
            song=self.playlist[index],
            mode=mode,
            by_user=True,
            base_index=self.current_index,
        )

    def consumePreviousSelection(self, mode: PlayMode) -> PlaySelection | None:
        selection = self.getPreviousSelection(mode)
        if selection is None:
            return None

        self.current_index = selection.index
        self.clearReservedNext()
        return selection

    def _buildNextSelection(
        self,
        mode: PlayMode,
        by_user: bool,
    ) -> PlaySelection | None:
        if not self.playlist:
            return None

        if self.current_index < 0 or self.current_index >= len(self.playlist):
            if mode == 'Play in order':
                return None
            return self._makeSelection(0, mode, by_user)

        if mode == 'Repeat one' and not by_user:
            return self._makeSelection(self.current_index, mode, by_user)

        if mode == 'Shuffle':
            return self._makeShuffleSelection(mode, by_user)

        next_index = self.current_index + 1
        if next_index < len(self.playlist):
            return self._makeSelection(next_index, mode, by_user)

        if mode == 'Repeat list':
            return self._makeSelection(0, mode, by_user)

        return None

    def _makeShuffleSelection(
        self,
        mode: PlayMode,
        by_user: bool,
    ) -> PlaySelection | None:
        if len(self.playlist) == 1:
            return self._makeSelection(0, mode, by_user)

        start_index = self.current_index
        for _ in range(len(self.playlist) * 2):
            song = self._randomer.random()
            try:
                index = self.playlist.index(song)
            except ValueError:
                self.refreshRandom()
                continue
            if index != start_index:
                return self._makeSelection(index, mode, by_user)

        index = (start_index + 1) % len(self.playlist)
        return self._makeSelection(index, mode, by_user)

    def _makeSelection(
        self,
        index: int,
        mode: PlayMode,
        by_user: bool,
    ) -> PlaySelection:
        return PlaySelection(
            index=index,
            song=self.playlist[index],
            mode=mode,
            by_user=by_user,
            base_index=self.current_index,
        )

    def onEndingNoSound(self) -> None:
        if cfg.skip_nosound:
            event_bus.emit(Events.ENDING_NO_SOUND)

    def onPlayerPositionChanged(self, position: float) -> None:
        player = self._player
        if player is None:
            return
        if self._transition_end is not None:
            if player.current_index >= self._transition_end:
                self._transition_end = None
                self.crossfading = False
                event_bus.emit(Events.FINISH_CROSSFADE)
        selection = self._queued_selection
        boundary = self._queued_boundary
        if selection is None or boundary is None:
            return
        if player.current_index >= boundary[0]:
            self._beginQueuedSong(selection, boundary)
        elif self._queued_crossfade_enabled != cfg.enable_crossfade:
            player.cancelQueuedTrack()
            self._queued_selection = None
            self._queued_boundary = None
            self._queuePreloadedSong(selection)

    def _beginQueuedSong(
        self, selection: PlaySelection, boundary: tuple[int, int]
    ) -> None:
        player = self._player
        audio = self.next_song_audio
        gain = self.next_song_gain
        if player is None or audio is None or gain is None:
            return
        if not self.isSelectionCurrent(selection):
            self.clearPreload()
            return
        prepared = self._next_song_buffer
        if prepared is None:
            return
        frames = self._queued_frames
        self._queued_selection = None
        self._queued_boundary = None
        self.current_index = selection.index
        self.clearReservedNext()
        self.current_song = selection.song
        self.current_song_audio = audio
        self._play_seq += 1
        self._resetBeatThis()
        boundary = player.beginQueuedTrack(boundary[0], frames, gain, boundary[1])
        self.total_length = player.getLength()
        self._startLyricSong(selection.song)
        event_bus.emit(Events.PLAYBACK_SONG_LOADING, selection.song)
        self.crossfading = boundary[1] > player.current_index
        self._transition_end = boundary[1] if self.crossfading else None
        if self.crossfading:
            event_bus.emit(Events.START_CROSSFADE)
        result: dict[str, object] = {'audio': audio}
        self._finishPlaybackLoad(
            selection.song, self._play_seq, result, player.is_paused, False, audio
        )
        self._loadPlaybackImageAsync(selection.song, self._play_seq)

    def refreshCrossfade(self) -> None:
        player = self._player
        if (
            player is None
            or not cfg.enable_crossfade
            or not self._preload_triggered
            or self._preload_download_song_id is not None
            or self._pending_play_selection is not None
            or player.getLength() - player.getPosition() <= cfg.crossfade_max_duration
        ):
            return
        self.clearPreload()
        self._preload_triggered = True
        self.preloadNextSong()

    def _computeCrossfadeInfo(
        self,
        current_audio: AudioSegment_ | None,
        next_audio: AudioSegment_,
        current_song_id: str | None = None,
        next_song_id: str | None = None,
        current_duration_seconds: float | None = None,
        current_gain: float = 1.0,
        next_gain: float = 1.0,
        next_song: SongStorable | None = None,
    ) -> CrossFadeInfo | None:
        if not cfg.enable_crossfade:
            self._logger.info('crossfade skipped -> disabled')
            return None
        if current_audio is None:
            self._logger.info('crossfade skipped -> current audio missing')
            return None
        rate = (
            self._player.sample_rate
            if self._player is not None and self._player.sample_rate > 0
            else current_audio.frame_rate
        )
        duration = (
            current_duration_seconds
            if current_duration_seconds is not None
            else ceil(current_audio.frame_count() * rate / current_audio.frame_rate)
            / rate
        )
        seconds = max(
            30, round(cfg.crossfade_max_duration), round(cfg.crossfade_bpm_window)
        )
        current_audio = crossfadeWindow(
            current_audio, seconds, tail=True, output_rate=rate
        )
        next_audio = crossfadeWindow(next_audio, seconds, tail=False, output_rate=rate)
        beat_grids: tuple[BeatGrid, BeatGrid] | None = None
        song = self.current_song
        if (
            cfg.beat_detection_enabled
            and cfg.crossfade_use_beat_this
            and cfg.crossfade_tempo_match
            and self._pending_play_selection is None
            and song is not None
            and next_song is not None
            and (self._beat_result is not None or self._beat_jobs)
        ):
            generation = self._beat_generation
            preload_seq = self._preload_download_seq
            model = getBeatThisModel().name
            remaining = duration - self.getDisplayPosition()
            deadline = timeLib.monotonic() + min(20, max(0, (remaining - 3) / 2))

            def _cancelled() -> bool:
                return (
                    self._workers_shutdown
                    or self._beat_generation != generation
                    or self._preload_download_seq != preload_seq
                    or self.current_song is not song
                    or (song.content_cache_hash or None) != current_song_id
                    or (next_song.content_cache_hash or None) != next_song_id
                    or not cfg.beat_detection_enabled
                    or not cfg.crossfade_use_beat_this
                    or not cfg.enable_crossfade
                    or not cfg.crossfade_tempo_match
                    or timeLib.monotonic() >= deadline
                )

            try:
                job = self._beat_jobs.get((model, str(song.id)))
                current = (
                    job.result(timeout=max(0, deadline - timeLib.monotonic()))
                    if job is not None
                    else self._beat_result
                )
                if current is not None and current.model == model and not _cancelled():
                    following = self._beat_executor.submit(
                        analyzeBeatThis, next_song, model, _cancelled
                    ).result(timeout=max(0, deadline - timeLib.monotonic()))
                    if following is not None and not _cancelled():
                        beat_grids = (
                            (current.beats, current.downbeats),
                            (following.beats, following.downbeats),
                        )
            except TimeoutError:
                self._logger.debug('Beat This timed out, using waveform for crossfade')
            except Exception:
                self._logger.debug('Beat This crossfade unavailable', exc_info=True)
            if (
                self._preload_download_seq != preload_seq
                or self.current_song is not song
            ):
                return None
        worker_info = self._computeCrossfadeInfoInWorker(
            current_audio,
            next_audio,
            current_song_id,
            next_song_id,
            duration,
            current_gain,
            next_gain,
            rate,
            beat_grids=beat_grids,
        )
        if worker_info is not None:
            info = worker_info
        else:
            try:
                info = getCrossfade(
                    current_audio,
                    next_audio,
                    crossfade_strength=cfg.crossfade_strength,
                    current_song_id=current_song_id,
                    next_song_id=next_song_id,
                    max_duration=cfg.crossfade_max_duration,
                    curve=cfg.crossfade_curve,
                    bpm_window=cfg.crossfade_bpm_window,
                    tempo_match=cfg.crossfade_tempo_match,
                    agc=cfg.crossfade_agc,
                    current_duration_seconds=duration,
                    current_gain=current_gain,
                    next_gain=next_gain,
                    output_rate=rate,
                    beat_grids=beat_grids,
                )
            except Exception as error:
                self._logger.exception('failed to compute crossfade timing: %s', error)
                return None
        self._logger.info(
            'crossfade computed -> '
            f'start={info.start_seconds:.3f}s '
            f'fade={info.fade_seconds:.3f}s '
            f'end={info.end_seconds:.3f}s '
            f'speed={info.target_speed:.2f}x '
            f'ending={info.ending_type} '
            f'transition={info.transition_type} '
            f'timbre={info.timbre_similarity:.2f}'
        )
        if info.fade_seconds <= 0:
            self._logger.info('crossfade skipped -> fade=0.000s')
            return None
        return info

    def _computeCrossfadeInfoInWorker(
        self,
        current_audio: AudioSegment_,
        next_audio: AudioSegment_,
        current_song_id: str | None,
        next_song_id: str | None,
        current_duration_seconds: float | None,
        current_gain: float,
        next_gain: float,
        output_rate: int,
        *,
        beat_grids: tuple[BeatGrid, BeatGrid] | None = None,
    ) -> CrossFadeInfo | None:
        payload: dict[str, object] = {
            'output_rate': output_rate,
            'current': current_audio.raw_data,
            'next': next_audio.raw_data,
            'current_sample_width': current_audio.sample_width,
            'current_sample_rate': current_audio.frame_rate,
            'current_channels': current_audio.channels,
            'next_sample_width': next_audio.sample_width,
            'next_sample_rate': next_audio.frame_rate,
            'next_channels': next_audio.channels,
            'strength': cfg.crossfade_strength,
            'current_song_id': current_song_id,
            'next_song_id': next_song_id,
            'max_duration': cfg.crossfade_max_duration,
            'curve': cfg.crossfade_curve,
            'bpm_window': cfg.crossfade_bpm_window,
            'tempo_match': cfg.crossfade_tempo_match,
            'beat_grids': beat_grids,
            'agc': cfg.crossfade_agc,
            'current_duration_seconds': current_duration_seconds,
            'current_gain': current_gain,
            'next_gain': next_gain,
        }
        result = self._callFreeThreadedWorker('crossfade', payload, timeout=60.0)
        if not isinstance(result, dict):
            return None
        samples_data = result.get('samples')
        samples_shape = result.get('samples_shape')
        if not isinstance(samples_data, bytes) or not isinstance(samples_shape, tuple):
            return None
        try:
            samples = np.frombuffer(samples_data, dtype=np.float32).reshape(
                tuple(int(value) for value in samples_shape)
            )
            return CrossFadeInfo(
                start_seconds=float(result['start_seconds']),
                fade_seconds=float(result['fade_seconds']),
                end_seconds=float(result['end_seconds']),
                sample_rate=int(result['sample_rate']),
                channels=int(result['channels']),
                samples=samples,
                target_speed=float(result.get('target_speed', 1.0)),
                ending_type=str(result.get('ending_type', '')),
                fade_out_profile=tuple(
                    float(value) for value in result.get('fade_out_profile', ())
                ),
                fade_in_profile=tuple(
                    float(value) for value in result.get('fade_in_profile', ())
                ),
                transition_type=str(result.get('transition_type', 'smart_crossfade')),
                timbre_similarity=float(result.get('timbre_similarity', 0.0)),
                beat_phase=float(result.get('beat_phase', 0.0)),
            )
        except (KeyError, TypeError, ValueError):
            self._logger.exception('invalid crossfade worker result')
            return None

    def getDisplayPosition(self) -> float:
        player = self._player
        return player.getPosition() if player is not None else 0.0

    def getDisplaySmoothPosition(self) -> float:
        player = self._player
        return player.getSmoothPosition() if player is not None else 0.0

    def getDisplayLength(self) -> float:
        player = self._player
        return player.getLength() if player is not None else 0.0

    def getDisplayLoadedTime(self) -> float:
        player = self._player
        return player.getLoadedTime() if player is not None else 0.0

    def getDisplayPreparedLead(self) -> float:
        player = self._player
        return player._producerPreparedLead() if player is not None else 0.0

    def setPlaySpeed(self, speed: float) -> None:
        player = self._player
        if player is not None:
            player.stopPlaySpeedAnimation()
            player.setPlaySpeed(speed)

    def setPlayPitch(self, pitch: float) -> None:
        player = self._player
        if player is not None:
            player.setPlayPitch(pitch)

    def restartPlaybackEffects(self) -> None:
        player = self._player
        if player is not None:
            player.restartProducer()

    def _deferCrossfadeQueue(self, player: AudioPlayer) -> bool:
        """Hold the crossfade PCM back until one second after the last seek."""
        elapsed = timeLib.perf_counter() - player.getLastSeekTime()
        if elapsed >= _SEEK_CROSSFADE_DEBOUNCE_SECONDS:
            return False
        remaining = _SEEK_CROSSFADE_DEBOUNCE_SECONDS - elapsed
        self._crossfade_debounce_timer.start(max(1, int(remaining * 1000)))
        return True

    def _flushDeferredCrossfade(self) -> None:
        selection = self._pending_crossfade_selection
        self._pending_crossfade_selection = None
        if selection is None:
            return
        self._queuePreloadedSong(selection)

    def _queueStreamCrossfade(self, selection: PlaySelection) -> None:
        player = self._player
        song = self.current_song
        following = self.next_song_audio
        tail = self._stream_analysis_tail
        if (
            player is None
            or song is None
            or following is None
            or not self.isSelectionCurrent(selection)
        ):
            return
        if not cfg.enable_crossfade or tail is None or not len(tail):
            self._queuePreloadedSong(selection)
            return
        play_seq = self._play_seq
        preload_seq = self._preload_download_seq
        rate = player.sample_rate
        duration = player.getLength()
        current_gain = player.loudness_gain
        next_gain = self.next_song_gain

        def _apply(info: CrossFadeInfo | None) -> None:
            if (
                self._play_seq != play_seq
                or self._preload_download_seq != preload_seq
                or self.next_song_audio is not following
                or self.next_song_selection is not selection
            ):
                return
            self.crossfade_info = info
            self._queuePreloadedSong(selection)

        def _compute() -> None:
            try:
                peak = np.nextafter(1.0, 0.0, dtype=np.float32)
                pcm = np.clip(tail, -1.0, peak)
                pcm = (pcm * 2**31).astype('<i4', copy=False)
                analysis_audio = AudioSegment_(
                    data=pcm.tobytes(),
                    sample_width=4,
                    frame_rate=rate,
                    channels=_STREAM_CHANNELS,
                )
                info = self._computeCrossfadeInfo(
                    analysis_audio,
                    following,
                    current_song_id=song.content_cache_hash or None,
                    next_song_id=selection.song.content_cache_hash or None,
                    current_duration_seconds=duration,
                    current_gain=current_gain,
                    next_gain=next_gain if next_gain is not None else 1.0,
                    next_song=selection.song,
                )
            except Exception:
                self._logger.exception('failed to prepare streaming crossfade')
                info = None
            self._schedule(_apply, info)

        threading.Thread(target=_compute, daemon=True).start()

    def _queuePreloadedSong(self, selection: PlaySelection) -> None:
        player = self._player
        following = self._next_song_buffer
        if (
            player is None
            or following is None
            or not self.isSelectionCurrent(selection)
            or selection != self.next_song_selection
            or self._queued_selection is not None
        ):
            return
        if self._deferCrossfadeQueue(player):
            self._pending_crossfade_selection = selection
            return
        info = self.crossfade_info if cfg.enable_crossfade else None
        transition = None
        start = player.getLength()
        if info is not None and info.fade_seconds > 0:
            transition = PreparedAudioBuffer(
                info.samples, info.sample_rate, info.channels
            )
            start = info.start_seconds
        gain = self.next_song_gain if self.next_song_gain is not None else 1.0
        boundary = player.queueNext(start, transition, following, gain)
        if boundary is None and transition is not None:
            # Late analysis must not rewrite PCM that has reached the DAC.
            boundary = player.queueNext(player.getLength(), None, following, gain)
        if boundary is None:
            self._logger.info('next PCM arrived too late to queue before EOF')
            return
        self._queued_selection = selection
        self._queued_boundary = boundary
        self._queued_crossfade_enabled = cfg.enable_crossfade
        self._queued_frames = ceil(
            len(following.samples) * player.sample_rate / following.sample_rate
        )
        self._logger.info('queued next PCM -> start=%s end=%s', *boundary)

    def _onSongChangedEvent(self, _song_storable: SongStorable) -> None:
        self.refreshLyricPreview()
        if self.personal_fm and self.current_index >= len(self.playlist) - 3:
            self._appendPersonalFMSongsAsync()
        player = self._player
        if player is None or not player.isPlaying():
            return
        if (
            not self._preload_triggered
            and self.getNextSong(
                self.play_mode,
                reserve=True,
            )
            is not None
        ):
            self._preload_triggered = True
            self.preloadNextSong()
        if self.getNextSong(self.play_mode) is None:
            self.preloaded = True

    def _setStorableLoudness(
        self,
        song_storable: SongStorable,
        target_lufs: int,
        gain: float,
    ) -> None:
        favorites_changed = False
        song_id = str(song_storable.id)

        for folder in self._favs_ref:
            for favorite in folder.songs:  # type: ignore
                if str(favorite.id) != song_id:
                    continue
                if (
                    favorite.target_lufs == target_lufs
                    and favorite.loudness_gain == gain
                    and favorite.loaded_loudness_gain
                ):
                    continue
                favorite.target_lufs = target_lufs
                favorite.loudness_gain = gain
                favorite.loaded_loudness_gain = True
                favorites_changed = True

        song_storable.target_lufs = target_lufs
        song_storable.loudness_gain = gain
        song_storable.loaded_loudness_gain = True

        if favorites_changed:
            scheduleFavoritesSave()

    @staticmethod
    def _hasLoadedLoudnessGain(song_storable: SongStorable) -> bool:
        return (
            song_storable.loaded_loudness_gain
            and song_storable.target_lufs == cfg.target_lufs
        )

    def _applyStoredLoudnessGain(self, song_storable: SongStorable) -> None:
        player = self._player
        if player is None:
            return
        gain = (
            song_storable.loudness_gain
            if song_storable.target_lufs == cfg.target_lufs
            else 1.0
        )
        player.setGain(gain)

    def refreshLoudnessGain(self) -> None:
        player = self._player
        song = self.current_song
        audio = self.current_song_audio
        if player is None or song is None or not isinstance(audio, AudioSegment_):
            return

        was_playing = player.isPlaying()
        player.pause()
        self.clearPreload()
        play_seq = self._play_seq
        target_lufs = cfg.target_lufs

        def _compute() -> None:
            gain = self._computeLoudnessGain(target_lufs, audio)

            def _apply() -> None:
                if (
                    self._play_seq != play_seq
                    or self.current_song is not song
                    or self.current_song_audio is not audio
                ):
                    return
                if target_lufs == cfg.target_lufs:
                    self._setStorableLoudness(song, target_lufs, gain)
                    player.setGain(gain)
                if was_playing and not player.isPlaying():
                    player.play()
                if target_lufs == cfg.target_lufs:
                    self._preload_triggered = True
                    self.preloadNextSong()

            self._schedule(_apply)

        threading.Thread(target=_compute, daemon=True).start()

    def preloadNextSong(self) -> None:
        if len(self.playlist) <= 1:
            return

        selection = self.getNextSelection(self.play_mode, reserve=True)
        if selection is None:
            return

        try:
            self.preloaded = False
            self._logger.info('preloading')

            next_song = selection.song
            self._logger.debug(next_song)
            play_seq = self._play_seq
            self._preload_download_seq += 1
            preload_seq = self._preload_download_seq

            def _is_preload_current() -> bool:
                return (
                    play_seq == self._play_seq
                    and preload_seq == self._preload_download_seq
                    and self.isSelectionCurrent(selection)
                )

            def _start_preload(redownload_on_failure: bool = True) -> None:
                threading.Thread(
                    target=lambda: _preload(redownload_on_failure),
                    daemon=True,
                ).start()

            def _download_then_preload(
                image_missing: bool, music_missing: bool
            ) -> None:
                self._logger.info('downloading next song before preload')
                self.next_song_audio = None
                self.next_song_gain = None
                self.next_song_selection = None

                self._preload_download_song_id = str(next_song.id)

                def _after_download(success: bool) -> None:
                    if not _is_preload_current():
                        self._logger.info('discarding stale preload download')
                        return
                    self._preload_download_song_id = None
                    if not success:
                        self._logger.warning('failed to download next song for preload')
                        self._preload_triggered = False
                        if self._pending_play_selection:
                            self._pending_play_selection = None
                            self._emitError(
                                tr('playing_manager.playback_failed'),
                                tr('playing_manager.failed_to_download_song_assets'),
                            )
                        return
                    _start_preload(False)

                self._downloadStorableMissingAssets(
                    next_song,
                    image_missing,
                    music_missing,
                    _after_download,
                    preload_seq=preload_seq,
                )

            def _preload(redownload_on_failure: bool) -> None:
                if not _is_preload_current():
                    self._logger.info('discarding stale preload')
                    return
                try:
                    lock = self._lock
                    if lock is None:
                        song_path = next_song.getMusicPath()
                    else:
                        with lock:
                            song_path = next_song.getMusicPath()
                    cache_key = next_song.content_cache_hash
                    cached = getCachedAudio(cache_key) if cache_key else None
                    if cached is not None:
                        audio = cached
                    else:
                        audio = decodeAudioWithSidecar(
                            song_path,
                            self._ft_worker,
                        )
                        if cache_key:
                            cacheDecodedAudio(cache_key, audio)
                except Exception as e:

                    def _apply_failure(error: Exception) -> None:
                        if not _is_preload_current():
                            return
                        next_song.content_cache_hash = ''
                        scheduleFavoritesSave()
                        self.next_song_audio = None
                        self.next_song_gain = None
                        self.crossfade_info = None
                        self.next_song_selection = None
                        self._logger.warning(
                            f'skipping preload because cached audio is invalid: {error}'
                        )
                        if redownload_on_failure:
                            self._schedule(self.preloadNextSong)

                    if _is_preload_current():
                        self._schedule(_apply_failure, e)
                    return

                if not _is_preload_current():
                    self._logger.info('discarding stale preload')
                    return

                target_lufs = cfg.target_lufs
                has_loaded_gain = self._hasLoadedLoudnessGain(next_song)
                if not has_loaded_gain:
                    gain = self._computeLoudnessGain(target_lufs, audio)
                else:
                    gain = next_song.loudness_gain
                current_audio = self.current_song_audio
                current_song = self.current_song
                player = self._player
                current_gain = player.loudness_gain if player is not None else 1.0
                current_id = (
                    current_song.content_cache_hash
                    if current_song is not None
                    else None
                )
                crossfade_info = self._computeCrossfadeInfo(
                    current_audio,
                    audio,
                    current_song_id=current_id or None,
                    next_song_id=next_song.content_cache_hash or None,
                    current_gain=current_gain,
                    next_gain=gain,
                    next_song=next_song,
                )

                next_buffer = AudioPlayer.prepareBuffer(audio)
                if not _is_preload_current():
                    self._logger.info('discarding stale prepared crossfade buffers')
                    return

                def _apply_preload() -> None:
                    if not _is_preload_current():
                        self._logger.info('discarding stale prepared crossfade buffers')
                        return
                    if not has_loaded_gain:
                        self._setStorableLoudness(next_song, target_lufs, gain)
                    self.next_song_audio = audio
                    self.next_song_gain = gain
                    self.crossfade_info = crossfade_info
                    self._next_song_buffer = next_buffer
                    self.next_song_selection = selection
                    self.preloaded = True

                    self._logger.debug(
                        f'preload -> gain {self.next_song_gain} {cfg.target_lufs=}'
                    )
                    self._logger.info('preloaded')
                    self._logger.debug(
                        f'(Types) {type(self.next_song_audio)=} '
                        f'{type(self.next_song_gain)=}'
                    )
                    if cfg.whisper_enabled:
                        self._queueWhisperLyrics(next_song)
                    if current_audio is None:
                        if self._stream_analysis_tail is not None:
                            self._queueStreamCrossfade(selection)
                        elif getattr(self._player, '_growing_file_path', None) is None:
                            self._queuePreloadedSong(selection)
                        else:
                            self._logger.info(
                                'waiting for stream completion before queueing next song'
                            )
                    else:
                        self._queuePreloadedSong(selection)

                    if self._pending_play_selection:
                        sel = self._pending_play_selection
                        self._pending_play_selection = None
                        self.current_index = sel.index
                        self.clearReservedNext()
                        self.playPreloadedSong(sel)

                self._schedule(_apply_preload)

            image_missing, music_missing = self._storable_asset_missing(next_song)
            if image_missing or music_missing:
                _download_then_preload(image_missing, music_missing)
            else:
                _start_preload()
        finally:
            self._logger.debug('started preload thread')

    def playNext(self, byuser: bool) -> None:
        if self.heart_mode and self.current_index >= len(self.playlist) - 3:
            self._appendHeartModeSongsAsync()
        if self.personal_fm and self.current_index >= len(self.playlist) - 3:
            self._appendPersonalFMSongsAsync()

        self._logger.debug(
            f'(Types) {type(self.next_song_audio)=} {type(self.next_song_gain)=}'
        )

        selection = self.getNextSelection(self.play_mode, by_user=byuser)
        if selection is None:
            self._emitError(
                tr('playing_manager.warning'),
                tr('playing_manager.last_song_in_playlist'),
            )
            player = self._player
            if player is not None:
                player.setPosition(0)
            return

        if (
            self._preload_download_song_id is not None
            and str(selection.song.id) == self._preload_download_song_id
            and byuser
        ):
            self._logger.info('bypassing in-progress preload for manual next')
            self._preload_download_seq += 1
            self._preload_download_song_id = None
            self._pending_play_selection = None

        if (
            isinstance(self.next_song_audio, AudioSegment_)
            and isinstance(self.next_song_gain, float)
            and self.next_song_selection == selection
            and self.isSelectionCurrent(selection)
        ):
            consumed = self.consumeNextSelection(self.play_mode, by_user=byuser)
            if consumed is None:
                return
            self.playPreloadedSong(consumed)
            return

        consumed = self.consumeNextSelection(self.play_mode, by_user=byuser)
        if consumed is None:
            return
        self.playSongAtIndex(consumed.index)

    def playPreloadedSong(self, selection: PlaySelection) -> None:
        if (not isinstance(self.next_song_audio, AudioSegment_)) or (
            not isinstance(self.next_song_gain, float)
        ):
            self._logger.error(
                f'cant play preloaded song: (Types) {type(self.next_song_audio)=} {type(self.next_song_gain)=}'
            )
            return

        self._logger.info('using preloaded song')
        self.playStorable(selection.song, preloaded_audio=self.next_song_audio)

    def playLast(self) -> None:
        selection = self.consumePreviousSelection(self.play_mode)
        if selection is None:
            self._emitError(
                tr('playing_manager.warning'),
                tr('playing_manager.first_song_in_playlist'),
            )
            player = self._player
            if player is not None:
                player.setPosition(0)
            return

        self.clearPreload()
        self.playSongAtIndex(selection.index)

    def continueLastSong(self, index: int) -> None:
        if index < 0 or index >= len(self.playlist):
            return

        self.current_index = index
        song_storable = self.playlist[index]
        self.playStorable(
            song_storable,
            restore_position=cfg.last_playing_time,
            pause_after_load=True,
            mark_loaded=True,
        )

    def playSongAtIndex(self, index: int) -> None:
        if index < 0 or index >= len(self.playlist):
            return

        self._cancelCrossfadePlayback()
        self.clearPreload()
        self.current_index = index
        self.playStorable(self.playlist[index])

    def playPlaylistStorable(self, storable: SongStorable) -> None:
        try:
            self.current_index = self.playlist.index(storable)
        except ValueError:
            return
        self._cancelCrossfadePlayback()
        self.clearPreload()
        self.playStorable(storable)

    def _heartModeSeed(self) -> SongStorable | None:
        if self.current_song is not None:
            return self.current_song
        if 0 <= self.current_index < len(self.playlist):
            return self.playlist[self.current_index]
        if self.playlist:
            return self.playlist[0]
        return None

    def _appendHeartModeSongsAsync(self, count: int = 20) -> None:
        if (
            not self.heart_mode
            or self._heart_mode_playlist_id is None
            or self._heart_mode_loading
        ):
            return
        seed = self._heartModeSeed()
        if seed is None:
            return
        playlist_id = self._heart_mode_playlist_id
        self._heart_mode_loading = True

        def _load() -> None:
            try:
                songs = getBackend().getHeartModeSongs(
                    seed.id,
                    playlist_id,
                    start_music_id=seed.id,
                    count=count,
                )
            except Exception as e:
                self._logger.exception(e)
                return

            def _apply() -> None:
                if not self.heart_mode or self._heart_mode_playlist_id != playlist_id:
                    return
                existing_ids = {str(song.id) for song in self.playlist}
                added = [song for song in songs if str(song.id) not in existing_ids]
                if not added:
                    return
                self.playlist.extend(added)
                self.refreshRandom()
                event_bus.emit(Events.PLAYLIST_CHANGED)

            self._schedule(_apply)

        asyncTask(
            _load,
            (),
            self._mwindow_obj,
            finished=lambda: setattr(self, '_heart_mode_loading', False),
        )

    def _appendPersonalFMSongsAsync(self) -> None:
        if not self.personal_fm or self._personal_fm_loading:
            return
        self._personal_fm_loading = True

        def _load() -> None:
            try:
                songs = getBackend().getPersonalFMSongs()
            except Exception as e:
                self._logger.exception(e)
                return

            def _apply() -> None:
                if not self.personal_fm:
                    return
                existing_ids = {str(song.id) for song in self.playlist}
                added = [song for song in songs if str(song.id) not in existing_ids]
                if not added:
                    return
                self.playlist.extend(added)
                self.refreshRandom()
                event_bus.emit(Events.PLAYLIST_CHANGED)

            self._schedule(_apply)

        asyncTask(
            _load,
            (),
            self._mwindow_obj,
            finished=lambda: setattr(self, '_personal_fm_loading', False),
        )

    def startHeartMode(self) -> None:
        seed = self._heartModeSeed()

        def _emit_error(title: str, message: str) -> None:
            self._schedule(self._emitError, title, message)

        def _load(seed_song: SongStorable | None) -> None:
            try:
                backend = getBackend()
                if not backend.loggedIn():
                    _emit_error(
                        tr('home_page.heart_mode'),
                        tr('home_page.heart_mode_login_required'),
                    )
                    return

                liked_playlist = backend.getLikedPlaylist()
                if liked_playlist is None:
                    _emit_error(
                        tr('home_page.heart_mode'),
                        tr('home_page.heart_mode_no_seed'),
                    )
                    return

                seed = seed_song
                if seed is None:
                    liked_songs = backend.getPlaylistTracks(liked_playlist.id)
                    seed = liked_songs[0] if liked_songs else None
                if seed is None:
                    daily_songs = backend.getDailyRecommendSongs()
                    seed = daily_songs[0] if daily_songs else None
                if seed is None:
                    _emit_error(
                        tr('home_page.heart_mode'),
                        tr('home_page.heart_mode_no_seed'),
                    )
                    return

                songs = backend.getHeartModeSongs(
                    seed.id,
                    liked_playlist.id,
                    start_music_id=seed.id,
                    count=24,
                )
                if not songs:
                    _emit_error(
                        tr('home_page.heart_mode'),
                        tr('home_page.heart_mode_empty'),
                    )
                    return

                if all(str(song.id) != str(seed.id) for song in songs):
                    songs.insert(0, seed)

                def _apply() -> None:
                    self.heart_mode = True
                    self._heart_mode_playlist_id = liked_playlist.id
                    self.personal_fm = False
                    self._personal_fm_loading = False
                    self._private_radar_loading = False
                    self._similar_songs_loading = False
                    self._cancelCrossfadePlayback()
                    self.clearPreload()
                    self.playlist = songs
                    self.refreshRandom()
                    self.clearReservedNext()
                    self.current_index = 0
                    event_bus.emit(Events.PLAYLIST_CHANGED)
                    self.playSongAtIndex(0)

                self._schedule(_apply)
            except Exception as e:
                self._logger.exception(e)
                _emit_error(
                    tr('home_page.heart_mode'),
                    tr('home_page.heart_mode_failed'),
                )

        asyncTask(_load, (seed,), self._mwindow_obj)

    def startPersonalFM(self) -> None:
        if self._personal_fm_loading:
            return
        self._personal_fm_loading = True

        def _emit_error(title: str, message: str) -> None:
            self._schedule(self._emitError, title, message)

        def _load() -> None:
            try:
                backend = getBackend()
                if not backend.loggedIn():
                    _emit_error(
                        tr('home_page.private_roam'),
                        tr('home_page.private_roam_login_required'),
                    )
                    return

                songs = backend.getPersonalFMSongs()
                if not songs:
                    _emit_error(
                        tr('home_page.private_roam'),
                        tr('home_page.private_roam_empty'),
                    )
                    return

                def _apply() -> None:
                    self.heart_mode = False
                    self._heart_mode_playlist_id = None
                    self._heart_mode_loading = False
                    self.personal_fm = True
                    self._private_radar_loading = False
                    self._similar_songs_loading = False
                    self._cancelCrossfadePlayback()
                    self.clearPreload()
                    self.playlist = songs
                    self.refreshRandom()
                    self.clearReservedNext()
                    self.current_index = 0
                    event_bus.emit(Events.PLAYLIST_CHANGED)
                    self.playSongAtIndex(0)

                self._schedule(_apply)
            except Exception as e:
                self._logger.exception(e)
                _emit_error(
                    tr('home_page.private_roam'),
                    tr('home_page.private_roam_failed'),
                )

        asyncTask(
            _load,
            (),
            self._mwindow_obj,
            finished=lambda: setattr(self, '_personal_fm_loading', False),
        )

    def startPrivateRadar(self) -> None:
        if self._private_radar_loading:
            return
        self._private_radar_loading = True

        def _emit_error(title: str, message: str) -> None:
            self._schedule(self._emitError, title, message)

        def _load() -> None:
            try:
                backend = getBackend()
                if not backend.loggedIn():
                    _emit_error(
                        tr('home_page.private_radar'),
                        tr('home_page.private_radar_login_required'),
                    )
                    return

                songs = backend.getPrivateRadarSongs()
                if not songs:
                    _emit_error(
                        tr('home_page.private_radar'),
                        tr('home_page.private_radar_empty'),
                    )
                    return

                def _apply() -> None:
                    self.heart_mode = False
                    self._heart_mode_playlist_id = None
                    self._heart_mode_loading = False
                    self.personal_fm = False
                    self._personal_fm_loading = False
                    self._similar_songs_loading = False
                    self._cancelCrossfadePlayback()
                    self.clearPreload()
                    self.playlist = songs
                    self.refreshRandom()
                    self.clearReservedNext()
                    self.current_index = 0
                    event_bus.emit(Events.PLAYLIST_CHANGED)
                    self.playSongAtIndex(0)

                self._schedule(_apply)
            except Exception as e:
                self._logger.exception(e)
                _emit_error(
                    tr('home_page.private_radar'),
                    tr('home_page.private_radar_failed'),
                )

        asyncTask(
            _load,
            (),
            self._mwindow_obj,
            finished=lambda: setattr(self, '_private_radar_loading', False),
        )

    def startSimilarSongs(self) -> None:
        if self._similar_songs_loading:
            return
        self._similar_songs_loading = True

        def _emit_error(title: str, message: str) -> None:
            self._schedule(self._emitError, title, message)

        def _load() -> None:
            try:
                backend = getBackend()
                if not backend.loggedIn():
                    _emit_error(
                        tr('home_page.similar_songs'),
                        tr('home_page.similar_songs_login_required'),
                    )
                    return

                songs = backend.getSimilarFMSongs()
                if not songs:
                    _emit_error(
                        tr('home_page.similar_songs'),
                        tr('home_page.similar_songs_empty'),
                    )
                    return

                def _apply() -> None:
                    self.heart_mode = False
                    self._heart_mode_playlist_id = None
                    self._heart_mode_loading = False
                    self.personal_fm = False
                    self._personal_fm_loading = False
                    self._private_radar_loading = False
                    self._cancelCrossfadePlayback()
                    self.clearPreload()
                    self.playlist = songs
                    self.refreshRandom()
                    self.clearReservedNext()
                    self.current_index = 0
                    event_bus.emit(Events.PLAYLIST_CHANGED)
                    self.playSongAtIndex(0)

                self._schedule(_apply)
            except Exception as e:
                self._logger.exception(e)
                _emit_error(
                    tr('home_page.similar_songs'),
                    tr('home_page.similar_songs_failed'),
                )

        asyncTask(
            _load,
            (),
            self._mwindow_obj,
            finished=lambda: setattr(self, '_similar_songs_loading', False),
        )

    def _storable_asset_missing(self, song_storable: SongStorable) -> tuple[bool, bool]:
        backend = getBackend()
        return not song_storable.imageCached(), not song_storable.audioCached(
            backend.loggedIn(), int(backend.getUserVipType())
        )

    def _downloadStorableMissingAssets(
        self,
        song_storable: SongStorable,
        image_missing: bool,
        music_missing: bool,
        finished: Callable[[bool], None],
        *,
        preload_seq: int | None = None,
    ) -> None:
        request_br = self._request_br
        play_seq = self._play_seq
        image_hash = ''
        audio_hash = ''

        def _current() -> bool:
            return (
                play_seq == self._play_seq
                and request_br == self._request_br
                and (preload_seq is None or preload_seq == self._preload_download_seq)
            )

        def _progress(value: float) -> None:
            if _current():
                event_bus.emit(Events.UPDATE_LOADING_PROGRESS, value)

        def _prepare() -> None:
            nonlocal image_hash, audio_hash
            try:
                if image_missing:
                    detail = getBackend().getTrackDetail(song_storable.id)
                    song_storable.ensureDetails(detail)
                    response = requests.get(detail.cover_url, timeout=30)
                    response.raise_for_status()
                    if not response.content or not _current():
                        return
                    image_hash = storeCacheFile(response.content, IMAGE_DATA_DIR)
                if music_missing and _current():
                    audio = getBackend().getTrackAudio(
                        str(song_storable.id), bitrate=request_br
                    )
                    if not audio.url or not _current():
                        return
                    data = downloadBytes(
                        audio.url,
                        _AUDIO_HEADERS,
                        None,
                        lambda value: self._schedule(_progress, value),
                    )
                    if data and _current():
                        audio_hash = storeCacheFile(data, MUSIC_DATA_DIR)
            except Exception:
                self._logger.exception('failed to prepare song assets')

        def _on_prepared() -> None:
            if (
                music_missing
                and play_seq == self._play_seq
                and (_current() or self._preload_download_song_id is None)
            ):
                event_bus.emit(Events.STOP_PROGRESS_LOADING)
            if (
                not _current()
                or (image_missing and not image_hash)
                or (music_missing and not audio_hash)
            ):
                finished(False)
                return
            try:
                song_storable.applyCacheHashes(image_hash, audio_hash)
                scheduleFavoritesSave()
            except Exception:
                self._logger.exception('failed to update song cache')
                finished(False)
                return
            if image_hash:
                event_bus.emit(Events.IMAGE_ASSET_PERSISTED, song_storable)
            finished(True)

        if music_missing:
            event_bus.emit(Events.START_PROGRESS_LOADING)
            _progress(0.0)
        asyncTask(_prepare, (), self._mwindow_obj, _on_prepared)

    def _downloadMissingStorableAssets(
        self,
        song_storable: SongStorable,
        image_missing: bool,
        music_missing: bool,
        after_download: Callable[[], None] | None = None,
    ) -> None:
        player = self._player
        if player is not None:
            player.stop(drain_stream=False)
        self.current_song = song_storable
        event_bus.emit(Events.PLAYBACK_SONG_LOADING, song_storable)

        play_seq = self._play_seq

        def _play_after_download(success: bool) -> None:
            if play_seq != self._play_seq or self.current_song is not song_storable:
                return
            if not success:
                self._emitError(
                    tr('playing_manager.playback_failed'),
                    tr('playing_manager.failed_to_download_missing_cached_files'),
                )
                return
            if after_download is not None:
                after_download()
            else:
                self.playStorable(song_storable)

        self._downloadStorableMissingAssets(
            song_storable,
            image_missing,
            music_missing,
            _play_after_download,
        )

    def ensureAssets(
        self,
        song_storable: SongStorable,
        after_download: Callable[[], None] | None = None,
    ) -> bool:
        image_missing, music_missing = self._storable_asset_missing(song_storable)
        if image_missing or music_missing:
            if (
                self._preload_download_song_id is not None
                and str(song_storable.id) == self._preload_download_song_id
            ):
                self._logger.info(
                    'ensureAssets: reusing in-progress preload download for %s',
                    song_storable.id,
                )
                self._pending_play_selection = PlaySelection(
                    index=self.current_index,
                    song=song_storable,
                    mode=self.play_mode,
                    by_user=True,
                    base_index=self.current_index,
                )
                event_bus.emit(Events.PLAYBACK_SONG_LOADING, song_storable)
                return False
            self._downloadMissingStorableAssets(
                song_storable,
                image_missing,
                music_missing,
                after_download,
            )
            return False
        return True

    def _loadStorableAudio(
        self,
        song_storable: SongStorable,
        preloaded_audio: AudioSegment_ | None = None,
    ) -> AudioSegment_ | Any:
        if preloaded_audio is not None:
            return preloaded_audio

        music_path = song_storable.getMusicPath()
        cache_key = song_storable.content_cache_hash
        cached = getCachedAudio(cache_key) if cache_key else None
        if cached is not None:
            return cached
        audio = decodeAudioWithSidecar(music_path, self._ft_worker)
        if cache_key:
            cacheDecodedAudio(cache_key, audio)
        return audio

    def _storableDuration(
        self,
        song_storable: SongStorable,
        fallback: float = 0.0,
    ) -> float:
        if song_storable.duration > 0:
            return song_storable.duration / 1000
        return fallback

    def _loadPlaybackImage(
        self,
        song_storable: SongStorable,
        result: dict[str, object],
        target: QSize | None = None,
    ) -> None:
        try:
            image_bytes = song_storable.getImageBytes()
            result['image'] = image_bytes
            image = loadImageFromBytes(image_bytes, target)
            result['image_qimage'] = image
            result['image_png'] = encodePng(image)
            result['avg_color'] = self._averageColorFromBytes(image_bytes)
        except FileNotFoundError as e:
            self._logger.warning('skipping missing playback image: %s', e)
        except Exception:
            self._logger.exception('failed to load image bytes for playback')

    def _coverTargetSize(self) -> QSize | None:
        page = getattr(self.ctx, 'playing_page', None)
        label = getattr(page, 'img_label', None)
        if label is None:
            return None
        return QSize(label.size())

    def _loadPlaybackImageAsync(
        self, song_storable: SongStorable, play_seq: int
    ) -> None:
        target = self._coverTargetSize()
        result: dict[str, object] = {}

        def _load() -> None:
            self._loadPlaybackImage(song_storable, result, target)

        def _apply() -> None:
            if play_seq != self._play_seq or self.current_song is not song_storable:
                return
            image_bytes = result.get('image')
            image = result.get('image_qimage')
            image_png = result.get('image_png')
            avg_color = result.get('avg_color')
            if isinstance(image_bytes, bytes) and isinstance(image, QImage):
                event_bus.emit(
                    Events.PLAYBACK_IMAGE_LOADED,
                    song_storable,
                    image_bytes,
                    avg_color,
                    image,
                    image_png if isinstance(image_png, bytes) else b'',
                )

        asyncTask(_load, (), self._mwindow_obj, _apply)

    def _finishPlaybackLoad(
        self,
        song_storable: SongStorable,
        play_seq: int,
        result: dict[str, object],
        pause_after_load: bool,
        mark_loaded: bool,
        gain_audio: AudioSegment_ | None,
    ) -> None:
        if play_seq != self._play_seq or self.current_song is not song_storable:
            return

        if gain_audio is not None:

            def _setMaxBr() -> None:
                target_br = min(
                    getBackend().getSongQualityPrivilege(song_storable.id).max_br,
                    self.ctx.config.target_request_br,
                )

                def _applyMaxBr() -> None:
                    if (
                        play_seq == self._play_seq
                        and self.current_song is song_storable
                    ):
                        self._logger.debug(f'max usable br: {target_br}')
                        if self.crossfading:
                            if target_br != self._request_br:
                                self._request_br = target_br
                                event_bus.emit(Events.REQUEST_BR_CHANGED, target_br)
                                self.clearPreload()
                                self._onSongChangedEvent(song_storable)
                        else:
                            self.setRequestBr(target_br)

                self._schedule(_applyMaxBr)

            asyncTask(_setMaxBr, (), self)

        self.clearPreload()
        if mark_loaded:
            self.preloaded = True

        playlist_changed = False
        if song_storable not in self.playlist:
            self.playlist.insert(self.current_index, song_storable)
            self.refreshRandom()
            playlist_changed = True

        if playlist_changed:
            event_bus.emit(Events.PLAYLIST_CHANGED)
        self._show_original_lyrics(song_storable)
        self._compute_gain_async(song_storable, gain_audio, play_seq)
        self._queueBeatThis(song_storable)
        self._download_update_lyrics(song_storable)

        event_bus.emit(Events.SONG_CHANGED, song_storable)
        image_bytes = result.get('image')
        image = result.get('image_qimage')
        image_png = result.get('image_png')
        avg_color = result.get('avg_color')
        if isinstance(image_bytes, bytes) and isinstance(image, QImage):
            event_bus.emit(
                Events.PLAYBACK_IMAGE_LOADED,
                song_storable,
                image_bytes,
                avg_color,
                image,
                image_png if isinstance(image_png, bytes) else b'',
            )
        event_bus.emit(Events.PLAY_STATE_CHANGED, not pause_after_load)
        event_bus.emit(Events.POST_PLAY_STORABLE, song_storable)

        previous = self._last_storable
        started = timeLib.time()
        played = started - self._play_storable_time
        self._play_storable_time = started
        self._last_storable = song_storable

        def _logAction() -> None:
            if previous is not None and played >= 30:
                previous.incrementCount(1)
            try:
                backend = getBackend()
            except Exception:
                self._logger.exception('failed to create backend for playback log')
                return

            if previous is not None:
                try:
                    backend.recordPlayed(previous, played)
                    self._logger.info(f'logged playback action id={previous.id}')
                except Exception:
                    self._logger.exception('failed to report playback completion')
            try:
                backend.recordPlay(song_storable)
                self._logger.info(f'logged start play action id={song_storable.id}')
            except Exception:
                self._logger.exception('failed to report play start')

        asyncTask(_logAction, (), self._mwindow_obj)

    def _playDownloadingStorable(
        self,
        song_storable: SongStorable,
        image_missing: bool,
        play_seq: int,
        mark_loaded: bool,
        restore_position: float | None = None,
        pause_after_load: bool = False,
    ) -> None:
        self._stream_analysis_tail = None
        player = self._player
        if player is None:
            return
        device_id = player._device_id
        request_br = self._request_br

        class PrepareInfo(TypedDict):
            error: str | None
            image_hash: str
            music_url: str | None
            sample_rate: int
            request_br: int

        prepared: PrepareInfo = PrepareInfo(
            error=None,
            image_hash='',
            music_url=None,
            sample_rate=0,
            request_br=request_br,
        )
        stream_sample_rate = 0
        result: dict[str, object] = {}
        audio_hash = ''
        state = {
            'started': False,
            'starting': False,
            'cancelled': False,
        }
        temp_path: Path | None = None

        def _is_current() -> bool:
            return play_seq == self._play_seq and self.current_song is song_storable

        def _refresh_current_audio() -> None:
            if not _is_current():
                return
            try:
                audio = self._loadStorableAudio(song_storable)
            except Exception:
                self._logger.exception('failed to load completed streaming audio')
                return

            def _apply() -> None:
                if not _is_current():
                    return
                self.current_song_audio = audio
                self._compute_gain_async(song_storable, audio, play_seq)

            self._schedule(_apply)

        def _cleanup(path: Path) -> None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                self._logger.exception('failed to delete stream temp file')

        def _try_start_playback() -> None:
            state['starting'] = False
            if state['started'] or not _is_current():
                return
            player = self._player
            if player is None:
                return
            if player.getLength() <= 0:
                return

            state['started'] = True
            self.total_length = self._storableDuration(
                song_storable,
                player.getLength(),
            )
            self._applyStoredLoudnessGain(song_storable)
            if restore_position is None:
                player.play()
            else:
                position = min(restore_position, player.getLength())
                if pause_after_load:
                    player.setPosition(position)
                    player.is_paused = True
                else:
                    threading.Thread(
                        target=player.playFromPosition,
                        args=(position,),
                        daemon=True,
                    ).start()
            self._finishPlaybackLoad(
                song_storable,
                play_seq,
                result,
                pause_after_load,
                mark_loaded,
                None,
            )
            self._loadPlaybackImageAsync(song_storable, play_seq)

        def _schedule_start() -> None:
            if state['started'] or state['starting']:
                return
            state['starting'] = True
            self._schedule(_try_start_playback)

        def _emit_progress(progress: float) -> None:
            if _is_current():
                event_bus.emit(Events.UPDATE_LOADING_PROGRESS, progress)

        def _stop_progress() -> None:
            if _is_current():
                event_bus.emit(Events.STOP_PROGRESS_LOADING)

        report_progress = throttledProgress(
            lambda progress: self._schedule(_emit_progress, progress)
        )

        def _decode_stream(path: Path, music_url: str) -> None:
            analysis_chunks: list[np.ndarray] = []
            analysis_frames = 0
            tail = None
            success = False
            process = None
            downloader = None
            try:
                if not _is_current():
                    return
                process = subprocess.Popen(
                    [
                        AudioSegment_.converter,
                        '-hide_banner',
                        '-loglevel',
                        'error',
                        '-i',
                        'pipe:0',
                        '-vn',
                        '-f',
                        'f32le',
                        '-acodec',
                        'pcm_f32le',
                        '-ac',
                        str(_STREAM_CHANNELS),
                        '-ar',
                        str(stream_sample_rate),
                        'pipe:1',
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                self._registerStreamProcess(process)
                stdout = process.stdout
                if not _is_current() or stdout is None:
                    return
                downloader = threading.Thread(
                    target=_download, args=(path, music_url, process), daemon=True
                )
                downloader.start()
                while True:
                    pcm_data = stdout.read(stream_sample_rate * _STREAM_CHANNELS * 4)
                    if not pcm_data:
                        break
                    player = self._player
                    if player is None or not _is_current():
                        return
                    valid_len = len(pcm_data) - (len(pcm_data) % (_STREAM_CHANNELS * 4))
                    chunk = (
                        np
                        .frombuffer(pcm_data[:valid_len], dtype='<f4')
                        .reshape(-1, _STREAM_CHANNELS)
                        .astype(np.float32, copy=True)
                    )
                    loaded_time = player.appendGrowingStreamPcm(
                        path,
                        pcm_data,
                        _STREAM_CHANNELS,
                    )
                    analysis_chunks.append(chunk)
                    analysis_frames += len(chunk)
                    max_frames = _STREAM_ANALYSIS_SECONDS * stream_sample_rate
                    if analysis_frames > max_frames:
                        trim = analysis_frames - max_frames
                        while trim > 0 and analysis_chunks:
                            first = analysis_chunks[0]
                            if len(first) <= trim:
                                trim -= len(first)
                                analysis_frames -= len(first)
                                analysis_chunks.pop(0)
                            else:
                                analysis_chunks[0] = first[trim:]
                                analysis_frames -= trim
                                trim = 0
                    if loaded_time >= (
                        _STREAM_PLAY_MIN_SECONDS + (restore_position or 0.0)
                    ):
                        _schedule_start()
                returncode = process.wait()
                if returncode == 0 and analysis_chunks and _is_current():
                    tail = np.concatenate(analysis_chunks, axis=0)
                    success = True
            except Exception:
                if _is_current():
                    self._logger.exception('failed to decode streaming audio')
            finally:
                if process is not None:
                    if process.poll() is None:
                        state['cancelled'] = True
                        self._terminateProcess(process, timeout=0.3)
                    self._unregisterStreamProcess(process)
                if downloader is not None and downloader.ident is not None:
                    downloader.join()
                _cleanup(path)
                self._schedule(
                    _on_stream_finished, path, success and bool(audio_hash), tail
                )

        def _download(
            path: Path,
            music_url: str,
            process: subprocess.Popen[bytes],
        ) -> None:
            nonlocal audio_hash
            digest = hashlib.sha256()
            downloaded = 0
            total_size = 0
            try:
                with requests.get(
                    music_url,
                    headers=_AUDIO_HEADERS,
                    stream=True,
                    timeout=30,
                ) as response:
                    response.raise_for_status()
                    content_length = response.headers.get('content-length')
                    if content_length:
                        total_size = int(content_length)

                    stdin = process.stdin
                    with open(path, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=65536):
                            if not chunk:
                                continue
                            if state['cancelled'] or not _is_current():
                                return
                            f.write(chunk)
                            digest.update(chunk)
                            if stdin is not None:
                                try:
                                    stdin.write(chunk)
                                    stdin.flush()
                                except (BrokenPipeError, OSError):
                                    stdin = None
                            downloaded += len(chunk)
                            if total_size > 0:
                                report_progress(downloaded / total_size)

                if state['cancelled'] or not _is_current() or not downloaded:
                    return
                cache_hash = digest.hexdigest()
                commitCacheFile(path, cache_hash)
                audio_hash = cache_hash
            except Exception:
                if not state['cancelled'] and _is_current():
                    self._logger.exception('failed to download streaming audio')
            finally:
                try:
                    if process.stdin is not None:
                        process.stdin.close()
                except (OSError, ValueError):
                    pass

        def _on_stream_finished(
            path: Path, success: bool, tail: np.ndarray | None
        ) -> None:
            if not _is_current():
                return
            _stop_progress()
            player = self._player
            if player is None:
                return
            player.finishGrowingStream(path)
            if audio_hash:
                song_storable.applyCacheHashes(audio_hash=audio_hash)
                scheduleFavoritesSave()
            if not success:
                if state['started']:
                    if self.next_song_selection is not None:
                        self._queuePreloadedSong(self.next_song_selection)
                    return
                if audio_hash:
                    self.playStorable(
                        song_storable,
                        restore_position=restore_position,
                        pause_after_load=pause_after_load,
                    )
                else:
                    self._emitError(
                        tr('playing_manager.playback_failed'),
                        tr('playing_manager.failed_to_download_missing_cached_files'),
                    )
                return
            if not state['started'] and player.getLength() <= 0:
                self._emitError(
                    tr('playing_manager.playback_failed'),
                    tr('playing_manager.failed_to_start_streaming_playback'),
                )
                return
            self._stream_analysis_tail = tail
            if state['started']:
                self.total_length = self._storableDuration(
                    song_storable,
                    player.getLength(),
                )
                self._queueBeatThis(song_storable)
                if cfg.whisper_enabled:
                    self._download_update_lyrics(song_storable)
            else:
                _try_start_playback()
            if self.next_song_selection is not None:
                self._queueStreamCrossfade(self.next_song_selection)
            threading.Thread(target=_refresh_current_audio, daemon=True).start()

        def _prepare() -> None:
            nonlocal temp_path, stream_sample_rate
            try:
                if image_missing:
                    detail = getBackend().getTrackDetail(song_storable.id)
                    song_storable.ensureDetails(detail)
                    response = requests.get(detail.cover_url, timeout=30)
                    response.raise_for_status()
                    if not response.content:
                        raise ValueError('Empty playback image')
                    prepared['image_hash'] = storeCacheFile(
                        response.content, IMAGE_DATA_DIR
                    )
                else:
                    song_storable.ensureDetails()
                if not _is_current():
                    return
                prepared['request_br'] = min(
                    getBackend().getSongQualityPrivilege(song_storable.id).max_br,
                    self.ctx.config.target_request_br,
                )
                audio = getBackend().getTrackAudio(
                    str(song_storable.id),
                    bitrate=prepared['request_br'],
                )
                prepared['music_url'] = audio.url
                prepared['sample_rate'] = audio.sample_rate
                if audio.url and prepared['sample_rate'] <= 0:
                    probe = subprocess.run(
                        [
                            get_prober_name(),
                            '-v',
                            'error',
                            '-select_streams',
                            'a:0',
                            '-show_entries',
                            'stream=sample_rate',
                            '-of',
                            'default=noprint_wrappers=1:nokey=1',
                            audio.url,
                        ],
                        capture_output=True,
                        check=True,
                        timeout=30,
                    )
                    prepared['sample_rate'] = int(probe.stdout.strip())
                if prepared['sample_rate'] <= 0:
                    raise ValueError('Invalid streaming audio sample rate')
                if not _is_current() or not audio.url:
                    return
                stream_sample_rate = prepared['sample_rate']
                device = sd.query_devices(device_id, 'output')
                channels = min(_STREAM_CHANNELS, int(device['max_output_channels']))
                try:
                    sd.check_output_settings(
                        device=device_id,
                        channels=channels,
                        dtype='float32',
                        samplerate=stream_sample_rate,
                    )
                except sd.PortAudioError:
                    stream_sample_rate = int(device['default_samplerate'])
                    sd.check_output_settings(
                        device=device_id,
                        channels=channels,
                        dtype='float32',
                        samplerate=stream_sample_rate,
                    )
                    self._logger.info(
                        'streaming audio resampled for output device: %s -> %s Hz',
                        prepared['sample_rate'],
                        stream_sample_rate,
                    )
                os.makedirs(MUSIC_DATA_DIR, exist_ok=True)
                fd, raw_path = tempfile.mkstemp(
                    prefix='stream_', suffix='.part', dir=MUSIC_DATA_DIR
                )
                os.close(fd)
                temp_path = Path(raw_path)
            except Exception as e:
                prepared['error'] = str(e)

        def _on_prepared() -> None:
            player = self._player
            if not _is_current() or player is None:
                if temp_path is not None:
                    _cleanup(temp_path)
                return
            if prepared['error'] is not None:
                self._logger.warning(
                    f'failed to prepare streaming playback: {prepared["error"]}'
                )
                self._emitError(
                    tr('playing_manager.playback_failed'),
                    tr('playing_manager.failed_to_download_missing_cached_files'),
                )
                return

            if prepared['request_br'] != self._request_br:
                self._request_br = prepared['request_br']
                event_bus.emit(Events.REQUEST_BR_CHANGED, self._request_br)

            if image_missing:
                song_storable.applyCacheHashes(image_hash=prepared['image_hash'])
                scheduleFavoritesSave()
                event_bus.emit(Events.IMAGE_ASSET_PERSISTED, song_storable)

            music_url = prepared['music_url']
            if not music_url or temp_path is None:
                self._emitError(
                    tr('playing_manager.playback_failed'),
                    tr('playing_manager.failed_to_download_missing_cached_files'),
                )
                return
            if player._device_id != device_id:
                _cleanup(temp_path)
                self._playDownloadingStorable(
                    song_storable,
                    False,
                    play_seq,
                    mark_loaded,
                    restore_position,
                    pause_after_load,
                )
                return
            try:
                player.loadGrowingStream(
                    temp_path, stream_sample_rate, _STREAM_CHANNELS
                )
            except Exception:
                _cleanup(temp_path)
                self._logger.exception('failed to start streaming playback')
                self._emitError(
                    tr('playing_manager.playback_failed'),
                    tr('playing_manager.failed_to_start_streaming_playback'),
                )
                return
            event_bus.emit(Events.START_PROGRESS_LOADING)
            event_bus.emit(Events.UPDATE_LOADING_PROGRESS, 0.0)
            threading.Thread(
                target=_decode_stream, args=(temp_path, music_url), daemon=True
            ).start()

        asyncTask(_prepare, (), self._mwindow_obj, _on_prepared)

    def _selectStorableForPlayback(self, song_storable: SongStorable) -> SongStorable:
        if 0 <= self.current_index < len(self.playlist):
            current_song = self.playlist[self.current_index]
            if current_song == song_storable:
                return current_song

        for index, song in enumerate(self.playlist):
            if song == song_storable:
                self.current_index = index
                return song

        insert_index = self.current_index + 1
        insert_index = max(0, min(insert_index, len(self.playlist)))
        self.playlist.insert(insert_index, song_storable)
        self.current_index = insert_index
        self.refreshRandom()
        event_bus.emit(Events.PLAYLIST_CHANGED)
        return song_storable

    def playStorable(
        self,
        song_storable: SongStorable,
        preloaded_audio: AudioSegment_ | None = None,
        restore_position: float | None = None,
        pause_after_load: bool = False,
        mark_loaded: bool = False,
    ) -> None:
        self.clearPreload()
        song_storable = self._selectStorableForPlayback(song_storable)
        self._logger.debug(f'{song_storable.target_lufs=} {cfg.target_lufs=}')

        player = self._player
        if player is None:
            return

        self._cancelCrossfadePlayback()
        image_missing, music_missing = self._storable_asset_missing(song_storable)
        player.stop(drain_stream=False)
        player.setVolume(1.0)
        self.current_song = song_storable
        self.current_song_audio = None
        self._resetBeatThis()
        self.total_length = self._storableDuration(song_storable)
        self._play_seq += 1
        play_seq = self._play_seq
        self._terminateStreamProcesses()

        def _is_current_playback() -> bool:
            return play_seq == self._play_seq and self.current_song is song_storable

        self._startLyricSong(song_storable, restore_position is not None)
        event_bus.emit(Events.STOP_PROGRESS_LOADING)
        event_bus.emit(Events.PLAYBACK_SONG_LOADING, song_storable)

        if (
            music_missing
            and preloaded_audio is None
            and restore_position is None
            and not pause_after_load
        ):
            self._playDownloadingStorable(
                song_storable,
                image_missing,
                play_seq,
                mark_loaded,
            )
            return

        if image_missing or music_missing:
            if not self.ensureAssets(
                song_storable,
                lambda: (
                    self.playStorable(
                        song_storable,
                        preloaded_audio,
                        restore_position,
                        pause_after_load,
                        mark_loaded,
                    )
                    if _is_current_playback()
                    else None
                ),
            ):
                return

        result: dict[str, object] = {}
        cover_target = self._coverTargetSize()

        def _prepare() -> None:
            if not _is_current_playback():
                return
            mwindow = self._mwindow_obj
            if mwindow is not None:
                mwindow._loading_song = True
            try:
                audio = self._loadStorableAudio(song_storable, preloaded_audio)
            finally:
                if mwindow is not None:
                    mwindow._loading_song = False

            if not _is_current_playback():
                return
            result['audio'] = audio
            self.current_song_audio = audio
            player.load(audio)
            if not _is_current_playback():
                return
            self.total_length = self._storableDuration(
                song_storable,
                player.getLength(),
            )
            self._applyStoredLoudnessGain(song_storable)
            if not player.isPlaying():
                player.play()

            if restore_position is not None:
                player.setPosition(restore_position)
            if pause_after_load:
                player.pause()

            song_storable.ensureDetails()
            self._loadPlaybackImage(song_storable, result, cover_target)

        def _finish() -> None:
            self._finishPlaybackLoad(
                song_storable,
                play_seq,
                result,
                pause_after_load,
                mark_loaded,
                result.get('audio'),  # type: ignore[arg-type]
            )

        asyncTask(_prepare, (), self._mwindow_obj, _finish)

    def _show_original_lyrics(self, song_storable: SongStorable) -> None:
        if not self.ctx:
            return
        self._lyrics_parse_seq += 1
        parse_seq = self._lyrics_parse_seq
        result: dict[str, object] = {}

        def _parse() -> None:
            lyrics = song_storable.getLyrics()
            try:
                payload = callCompute(
                    'parse_lyrics',
                    {
                        'lyric': lyrics['lyric'],
                        'yrc_lyric': lyrics['yrc_lyric'],
                        'translated_lyric': lyrics['translated_lyric'],
                    },
                )
            except Exception as error:
                self._logger.exception(error)
                from core.lyrics import parseLyricsPayload

                payload = parseLyricsPayload(
                    lyrics['lyric'],
                    lyrics['yrc_lyric'],
                    lyrics['translated_lyric'],
                )
            result['payload'] = payload

        def _apply() -> None:
            payload = result.get('payload')
            if (
                parse_seq != self._lyrics_parse_seq
                or self.current_song is not song_storable
                or not isinstance(payload, dict)
            ):
                return
            self.ctx.lyrics_manager.applyParsedLyrics(payload, self.total_length)
            event_bus.emit(Events.PLAYBACK_LYRICS_UPDATED, song_storable)

        asyncTask(_parse, (), self, _apply)

    def _compute_gain_async(
        self,
        song_storable: SongStorable,
        raw_audio: AudioSegment_ | None,
        play_seq: int,
    ) -> None:
        if raw_audio is None:
            return
        if self._hasLoadedLoudnessGain(song_storable):
            return

        def _compute_and_apply() -> None:
            player = self._player
            if player is None:
                return
            target_lufs = cfg.target_lufs
            gain = self._computeLoudnessGain(target_lufs, raw_audio)

            def _apply() -> None:
                if (
                    play_seq == self._play_seq
                    and self.current_song is song_storable
                    and target_lufs == cfg.target_lufs
                ):
                    self._setStorableLoudness(song_storable, target_lufs, gain)
                    player.animateLoudnessGain(gain)

            self.ctx.addScheduledTask(_apply)  # type: ignore

        threading.Thread(target=_compute_and_apply, daemon=True).start()

    def applyCurrentLyrics(self, payload: dict[str, object]) -> None:
        self._lyrics_parse_seq += 1
        self.ctx.lyrics_manager.applyParsedLyrics(payload, self.total_length)

    def _applyLyricTextsAsync(
        self,
        song: SongStorable,
        lyric: str,
        yrc_lyric: str,
        translated_lyric: str,
        source: str,
    ) -> None:
        if self.current_song is not song:
            return
        self._lyrics_parse_seq += 1
        parse_seq = self._lyrics_parse_seq
        result: dict[str, object] = {}

        def _parse() -> None:
            payload = callCompute(
                'parse_lyrics',
                {
                    'lyric': lyric,
                    'yrc_lyric': yrc_lyric,
                    'translated_lyric': translated_lyric,
                },
            )
            result['payload'] = payload

        def _apply() -> None:
            payload = result.get('payload')
            if (
                parse_seq != self._lyrics_parse_seq
                or self.current_song is not song
                or not isinstance(payload, dict)
            ):
                return
            self.ctx.lyrics_manager.applyParsedLyrics(payload, self.total_length)
            self._logger.info('applied %s lyrics for %s', source, song.name)
            event_bus.emit(Events.PLAYBACK_LYRICS_UPDATED, song)

        asyncTask(_parse, (), self, _apply)

    def _applyLyricUpdate(self, song: SongStorable, candidate: LyricCandidate) -> None:
        if cfg.whisper_enabled:
            return
        if self.current_song is not song:
            return

        def _write() -> None:
            song.writeLyrics(
                candidate.lyric,
                candidate.translated_lyric,
                candidate.yrc_lyric,
            )

        def _finish() -> None:
            if self.current_song is not song:
                return
            scheduleFavoritesSave()
            self._logger.info('applied %s lyrics for %s', candidate.source, song.name)
            self._show_original_lyrics(song)

        asyncTask(_write, (), self, _finish)

    def _download_update_lyrics(self, song_storable: SongStorable) -> None:
        if cfg.whisper_enabled:
            self._queueWhisperLyrics(song_storable)
            return
        lyric_target = song_storable

        def _download() -> None:
            artists = [artist.name for artist in song_storable.artists if artist.name]
            try:
                lyrics = lyric_target.getLyrics()
                if lyrics['yrc_lyric'].strip() and lyrics['translated_lyric'].strip():
                    return
                for candidate in iterLyricUpdates(
                    song_storable.name,
                    artists,
                    song_storable.id,
                    song_storable.duration,
                    cached=lyrics,
                ):
                    if self.current_song is not song_storable:
                        return
                    self.ctx.addScheduledTask(
                        self._applyLyricUpdate, lyric_target, candidate
                    )
            except Exception:
                self._logger.exception(
                    'failed to download lyrics for storable playback'
                )

        asyncTask(_download, (), self._mwindow_obj, None)

    def updateWhisperLyrics(self) -> None:
        self._whisper_generation += 1
        for future in list(self._whisper_jobs.values()):
            future.cancel()
        self._whisper_jobs.clear()
        self._lyric_preview_selection = None
        if self.current_song is not None:
            self._startLyricSong(self.current_song)
            self._show_original_lyrics(self.current_song)
            self._download_update_lyrics(self.current_song)
        self.refreshLyricPreview()

    def _queueWhisperLyrics(self, song: SongStorable) -> None:
        if not cfg.whisper_enabled or self._workers_shutdown:
            return
        if (
            song is not self.current_song
            and cfg.beat_detection_enabled
            and isBeatThisReady(getBeatThisModel().name)
        ):
            return
        model_name = getWhisperModel().name
        if not isWhisperReady(model_name) or hasWhisperLyrics(song, model_name):
            return
        if (
            song is not self.current_song
            and self.current_song is not None
            and not hasWhisperLyrics(self.current_song, model_name)
        ):
            return
        try:
            song.getMusicPath()
        except (FileNotFoundError, PermissionError):
            return
        key = (model_name, id(song))
        if key in self._whisper_jobs:
            return
        generation = self._whisper_generation
        audio_hash = song.content_cache_hash

        def _cancelled() -> bool:
            return (
                self._workers_shutdown
                or generation != self._whisper_generation
                or not cfg.whisper_enabled
                or model_name != getWhisperModel().name
                or song.content_cache_hash != audio_hash
                or (
                    song is not self.current_song
                    and song is not self._whisper_next_song
                )
            )

        def _onUpdate(lyrics: dict[str, str]) -> None:
            if not _cancelled():
                self._schedule(
                    self._applyWhisperLyrics,
                    song,
                    model_name,
                    generation,
                    audio_hash,
                    lyrics,
                )

        def _transcribe(
            target: SongStorable,
            model: str,
            cancelled: Callable[[], bool],
            on_update: Callable[[dict[str, str]], None],
        ) -> dict[str, str] | None:
            deadline = timeLib.monotonic() + 5
            while self._beat_jobs and timeLib.monotonic() < deadline:
                if cancelled():
                    return None
                timeLib.sleep(0.05)
            if cancelled():
                return None
            return transcribeWhisper(target, model, cancelled, on_update)

        future = self._whisper_executor.submit(
            _transcribe, song, model_name, _cancelled, _onUpdate
        )
        self._whisper_jobs[key] = future

        def _finished(result: Future[dict[str, str] | None]) -> None:
            if not self._workers_shutdown:
                self._schedule(
                    self._finishWhisperLyrics, song, model_name, generation, result
                )

        future.add_done_callback(_finished)

    def _applyWhisperLyrics(
        self,
        song: SongStorable,
        model_name: str,
        generation: int,
        audio_hash: str,
        lyrics: dict[str, str],
    ) -> None:
        if (
            self._workers_shutdown
            or not cfg.whisper_enabled
            or generation != self._whisper_generation
            or model_name != getWhisperModel().name
            or song.content_cache_hash != audio_hash
            or self.current_song is not song
        ):
            return
        self._applyLyricTextsAsync(
            song,
            lyrics['lyric'],
            lyrics['yrc_lyric'],
            lyrics['translated_lyric'],
            'Whisper',
        )

    def _finishWhisperLyrics(
        self,
        song: SongStorable,
        model_name: str,
        generation: int,
        future: Future[dict[str, str] | None],
    ) -> None:
        key = (model_name, id(song))
        if self._whisper_jobs.get(key) is future:
            self._whisper_jobs.pop(key)
        if (
            self._workers_shutdown
            or not cfg.whisper_enabled
            or generation != self._whisper_generation
            or model_name != getWhisperModel().name
            or future.cancelled()
        ):
            return
        try:
            result = future.result()
        except Exception as error:
            self._logger.exception('Whisper lyric recognition failed for %s', song.name)
            if self.current_song is song:
                self._emitError('Whisper', str(error))
            return
        if result is None:
            if self.current_song is song:
                self._queueWhisperLyrics(song)
            return
        self._lyric_preview_selection = None
        self.refreshLyricPreview()

    def _resetBeatThis(self) -> None:
        self._beat_generation += 1
        for future in list(self._beat_jobs.values()):
            future.cancel()
        self._beat_jobs.clear()
        self._beat_result = None

    def updateBeatThis(self) -> None:
        self._resetBeatThis()
        if self.current_song is not None:
            self._queueBeatThis(self.current_song)
            if cfg.crossfade_use_beat_this and cfg.crossfade_tempo_match:
                self.refreshCrossfade()
        elif cfg.beat_detection_enabled and not self._workers_shutdown:
            threading.Thread(
                target=self._warmBeatThisWorker,
                daemon=True,
                name='southside-beat-this-warmup',
            ).start()

    def _queueBeatThis(self, song: SongStorable) -> None:
        if (
            not cfg.beat_detection_enabled
            or self._workers_shutdown
            or self.current_song is not song
        ):
            return
        model_name = getBeatThisModel().name
        if not isBeatThisReady(model_name):
            return
        try:
            song.getMusicPath()
        except (FileNotFoundError, PermissionError):
            return
        key = (model_name, str(song.id))
        if key in self._beat_jobs:
            return
        generation = self._beat_generation
        audio_hash = song.content_cache_hash

        def _cancelled() -> bool:
            return (
                self._workers_shutdown
                or generation != self._beat_generation
                or not cfg.beat_detection_enabled
                or model_name != getBeatThisModel().name
                or song.content_cache_hash != audio_hash
                or self.current_song is not song
            )

        def _onUpdate(result: BeatThisResult) -> None:
            if not _cancelled():
                self._schedule(
                    self._applyBeatThisPartial,
                    song,
                    model_name,
                    generation,
                    audio_hash,
                    result,
                )

        future = self._beat_executor.submit(
            analyzeBeatThis, song, model_name, _cancelled, _onUpdate
        )
        self._beat_jobs[key] = future

        def _finished(result: Future[BeatThisResult | None]) -> None:
            if not self._workers_shutdown:
                self._schedule(
                    self._finishBeatThis, song, model_name, generation, result
                )

        future.add_done_callback(_finished)

    def _applyBeatThisPartial(
        self,
        song: SongStorable,
        model_name: str,
        generation: int,
        audio_hash: str,
        result: BeatThisResult,
    ) -> None:
        if (
            self._workers_shutdown
            or generation != self._beat_generation
            or not cfg.beat_detection_enabled
            or model_name != getBeatThisModel().name
            or song.content_cache_hash != audio_hash
            or self.current_song is not song
        ):
            return
        self._beat_result = result

    def _finishBeatThis(
        self,
        song: SongStorable,
        model_name: str,
        generation: int,
        future: Future[BeatThisResult | None],
    ) -> None:
        key = (model_name, str(song.id))
        if self._beat_jobs.get(key) is future:
            self._beat_jobs.pop(key)
        if (
            self._workers_shutdown
            or generation != self._beat_generation
            or not cfg.beat_detection_enabled
            or model_name != getBeatThisModel().name
            or self.current_song is not song
            or future.cancelled()
        ):
            return
        try:
            result = future.result()
        except Exception as error:
            self._logger.exception('Beat This analysis failed for %s', song.name)
            if self.current_song is song:
                self._beat_result = None
                self._emitError('Beat This!', str(error))
            return
        if result is None:
            return
        self._beat_result = result

    def loadMusicFromBase64(self, content_base64: str, gain: float) -> None:
        self.loadMusicFromBytes(self._decodeBase64(content_base64), gain)

    def loadMusicFromBytes(self, music_bytes: bytes, gain: float) -> None:
        self._logger.debug(f'loading data {len(music_bytes)}')
        lock = self._lock
        if lock is None:
            audio = decodeAudioWithSidecar(music_bytes, self._ft_worker)
        else:
            with lock:
                audio = decodeAudioWithSidecar(music_bytes, self._ft_worker)

        self._logger.debug(f'applying gain {gain} {cfg.target_lufs=}')
        audio = audio.apply_gain(20 * np.log10(gain))

        player = self._player
        if player is None:
            return
        self.current_song_audio = audio
        player.load(audio)
        self.total_length = player.getLength()

    def startPlaylist(self) -> None:
        if self._fp is None:
            return
        self._fp.addFolderToPlaylist()

        self.current_index = 0
        self.playSongAtIndex(0)

        player = self._player
        if player is not None and not player.isPlaying():
            player.play()
