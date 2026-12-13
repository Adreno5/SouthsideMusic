from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from core.models import (
    AlbumInfo,
    ArtistInfo,
    BackendAccountInfo,
    BackendSessionSnapshot,
    CloudFolderInfo,
    Comment,
    CommentInfo,
    LoginQRCodeInfo,
    MusicServiceBackend,
    PrivilegeInfo,
    QualityLevelInfo,
    QualityPrivilegeInfo,
    SearchCloudFolderInfo,
    SearchSongInfo,
    SongInfo,
    SongStorable,
    TrackAudioInfo,
    TrackDetailInfo,
    TrackLyricsInfo,
    UserInfo,
)


def makeSong(song_id: str = '123') -> SongStorable:
    return SongStorable(
        SongInfo(
            name='Test Song',
            artists=[ArtistInfo(id=7, name='Artist')],
            id=song_id,
            privilege=0,
            duration=180000,
        ),
        gain=1.25,
        target_lufs=-14,
        image_cache_hash='image-hash',
        content_cache_hash='audio-hash',
    )


class FakeBackend(MusicServiceBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.failures: dict[str, Exception] = {}
        self.song = makeSong()
        self.artist = ArtistInfo(id=7, name='Artist')
        self.snapshot = BackendSessionSnapshot(
            session='session-data',
            login_status={'code': 200, 'profile': {'nickname': 'tester'}},
        )
        self.responses: dict[str, Any] = {
            'getCurrentLoginStatus': {'code': 200, 'profile': {'nickname': 'tester'}},
            'writeLoginInfo': None,
            'currentSessionIsAnonymous': False,
            'loadSession': None,
            'dumpSession': 'session-data',
            'setRandomDeviceId': None,
            'getSessionBindings': [{'expiresIn': 123}],
            'refreshSessionIfNeeded': self.snapshot,
            'getAccountInfo': BackendAccountInfo(
                user_id=1,
                nickname='tester',
                avatar_url='https://avatar',
                logged_in=True,
                vip_type=0,
            ),
            'logout': self.snapshot,
            'createLoginQRCode': LoginQRCodeInfo(key='qr-key', url='https://qr'),
            'checkLoginQRCode': 803,
            'sendCellphoneVerificationCode': True,
            'verifyCellphoneVerificationCode': True,
            'loginViaCellphone': self.snapshot,
            'loginViaCookie': self.snapshot,
            'searchSong': [
                SearchSongInfo(
                    id=123,
                    name='Song',
                    artists=[self.artist],
                    album=AlbumInfo(id=3, name='Album', cover_url='https://cover'),
                    privilege=PrivilegeInfo(fee=0, max_br=320000, is_vip_only=False),
                    duration=180000,
                )
            ],
            'searchPlaylist': [
                SearchCloudFolderInfo(
                    folder_name='Playlist',
                    image_url='https://cover',
                    id='42',
                    author='tester',
                )
            ],
            'getTrackDetail': TrackDetailInfo(
                cover_url='https://cover',
                album_name='Album',
                cd='1',
                track_no=2,
                publish_time=1700000000000,
                artists=[self.artist],
                duration=180000,
                name='Song',
                aliases=['Alias'],
                display_tags=['Tag'],
                song_feature={'key': ['value']},
            ),
            'getTrackAudio': TrackAudioInfo(url='https://audio', sample_rate=44100),
            'getTrackLyrics': TrackLyricsInfo(
                lyric='[00:00]line',
                translated_lyric='[00:00]translated',
                yrc_lyric='[0,1]word',
                ytlrc_lyric='[0,1]translated',
            ),
            'getPublicTrackLyrics': TrackLyricsInfo(
                lyric='[00:00]public',
                translated_lyric='[00:00]translated',
                yrc_lyric='[0,1]word',
                ytlrc_lyric='[0,1]translated',
            ),
            'userPrivilegeLevel': 1,
            'getUserPlaylists': [
                CloudFolderInfo(
                    folder_name='Liked',
                    image_url='https://cover',
                    id='42',
                    song_count=1,
                    special_type=5,
                )
            ],
            'loggedIn': True,
            'createPlaylist': '999',
            'removePlaylist': None,
            'editPlaylist': True,
            'getPlaylistTracks': [self.song],
            'getUserVipType': 0,
            'getDailyRecommendSongs': [self.song],
            'getDailyRecommendFolders': [
                CloudFolderInfo(
                    folder_name='Daily',
                    image_url='https://cover',
                    id='43',
                )
            ],
            'getLikedPlaylist': CloudFolderInfo(
                folder_name='Liked',
                image_url='https://cover',
                id='42',
                special_type=5,
            ),
            'getHeartModeSongs': [self.song],
            'getPersonalFMSongs': [self.song],
            'getPrivateRadarSongs': [self.song],
            'getSimilarFMSongs': [self.song],
            'recordPlayed': None,
            'recordPlay': None,
            'getComments': CommentInfo(
                comments=[
                    Comment(
                        id='c1',
                        publisher=UserInfo(
                            id='u1', avatar_url='https://avatar', nickname='tester'
                        ),
                        content='hello',
                        likes=2,
                        date=datetime(2024, 1, 2, 3, 4, 5),
                        be_replied=None,
                    )
                ],
                total=1,
                cursor='1',
            ),
            'addComment': None,
            'getSongQualityPrivilege': QualityPrivilegeInfo(
                max_br=999000,
                max_display_text='lossless',
                levels=[
                    QualityLevelInfo(
                        br=999000, charge_type=False, display_text='lossless'
                    )
                ],
            ),
        }

    def _invoke(self, method: str, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((method, args, kwargs))
        failure = self.failures.get(method)
        if failure is not None:
            raise failure
        return self.responses[method]

    def getCurrentLoginStatus(self) -> dict:
        return self._invoke('getCurrentLoginStatus')

    def writeLoginInfo(self, login_status: dict | None) -> None:
        self._invoke('writeLoginInfo', login_status)

    def currentSessionIsAnonymous(self) -> bool:
        return self._invoke('currentSessionIsAnonymous')

    def loadSession(self, session: str) -> None:
        self._invoke('loadSession', session)

    def dumpSession(self) -> str:
        return self._invoke('dumpSession')

    def setRandomDeviceId(self) -> None:
        self._invoke('setRandomDeviceId')

    def getSessionBindings(self) -> list[dict[str, Any]]:
        return self._invoke('getSessionBindings')

    def refreshSessionIfNeeded(
        self, expiry_window_seconds: int = 300
    ) -> BackendSessionSnapshot | None:
        return self._invoke('refreshSessionIfNeeded', expiry_window_seconds)

    def getAccountInfo(self) -> BackendAccountInfo:
        return self._invoke('getAccountInfo')

    def logout(self) -> BackendSessionSnapshot:
        return self._invoke('logout')

    def createLoginQRCode(self) -> LoginQRCodeInfo:
        return self._invoke('createLoginQRCode')

    def checkLoginQRCode(self, key: str) -> int:
        return self._invoke('checkLoginQRCode', key)

    def sendCellphoneVerificationCode(self, phone: str, ctcode: int = 86) -> bool:
        return self._invoke('sendCellphoneVerificationCode', phone, ctcode)

    def verifyCellphoneVerificationCode(
        self, phone: str, captcha: str, ctcode: int = 86
    ) -> bool:
        return self._invoke('verifyCellphoneVerificationCode', phone, captcha, ctcode)

    def loginViaCellphone(
        self, phone: str, captcha: str, ctcode: int = 86
    ) -> BackendSessionSnapshot:
        return self._invoke('loginViaCellphone', phone, captcha, ctcode)

    def loginViaCookie(self, music_u: str) -> BackendSessionSnapshot:
        return self._invoke('loginViaCookie', music_u)

    def searchSong(
        self, keywords: str, offset: int = 0, limit: int = 30
    ) -> list[SearchSongInfo]:
        return self._invoke('searchSong', keywords, offset, limit)

    def searchPlaylist(
        self, keywords: str, offset: int = 0, limit: int = 30
    ) -> list[SearchCloudFolderInfo]:
        return self._invoke('searchPlaylist', keywords, offset, limit)

    def getTrackDetail(self, track_id: int | str) -> TrackDetailInfo:
        return self._invoke('getTrackDetail', track_id)

    def getTrackAudio(
        self, track_id: int | str, bitrate: int = 999000
    ) -> TrackAudioInfo:
        return self._invoke('getTrackAudio', track_id, bitrate)

    def getTrackLyrics(self, track_id: int | str) -> TrackLyricsInfo:
        return self._invoke('getTrackLyrics', track_id)

    def getPublicTrackLyrics(self, track_id: int | str) -> TrackLyricsInfo:
        return self._invoke('getPublicTrackLyrics', track_id)

    def userPrivilegeLevel(self) -> int:
        return self._invoke('userPrivilegeLevel')

    def getUserPlaylists(self) -> list[CloudFolderInfo]:
        return self._invoke('getUserPlaylists')

    def loggedIn(self) -> bool:
        return self._invoke('loggedIn')

    def createPlaylist(self, name: str) -> str:
        return self._invoke('createPlaylist', name)

    def removePlaylist(self, id: str) -> None:
        self._invoke('removePlaylist', id)

    def editPlaylist(
        self,
        option: Literal['add', 'del'],
        song_ids: list[str],
        folder_id: str,
    ) -> bool:
        return self._invoke('editPlaylist', option, song_ids, folder_id)

    def getPlaylistTracks(self, playlist_id: str) -> list[SongStorable]:
        return self._invoke('getPlaylistTracks', playlist_id)

    def getUserVipType(self) -> int | str:
        return self._invoke('getUserVipType')

    def getDailyRecommendSongs(self) -> list[SongStorable]:
        return self._invoke('getDailyRecommendSongs')

    def getDailyRecommendFolders(self) -> list[CloudFolderInfo]:
        return self._invoke('getDailyRecommendFolders')

    def getLikedPlaylist(self) -> CloudFolderInfo | None:
        return self._invoke('getLikedPlaylist')

    def getHeartModeSongs(
        self,
        seed_song_id: int | str,
        playlist_id: int | str,
        start_music_id: int | str | None = None,
        count: int = 20,
    ) -> list[SongStorable]:
        return self._invoke(
            'getHeartModeSongs',
            seed_song_id,
            playlist_id,
            start_music_id,
            count,
        )

    def getPersonalFMSongs(self) -> list[SongStorable]:
        return self._invoke('getPersonalFMSongs')

    def getPrivateRadarSongs(self) -> list[SongStorable]:
        return self._invoke('getPrivateRadarSongs')

    def getSimilarFMSongs(self) -> list[SongStorable]:
        return self._invoke('getSimilarFMSongs')

    def recordPlayed(self, song: SongStorable, played: float) -> None:
        self._invoke('recordPlayed', song, played)

    def recordPlay(self, song: SongStorable) -> None:
        self._invoke('recordPlay', song)

    def getComments(
        self,
        song_id: str,
        page: int = 1,
        limit: int = 20,
        sort: Literal['recommend', 'time', 'hot'] = 'time',
        cursor: str = '-1',
    ) -> CommentInfo:
        return self._invoke('getComments', song_id, page, limit, sort, cursor)

    def addComment(self, song_id: str, content: str) -> None:
        self._invoke('addComment', song_id, content)

    def getSongQualityPrivilege(self, song_id: str) -> QualityPrivilegeInfo:
        return self._invoke('getSongQualityPrivilege', song_id)
