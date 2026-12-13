from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, Callable, cast

from PySide6.QtCore import QObject, Qt, Signal

if TYPE_CHECKING:
    from core.audio_player import AudioPlayer
    from core.config import Config
    from core.debugging import Debugging
    from core.llm import LLM
    from core.lyrics import LRCLyricParser, LyricManager, YRCLyricParser
    from core.models import (
        CloudFolderInfo,
        LocalFolderInfo,
        SearchSongInfo,
        SongStorable,
    )
    from core.playing_manager import PlayingManager
    from core.smtc import SmtcController
    from core.ws_server import WebSocketServer, QObjectHandler
    from PySide6.QtWidgets import QApplication
    from services.services import EventsServices
    from views.comments_page import CommentsPage
    from views.desktop_lyrics import DesktopLyricsPage
    from views.dependences_window import DependencesWindow
    from views.favorites_page import FavoritesPage
    from views.launch_window import LaunchWindow
    from views.main_window import MainWindow
    from views.playing_page import PlayingPage
    from views.playlist_page import PlaylistPage
    from views.search_page import SearchPage
    from views.setting_page import SettingPage
    from views.home_page import HomePage
    from views.rediscovery_page import RediscoveryPage
    from views.lyric_editor_page import LyricEditorPage


class _ScheduledTaskRunner(QObject):
    scheduledTaskRequested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._logger = logging.getLogger(__name__)
        self._scheduled_tasks: deque[
            tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]
        ] = deque()
        self._scheduled_tasks_lock = threading.Lock()
        self._scheduled = False
        self.scheduledTaskRequested.connect(
            self._runScheduledTasks, Qt.ConnectionType.QueuedConnection
        )

    def addTask(self, task: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        with self._scheduled_tasks_lock:
            self._scheduled_tasks.append((task, args, kwargs))
            if self._scheduled:
                return
            self._scheduled = True
        self.scheduledTaskRequested.emit()

    def runStep(self, steps: Iterator[None]) -> None:
        try:
            next(steps)
        except StopIteration:
            return
        self.addTask(self.runStep, steps)

    def _runScheduledTasks(self) -> None:
        with self._scheduled_tasks_lock:
            queue_next = len(self._scheduled_tasks) > 1
            self._scheduled = queue_next
        if queue_next:
            self.scheduledTaskRequested.emit()
        deadline = time.perf_counter() + 0.003
        while True:
            with self._scheduled_tasks_lock:
                if not self._scheduled_tasks:
                    return
                task, args, kwargs = self._scheduled_tasks.popleft()
            try:
                task(*args, **kwargs)
            except Exception:
                self._logger.exception('scheduled task failed')
            if time.perf_counter() >= deadline:
                return


class AppContext:
    def __init__(self) -> None:
        self.app: QApplication = cast('QApplication', cast(object, None))
        self.player: AudioPlayer = cast('AudioPlayer', cast(object, None))
        self.config: Config = cast('Config', cast(object, None))
        self.lyrics_manager: LyricManager = cast('LyricManager', cast(object, None))
        self.mgr: LRCLyricParser = cast('LRCLyricParser', cast(object, None))
        self.transmgr: LRCLyricParser = cast('LRCLyricParser', cast(object, None))
        self.ymgr: YRCLyricParser = cast('YRCLyricParser', cast(object, None))
        self.ws_server: WebSocketServer = cast('WebSocketServer', cast(object, None))
        self.ws_handler: QObjectHandler = cast('QObjectHandler', cast(object, None))
        self.harmony_font_family: str = ''
        self.favs: list[LocalFolderInfo | CloudFolderInfo] = []
        self.lock: threading.Lock = threading.Lock()
        self._scheduled_task_runner = _ScheduledTaskRunner()
        self.playing_manager: PlayingManager = cast(
            'PlayingManager', cast(object, None)
        )
        self.llm: LLM = cast('LLM', cast(object, None))
        self.llm_song_handles: dict[str, SearchSongInfo | SongStorable] = {}
        self.llm_folder_handles: dict[str, LocalFolderInfo | CloudFolderInfo] = {}
        self.llm_cloud_search_query: str = ''
        self.llm_cloud_search_offset: int = 0
        self.dependences_available: bool = True
        self.debugging: bool = False
        self.process_pids: dict[str, int] = {}

        self.launch_window: LaunchWindow = cast('LaunchWindow', cast(object, None))
        self.main_window: MainWindow = cast('MainWindow', None)
        self.playing_page: PlayingPage = cast('PlayingPage', cast(object, None))
        self.search_page: SearchPage = cast('SearchPage', cast(object, None))
        self.desktop_lyrics_page: DesktopLyricsPage = cast(
            'DesktopLyricsPage', cast(object, None)
        )
        self.favorites_page: FavoritesPage = cast('FavoritesPage', cast(object, None))
        self.setting_page: SettingPage = cast('SettingPage', cast(object, None))
        self.playlist_page: PlaylistPage = cast('PlaylistPage', cast(object, None))
        self.home_page: HomePage = cast('HomePage', cast(object, None))
        self.rediscovery_page: RediscoveryPage = cast('RediscoveryPage', None)
        self.lyric_editor_page: LyricEditorPage = cast(
            'LyricEditorPage', cast(object, None)
        )
        self.comments_page: CommentsPage = cast('CommentsPage', cast(object, None))
        self.dependences_window: DependencesWindow = cast(
            'DependencesWindow', cast(object, None)
        )
        self.debugging_obj: Debugging = cast('Debugging', cast(object, None))
        self.events_service: EventsServices = cast('EventsServices', cast(object, None))

        self.smtc: SmtcController = cast('SmtcController', cast(object, None))

    def addScheduledTask(
        self,
        task: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> None:
        self._scheduled_task_runner.addTask(task, *args, **kwargs)

    def addScheduledSteps(self, steps: Iterator[None]) -> None:
        self.addScheduledTask(self._scheduled_task_runner.runStep, steps)
