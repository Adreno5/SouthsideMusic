from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace
from typing import override

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QImage, QPaintEvent, QPixmapCache, QWheelEvent
from PySide6.QtTest import QTest

from core import theme
from core.app_context import AppContext
from core.config import cfg
from core.image import encodePng
from core.models import (
    AlbumInfo,
    ArtistInfo,
    CloudFolderInfo,
    LocalFolderInfo,
    PrivilegeInfo,
    SearchSongInfo,
    SongInfo,
    SongStorable,
)
from core.profiled_application import ProfiledApplication
from services.events import Events, event_bus
from views.favorites_page import FavoritesPage
from views.playlist_page import PlaylistPage
from views.rediscovery_page import RediscoveryPage
from views.search_page import SearchPage


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--songs', type=int, default=1000)
    parser.add_argument('--frames', type=int, default=1000)
    parser.add_argument('--seed', type=int, default=15489)
    parser.add_argument('--wheel', action='store_true')
    pages = ('playlist', 'favorites', 'cloud', 'search', 'rediscovery')
    parser.add_argument('--pages', nargs='+', choices=pages, default=pages)
    args = parser.parse_args()
    if args.songs < 1 or args.frames < 1:
        parser.error('Expected positive song and frame counts')
    app = ProfiledApplication([])
    theme.loadUiFont(app, cfg.ui_font_family)
    ctx = AppContext()
    ctx.app = app
    ctx.config = cfg
    ctx.playing_page = SimpleNamespace(cur=None)
    ctx.main_window = SimpleNamespace(ctx=ctx)
    image = QImage(256, 256, QImage.Format.Format_RGB32)
    covers = []
    for hue in range(0, 360, 15):
        image.fill(QColor.fromHsv(hue, 175, 205))
        covers.append(encodePng(image))

    class Song(SongStorable):
        @override
        def getImageBytes(self) -> bytes:
            return covers[int(self.id) % len(covers)]

    songs = []
    for i in range(args.songs):
        title = f'南方音乐 {i}' + ' · Live Session' * (i % 5)
        artists = [ArtistInfo(i, f'Artist {i}'), ArtistInfo(i + 1, '演唱者')]
        song = Song(SongInfo(title, artists, str(i), 0), image_cache_hash=f'bench-{i}')
        song.count = i
        songs.append(song)
    ctx.playing_manager = SimpleNamespace(playlist=songs)
    print(
        f'songs={args.songs} frames={args.frames} seed={args.seed} wheel={args.wheel} qt={app.platformName()}'
    )
    failed = False
    for name in args.pages:
        QPixmapCache.clear()
        if name == 'playlist':
            page = PlaylistPage(ctx)
            page.refreshPlaylistWidget()
            view = page.lst
        elif name == 'search':
            page = SearchPage(ctx)
            page.addSongs([
                SearchSongInfo(
                    i,
                    song.name,
                    song.artists,
                    AlbumInfo(i, 'Album', ''),
                    PrivilegeInfo(0, 0, False),
                    1,
                )
                for i, song in enumerate(songs)
            ])
            cover = image.scaled(100, 100)
            for card in page.cards:
                card.load = True
                card.onImageLoaded('', cover)
            view = page.lst
        elif name == 'rediscovery':
            page = RediscoveryPage(ctx)
            page._songs = songs
            while page._next_song_index < len(songs):
                page._appendSongBatch()
                while page._building_batch:
                    QTest.qWait(1)
            view = page.song_viewer
        else:
            page = FavoritesPage(ctx)
            if name == 'cloud':
                page.is_cloud = True
                page.curr_cloud_folder = CloudFolderInfo('Cloud', '', '1')
                page.curr_cloud_songs = songs
                page.refresh()
            else:
                page.setDisplayFolder(LocalFolderInfo('Benchmark', songs))
            view = page.song_viewer
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        page.resize(1024, 780)
        page.show()
        QTest.qWait(200)
        bar = view.verticalScrollBar()
        viewport = view.viewport()
        if view.count() != args.songs:
            raise RuntimeError(f'Expected {args.songs} songs in {name}')
        page_event = page.event
        view_paint = view.paintEvent
        paints: list[float] = []
        painted = False

        def measureEvent(event: QEvent) -> bool:
            if event.type() != QEvent.Type.UpdateRequest:
                return page_event(event)
            before = perf_counter_ns()
            result = page_event(event)
            paints.append((perf_counter_ns() - before) / 1_000_000)
            return result

        def recordPaint(event: QPaintEvent) -> None:
            nonlocal painted
            view_paint(event)
            painted = True

        page.event = measureEvent
        view.paintEvent = recordPaint
        rng = random.Random(args.seed)
        direction = 1
        totals = []
        incomplete = 0
        visited = set()
        moved = 0
        event_bus.emit(Events.REPAINT, 1.0)
        while (moved if bar.maximum() else len(totals)) < args.frames:
            frame = len(totals)
            if frame >= args.frames * 2 + 100:
                raise RuntimeError(f'{name} only moved on {moved} frames')
            previous = bar.value()
            if len(visited) == len(songs) and rng.random() < 0.025:
                direction *= -1
            if bar.value() == 0:
                direction = 1
            elif bar.value() == bar.maximum():
                direction = -1
            step = rng.randint(1, rng.choice((20, 100, 400, viewport.height())))
            position = bar.value() + direction * step
            painted = False
            start = perf_counter_ns()
            if args.wheel:
                if frame % 4 == 0:
                    center = viewport.rect().center()
                    event = QWheelEvent(
                        center.toPointF(),
                        viewport.mapToGlobal(center).toPointF(),
                        QPoint(),
                        QPoint(0, -direction * 120 * rng.randint(1, 8)),
                        Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase,
                        False,
                    )
                    app.sendEvent(viewport, event)
                event_bus.emit(Events.REPAINT, 1.0)
            else:
                bar.setValue(position)
            scrolled = perf_counter_ns()
            if name == 'rediscovery':
                page._checkVisibleCards()
            viewport.update()
            app.processEvents()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            if not painted:
                app.sendPostedEvents(page, QEvent.Type.UpdateRequest)
            end = perf_counter_ns()
            if not painted:
                raise RuntimeError(f'{name} frame {frame} did not paint')
            moved += bar.value() != previous
            totals.append((end - start) / 1_000_000)
            if totals[-1] > 30:
                print(
                    f'{name} frame={frame} offset={previous}->{bar.value()} '
                    f'scroll={(scrolled - start) / 1_000_000:.3f}ms '
                    f'total={totals[-1]:.3f}ms',
                    flush=True,
                )
            first = view.indexAt(QPoint(5, 0)).row()
            last = view.indexAt(QPoint(5, viewport.height() - 1)).row()
            if last < 0:
                last = len(songs) - 1
            if first < 0 or last < first:
                raise RuntimeError(f'Invalid visible range {first}..{last}')
            visited.update(range(first, last + 1))
            rows = range(first, last + 1)
            for row in rows:
                item = view.item(row)
                card = view.itemWidget(item)
                if card is None:
                    incomplete += 1
                    break
                if (
                    not card.isVisible()
                    or (
                        card.info.id != row
                        if name == 'search'
                        else card.storable is not songs[row]
                    )
                    or card.geometry() != view.visualItemRect(item).adjusted(8, 0, 0, 0)
                ):
                    raise RuntimeError(f'Incorrect card in {name} row {row}')
        over = sum(ms > 30 for ms in totals)
        print(
            f'{name} {viewport.width()}x{viewport.height()} visited={len(visited)} '
            f'moved={moved}/{len(totals)} paint_max={max(paints):.3f}ms '
            f'p99={sorted(totals)[int(0.99 * len(totals))]:.3f}ms '
            f'max={max(totals):.3f}ms over30={over} incomplete={incomplete}',
            flush=True,
        )
        failed |= bool(over or incomplete or max(paints) > 30)
        page.event = page_event
        view.paintEvent = view_paint
        page.close()
        page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
