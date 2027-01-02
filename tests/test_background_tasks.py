from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast, override
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QObject,
    QThread,
    QTimer,
    Qt,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractScrollArea, QApplication
import shiboken6

from core import models
from core.app_context import AppContext
from core.deferred_writes import DeferredWriter
from core.downloader import TaskManager, downloadBytes, throttledProgress
from core.favorites import FavoritesManager
from core.models import ArtistInfo, SongInfo, SongStorable
from services.events import Events, EventBus, event_bus
from services.services import EventsServices
from views.list_widget import SSmoothScrollBar


class BackgroundTaskTests(unittest.TestCase):
    _app: QApplication | None = None

    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls._app = cast(QApplication, QApplication.instance()) or QApplication([])

    @override
    def setUp(self) -> None:
        self.parent = QObject()

    @override
    def tearDown(self) -> None:
        if shiboken6.isValid(self.parent):
            shiboken6.delete(self.parent)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        cast(QApplication, self._app).processEvents()

    def test_burst_yields_and_resumes_on_gui_thread(self) -> None:
        ctx = AppContext()
        received: list[tuple[int, QThread]] = []
        wakes = Mock()
        ctx._scheduled_task_runner.scheduledTaskRequested.connect(wakes)

        def apply(value: int) -> None:
            received.append((value, QThread.currentThread()))

        def produce() -> None:
            for value in range(100):
                ctx.addScheduledTask(apply, value=value)

        thread = threading.Thread(target=produce)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(received)
        runner = ctx._scheduled_task_runner
        with patch('core.app_context.time.perf_counter', side_effect=[0, 1]):
            QCoreApplication.sendPostedEvents(runner, QEvent.Type.MetaCall)
        self.assertEqual(received, [(0, QThread.currentThread())])
        with patch('core.app_context.time.perf_counter', return_value=1):
            QCoreApplication.sendPostedEvents(runner, QEvent.Type.MetaCall)
        QCoreApplication.processEvents()
        self.assertEqual(received, [(i, QThread.currentThread()) for i in range(100)])
        self.assertLessEqual(wakes.call_count, 3)

    def test_modal_loop_does_not_block_pending_or_new_tasks(self) -> None:
        for already_queued in (True, False):
            ctx = AppContext()
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            seen: list[str] = []

            def close() -> None:
                seen.append('close')
                loop.quit()

            def show() -> None:
                if not already_queued:
                    QTimer.singleShot(0, lambda: ctx.addScheduledTask(close))
                timer.start(500)
                loop.exec()
                timer.stop()
                seen.append('returned')

            ctx.addScheduledTask(show)
            if already_queued:
                ctx.addScheduledTask(close)
            QTest.qWait(25)
            self.assertEqual(seen, ['close', 'returned'])

    def test_missing_song_details_do_not_start_network_in_constructor(self) -> None:
        with patch('core.backend.getBackend') as backend:
            song = SongStorable(SongInfo('test', [], '1', 0))
            backend.assert_not_called()
            detail = Mock(artists=[ArtistInfo(1, 'singer')], duration=123)
            song.ensureDetails(detail)
            self.assertEqual(song.artists, detail.artists)
            self.assertEqual(song.duration, 123)
            song.ensureDetails()
            backend.assert_not_called()

    def test_steps_share_the_queue_and_leave_room_for_controls(self) -> None:
        ctx = AppContext()
        seen: list[str] = []

        def rows(name: str) -> Iterator[None]:
            for index in range(2):
                seen.append(f'{name}{index}')
                yield

        ctx.addScheduledSteps(rows('a'))
        ctx.addScheduledSteps(rows('b'))
        ctx.addScheduledTask(seen.append, 'play')
        self.assertEqual(seen, [])
        QTest.qWait(25)
        self.assertEqual(seen, ['a0', 'b0', 'play', 'a1', 'b1'])

    def test_slow_saves_do_not_hold_read_locks_or_revert_newer_changes(self) -> None:
        started = threading.Event()
        resume = threading.Event()
        dump = json.dump

        def slowDump(*args: Any, **kwargs: Any) -> None:
            started.set()
            resume.wait(5)
            dump(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            writer = DeferredWriter('test')
            index = Path(directory, 'index.json')
            count = Path(directory, 'count.json')
            with (
                patch.multiple(
                    models,
                    DATA_DIR=directory,
                    _CACHE_INDEX_PATH=str(index),
                    _cache_index_writer=writer,
                    _cache_index={},
                    _cache_index_key=None,
                    _cache_index_loaded=False,
                    COUNT_FILE=str(count),
                    _count_writer=writer,
                    _count_cache=None,
                    _count_cache_key=None,
                ),
                patch('core.models.json.dump', side_effect=slowDump),
                patch.object(event_bus, 'emitInMainThread'),
            ):
                song = SongStorable(SongInfo('test', [ArtistInfo(1, 'a')], '1', 0, 1))
                for lock in (models._cache_index_lock, models._count_lock):
                    started.clear()
                    resume.clear()
                    try:
                        if lock is models._cache_index_lock:
                            song.applyCacheHashes(image_hash='cover')
                        else:
                            song.incrementCount(1)
                        self.assertTrue(started.wait(2))
                        self.assertTrue(lock.acquire(blocking=False))
                        lock.release()
                        if lock is models._cache_index_lock:
                            song.applyCacheHashes(audio_hash='audio')
                            models._updateCacheIndex('2', audio_hash='other')
                        else:
                            song.incrementCount(1)
                            self.assertEqual(song.count, 2)
                    finally:
                        resume.set()
                        self.assertTrue(writer.flush(3))
                saved = json.loads(index.read_text())
                self.assertEqual(saved['1']['image_cache_hash'], 'cover')
                self.assertEqual(saved['1']['content_cache_hash'], 'audio')
                self.assertEqual(saved['2']['content_cache_hash'], 'other')
                self.assertEqual(json.loads(count.read_text()), {'1': 2})

    def test_favorites_remain_editable_during_disk_write(self) -> None:
        manager = FavoritesManager()
        writer = DeferredWriter('test-favorites')
        started = threading.Event()
        resume = threading.Event()
        saved: list[list[str]] = []

        def slowSave(data: list[dict]) -> None:
            saved.append([folder['folder_name'] for folder in data])
            started.set()
            resume.wait(5)

        with (
            patch('core.favorites._favorites_writer', writer),
            patch('core.favorites._write_raw', side_effect=slowSave),
        ):
            try:
                manager.addFolder('first')
                self.assertTrue(started.wait(2))
                self.assertTrue(manager._lock.acquire(blocking=False))
                manager._lock.release()
                manager.addFolder('second')
            finally:
                resume.set()
                self.assertTrue(writer.flush(3))
        self.assertEqual(saved[0], ['first'])
        self.assertCountEqual(saved[-1], ['first', 'second'])

    def test_scheduling_is_not_recursive_and_recovers_after_failure(self) -> None:
        ctx = AppContext()
        seen: list[str] = []

        def first() -> None:
            ctx.addScheduledTask(seen.append, 'nested')
            seen.append('first')
            raise ValueError('test')

        ctx.addScheduledTask(first)
        ctx.addScheduledTask(seen.append, 'second')
        self.assertEqual(seen, [])
        with self.assertLogs('core.app_context', level='ERROR'):
            QTest.qWait(25)
        self.assertEqual(seen, ['first', 'second', 'nested'])
        ctx.addScheduledTask(seen.append, 'next burst')
        QTest.qWait(25)
        self.assertEqual(seen[-1], 'next burst')

    def test_progress_is_limited_before_delivery_and_completion_is_not_lost(
        self,
    ) -> None:
        updates: list[float] = []
        report = throttledProgress(updates.append)
        with patch(
            'core.downloader.time.monotonic', side_effect=[1, 1.01, 1.06, 1.07, 1.08]
        ):
            for progress in [0.1, 0.2, 0.3, 1, 1.1]:
                report(progress)
        self.assertEqual(updates, [0.1, 0.3, 1.0])
        updates.clear()
        with (
            patch('core.downloader.requests.get') as get,
            patch('core.downloader.requests.head') as head,
            patch('core.downloader.time.monotonic', return_value=1),
        ):
            response = get.return_value
            response.__enter__.return_value = response
            response.headers = {'content-length': '1024'}
            response.iter_content.return_value = [b'x'] * 1024
            self.assertEqual(
                downloadBytes('https://example.com/audio', progress=updates.append),
                b'x' * 1024,
            )
            head.assert_not_called()
        self.assertEqual(updates, [1 / 1024, 1.0])

    def test_parent_deleted_while_task_runs_skips_finished_callback(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        arguments: list[str] = []

        def task(value: str) -> None:
            arguments.append(value)
            entered.set()
            if not release.wait(5):
                raise TimeoutError('Test did not release the background task')

        manager = TaskManager(task, ('payload',), self.parent)
        finished = Mock()
        manager.taskFinished.connect(finished)
        thread_errors: list[threading.ExceptHookArgs] = []
        with patch('threading.excepthook', side_effect=thread_errors.append):
            manager.start()
            worker = manager._thread
            self.assertIsNotNone(worker)
            try:
                self.assertTrue(entered.wait(2), 'Background task did not start')
                self.parent.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertFalse(shiboken6.isValid(self.parent))
                self.assertFalse(shiboken6.isValid(manager))
            finally:
                release.set()
                cast(threading.Thread, worker).join(2)
            self.assertFalse(cast(threading.Thread, worker).is_alive())
        cast(QApplication, self._app).processEvents()
        self.assertEqual(arguments, ['payload'])
        self.assertEqual(
            [error.exc_value for error in thread_errors],
            [],
            'Completing a task after Qt deletion raised an unhandled thread exception',
        )
        finished.assert_not_called()
        self.assertEqual(manager.args, ())
        self.assertIsNot(manager.task, task)

    def test_deletion_between_validity_check_and_emit_is_handled(self) -> None:
        task = Mock()
        manager = TaskManager(task, ('payload',), self.parent)
        finished = Mock()
        manager.taskFinished.connect(finished)
        is_valid = shiboken6.isValid

        def deleteAfterCheck(obj: QObject) -> bool:
            valid = is_valid(obj)
            if valid and obj is manager:
                shiboken6.delete(self.parent)
            return valid

        with patch('core.downloader.shiboken6.isValid', side_effect=deleteAfterCheck):
            manager._run()
        self.assertFalse(shiboken6.isValid(self.parent))
        self.assertFalse(shiboken6.isValid(manager))
        task.assert_called_once_with('payload')
        finished.assert_not_called()
        self.assertEqual(manager.args, ())
        self.assertIsNot(manager.task, task)

    def test_live_parent_receives_finished_callback_once(self) -> None:
        task = Mock()
        manager = TaskManager(task, ('payload',), self.parent)
        finished = Mock()
        manager.taskFinished.connect(finished)
        manager._run()
        self.assertTrue(shiboken6.isValid(manager))
        task.assert_called_once_with('payload')
        finished.assert_called_once_with()
        self.assertEqual(manager.args, ())
        self.assertIsNot(manager.task, task)

    def testRepaintKeepsDisplayCadenceAfterLateFirstFrame(self) -> None:
        ctx = AppContext()
        ctx.app = cast(QApplication, self._app)
        bus = EventBus()
        frames: list[int] = []
        with (
            patch('services.services.event_bus', bus),
            patch('services.services.threading'),
            patch('services.services.time.perf_counter_ns', return_value=0) as clock,
        ):
            service = EventsServices(ctx)
            service.setParent(self.parent)
            period = round(1_000_000_000 / service.refresh_rate)
            bus.subscribe(Events.REPAINT, lambda _: frames.append(service.last_repaint))
            clock.return_value = period + 800_000
            service._tickRepaint()
            bus.emit(Events.REPAINT_EVENT_INTERVAL, 1000 / service.refresh_rate)
            clock.return_value = 2 * period + 100_000
            service._tickRepaint()
            bus.emit(Events.REPAINT_EVENT_INTERVAL, 200.0)
            clock.return_value = 3 * period
            service._tickRepaint()
            self.assertEqual(frames, [period + 800_000, 2 * period + 100_000])

    def testScrollBarAppliesLastAnimationStep(self) -> None:
        area = QAbstractScrollArea()
        self.addCleanup(shiboken6.delete, area)
        area.verticalScrollBar().setRange(0, 500)
        bus = EventBus()
        with (
            patch('views.list_widget.event_bus', bus),
            patch('core.smooth.event_bus', bus),
            patch('core.smooth.time.perf_counter_ns', return_value=0) as clock,
        ):
            bar = SSmoothScrollBar(Qt.Orientation.Vertical, area)
            bar.duration = 100
            bar.scrollValue(120)
            clock.return_value = 50_000_000
            bus.emit(Events.REPAINT, 1.0)
            self.assertEqual(area.verticalScrollBar().value(), 60)
            clock.return_value = 100_000_000
            bus.emit(Events.REPAINT, 1.0)
            self.assertEqual(area.verticalScrollBar().value(), 120)
            bar.scrollValue(960)
            clock.return_value = 150_000_000
            bus.emit(Events.REPAINT, 1.0)
            self.assertEqual(area.verticalScrollBar().value(), 500)
            bar.scrollValue(-120)
            clock.return_value = 200_000_000
            bus.emit(Events.REPAINT, 1.0)
            self.assertEqual(area.verticalScrollBar().value(), 440)

    def test_worker_event_is_dispatched_on_main_thread(self) -> None:
        bus = EventBus()
        seen: list[QThread] = []

        def listener() -> None:
            seen.append(QThread.currentThread())

        bus.subscribe(Events.SECOND_TICK, listener)
        worker = threading.Thread(
            target=lambda: bus.emitInMainThread(Events.SECOND_TICK),
            daemon=True,
        )
        worker.start()
        worker.join(2)
        deadline = time.monotonic() + 2
        while not seen and time.monotonic() < deadline:
            QTest.qWait(10)
        bus.unsubscribe(Events.SECOND_TICK, listener)
        self.assertEqual(seen, [QThread.currentThread()])


if __name__ == '__main__':
    unittest.main()
