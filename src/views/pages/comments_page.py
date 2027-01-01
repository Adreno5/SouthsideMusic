import logging
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import shiboken6

from core.backend import getBackend
from core.downloader import downloadBytes
from PySide6.QtCore import QSize
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)
from views.widgets.ui import (
    AvatarWidget,
    BodyLabel,
    CaptionLabel,
    CardWidget,
    InfoBar,
    PrimaryToolButton,
    SubtitleLabel,
    TextEdit,
    TitleLabel,
)
from core.icons import SouthsideIcon
from core.i18n import bindText
from services.events import Events, event_bus
from views.widgets.list_widget import SScrollArea
from views.widgets.translation_handler import TranslationHandler
from core.i18n import tr
from core.qt_utils import removeWidgets
from core.downloader import asyncTask
from core.image import loadImageFromBytes, loadImageFromPath, submitImageTask
from core.models import BeReplyComment, Comment, CommentInfo, SongStorable, UserInfo

if TYPE_CHECKING:
    from core.app_context import AppContext


class CommentCard(QWidget):
    def __init__(
        self,
        comment: Comment | BeReplyComment,
        ctx: AppContext,
    ) -> None:
        super().__init__()
        self.ctx = ctx
        self.main_id = comment.id
        self.comment_ids = {comment.id}
        self.replies: list[Comment] = []
        self.global_layout = QVBoxLayout()
        self.layout_ = QHBoxLayout()

        left = QVBoxLayout()
        self.avatar = AvatarWidget()
        self.avatar.setRadius(16)
        left.addWidget(self.avatar)
        left.addSpacerItem(
            QSpacerItem(
                0,
                0,
                QSizePolicy.Policy.Ignored,
                QSizePolicy.Policy.Expanding,
            )
        )
        self.layout_.addLayout(left)

        right = QVBoxLayout()
        right.addWidget(SubtitleLabel(comment.publisher.nickname))
        right.addWidget(BodyLabel(comment.content))

        self.layout_.addLayout(right)
        self.global_layout.addLayout(self.layout_)
        self.setLayout(self.global_layout)

        self._loadAvatar(self.avatar, comment.publisher, 32)

    def addReply(self, comment: Comment) -> bool:
        if comment.id in self.comment_ids:
            return False

        self.comment_ids.add(comment.id)
        self.replies.append(comment)
        card = CardWidget()
        reply = QHBoxLayout()
        reply.addSpacerItem(
            QSpacerItem(
                20,
                0,
                QSizePolicy.Policy.Preferred,
                QSizePolicy.Policy.Ignored,
            )
        )
        middle = QVBoxLayout()
        reply_avatar = AvatarWidget()
        reply_avatar.setRadius(14)
        middle.addWidget(reply_avatar)
        middle.addSpacerItem(
            QSpacerItem(
                0,
                0,
                QSizePolicy.Policy.Ignored,
                QSizePolicy.Policy.Expanding,
            )
        )
        reply.addLayout(middle)

        reply_right = QVBoxLayout()
        reply_right.addWidget(SubtitleLabel(comment.publisher.nickname))
        reply_right.addWidget(CaptionLabel(comment.content))
        reply.addLayout(reply_right)
        card.setLayout(reply)
        self.global_layout.addWidget(card)

        self._loadAvatar(reply_avatar, comment.publisher, 28)
        return True

    def _loadAvatar(
        self,
        avatar: AvatarWidget,
        publisher: UserInfo,
        size: int,
    ) -> None:
        ctx = self.ctx
        avatar_ref = weakref.ref(avatar)
        target = QSize(size, size)

        def _apply(image: QImage) -> None:
            current = avatar_ref()
            if (
                current is not None
                and shiboken6.isValid(current)
                and not image.isNull()
            ):
                current.setImage(QPixmap.fromImage(image))

        def _load() -> None:
            if avatar_ref() is None:
                return
            avatar_path = Path('data', 'image', f'u_avatar{publisher.id}')
            try:
                if avatar_path.is_file():
                    image = loadImageFromPath(str(avatar_path), target)
                else:
                    data = downloadBytes(publisher.avatar_url, timeout=(3.05, 8))
                    if not data:
                        return
                    image = loadImageFromBytes(data, target)
                    if not image.isNull():
                        avatar_path.parent.mkdir(parents=True, exist_ok=True)
                        avatar_path.write_bytes(data)
            except OSError:
                return
            ctx.addScheduledTask(_apply, image)

        submitImageTask(_load)


