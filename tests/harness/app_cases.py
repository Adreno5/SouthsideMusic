from __future__ import annotations

import base64
import asyncio
import json
import sys
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def waitUntil(
    predicate: Callable[[], bool], description: str, timeout: float = 20
) -> None:
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= end:
            raise AssertionError('Timed out waiting for ' + description)
        QApplication.processEvents()
        QTest.qWait(25)


def enterText(widget: Any, text: str) -> None:
    widget.setFocus()
    QTest.keyClick(widget, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(widget, Qt.Key.Key_Backspace)
    event = QInputMethodEvent()
    event.setCommitString(text)
    QApplication.sendEvent(widget, event)


def snapshotState(ctx: Any) -> dict[str, Any]:
    from core.favorites import favorites_manager

    pm = ctx.playing_manager
    panel = ctx.main_window.llm_viewer_panel
    return {
        'visible': ctx.main_window.isVisible(),
        'page': ctx.main_window.contents_widget.currentWidget().objectName(),
        'folders': {
            folder.folder_name: [song.id for song in folder.songs]
            for folder in favorites_manager.folders
        },
        'playlist': [song.id for song in pm.playlist],
        'song': pm.current_song.id if pm.current_song else None,
        'position': ctx.player.getPosition(),
        'messages': panel.llm_messages,
        'lyrics': ctx.mgr.cur,
        'translated_lyrics': ctx.transmgr.cur,
        'word_lyrics': ctx.ymgr.cur,
        'ws_port': ctx.ws_server.port,
    }


def performAction(ctx: Any, operation: str, data: dict[str, Any], backend: Any) -> Any:
    if operation == 'audio_latency':
        from collections.abc import Iterator

        import numpy as np
        import requests
        from PySide6.QtCore import QEventLoop

        manager = ctx.playing_manager
        player = ctx.player
        controls = ctx.main_window.controller
        songs = backend.songs[:3]
        for song in songs:
            song.loggedin_when_download = backend.loggedIn()
            song.viptype_when_download = int(backend.getUserVipType())
            song.loaded_loudness_gain = True
            song.loudness_gain = 1.0
            song.target_lufs = ctx.config.target_lufs
        manager.setPlaylist(songs)
        original = player._renderAudio
        results = []
        started = 0
        first = 0
        remaining = 0
        initial_block = np.empty(0)
        target = None
        sequence = 0
        buffered_ms = 0.0
        request_ns = 0
        send = requests.Session.send
        loop = QEventLoop()

        def runFor(milliseconds: int) -> None:
            QTimer.singleShot(milliseconds, loop.quit)
            loop.exec()

        def timedSend(
            session: requests.Session, request: requests.PreparedRequest, **kwargs: Any
        ) -> requests.Response:
            nonlocal request_ns
            if (
                action != 'stream'
                or not str(request.url).endswith('/track-2.flac')
                or not kwargs.get('stream')
                or not started
                or first
            ):
                return send(session, request, **kwargs)
            trigger = started
            begin = time.perf_counter_ns()
            response = send(session, request, **kwargs)
            if trigger == started and not first:
                request_ns += time.perf_counter_ns() - begin
            original_chunks = response.iter_content

            def chunks(chunk_size: int) -> Iterator[bytes]:
                nonlocal request_ns
                iterator = original_chunks(chunk_size=chunk_size)
                begin = time.perf_counter_ns()
                chunk = next(iterator, b'')
                if trigger == started and not first:
                    request_ns += time.perf_counter_ns() - begin
                yield chunk
                yield from iterator

            response.iter_content = chunks
            return response

        def render(out: np.ndarray, frames: int, info: Any, status: Any) -> None:
            nonlocal first, remaining, buffered_ms, initial_block
            try:
                original(out, frames, info, status)
            finally:
                if (
                    started
                    and not first
                    and manager.current_song is target
                    and (action == 'resume' or manager._play_seq != sequence)
                    and np.any(out)
                ):
                    first = time.perf_counter_ns()
                    initial_block = out[:, 0].copy()
                    buffered_ms = (info.outputBufferDacTime - info.currentTime) * 1000
                    if data.get('tones'):
                        remaining = int(player.sample_rate * 0.015)
                keep = min(remaining, frames)
                if keep:
                    out[:keep] *= 0.00001
                    np.clip(out[:keep], -0.0000025, 0.0000025, out=out[:keep])
                out[keep:] = 0
                remaining -= keep

        player._renderAudio = render
        requests.Session.send = timedSend
        try:
            for action in data['actions']:
                if action == 'resume':
                    QTest.mouseClick(controls.play_pausebtn, Qt.MouseButton.LeftButton)
                    waitUntil(lambda: player.is_paused, 'pause')
                    runFor(180)
                if action == 'preloaded':
                    waitUntil(lambda: manager.next_song_audio is not None, 'preload')
                if action == 'stream':
                    manager.clearPreload()
                    songs[2].content_cache_hash = ''
                    songs[2].image_cache_hash = ''
                target_index = {'preloaded': 1, 'stream': 2}.get(action, 0)
                target = songs[target_index]
                sequence = manager._play_seq
                first = 0
                request_ns = 0
                started = time.perf_counter_ns()
                button = None
                if action in ('cold', 'stream'):
                    manager.playSongAtIndex(0 if action == 'cold' else 2)
                elif action == 'resume':
                    QTest.keyPress(ctx.main_window, Qt.Key.Key_Space)
                else:
                    button = {
                        'start': controls.play_pausebtn,
                        'preloaded': controls.next_btn,
                        'previous': controls.last_btn,
                    }[action]
                    QTest.mousePress(button, Qt.MouseButton.LeftButton)
                returned = time.perf_counter_ns()
                runFor(150)
                if button is not None:
                    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
                elif action == 'resume':
                    QTest.keyRelease(ctx.main_window, Qt.Key.Key_Space)
                runFor(250)
                if not first:
                    waitUntil(lambda: bool(first), f'first nonzero PCM for {action}')
                    runFor(160)
                assert player.isPlaying()
                assert manager.current_song is target
                power = np.abs(np.fft.rfft(initial_block, n=8192))
                frequency = float(np.argmax(power)) * player.sample_rate / 8192
                assert abs(frequency - (target_index + 1) * 220) < 40, (
                    action,
                    frequency,
                )
                assert 0 <= request_ns <= first - started
                assert (request_ns > 0) == (action == 'stream')
                results.append(
                    dict(
                        action=action,
                        id=manager.current_song.id,
                        frequency=frequency,
                        started=started,
                        dispatch_ms=(returned - started) / 1e6,
                        pcm_ms=(first - started) / 1e6,
                        request_ms=request_ns / 1e6,
                        net_pcm_ms=(first - started - request_ns) / 1e6,
                        dac_ms=buffered_ms,
                        latency_ms=getattr(player.stream, 'latency', 0) * 1000,
                        device=getattr(player.stream, 'device', player._device_id),
                        rate=player.sample_rate,
                        loaded=player.getLoadedTime(),
                        position=player.getPosition(),
                        underruns=player._queue_underruns,
                        underflows=player._output_underflows,
                    )
                )
                started = 0
            return results
        finally:
            requests.Session.send = send
            player.stop(drain_stream=False)
            if data.get('tones'):
                player._renderAudio = lambda out, *_args: out.fill(0)
            else:
                player._renderAudio = original

    if operation == 'ui_frames':
        from copy import copy

        import numpy as np
        from PySide6.QtCore import QEventLoop
        from PySide6.QtOpenGLWidgets import QOpenGLWidget

        from services.events import Events, event_bus

        window = ctx.main_window
        player = window.controller
        action = data['action']
        if action == 'prepare':
            for index, song in enumerate(backend.songs[:3]):
                song.duration = 120000
                song.loggedin_when_download = backend.loggedIn()
                song.cacheAudio(Path(f'fixtures/long-{index}.flac').read_bytes())
                song.cacheImage(Path(f'fixtures/cover-{index}.jpg').read_bytes())
                song.writeLyrics(
                    ''.join(
                        f'[{i // 60:02}:{i % 60:02}.000]Southside music {i}\n'
                        for i in range(120)
                    ),
                    ''.join(
                        f'[{i // 60:02}:{i % 60:02}.000]南方音乐 {i}\n'
                        for i in range(120)
                    ),
                    ''.join(
                        f'[{i * 1000},1000]({i * 1000},450,0)Southside '
                        f'({i * 1000 + 450},350,0)music ({i * 1000 + 800},200,0){i}\n'
                        for i in range(120)
                    ),
                )
            while len(backend.songs) < 1000:
                song = copy(backend.songs[len(backend.songs) % 3])
                song.id = str(90001 + len(backend.songs))
                song.name = f'Harness Song {len(backend.songs) + 1}'
                backend.songs.append(song)
            ctx.playing_manager.setPlaylist(backend.songs.copy())
            ctx.playing_manager.playSongAtIndex(0)
            waitUntil(
                lambda: (
                    len(ctx.ymgr.parsed) >= 100
                    and ctx.player.getPosition() > 0.5
                    and ctx.player.getLength() > 110
                ),
                'word lyrics and long audio',
            )
            return [
                window.width(),
                window.height(),
                ctx.events_service.refresh_rate,
                ctx.app.platformName(),
                player.isValid(),
                ctx.player.getLength(),
                len(ctx.playing_manager.playlist),
            ]

        buttons = {
            'settings': window.settings_btn,
            'next': player.next_btn,
            'home': window.home_button,
            'expand': player,
            'next_expanded': player.next_btn,
            'previous_expanded': player.last_btn,
            'rapid_switch': player.last_btn,
            'pause': player.play_pausebtn,
            'collapse': player,
            'queue': player.playlist_btn,
            'queue_close': player.playlist_btn,
        }
        target = buttons.get(action)
        queue = ctx.playlist_page.lst
        if action == 'queue_select':
            target = queue.itemWidget(queue.item(997))
            assert target is not None
        elif action == 'search_select':
            target = ctx.search_page.cards[0].playbtn
        if target is not None:
            assert target.isVisible() and target.isEnabled()
        manager = ctx.playing_manager
        previous = manager.current_song
        render_audio = ctx.player._renderAudio
        underruns = ctx.player._queue_underruns
        underflows = ctx.player._output_underflows
        presses: dict[int, tuple[int, int]] = {}
        samples: dict[int, tuple[int, np.ndarray]] = {}

        def measureAudio(out: np.ndarray, frames: int, info: Any, status: Any) -> None:
            render_audio(out, frames, info, status)
            seq = manager._play_seq
            if (
                seq in presses
                and seq not in samples
                and manager.current_song is manager.playlist[presses[seq][1]]
                and np.any(out)
            ):
                samples[seq] = time.perf_counter_ns(), out[:, 0].copy()

        def switch(delta: int) -> None:
            index = manager.current_index + delta
            presses[manager._play_seq + 1] = time.perf_counter_ns(), index
            button = player.next_btn if delta == 1 else player.last_btn
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)

        ctx.player._renderAudio = measureAudio
        timestamps: list[int] = []
        swaps: list[int] = []
        display: list[tuple[int, float, float]] = []
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(60000)
        count = 1000

        def screenChanged() -> None:
            screen = window.screen()
            display.append((
                len(timestamps),
                screen.refreshRate(),
                screen.devicePixelRatio(),
            ))

        def swap() -> None:
            if swaps and len(swaps) <= count:
                swaps.append(time.perf_counter_ns())
            if len(swaps) > count and len(timestamps) > count:
                loop.quit()

        def tick(_factor: float) -> None:
            if len(timestamps) <= count:
                timestamps.append(time.perf_counter_ns())
            player.update()
            if len(timestamps) == 1:
                swaps.append(timestamps[-1])
                if action == 'search':
                    ctx.setting_page.search_input.setText('音')
                elif action == 'clear':
                    ctx.setting_page.search_input.clear()
                elif action == 'queue_scroll':
                    queue.scrollToBottom()
                elif action == 'music_search':
                    window.search_input.setText('Harness')
                    QTest.keyClick(window.search_input, Qt.Key.Key_Return)
                elif action in ('queue_select', 'search_select'):
                    presses[manager._play_seq + 1] = (
                        time.perf_counter_ns(),
                        997 if action == 'queue_select' else 0,
                    )
                    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
                elif action == 'resume':
                    presses[manager._play_seq] = (
                        time.perf_counter_ns(),
                        manager.current_index,
                    )
                    QTest.keyClick(window, Qt.Key.Key_Space)
                elif action == 'rapid_switch':
                    switch(-1)
                    QTimer.singleShot(65, lambda: switch(1))
                    QTimer.singleShot(130, lambda: switch(1))
                elif action in ('next', 'next_expanded', 'previous_expanded'):
                    switch(-1 if action == 'previous_expanded' else 1)
                else:
                    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            elif len(timestamps) > count and len(swaps) > count:
                loop.quit()

        screenChanged()
        event_bus.subscribe(Events.REFRESH_RATE_CHANGED, screenChanged)
        player.frameSwapped.connect(swap)
        event_bus.subscribe(Events.REPAINT, tick)
        try:
            loop.exec()
        finally:
            event_bus.unsubscribe(Events.REFRESH_RATE_CHANGED, screenChanged)
            event_bus.unsubscribe(Events.REPAINT, tick)
            player.frameSwapped.disconnect(swap)
            ctx.player._renderAudio = render_audio
        assert len(timestamps) == len(swaps) == count + 1, (len(timestamps), len(swaps))
        assert ctx.player.isPlaying() == (action != 'pause')
        if action in ('next', 'next_expanded', 'previous_expanded', 'rapid_switch'):
            direction = -1 if action == 'previous_expanded' else 1
            assert (
                ctx.playing_manager.current_song
                is backend.songs[backend.songs.index(previous) + direction]
            )
            assert (
                ctx.playing_page._cover_image is not None
                and len(ctx.ymgr.parsed) >= 100
            )
            assert not player.cover_label.findChildren(QOpenGLWidget)
        elif action in ('queue_select', 'search_select'):
            assert (
                manager.current_song
                is backend.songs[997 if action == 'queue_select' else 0]
            )
        else:
            assert ctx.playing_manager.current_song is previous
        if action in ('expand', 'collapse'):
            assert not window.dp_animating
            assert ctx.playing_page.isVisible() == (action == 'expand')
            if action == 'expand':
                assert ctx.playing_page.viewer.isValid()
        elif action in ('queue', 'queue_close'):
            assert ctx.playlist_page.isVisible() == (action == 'queue')
        elif action == 'queue_scroll':
            assert queue.itemWidget(queue.item(999)) is not None
        elif action == 'music_search':
            assert ctx.search_page.isVisible() and not ctx.search_page.searching
            assert len(ctx.search_page.cards) == 30
            assert not ctx.search_page.cards[0].img_label.pixmap().isNull()
        elif action in ('settings', 'home'):
            assert (
                ctx.setting_page if action == 'settings' else ctx.home_page
            ).isVisible()
        elif action in ('search', 'clear'):
            assert bool(ctx.setting_page.search_input.text()) == (action == 'search')
        assert samples.keys() == presses.keys(), (action, presses, samples.keys())
        latencies = []
        for seq, (start, index) in presses.items():
            timestamp, block = samples[seq]
            frequency = (
                np.argmax(abs(np.fft.rfft(block, n=8192)))
                * ctx.player.sample_rate
                / 8192
            )
            assert abs(frequency - 220 * (1 + index % 3)) < 40, (index, frequency)
            latencies.append((timestamp - start) / 1e6)
        return {
            'frames': [b - a for a, b in zip(timestamps, timestamps[1:])],
            'swaps': [b - a for a, b in zip(swaps, swaps[1:])],
            'pcm_ms': latencies,
            'display': display,
            'underruns': ctx.player._queue_underruns - underruns,
            'underflows': ctx.player._output_underflows - underflows,
            'position': ctx.player.getPosition(),
            'song': ctx.playing_manager.current_song.id,
        }

    if operation == 'performance':
        from core.frame_profiler import frame_profiler
        from views.performances import PerformanceOverlay

        performAction(ctx, 'play', {}, backend)
        overlay = PerformanceOverlay(ctx, ctx.main_window)
        QTest.qWait(2500)
        frame_profiler.setPerformanceEnabled(True)
        frame_profiler.startCapture()
        QTest.qWait(10000)
        frames = frame_profiler.finishCapture()
        frame_profiler.setPerformanceEnabled(False)
        context = overlay._performanceReportContext(frames)
        return {'path': overlay._savePerformanceReport(frames, context)}

    if operation == 'play':
        index = int(data.get('index', 0))
        paused = bool(data.get('paused'))
        ctx.playing_manager.setPlaylist(backend.songs[:3])
        if paused:
            ctx.playing_manager.playStorable(
                backend.songs[index], pause_after_load=True
            )
        else:
            ctx.playing_manager.playSongAtIndex(index)
        waitUntil(
            lambda: (
                ctx.playing_manager.current_song is backend.songs[index]
                and (not ctx.player.isPlaying() if paused else ctx.player.isPlaying())
                and ctx.player.getLength() > 0
            ),
            'decoded current song',
            40,
        )
    elif operation == 'search':
        enterText(ctx.main_window.search_input, str(data.get('text', 'Harness')))
        QTest.keyClick(ctx.main_window.search_input, Qt.Key.Key_Return)
        waitUntil(lambda: not ctx.search_page.searching, 'search results')
    elif operation == 'llm':
        panel = ctx.main_window.llm_viewer_panel
        if not panel.expanded:
            QTest.mouseClick(ctx.main_window.llm_viewer_btn, Qt.MouseButton.LeftButton)
            waitUntil(lambda: not panel.animating, 'assistant panel')
        provider = str(data.get('provider', 'Harness Chat'))
        index = next(
            index
            for index in range(panel.llm_model_box.count())
            if panel.llm_model_box.itemData(index)[0] == provider
        )
        panel.llm_model_box.setCurrentIndex(index)
        if data.get('clear', True):
            QTest.mouseClick(panel.llm_clear_btn, Qt.MouseButton.LeftButton)
        enterText(panel.llm_input, str(data.get('text', 'Harness test')))
        QTest.mouseClick(panel.llm_send_btn, Qt.MouseButton.LeftButton)
        if data.get('wait', True):
            waitUntil(lambda: not panel.llm_streaming, 'assistant completion', 45)
            assert panel.llm_messages and panel.llm_messages[-1]['role'] == 'assistant'
            waitUntil(lambda: not panel.llm_typing_viewers, 'rendered assistant', 20)
    elif operation == 'confirm':
        panel = ctx.main_window.llm_viewer_panel
        assert panel.llm_confirm_buttons
        button = panel.llm_confirm_buttons[int(data.get('cancel', False))]
        panel.llm_chat_scroller.ensureWidgetVisible(button)
        waitUntil(
            lambda: button.isVisible() and button.isEnabled() and button.height() > 0,
            'confirmation button',
        )
        QTest.qWait(450)
        from PySide6.QtTest import QSignalSpy

        clicked = QSignalSpy(button.clicked)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=button.rect().center())
        assert clicked.count() == 1, (
            'Confirmation click ignored',
            button.geometry(),
            button.isVisible(),
            button.isEnabled(),
        )
        waitUntil(lambda: not panel.llm_streaming, 'confirmed tools', 30)
    elif operation == 'stop':
        panel = ctx.main_window.llm_viewer_panel
        if panel.llm_streaming:
            QTest.mouseClick(panel.llm_send_btn, Qt.MouseButton.LeftButton)
    else:
        raise ValueError('Unknown action: ' + operation)
    return snapshotState(ctx)


