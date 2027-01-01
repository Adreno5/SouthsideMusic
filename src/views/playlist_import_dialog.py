from __future__ import annotations

from threading import Event
from typing import override

import shiboken6
from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QListWidgetItem,
    QSizePolicy,
)
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    InfoBar,
    LineEdit,
    MessageBoxBase,
    PushButton,
    SubtitleLabel,
)

from core.app_context import AppContext
from core.backend import getBackend
from core.downloader import asyncTask
from core.favorites import favorites_manager
from core.i18n import tr
from core.models import CloudFolderInfo, SearchSongInfo, SongStorable
from core.playlist_import import (
    PLAYLIST_HOSTS,
    ImportPlaylist,
    ImportTrack,
    detectProvider,
    fetchPlaylist,
    matchedSong,
    playlistLink,
    searchMatches,
)
from services.events import Events, event_bus
from views.list_widget import SListWidget


def _songLabel(song: SearchSongInfo | SongStorable) -> str:
    artists = ', '.join(a.name for a in song.artists)
    return f'{song.name} · {artists}' if artists else song.name


class PlaylistImportDialog(MessageBoxBase):
    def __init__(self, ctx: AppContext, text: str) -> None:
        super().__init__(ctx.main_window)
        self.ctx = ctx
        self._link = playlistLink(text)
        self._stop = Event()
        self._tracks: list[ImportTrack] = []
        self._choices: dict[int, list[SearchSongInfo]] = {}
        self._checked: set[int] = set()
        self._saving = False
        self._searching = False
        self._closed = False
        self.widget.setFixedWidth(min(840, ctx.main_window.width() - 32))
        self.viewLayout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(SubtitleLabel(tr('playlist_import.title')), 1)
        header.addWidget(BodyLabel(tr('playlist_import.source')))
        self.source = ComboBox()
        self.source.addItem(tr('playlist_import.choose'), userData='')
        for provider in PLAYLIST_HOSTS:
            self.source.addItem(tr(f'playlist_import.{provider}'), userData=provider)
        if detectProvider(self._link) == 'text':
            self.source.addItem(tr('playlist_import.text'), userData='text')
        self.source.setCurrentIndex(self.source.findData(detectProvider(self._link)))
        self.source.setItemEnabled(0, False)
        header.addWidget(self.source)
        self.retry = PushButton(tr('playlist_import.retry'))
        header.addWidget(self.retry)
        self.viewLayout.addLayout(header)

        self.status = BodyLabel()
        self.status.setWordWrap(True)
        self.viewLayout.addWidget(self.status)
        self.warning = BodyLabel()
        self.warning.setWordWrap(True)
        self.viewLayout.addWidget(self.warning)
        self.lst = SListWidget()
        self.lst.setFixedHeight(max(104, min(368, ctx.main_window.height() - 365)))
        self.lst.setUniformItemSizes(True)
        self.lst.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.lst.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.lst.verticalScrollBar().setSingleStep(14)
        self.viewLayout.addWidget(self.lst)

        review = QHBoxLayout()
        self.query = LineEdit()
        self.query.setPlaceholderText(tr('playlist_import.keywords'))
        self.search = PushButton(tr('playlist_import.search'))
        self.candidates = ComboBox()
        self.candidates.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        review.addWidget(self.query, 3)
        review.addWidget(self.search)
        review.addWidget(self.candidates, 4)
        self.viewLayout.addLayout(review)

        target = QHBoxLayout()
        target.addWidget(BodyLabel(tr('playlist_import.destination')))
        self.destination = ComboBox()
        self.destination.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.destination.setMaxVisibleItems(8)
        self.destination.addItem(tr('playlist_import.local'))
        self.name = LineEdit()
        self.name.setPlaceholderText(tr('playlist_import.name'))
        target.addWidget(self.destination, 1)
        target.addWidget(self.name, 1)
        self.viewLayout.addLayout(target)
        self.cancelButton.setText(tr('favorites_page.cancel'))
        for button in self.widget.findChildren(PushButton):
            button.setAutoDefault(False)
        self.yesButton.setAutoDefault(False)
        self.yesButton.setDefault(False)
        self.cancelButton.setAutoDefault(False)

        self.destination.currentIndexChanged.connect(
            lambda index: self.name.setVisible(index == 0)
        )
        self.source.currentIndexChanged.connect(self._load)
        self.retry.clicked.connect(self._toggleSearch)
        self.lst.currentRowChanged.connect(self._showChoices)
        self.lst.itemChanged.connect(self._selectionChanged)
        self.candidates.activated.connect(self._choose)
        self.query.returnPressed.connect(self._searchAgain)
        self.search.clicked.connect(self._searchAgain)
        self._load()
        if getBackend().loggedIn():
            asyncTask(self._loadCloudFolders, (), ctx.main_window)
        else:
            self.destination.addItem(tr('playlist_import.login'))
            self.destination.setItemEnabled(1, False)

    def _loadCloudFolders(self) -> None:
        folders: list[CloudFolderInfo] = []
        try:
            folders = getBackend().getUserPlaylists()
        except Exception:
            pass

        def show() -> None:
            if not shiboken6.isValid(self) or self._closed:
                return
            for folder in folders:
                if not folder.subscribed:
                    self.destination.addItem(
                        tr('playlist_import.cloud', name=folder.folder_name),
                        userData=folder,
                    )
            if self.destination.count() == 1:
                self.destination.addItem(tr('playlist_import.no_cloud'))
                self.destination.setItemEnabled(1, False)

        self.ctx.addScheduledTask(show)

    def _load(self) -> None:
        self._stop.set()
        self._stop = stop = Event()
        self._tracks = []
        self._choices.clear()
        self._checked.clear()
        self._searching = False
        with QSignalBlocker(self.lst):
            self.lst.clear()
        self._showChoices()
        self.name.clear()
        self.warning.hide()
        self.retry.hide()
        self.yesButton.setText(tr('playlist_import.confirm', count=0))
        self.yesButton.setEnabled(False)
        provider = self.source.currentData()
        if not provider:
            self.status.setText(tr('playlist_import.unknown'))
            return
        self.status.setText(tr('playlist_import.loading'))

        def load() -> None:
            try:
                playlist = fetchPlaylist(self._link, provider, stop)
            except Exception:
                playlist = None
            self.ctx.addScheduledTask(self._loaded, stop, playlist)

        asyncTask(load, (), self.ctx.main_window)

    def _loaded(self, stop: Event, playlist: ImportPlaylist | None) -> None:
        if stop.is_set() or not shiboken6.isValid(self):
            return
        if not playlist:
            self.status.setText(tr('playlist_import.failed'))
            self.retry.setText(tr('playlist_import.retry'))
            self.retry.show()
            return
        self._tracks = tracks = playlist.tracks
        names = {folder.folder_name for folder in favorites_manager.folders}
        base_name = playlist.name or tr('playlist_import.text')
        name = base_name
        suffix = 2
        while name in names:
            name = f'{base_name} ({suffix})'
            suffix += 1
        self.name.setText(name)
        if playlist.partial:
            self.warning.setText(
                tr(
                    'playlist_import.incomplete'
                    if playlist.total
                    else 'playlist_import.preview',
                    count=len(tracks),
                    total=playlist.total,
                )
            )
            self.warning.show()
        with QSignalBlocker(self.lst):
            for row, track in enumerate(tracks):
                item = QListWidgetItem()
                item.setSizeHint(QSize(0, 58))
                self.lst.addItem(item)
                if track.song:
                    self._choices[row] = []
                    self._setMatch(row, track.song, True)
                    self._checked.add(row)
                else:
                    self._setResult(row, tr('playlist_import.waiting'))
        self.lst.setCurrentRow(0)
        self._matchPending()

    def _matchPending(self) -> None:
        stop = self._stop
        pending = [
            (row, track)
            for row, track in enumerate(self._tracks)
            if row not in self._choices
        ]
        self._searching = bool(pending)
        self.retry.setVisible(self._searching)
        self.retry.setText(tr('playlist_import.pause'))
        self._refresh()

        def match() -> None:
            for row, track in pending:
                if stop.is_set():
                    return
                self._searchTrack(stop, row, track, track.keywords())
                if row != pending[-1][0] and stop.wait(0.15):
                    return
            self.ctx.addScheduledTask(self._finished, stop)

        if self._searching:
            asyncTask(match, (), self.ctx.main_window)

    def _searchTrack(
        self, stop: Event, row: int, track: ImportTrack, query: str
    ) -> None:
        try:
            choices, exact = searchMatches(track, query)
        except Exception:
            choices, exact = None, False

        def apply() -> None:
            if stop.is_set() or not shiboken6.isValid(self):
                return
            self._choices[row] = choices or []
            if choices:
                self._setMatch(row, matchedSong(choices[0]), exact)
            else:
                self._tracks[row].song = None
                self.lst.item(row).setData(Qt.ItemDataRole.CheckStateRole, None)
                self._setResult(
                    row,
                    tr(
                        'playlist_import.missing'
                        if choices is not None
                        else 'playlist_import.search_failed'
                    ),
                )
            if row == self.lst.currentRow():
                self._showChoices()
                self.query.setText(query)
            self._refresh()

        self.ctx.addScheduledTask(apply)

    def _searchAgain(self) -> None:
        row = self.lst.currentRow()
        query = self.query.text().strip()
        if row < 0 or self._searching or not query:
            return
        self._searching = True
        self.retry.hide()
        self._refresh()
        stop = self._stop
        asyncTask(
            self._searchTrack,
            (stop, row, self._tracks[row], query),
            self.ctx.main_window,
            lambda: self._finished(stop),
        )

    def _finished(self, stop: Event) -> None:
        if stop.is_set() or not shiboken6.isValid(self):
            return
        self._searching = False
        self.retry.setText(tr('playlist_import.resume'))
        self.retry.setVisible(len(self._choices) < len(self._tracks))
        self._refresh()

    def _toggleSearch(self) -> None:
        if not self._tracks:
            self._load()
        elif self._searching:
            self._stop.set()
            self._stop = Event()
            self._finished(self._stop)
        else:
            self._matchPending()

    def _showChoices(self) -> None:
        row = self.lst.currentRow()
        self.candidates.clear()
        if row < 0 or row >= len(self._tracks):
            row = -1
        self.query.setText(self._tracks[row].keywords() if row >= 0 else '')
        self.query.setEnabled(row >= 0)
        self.search.setEnabled(row >= 0 and not self._searching)
        choices = self._choices.get(row, [])
        self.candidates.setEnabled(bool(choices))
        self.candidates.addItem(tr('playlist_import.alternatives'))
        self.candidates.setItemEnabled(0, False)
        for choice in choices:
            label = _songLabel(choice)
            if choice.album.name:
                label += ' · ' + choice.album.name
            self.candidates.addItem(label, userData=choice)

    def _choose(self, index: int) -> None:
        if index > 0:
            self._setMatch(
                self.lst.currentRow(), matchedSong(self.candidates.currentData()), True
            )

    def _setResult(self, row: int, result: str) -> None:
        track = self._tracks[row]
        original = track.title + (f' · {track.artist}' if track.artist else '')
        text = f'{row + 1}. {original}\n    →  {result}'
        item = self.lst.item(row)
        with QSignalBlocker(self.lst):
            item.setText(text)
            item.setToolTip(text)

    def _setMatch(self, row: int, song: SongStorable, checked: bool) -> None:
        self._tracks[row].song = song
        self._setResult(row, _songLabel(song))
        self.lst.item(row).setCheckState(
            Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        )

    def _selectionChanged(self, item: QListWidgetItem) -> None:
        row = self.lst.row(item)
        if item.checkState() == Qt.CheckState.Checked:
            self._checked.add(row)
        else:
            self._checked.discard(row)
        self._refresh()

    def _refresh(self) -> None:
        status = 'playlist_import.review'
        if self._searching:
            status = 'playlist_import.matching'
        elif len(self._choices) < len(self._tracks):
            status = 'playlist_import.paused'
        self.status.setText(
            tr(
                status,
                count=len(self._tracks),
                done=len(self._choices),
                checked=len(self._checked),
            )
        )
        self.yesButton.setText(tr('playlist_import.confirm', count=len(self._checked)))
        self.yesButton.setEnabled(bool(self._checked) and not self._searching)
        self.search.setEnabled(not self._searching and self.lst.currentRow() >= 0)

    @override
    def validate(self) -> bool:
        if self._closed or self._saving or self._searching or not self._checked:
            return False
        songs = {
            str(song.id): song
            for row in sorted(self._checked)
            if (song := self._tracks[row].song) is not None
        }
        folder = self.destination.currentData()
        if folder is None:
            name = self.name.text().strip()
            if not name or any(
                f.folder_name == name for f in favorites_manager.folders
            ):
                self.status.setText(tr('playlist_import.rename'))
                return False
            favorites_manager.addFolder(name, list(songs.values()))
            event_bus.emit(Events.FAVORITES_CHANGED, name)
            self._success(name, len(songs))
            return True

        self._saving = True
        self.widget.setEnabled(False)
        self.status.setText(tr('playlist_import.saving'))
        added = 0
        failed = False

        def save() -> None:
            nonlocal added, failed
            try:
                backend = getBackend()
                existing = {str(s.id) for s in backend.getPlaylistTracks(folder.id)}
                ids = [key for key in reversed(songs) if key not in existing]
                for offset in range(0, len(ids), 100):
                    batch = ids[offset : offset + 100]
                    if not backend.editPlaylist('add', batch, folder.id):
                        failed = True
                        break
                    added += len(batch)
            except Exception:
                failed = True

        def finish() -> None:
            if not shiboken6.isValid(self):
                return
            self._saving = False
            self.widget.setEnabled(True)
            if failed:
                if added:
                    event_bus.emit(Events.MWINDOW_REFRESH_FOLDERS)
                self.status.setText(tr('playlist_import.write_failed', count=added))
            elif not added:
                self.status.setText(tr('playlist_import.duplicates'))
            else:
                self._success(folder.folder_name, added)
                self.accept()

        asyncTask(save, (), self.ctx.main_window, finish)
        return False

    def _success(self, name: str, count: int) -> None:
        event_bus.emit(Events.MWINDOW_REFRESH_FOLDERS)
        InfoBar.success(
            tr('playlist_import.title'),
            tr('playlist_import.saved', name=name, count=count),
            parent=self.ctx.main_window,
        )

    @override
    def done(self, code: int) -> None:
        if self._saving or self._closed:
            return
        self._closed = True
        self._stop.set()
        super().done(code)