class CommentsPage(SScrollArea):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self._logger = logging.getLogger(__name__)
        self.ctx = ctx
        if ctx.launch_window:
            ctx.launch_window.subtitle('Initializing comments page...')

        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        self._comments_seq = 0
        self._comments_song: SongStorable | None = None
        self.page: int = 1
        self.cursor: str = '-1'
        self.loading = False
        self.can_load_more = True
        self.comment_card_map: dict[str, CommentCard] = {}

        title_label = TitleLabel('')
        bindText(title_label, 'comments_page.title')
        layout.addWidget(title_label)

        if ctx.launch_window:
            ctx.launch_window.subtitle('  Building comment input...')
        top_layout = QHBoxLayout()
        self.avatar_widget = AvatarWidget(
            str(Path('./images/def_avatar.png').resolve())
        )
        self._default_avatar_pixmap = QPixmap('./images/def_avatar.png')
        self.avatar_widget.setRadius(18)
        top_layout.addWidget(self.avatar_widget)
        self.inputer = TextEdit()
        self.inputer.textChanged.connect(self.recalculatePayload)
        topright_layout = QVBoxLayout()
        topright_layout.addWidget(self.inputer)
        self.send_button = PrimaryToolButton(SouthsideIcon.SEND)
        toprightbottom_layout = QHBoxLayout()
        toprightbottom_layout.addSpacerItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        )
        self.remain_label = CaptionLabel('140')
        toprightbottom_layout.addWidget(self.remain_label)
        toprightbottom_layout.addWidget(self.send_button)
        topright_layout.addLayout(toprightbottom_layout)
        self.send_button.clicked.connect(self.send)
        top_layout.addLayout(topright_layout)
        place_handler = TranslationHandler()
        bindText(place_handler, 'comments_page.say_sth')
        place_handler.textChanged.connect(lambda t: self.inputer.setPlaceholderText(t))
        self.inputer.setPlaceholderText(tr('comments_page.say_sth'))
        layout.addLayout(top_layout)

        self.comments_layout = QVBoxLayout()
        layout.addLayout(self.comments_layout)

        layout.addSpacerItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        )

        if ctx.launch_window:
            ctx.launch_window.subtitle('  Setting up comment list...')
        self.setWidget(widget)
        self.setWidgetResizable(True)

        if ctx.launch_window:
            ctx.launch_window.subtitle('  Wiring comments events...')
        event_bus.subscribe(Events.TICK_50MS, self.checkRect)

    def _getTextPayload(self, text: str) -> int:
        units = sum(2 if '\u4e00' <= char <= '\u9fff' else 1 for char in text)
        return (units + 1) // 2

    def recalculatePayload(self):
        text = self.inputer.toPlainText()
        payload = self._getTextPayload(text)
        self.remain_label.setText(str(int(140 - payload)))
        self.send_button.setEnabled(payload <= 140)

    def checkRect(self) -> None:
        if not self.isVisible():
            return
        if self._comments_song is not self.ctx.playing_manager.current_song:
            self.loadComments()
            return
        bar = self.verticalScrollBar()
        if (
            self.ctx.main_window
            and bar.value() >= bar.maximum() - 5
            and not self.loading
            and self.ctx.main_window.contents_widget.currentWidget() == self
            and self.can_load_more
        ):
            self._logger.info('load more comments')
            self.loadMore()

    def loadComments(self) -> None:
        self._comments_seq += 1
        self._comments_song = self.ctx.playing_manager.current_song
        self.loading = False
        self.page = 1
        self.cursor = '-1'
        self.can_load_more = True
        removeWidgets(self.comments_layout)
        self.comment_card_map.clear()
        self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
        self.loadMore()

    def loadMore(self) -> None:
        if self.loading or not self.can_load_more:
            return

        current = self._comments_song
        if current is None:
            return

        self.loading = True
        seq = self._comments_seq
        page = self.page
        cursor = self.cursor

        def _load() -> None:
            try:
                info = getBackend().getComments(current.id, page, 20, 'time', cursor)
            except Exception as error:
                self._logger.exception(error)
                info = None
            self.ctx.addScheduledSteps(_show(info))

        def _current() -> bool:
            return (
                seq == self._comments_seq
                and current is self.ctx.playing_manager.current_song
                and shiboken6.isValid(self)
            )

        def _show(info: CommentInfo | None) -> Iterator[None]:
            if not _current():
                return
            if info is None:
                self.can_load_more = False
                self.loading = False
                return
            added_count = 0
            for comment in info.comments:
                parent = comment.be_replied[0] if comment.be_replied else None
                if parent is None:
                    if comment.id not in self.comment_card_map:
                        card = CommentCard(comment, self.ctx)
                        self.comments_layout.addWidget(card)
                        self.comment_card_map[comment.id] = card
                        added_count += 1
                else:
                    parent_card = self.comment_card_map.get(parent.id)
                    if parent_card is None:
                        parent_card = CommentCard(parent, self.ctx)
                        self.comments_layout.addWidget(parent_card)
                        self.comment_card_map[parent.id] = parent_card
                        added_count += 1

                    current_card = self.comment_card_map.get(comment.id)
                    if current_card is not None and current_card is not parent_card:
                        added_count += parent_card.addReply(comment)
                        for reply in current_card.replies:
                            added_count += parent_card.addReply(reply)
                        for comment_id in current_card.comment_ids:
                            self.comment_card_map[comment_id] = parent_card
                        self.comments_layout.removeWidget(current_card)
                        current_card.deleteLater()
                    else:
                        added_count += parent_card.addReply(comment)

                    self.comment_card_map[comment.id] = parent_card
                yield
                if not _current():
                    return
            self.cursor = info.cursor
            self.can_load_more = (
                bool(info.comments)
                and page * 20 < info.total
                and (added_count > 0 or info.cursor != cursor)
            )
            self.page += 1
            self.loading = False

        asyncTask(_load, (), self)

    def send(self):
        backend = getBackend()
        if not backend.loggedIn():
            InfoBar.warning(
                'Error',
                "You' not logged in!",
                duration=3500,
                parent=self.ctx.main_window,
            )
            return

        current = self.ctx.playing_manager.current_song
        if not current:
            return
        text = self.inputer.toPlainText()
        if not text.strip():
            return
        self.send_button.setEnabled(False)
        result: dict[str, object] = {}

        def _send() -> None:
            try:
                backend.addComment(current.id, text)
            except Exception as error:
                result['error'] = error

        def _finish() -> None:
            self.send_button.setEnabled(True)
            error = result.get('error')
            if error is not None:
                InfoBar.error(
                    'Error',
                    str(error),
                    duration=3500,
                    parent=self.ctx.main_window,
                )
                return
            self.inputer.clear()
            InfoBar.success(
                'Success',
                'Added a comment successfully',
                duration=3500,
                parent=self.ctx.main_window,
            )

        asyncTask(_send, (), self, _finish)

    def applyLoginInformations(
        self,
        nickname: str,
        avatar: QImage | None = None,
    ) -> None:
        self._nickname = nickname
        pixmap = (
            QPixmap.fromImage(avatar)
            if avatar is not None
            else self._default_avatar_pixmap
        )
        if not pixmap.isNull():
            self.avatar_widget.setPixmap(pixmap)