def runCase(
    ctx: Any, case_id: str, data: dict[str, Any], output: Path, backend: Any, smtc: Any
) -> dict[str, Any]:
    from core.favorites import favorites_manager
    from services.events import Events, event_bus

    if case_id == 'boot':
        assert ctx.dependences_available
        assert ctx.main_window.isVisible()
        assert len(favorites_manager.folders[0].songs) == 6
    elif case_id.startswith('md_'):
        from harness.markdown_cases import MARKDOWN_CASES
        from views.chatting_viewer import ChattingViewer, renderMarkdown

        case = next(case for case in MARKDOWN_CASES if 'md_' + case['id'] == case_id)
        viewer = ChattingViewer()
        viewer.setParent(ctx.main_window)
        viewer.resize(400, 300)
        for name, encoded in case.get('image_files', {}).items():
            (output / name).write_bytes(base64.b64decode(encoded))
        viewer.browser.document().setBaseUrl(QUrl.fromLocalFile(str(output) + '/'))
        viewer.show()
        source = case['source']
        for offset in range(0, len(source), 7):
            viewer.appendChunk(source[offset : offset + 7])
        viewer.finishStream()
        waitUntil(lambda: viewer.toMarkdown() == source, 'Markdown stream', 20)
        waitUntil(
            lambda: not viewer._render_finish and not viewer._render_running,
            'Markdown render',
            20,
        )
        rendered = renderMarkdown(source)
        for fragment in case['html_contains']:
            assert fragment in rendered, fragment
        for fragment in case.get('html_not_contains', []):
            assert fragment not in rendered, fragment
        plain = viewer.browser.toPlainText()
        for fragment in case['plain_contains']:
            assert fragment in plain, repr((fragment, plain))
        viewer.grab().save(str(output / (case_id + '.png')))
        viewer.deleteLater()
    elif case_id in (
        'playback',
        'effects',
        'lyrics',
        'lyric_editor',
        'queue',
        'smtc',
        'bridge',
    ):
        performAction(ctx, 'play', {}, backend)
        player = ctx.player
        pm = ctx.playing_manager
        if case_id == 'playback':
            from harness.fixtures import VirtualOutputStream

            waitUntil(lambda: player.getPosition() > 0.15, 'PCM progress')
            assert VirtualOutputStream.streams
            waitUntil(
                lambda: any(
                    any(block.any() for block in stream.blocks)
                    for stream in VirtualOutputStream.streams
                ),
                'nonzero PCM',
            )
            assert all(not stream.errors for stream in VirtualOutputStream.streams)
            QTest.mouseClick(
                ctx.main_window.controller.play_pausebtn, Qt.MouseButton.LeftButton
            )
            assert not player.isPlaying()
            paused = player.getPosition()
            QTest.qWait(180)
            assert abs(player.getPosition() - paused) < 0.06
            QTest.mouseClick(
                ctx.main_window.controller.play_pausebtn, Qt.MouseButton.LeftButton
            )
            waitUntil(lambda: player.getPosition() > paused + 0.1, 'resumed audio')
            player.setPosition(3)
            assert abs(player.getPosition() - 3) < 0.2
            QTest.mouseClick(
                ctx.main_window.controller.next_btn, Qt.MouseButton.LeftButton
            )
            waitUntil(
                lambda: pm.current_song is backend.songs[1] and player.isPlaying(),
                'next song',
            )
            QTest.mouseClick(
                ctx.main_window.controller.last_btn, Qt.MouseButton.LeftButton
            )
            waitUntil(
                lambda: pm.current_song is backend.songs[0] and player.isPlaying(),
                'previous song',
            )
        elif case_id == 'queue':
            ctx.playlist_page.movePlaylistSong(backend.songs[0], 1)
            assert pm.playlist[:2] == [backend.songs[1], backend.songs[0]]
            assert pm.current_index == 1
            clicked: list[bool] = []
            timer = QTimer(ctx.main_window)

            def acceptQueue() -> None:
                for widget in QApplication.allWidgets():
                    if widget.isVisible() and hasattr(widget, 'yesButton'):
                        QTest.mouseClick(widget.yesButton, Qt.MouseButton.LeftButton)
                        clicked.append(True)
                        timer.stop()
                        return

            timer.timeout.connect(acceptQueue)
            timer.start(30)
            QTest.mouseClick(
                ctx.main_window.controller.playlist_btn, Qt.MouseButton.LeftButton
            )
            QTest.mouseClick(ctx.playlist_page.removeall_btn, Qt.MouseButton.LeftButton)
            timer.stop()
            assert clicked
            assert pm.playlist == [backend.songs[0]] and pm.current_index == 0
        elif case_id == 'effects':
            from harness.fixtures import VirtualOutputStream

            player.setVolume(0.4)
            pm.setPlaySpeed(1.15)
            pm.setPlayPitch(1.1)
            ctx.config.eq_bands = [
                (frequency, 3.0) for frequency, _ in ctx.config.eq_bands
            ]
            player.setEqualizer()
            waitUntil(lambda: player.getPosition() > 0.3, 'processed audio', 35)
            assert all(not stream.errors for stream in VirtualOutputStream.streams)
            assert player.volume_gain == 0.4
            pm.setPlaySpeed(1.0)
            pm.setPlayPitch(0.0)
            ctx.config.eq_bands = [
                (frequency, 0.0) for frequency, _ in ctx.config.eq_bands
            ]
            player.setEqualizer()
        elif case_id == 'lyrics':
            waitUntil(lambda: bool(ctx.mgr.parsed), 'parsed LRC')
            assert any('Hello' in line.content for line in ctx.mgr.parsed)
            assert ctx.transmgr.parsed
            performAction(ctx, 'play', {'index': 1}, backend)
            waitUntil(lambda: bool(ctx.ymgr.parsed), 'parsed YRC')
            assert ctx.ymgr.parsed[0].chars
            ctx.desktop_lyrics_page.onResetPos()
            assert ctx.config.desktop_lyrics_x == 0 and ctx.config.desktop_lyrics_y == 0
        elif case_id == 'lyric_editor':
            editor = ctx.lyric_editor_page
            editor.openForCurrentSong()
            ctx.main_window.contents_widget.setCurrentWidget(editor)
            waitUntil(lambda: editor.next_button.isEnabled(), 'lyric editor loaded')
            enterText(editor.editor, 'Alpha beta\nGamma delta')
            QTest.mouseClick(editor.next_button, Qt.MouseButton.LeftButton)
            assert editor.global_layout.currentWidget() is editor.beat_page
            for _ in range(4):
                QTest.keyPress(editor.beat_page, Qt.Key.Key_Space)
                QTest.qWait(90)
                QTest.keyRelease(editor.beat_page, Qt.Key.Key_Space)
                QTest.qWait(40)
            QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
            waitUntil(lambda: 'Alpha beta' in ctx.mgr.cur, 'lyrics applied')
            waitUntil(
                lambda: (
                    'Alpha beta' in pm.current_song.getLyrics()['lyric']
                    and len(ctx.ymgr.parsed) == 2
                ),
                'saved lyrics',
            )
            saved = pm.current_song.getLyrics()
            assert 'Alpha beta' in saved['lyric'] and 'Gamma delta' in saved['lyric']
            assert saved['yrc_lyric'] and len(ctx.ymgr.parsed) == 2
            assert ctx.ymgr.parsed[0].chars[1].start > ctx.ymgr.parsed[0].chars[0].start
        elif case_id == 'smtc':
            if sys.platform != 'win32':
                raise unittest.SkipTest('SMTC is only available on Windows')
            from winrt.windows.media import SystemMediaTransportControlsButton

            waitUntil(
                lambda: (
                    smtc.display_updater.music_properties.title == pm.current_song.name
                ),
                'SMTC metadata',
            )
            assert smtc.timeline is not None
            assert smtc.button_callback is not None
            from types import SimpleNamespace

            smtc.button_callback(
                smtc, SimpleNamespace(button=SystemMediaTransportControlsButton.PAUSE)
            )
            waitUntil(lambda: not player.isPlaying(), 'SMTC pause')
            smtc.button_callback(
                smtc, SimpleNamespace(button=SystemMediaTransportControlsButton.PLAY)
            )
            waitUntil(player.isPlaying, 'SMTC play')
        else:
            result: dict[str, Any] = {}

            def bridgeClient() -> None:
                try:
                    from tornado.websocket import websocket_connect

                    async def exchange() -> None:
                        client = await websocket_connect(
                            f'ws://127.0.0.1:{ctx.ws_server.port}/', connect_timeout=12
                        )
                        await client.write_message(
                            json.dumps({
                                'option': 'bridge_hello',
                                'protocol_version': 2,
                            })
                        )
                        packets: list[dict[str, Any]] = []
                        while not any(
                            packet.get('option') == 'playlist_update'
                            for packet in packets
                        ):
                            message = await client.read_message()
                            assert message is not None, (
                                'Bridge disconnected before state'
                            )
                            packets.append(json.loads(message))
                        packet = next(
                            packet
                            for packet in packets
                            if packet.get('option') == 'playlist_update'
                        )
                        assert (
                            packet['count'] == 3
                            and packet['current_song_id'] == '90001'
                        )
                        assert packet['items'][0]['duration_ms'] == 12000
                        await client.write_message(
                            json.dumps({
                                'option': 'music_control',
                                'command': 'seek',
                                'position': 4,
                            })
                        )
                        await client.write_message(
                            json.dumps({
                                'option': 'playlist_control',
                                'action': 'play_index',
                                'index': 1,
                            })
                        )
                        result['packet'] = packet
                        client.close()

                    asyncio.run(exchange())
                except BaseException as error:
                    result['error'] = repr(error)

            thread = threading.Thread(target=bridgeClient, daemon=True)
            thread.start()
            waitUntil(lambda: not thread.is_alive(), 'WebSocket exchange', 20)
            assert 'error' not in result, result
            waitUntil(lambda: pm.current_song is backend.songs[1], 'bridge play index')
        player.pause()
        event_bus.emit(Events.PLAY_STATE_CHANGED, False)
    elif case_id == 'search_ui':
        performAction(ctx, 'search', {'text': 'Harness'}, backend)
        assert len(ctx.search_page.cards) >= 30
        ctx.search_page.search('Harness', 30)
        waitUntil(lambda: not ctx.search_page.searching, 'search pagination')
        assert ctx.search_page.curr_offset == 36
        performAction(ctx, 'search', {'text': 'no-results'}, backend)
        assert not ctx.search_page.cards
        assert not ctx.search_page.can_load_more
        ctx.search_page.search_type.setCurrentIndex(1)
        performAction(ctx, 'search', {'text': 'Harness'}, backend)
        assert len(ctx.search_page.cards) == 1
        ctx.search_page.search_type.setCurrentIndex(0)
    elif case_id == 'favorites_ui':
        folder = favorites_manager.folders[0]
        ctx.main_window._openFolder(folder)
        page = ctx.favorites_page
        enterText(page.search_input, 'Harness Song 02')
        waitUntil(lambda: page.song_viewer.count() == 1, 'favorite filter')
        enterText(page.search_input, '')
        waitUntil(lambda: page.song_viewer.count() == 6, 'favorite list')
        QTest.mouseClick(page.batch_btn, Qt.MouseButton.LeftButton)
        QTest.mouseClick(page.selectall_btn, Qt.MouseButton.LeftButton)
        assert len(page._selected_song_ids) == 6
        QTest.mouseClick(page.clear_selection_btn, Qt.MouseButton.LeftButton)
        assert not page._selected_song_ids
        QTest.mouseClick(page.batch_btn, Qt.MouseButton.LeftButton)
    elif case_id == 'settings':
        from core.config import saveConfig

        ctx.main_window.contents_widget.setCurrentWidget(ctx.setting_page)
        box = ctx.setting_page.enableFFT_box
        previous = ctx.config.enable_fft
        box.setChecked(not previous)
        assert ctx.config.enable_fft == (not previous)
        saveConfig()
        saved = json.loads(Path('config.json').read_text(encoding='utf-8'))
        assert saved['enable_fft'] == (not previous)
        box.setChecked(previous)
    elif case_id.startswith('llm_'):
        if case_id == 'llm_lyrics':
            performAction(ctx, 'play', {'paused': True}, backend)
        provider = {
            'llm_responses': 'Harness Responses',
            'llm_responses_tools': 'Harness Responses',
            'llm_anthropic': 'Harness Anthropic',
        }.get(case_id, 'Harness Chat')
        performAction(
            ctx,
            'llm',
            {
                'provider': provider,
                'text': data.get('prompt', case_id),
                'wait': case_id != 'llm_stop',
            },
            backend,
        )
        panel = ctx.main_window.llm_viewer_panel
        if case_id == 'llm_stop':
            waitUntil(
                lambda: panel.llm_stream_viewer is not None, 'first streamed text'
            )
            performAction(ctx, 'stop', {}, backend)
            assert not panel.llm_streaming
            messages = [message.copy() for message in panel.llm_messages]
            QTest.qWait(220)
            assert messages == panel.llm_messages
        elif case_id == 'llm_history':
            performAction(ctx, 'llm', {'clear': False, 'text': 'Follow up'}, backend)
            assert len(panel.llm_messages) == 4
            panel.editLLMMessage(0)
            enterText(panel.llm_input, 'Edited prompt')
            QTest.mouseClick(panel.llm_send_btn, Qt.MouseButton.LeftButton)
            waitUntil(lambda: not panel.llm_streaming, 'edited response')
            assert len(panel.llm_messages) == 2
            assert panel.llm_messages[0]['content'] == 'Edited prompt'
        elif case_id in ('llm_confirm', 'llm_cancel'):
            name = (
                'Harness Approved' if case_id == 'llm_confirm' else 'Harness Cancelled'
            )
            assert name not in snapshotState(ctx)['folders']
            assert panel.llm_pending_tools and panel.llm_confirm_buttons
            performAction(ctx, 'confirm', {'cancel': case_id == 'llm_cancel'}, backend)
            assert not panel.llm_pending_tools
            assert (name in snapshotState(ctx)['folders']) == (case_id == 'llm_confirm')
        elif case_id == 'llm_organize':
            assert set(snapshotState(ctx)['folders']['Harness Mix']) == {
                '90001',
                '90002',
            }
            saved = json.loads(Path('favorites.json').read_text(encoding='utf-8'))
            assert any(
                folder['folder_name'] == 'Harness Mix' and len(folder['songs']) == 2
                for folder in saved
            )
        elif case_id == 'llm_lyrics':
            waitUntil(
                lambda: (
                    'Harness edited' in ctx.mgr.cur
                    and '测试歌词' in ctx.transmgr.cur
                    and 'Harness edited' in ctx.ymgr.cur
                ),
                'edited lyrics',
            )
            assert 'Harness edited' in ctx.mgr.cur
            assert '测试歌词' in ctx.transmgr.cur
            assert 'Harness edited' in ctx.ymgr.cur
            assert (
                'Harness edited'
                in ctx.playing_manager.current_song.getLyrics()['lyric']
            )
        elif case_id in ('llm_http_error', 'llm_disconnect', 'llm_timeout'):
            assert panel.llm_messages[-1]['content'].startswith('Error:'), (
                panel.llm_messages
            )
            assert panel.llm_send_btn.isEnabled()
        else:
            assert not panel.llm_messages[-1]['content'].startswith('Error:'), (
                panel.llm_messages
            )
    elif case_id.startswith('export_') or case_id in (
        'whisper',
        'native_audio',
        'native_smtc',
    ):
        from harness.export_cases import runExportCase

        return runExportCase(ctx, case_id, output, backend)
    elif case_id == 'online_search':
        import requests
        from unittest.mock import patch
        from ncm.apis import cloudsearch
        from core.backend import getBackend

        original_search = cloudsearch.getSearchResult

        def checkedSearch(*args: Any, **kwargs: Any) -> Any:
            response = original_search(*args, **kwargs)
            if isinstance(response, dict) and response.get('code') in (
                401,
                403,
                429,
                460,
                500,
                502,
                503,
                504,
            ):
                raise unittest.SkipTest(
                    'NetEase unavailable: code=' + str(response['code'])
                )
            return response

        backend.online = True
        try:
            with patch.object(cloudsearch, 'getSearchResult', checkedSearch):
                results = getBackend().searchSong('周杰伦', limit=5)
                assert results and all(song.id and song.name for song in results)
                playlists = getBackend().searchPlaylist('周杰伦', limit=3)
                assert playlists and all(
                    folder.id and folder.folder_name for folder in playlists
                )
        except (requests.ConnectionError, requests.Timeout) as error:
            raise unittest.SkipTest('NetEase unavailable: ' + str(error)) from error
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code in (
                401,
                403,
                429,
                500,
                502,
                503,
                504,
            ):
                raise unittest.SkipTest(
                    'NetEase access unavailable: ' + str(error)
                ) from error
            raise
        finally:
            backend.online = False
    else:
        raise ValueError('Unknown case: ' + case_id)
    state = snapshotState(ctx)
    if not case_id.startswith('md_'):
        ctx.main_window.grab().save(str(output / (case_id + '.png')))
    return state
