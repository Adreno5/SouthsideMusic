from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Literal

import requests

from core.api_codec import fromWire, toWire
from core.models import MusicServiceBackend

if TYPE_CHECKING:
    from core.models import (
        BackendAccountInfo,
        BackendSessionSnapshot,
        CloudFolderInfo,
        CommentInfo,
        LoginQRCodeInfo,
        QualityPrivilegeInfo,
        SearchCloudFolderInfo,
        SearchSongInfo,
        SongStorable,
        TrackAudioInfo,
        TrackDetailInfo,
        TrackLyricsInfo,
    )


class ApiError(RuntimeError):
    pass


class HttpBackend(MusicServiceBackend):
    def __init__(self, base_url: str, token: str, timeout: float = 120.0) -> None:
        self._base_url = base_url.rstrip('/')
        self._token = token
        self._timeout = timeout
        self._local = threading.local()

    def _session(self) -> requests.Session:
        session = getattr(self._local, 'session', None)
        if session is None:
            session = requests.Session()
            session.trust_env = False
            session.headers['X-Southside-Token'] = self._token
            setattr(self._local, 'session', session)
        return session

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        payload = {
            'method': method,
            'args': toWire(list(args)),
            'kwargs': toWire(kwargs),
        }
        try:
            response = self._session().post(
                f'{self._base_url}/rpc',
                json=payload,
                timeout=self._timeout,
            )
        except requests.RequestException as error:
            raise ApiError(f'api request failed: {error}') from error
        if response.status_code != 200:
            raise ApiError(f'api http {response.status_code}: {response.text[:200]}')
        try:
            data = response.json()
        except ValueError as error:
            raise ApiError('api returned invalid json') from error
        if not isinstance(data, dict) or not data.get('ok'):
            if isinstance(data, dict):
                error_type = data.get('type')
                message = data.get('error')
                detail = f'{error_type}: {message}' if error_type else str(message)
            else:
                detail = 'api call failed'
            raise ApiError(detail)
        return fromWire(data.get('result'))

    def getCurrentLoginStatus(self) -> dict:
        return self._call('getCurrentLoginStatus')

    def writeLoginInfo(self, login_status: dict | None) -> None:
        self._call('writeLoginInfo', login_status)

    def currentSessionIsAnonymous(self) -> bool:
        return self._call('currentSessionIsAnonymous')

    def loadSession(self, session: str) -> None:
        self._call('loadSession', session)

    def dumpSession(self) -> str:
        return self._call('dumpSession')

    def setRandomDeviceId(self) -> None:
        self._call('setRandomDeviceId')

    def getSessionBindings(self) -> list[dict[str, Any]]:
        return self._call('getSessionBindings')

    def refreshSessionIfNeeded(
        self, expiry_window_seconds: int = 300
    ) -> BackendSessionSnapshot | None:
        return self._call('refreshSessionIfNeeded', expiry_window_seconds)

    def getAccountInfo(self) -> BackendAccountInfo:
        return self._call('getAccountInfo')

    def logout(self) -> BackendSessionSnapshot:
        return self._call('logout')

    def createLoginQRCode(self) -> LoginQRCodeInfo:
        return self._call('createLoginQRCode')

    def checkLoginQRCode(self, key: str) -> int:
        return self._call('checkLoginQRCode', key)

    def sendCellphoneVerificationCode(self, phone: str, ctcode: int = 86) -> bool:
        return self._call('sendCellphoneVerificationCode', phone, ctcode)

    def verifyCellphoneVerificationCode(
        self, phone: str, captcha: str, ctcode: int = 86
    ) -> bool:
        return self._call('verifyCellphoneVerificationCode', phone, captcha, ctcode)

    def loginViaCellphone(
        self, phone: str, captcha: str, ctcode: int = 86
    ) -> BackendSessionSnapshot:
        return self._call('loginViaCellphone', phone, captcha, ctcode)

    def loginViaCookie(self, music_u: str) -> BackendSessionSnapshot:
        return self._call('loginViaCookie', music_u)

    def searchSong(
        self, keywords: str, offset: int = 0, limit: int = 30
    ) -> list[SearchSongInfo]:
        return self._call('searchSong', keywords, offset, limit)

    def searchPlaylist(
        self, keywords: str, offset: int = 0, limit: int = 30
    ) -> list[SearchCloudFolderInfo]:
        return self._call('searchPlaylist', keywords, offset, limit)

    def getTrackDetail(self, track_id: int | str) -> TrackDetailInfo:
        return self._call('getTrackDetail', track_id)

    def getTrackAudio(
        self, track_id: int | str, bitrate: int = 999000
    ) -> TrackAudioInfo:
        return self._call('getTrackAudio', track_id, bitrate)

    def getTrackLyrics(self, track_id: int | str) -> TrackLyricsInfo:
        return self._call('getTrackLyrics', track_id)

    def getPublicTrackLyrics(self, track_id: int | str) -> TrackLyricsInfo:
        return self._call('getPublicTrackLyrics', track_id)

    def userPrivilegeLevel(self) -> int:
        return self._call('userPrivilegeLevel')

    def getUserPlaylists(self) -> list[CloudFolderInfo]:
        return self._call('getUserPlaylists')

    def loggedIn(self) -> bool:
        return self._call('loggedIn')

    def createPlaylist(self, name: str) -> str:
        return self._call('createPlaylist', name)

    def removePlaylist(self, id: str) -> None:
        self._call('removePlaylist', id)

    def editPlaylist(
        self,
        option: Literal['add', 'del'],
        song_ids: list[str],
        folder_id: str,
    ) -> bool:
        return self._call('editPlaylist', option, song_ids, folder_id)

    def getPlaylistTracks(self, playlist_id: str) -> list[SongStorable]:
        return self._call('getPlaylistTracks', playlist_id)

    def getUserVipType(self) -> int | str:
        return self._call('getUserVipType')

    def getDailyRecommendSongs(self) -> list[SongStorable]:
        return self._call('getDailyRecommendSongs')

    def getDailyRecommendFolders(self) -> list[CloudFolderInfo]:
        return self._call('getDailyRecommendFolders')

    def getLikedPlaylist(self) -> CloudFolderInfo | None:
        return self._call('getLikedPlaylist')

    def getHeartModeSongs(
        self,
        seed_song_id: int | str,
        playlist_id: int | str,
        start_music_id: int | str | None = None,
        count: int = 20,
    ) -> list[SongStorable]:
        return self._call(
            'getHeartModeSongs',
            seed_song_id,
            playlist_id,
            start_music_id,
            count,
        )

    def getPersonalFMSongs(self) -> list[SongStorable]:
        return self._call('getPersonalFMSongs')

    def getPrivateRadarSongs(self) -> list[SongStorable]:
        return self._call('getPrivateRadarSongs')

    def getSimilarFMSongs(self) -> list[SongStorable]:
        return self._call('getSimilarFMSongs')

    def recordPlayed(self, song: SongStorable, played: float) -> None:
        self._call('recordPlayed', song, played)

    def recordPlay(self, song: SongStorable) -> None:
        self._call('recordPlay', song)

    def getComments(
        self,
        song_id: str,
        page: int = 1,
        limit: int = 20,
        sort: Literal['recommend', 'time', 'hot'] = 'time',
        cursor: str = '-1',
    ) -> CommentInfo:
        return self._call('getComments', song_id, page, limit, sort, cursor)

    def addComment(self, song_id: str, content: str) -> None:
        self._call('addComment', song_id, content)

    def getSongQualityPrivilege(self, song_id: str) -> QualityPrivilegeInfo:
        return self._call('getSongQualityPrivilege', song_id)
