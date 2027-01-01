from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from core.cache_cleanup import touchCacheFile
from core.deferred_writes import getDeferredWriter

_logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DATA_DIR = os.path.join(_PROJECT_ROOT, 'data')
MUSIC_DATA_DIR = os.path.join(DATA_DIR, 'music')
IMAGE_DATA_DIR = os.path.join(DATA_DIR, 'image')
LYRIC_DATA_DIR = os.path.join(DATA_DIR, 'lyrics')
LEGACY_CACHE_DIR = os.path.join(_PROJECT_ROOT, 'cache')
LEGACY_MUSIC_CACHE_DIR = os.path.join(LEGACY_CACHE_DIR, 'music')
LEGACY_IMAGE_CACHE_DIR = os.path.join(LEGACY_CACHE_DIR, 'image')
COUNT_FILE = os.path.join(DATA_DIR, 'count.json')
_count_lock = threading.RLock()
_count_cache: dict[str, int] | None = None
_count_cache_key: tuple[str, int, int] | None = None
_count_writer = getDeferredWriter('count')

_CACHE_INDEX_PATH = os.path.join(DATA_DIR, 'cache_index.json')
_cache_index: dict[str, dict[str, str]] = {}
_cache_index_loaded: bool = False
_cache_index_key: tuple[str, int, int] | None = None
_cache_index_lock = threading.RLock()
_cache_index_writer = getDeferredWriter('cache-index')
_lyric_write_lock = threading.Lock()


def _loadCacheIndex() -> dict[str, dict[str, str]]:
    global _cache_index, _cache_index_key, _cache_index_loaded
    with _cache_index_lock:
        key = _fileKey(_CACHE_INDEX_PATH)
        if _cache_index_loaded and key == _cache_index_key:
            return _cache_index
        _cache_index_loaded = True
        _cache_index_key = key
        if key is None:
            _cache_index = {}
            return _cache_index
        try:
            with open(_CACHE_INDEX_PATH, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
        except (OSError, ValueError):
            _logger.exception('failed to read cache index')
            loaded = {}
        if isinstance(loaded, dict):
            _cache_index = loaded
        else:
            _cache_index = {}
        return _cache_index


def _saveCacheIndex() -> None:
    global _cache_index_key
    with _cache_index_lock:
        data = _cache_index.copy()
    os.makedirs(DATA_DIR, exist_ok=True)
    temporary = _CACHE_INDEX_PATH + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    with _cache_index_lock:
        os.replace(temporary, _CACHE_INDEX_PATH)
        _cache_index_key = _fileKey(_CACHE_INDEX_PATH)


def _updateCacheIndex(song_id: str, image_hash: str = '', audio_hash: str = '') -> None:
    with _cache_index_lock:
        idx = _loadCacheIndex()
        entry = dict(idx.get(song_id, {}))
        if image_hash:
            entry['image_cache_hash'] = image_hash
        if audio_hash:
            entry['content_cache_hash'] = audio_hash
        if entry:
            idx[song_id] = entry
            _cache_index_writer.submit(_saveCacheIndex)


def getCachedHashes(song_id: str) -> dict[str, str]:
    return _loadCacheIndex().get(song_id, {}).copy()


def commitCacheFile(path: Path, cache_hash: str) -> None:
    destination = path.with_name(cache_hash)
    if not destination.exists():
        try:
            path.replace(destination)
            return
        except PermissionError:
            if not destination.is_file():
                raise
    touchCacheFile(str(destination))


def storeCacheFile(data: bytes, cache_dir: str) -> str:
    os.makedirs(cache_dir, exist_ok=True)
    cache_hash = hashlib.sha256(data).hexdigest()
    cache_path = os.path.join(cache_dir, cache_hash)
    if os.path.isfile(cache_path):
        touchCacheFile(cache_path)
        return cache_hash
    fd, raw_path = tempfile.mkstemp(dir=cache_dir, suffix='.part')
    path = Path(raw_path)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        commitCacheFile(path, cache_hash)
    finally:
        path.unlink(missing_ok=True)
    return cache_hash


@dataclass
class CurveInfo:
    points: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class ArtistInfo:
    id: int
    name: str


@dataclass
class SongDetail:
    image_url: str


@dataclass
class SongInfo:
    name: str
    artists: list[ArtistInfo]
    id: str
    privilege: int
    duration: int = 0


def _artist_to_object(artist: ArtistInfo) -> dict[str, object]:
    return {
        'id': artist.id,
        'name': artist.name,
    }


def _artist_from_object(obj: object) -> ArtistInfo | None:
    if isinstance(obj, ArtistInfo):
        return obj
    if isinstance(obj, str):
        return ArtistInfo(id=0, name=obj)
    if not isinstance(obj, dict):
        return None

    try:
        artist_id = int(obj.get('id', 0))
    except (TypeError, ValueError):
        artist_id = 0
    return ArtistInfo(id=artist_id, name=str(obj.get('name', '')))


def _artistsFromObject(obj: object) -> list[ArtistInfo]:
    if not isinstance(obj, list):
        return []
    return [
        artist
        for artist in (_artist_from_object(item) for item in obj)
        if artist is not None
    ]


def _intFromObject(obj: object, default: int = 0) -> int:
    try:
        return int(obj)  # type: ignore
    except (TypeError, ValueError):
        return default


def _song_id_from_object(obj: object) -> str:
    return str(obj or '')


def _load_count() -> dict[str, int]:
    global _count_cache, _count_cache_key
    with _count_lock:
        key = _fileKey(COUNT_FILE)
        if _count_cache is not None and key == _count_cache_key:
            return _count_cache
        if key is None:
            _count_cache = {}
            _count_cache_key = None
            return _count_cache
        with open(COUNT_FILE, 'r', encoding='utf-8') as fp:
            content = fp.read().strip()
        obj: object = {}
        if content:
            try:
                obj = json.loads(content)
            except json.JSONDecodeError:
                try:
                    obj, _ = json.JSONDecoder().raw_decode(content)
                except json.JSONDecodeError:
                    obj = {}
        if isinstance(obj, dict):
            _count_cache = {
                str(song_id): _intFromObject(count) for song_id, count in obj.items()
            }
        else:
            _count_cache = {}
        _count_cache_key = key
        return _count_cache


def _save_count() -> None:
    global _count_cache_key
    with _count_lock:
        data = _load_count().copy()
    data.pop('', None)
    os.makedirs(DATA_DIR, exist_ok=True)
    temporary = COUNT_FILE + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as fp:
        json.dump(data, fp, indent=4)
    with _count_lock:
        os.replace(temporary, COUNT_FILE)
        _count_cache_key = _fileKey(COUNT_FILE)


def _fileKey(path: str) -> tuple[str, int, int] | None:
    try:
        stat_result = os.stat(path)
    except OSError:
        return None
    return path, stat_result.st_mtime_ns, stat_result.st_size


class SongStorable:
    name: str
    artists: list[ArtistInfo]
    id: str
    loudness_gain: float
    target_lufs: int
    loaded_loudness_gain: bool = False
    image_cache_hash: str = ''
    content_cache_hash: str = ''
    lyric_cache_hash: str = ''
    loggedin_when_download: bool = False
    viptype_when_download: int = 0
    duration: int = 0
    count: int = 0

    def __init__(
        self,
        info: SongInfo,
        image: bytes | None = None,
        music_bin: bytes | None = None,
        lyric: str = '',
        translated_lyric: str = '',
        yrc_lyric: str = '',
        gain: float = 1.0,
        target_lufs: int = -16,
        loaded_loudness_gain: bool = False,
        image_cache_hash: str = '',
        content_cache_hash: str = '',
        lyric_cache_hash: str = '',
        loggedin_when_download: bool = False,
        viptype_when_download: int = 0,
    ) -> None:
        self.name = info.name
        self.artists = info.artists
        self.id = _song_id_from_object(info.id)
        self.duration = max(0, _intFromObject(info.duration))

        if isinstance(image, bytes):
            self.cacheImage(image)
        else:
            self.image_cache_hash = image_cache_hash

        if isinstance(music_bin, bytes):
            self.cacheAudio(music_bin)
        else:
            self.content_cache_hash = content_cache_hash

        self.lyric_cache_hash = lyric_cache_hash
        if lyric or translated_lyric or yrc_lyric:
            self.writeLyrics(lyric, translated_lyric, yrc_lyric)
        self.loudness_gain = gain
        self.target_lufs = target_lufs
        self.loaded_loudness_gain = loaded_loudness_gain
        self.loggedin_when_download = loggedin_when_download
        self.viptype_when_download = viptype_when_download
        self.count = _load_count().get(self.id, 0)

    def _ensureCount(self) -> None:
        with _count_lock:
            obj = _load_count()
            if self.id not in obj:
                obj[self.id] = 0
            _count_writer.submit(_save_count)

    def incrementCount(self, count: int) -> None:
        with _count_lock:
            obj = _load_count()
            key = _song_id_from_object(self.id)
            obj[key] = obj.get(key, 0) + count
            self.count = obj[key]
            _count_writer.submit(_save_count)

        from services.events import Events, event_bus

        event_bus.emitInMainThread(Events.STORABLE_COUNT_CHANGED, self)

    def ensureDetails(self, detail: TrackDetailInfo | None = None) -> None:
        if (self.artists and self.duration > 0) or not self.id:
            return
        if detail is None:
            from core.backend import getBackend

            try:
                detail = getBackend().getTrackDetail(self.id)
            except Exception:
                _logger.warning('failed to fetch track details for %s', self.id)
                return
        if not self.artists:
            self.artists = detail.artists
        if self.duration <= 0:
            self.duration = max(0, _intFromObject(detail.duration))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SongStorable):
            return NotImplemented
        return self.id == other.id

    def __hash__(self) -> int:
        return hash(self.id)

    def applyCacheHashes(self, image_hash: str = '', audio_hash: str = '') -> None:
        if image_hash:
            self.image_cache_hash = image_hash
        if audio_hash:
            self.content_cache_hash = audio_hash
        if self.id:
            _updateCacheIndex(self.id, image_hash, audio_hash)

    @staticmethod
    def _ensureCacheDirs() -> None:
        os.makedirs(MUSIC_DATA_DIR, exist_ok=True)
        os.makedirs(IMAGE_DATA_DIR, exist_ok=True)
        os.makedirs(LYRIC_DATA_DIR, exist_ok=True)

    @staticmethod
    def _getCachePath(cache_dir: str, cache_hash: str) -> str:
        return os.path.join(cache_dir, cache_hash)

    @staticmethod
    def _getLegacyCachePath(cache_dir: str, cache_hash: str) -> str:
        legacy_dir = (
            LEGACY_IMAGE_CACHE_DIR
            if cache_dir == IMAGE_DATA_DIR
            else LEGACY_MUSIC_CACHE_DIR
        )
        return os.path.join(legacy_dir, cache_hash)

    def _readCache(self, cache_hash: str, cache_dir: str) -> bytes | None:
        if not cache_hash:
            return None
        cache_path = self._getCachePath(cache_dir, cache_hash)
        if os.path.exists(cache_path):
            with open(cache_path, 'rb') as f:
                data = f.read()
            touchCacheFile(cache_path)
            return data
        legacy_path = self._getLegacyCachePath(cache_dir, cache_hash)
        if os.path.exists(legacy_path):
            shutil.move(legacy_path, cache_path)
            with open(cache_path, 'rb') as f:
                data = f.read()
            touchCacheFile(cache_path)
            return data
        return None

    def imageCached(self) -> bool:
        self._ensureCacheFields()
        return bool(self.image_cache_hash) and os.path.exists(
            self._getCachePath(IMAGE_DATA_DIR, self.image_cache_hash)
        )

    def audioCached(self, logged_in: bool, vip_type: int) -> bool:
        self._ensureCacheFields()
        if (
            logged_in != self.loggedin_when_download
            or vip_type != self.viptype_when_download
        ):
            self.loggedin_when_download = logged_in
            self.viptype_when_download = vip_type
            return False
        return bool(self.content_cache_hash) and os.path.exists(
            self._getCachePath(MUSIC_DATA_DIR, self.content_cache_hash)
        )

    def cacheImage(self, data: bytes) -> str:
        image_hash = storeCacheFile(data, IMAGE_DATA_DIR)
        self.applyCacheHashes(image_hash=image_hash)
        return image_hash

    def cacheAudio(self, data: bytes) -> str:
        audio_hash = storeCacheFile(data, MUSIC_DATA_DIR)
        self.applyCacheHashes(audio_hash=audio_hash)
        return audio_hash

    def _ensureCacheFields(self) -> None:
        self.id = _song_id_from_object(self.id)
        if not hasattr(self, 'image_cache_hash'):
            self.image_cache_hash = ''
        if not hasattr(self, 'content_cache_hash'):
            self.content_cache_hash = ''
        if not hasattr(self, 'duration'):
            self.duration = 0
        if 'loaded_loudness_gain' not in self.__dict__:
            self.loaded_loudness_gain = bool(
                self.__dict__.pop('loudness_analyzed', False)
            )
        else:
            self.__dict__.pop('loudness_analyzed', None)
        if not hasattr(self, 'lyric_cache_hash'):
            self.lyric_cache_hash = ''
            lyric = self.__dict__.get('lyric', '')
            translated_lyric = self.__dict__.get('translated_lyric', '')
            yrc_lyric = self.__dict__.get('yrc_lyric', '')
            if lyric or translated_lyric or yrc_lyric:
                self.writeLyrics(lyric, translated_lyric, yrc_lyric)
        self.__dict__.pop('lyric', None)
        self.__dict__.pop('translated_lyric', None)
        self.__dict__.pop('yrc_lyric', None)

    def __setstate__(self, state: dict) -> None:
        self.__dict__.update(state)
        self._ensureCacheFields()

    def getImageBytes(self) -> bytes:
        self._ensureCacheFields()
        result = self._readCache(self.image_cache_hash, IMAGE_DATA_DIR)
        if result is not None:
            return result
        raise FileNotFoundError(
            f'Image cache not found for {self.name}: hash={self.image_cache_hash}'
        )

    def getMusicBytes(self) -> bytes:
        with open(self.getMusicPath(), 'rb') as file:
            return file.read()

    def getMusicPath(self) -> str:
        self._ensureCacheFields()
        path = self._getCachePath(MUSIC_DATA_DIR, self.content_cache_hash)
        if self.content_cache_hash and not os.path.isfile(path):
            legacy_path = self._getLegacyCachePath(
                MUSIC_DATA_DIR, self.content_cache_hash
            )
            if os.path.isfile(legacy_path):
                self._ensureCacheDirs()
                shutil.move(legacy_path, path)
        if not self.content_cache_hash or not os.path.isfile(path):
            raise FileNotFoundError(
                f'Music cache not found for {self.name}: hash={self.content_cache_hash}'
            )
        touchCacheFile(path)
        return path

    def getLyricPath(self) -> str:
        self._ensureCacheFields()
        cache_name = self.lyric_cache_hash or f'{self.id}.json'
        return os.path.join(LYRIC_DATA_DIR, cache_name)

    def getStoredLyrics(self) -> dict[str, str]:
        self._ensureCacheFields()
        path = self.getLyricPath()
        empty = {
            'lyric': '',
            'translated_lyric': '',
            'yrc_lyric': '',
            'ytlrc_lyric': '',
        }
        if not os.path.exists(path):
            return empty
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        lyrics = {
            'lyric': data.get('lyric', ''),
            'translated_lyric': data.get('translated_lyric', ''),
            'yrc_lyric': data.get('yrc_lyric', ''),
            'ytlrc_lyric': data.get('ytlrc_lyric', ''),
        }
        if lyrics['yrc_lyric']:
            from core.lyrics_recognition import matchesRecognitionLyrics
            from core.whisper_lyrics import matchesWhisperLyrics

            if matchesWhisperLyrics(self, lyrics) or matchesRecognitionLyrics(
                self, lyrics
            ):
                return empty
        return lyrics

    def getLyrics(self) -> dict[str, str]:
        from core.config import cfg

        if cfg.whisper_enabled:
            from core.whisper_lyrics import readWhisperLyrics

            return readWhisperLyrics(self)
        if cfg.local_lyrics_enabled:
            from core.lyrics_recognition import readRecognitionLyrics

            return readRecognitionLyrics(self)
        return self.getStoredLyrics()

    @property
    def lyric(self) -> str:
        return self.getLyrics()['lyric']

    @property
    def translated_lyric(self) -> str:
        return self.getLyrics()['translated_lyric']

    @property
    def yrc_lyric(self) -> str:
        return self.getLyrics()['yrc_lyric']

    def writeLyrics(
        self,
        lyric: str = '',
        translated_lyric: str = '',
        yrc_lyric: str = '',
        ytlrc_lyric: str = '',
    ) -> None:
        with _lyric_write_lock:
            os.makedirs(LYRIC_DATA_DIR, exist_ok=True)
            self.lyric_cache_hash = f'{self.id}.json'
            path = self.getLyricPath()
            temporary = path + '.tmp'
            with open(temporary, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'lyric': lyric,
                        'translated_lyric': translated_lyric,
                        'yrc_lyric': yrc_lyric,
                        'ytlrc_lyric': ytlrc_lyric,
                        'has_yrc_lyric': bool(yrc_lyric),
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(temporary, path)

    def lyricsMissing(self) -> bool:
        self._ensureCacheFields()
        return not self.lyric_cache_hash or not os.path.exists(self.getLyricPath())

    def yrcLyricsMissing(self) -> bool:
        self._ensureCacheFields()
        if self.lyricsMissing():
            return True
        try:
            with open(self.getLyricPath(), 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return True
        return not data.get('has_yrc_lyric')

    def translatedLyricsMissing(self) -> bool:
        self._ensureCacheFields()
        if self.lyricsMissing():
            return True
        try:
            with open(self.getLyricPath(), 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return True
        return not data.get('translated_lyric')

    def ytlrcMissing(self) -> bool:
        self._ensureCacheFields()
        if self.lyricsMissing():
            return True
        try:
            with open(self.getLyricPath(), 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return True
        return not data.get('ytlrc_lyric')
        self._ensureCacheFields()
        if self.lyricsMissing():
            return True
        try:
            with open(self.getLyricPath(), 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return True
        return not data.get('has_yrc_lyric')

    def ensureCachedAssets(self, logged_in: bool, vip_type: int) -> bool:
        self._ensureCacheFields()
        return not (self.imageCached() and self.audioCached(logged_in, vip_type))

    def toObject(self) -> dict[str, object]:
        return {
            'name': self.name,
            'artists': [_artist_to_object(artist) for artist in self.artists],
            'id': self.id,
            'image_cache_hash': self.image_cache_hash,
            'content_cache_hash': self.content_cache_hash,
            'lyric_cache_hash': self.lyric_cache_hash,
            'gain': self.loudness_gain,
            'target_lufs': self.target_lufs,
            'loaded_loudness_gain': self.loaded_loudness_gain,
            'loggedin_when_download': self.loggedin_when_download,
            'viptype_when_download': self.viptype_when_download,
            'duration': self.duration,
        }

    @staticmethod
    def fromObject(obj: dict[str, object]) -> 'SongStorable':
        image_bytes = None
        music_bytes = None
        image_cache_hash: str = obj.get('image_cache_hash', '')  # type: ignore[assignment]
        content_cache_hash: str = obj.get('content_cache_hash', '')  # type: ignore[assignment]
        lyric_cache_hash: str = obj.get('lyric_cache_hash', '')  # type: ignore[assignment]

        old_image_b64 = obj.get('image_base64')
        old_content_b64 = obj.get('content_base64')

        if old_image_b64:
            assert isinstance(old_image_b64, str)
            image_bytes = base64.b64decode(old_image_b64)
            image_cache_hash = ''
        if old_content_b64:
            assert isinstance(old_content_b64, str)
            music_bytes = base64.b64decode(old_content_b64)
            content_cache_hash = ''
        loaded_loudness_gain = obj.get(
            'loaded_loudness_gain',
            obj.get('loudness_analyzed', False),
        )

        return SongStorable(
            info=SongInfo(
                name=str(obj.get('name', '')),
                artists=_artistsFromObject(obj.get('artists', [])),
                id=str(obj.get('id', '')),
                privilege=-1,
                duration=_intFromObject(obj.get('duration', 0)),
            ),
            image=image_bytes,
            music_bin=music_bytes,
            image_cache_hash=image_cache_hash,
            content_cache_hash=content_cache_hash,
            lyric=str(obj.get('lyric', '')),
            translated_lyric=str(obj.get('translated_lyric', '')),
            yrc_lyric=str(obj.get('yrc_lyric', '')),
            lyric_cache_hash=lyric_cache_hash,
            gain=float(obj.get('gain', 1.0)),  # type: ignore[arg-type]
            target_lufs=int(obj.get('target_lufs', -16)),  # type: ignore[arg-type]
            loaded_loudness_gain=bool(loaded_loudness_gain),
            loggedin_when_download=bool(obj.get('loggedin_when_download', False)),
            viptype_when_download=int(obj.get('viptype_when_download', 0)),  # type: ignore[arg-type]
        )


@dataclass
class LocalFolderInfo:
    folder_name: str
    songs: list[SongStorable]


@dataclass
class CloudFolderInfo:
    folder_name: str
    image_url: str
    id: str
    song_count: int | None = None
    special_type: int | None = None
    subscribed: bool = False


@dataclass
class SearchCloudFolderInfo:
    folder_name: str
    image_url: str
    id: str
    author: str


@dataclass
class AlbumInfo:
    id: int
    name: str
    cover_url: str


@dataclass
class PrivilegeInfo:
    fee: int
    max_br: int
    is_vip_only: bool


@dataclass
class SearchSongInfo:
    id: int | str
    name: str
    artists: list[ArtistInfo]
    album: AlbumInfo
    privilege: PrivilegeInfo
    duration: int


@dataclass
class TrackDetailInfo:
    cover_url: str
    album_name: str
    cd: str
    track_no: int
    publish_time: int
    artists: list[ArtistInfo]
    duration: int = 0
    name: str = ''
    aliases: list[str] = field(default_factory=list)
    display_tags: list[str] = field(default_factory=list)
    entertainment_tags: list[str] = field(default_factory=list)
    award_tags: list[str] = field(default_factory=list)
    mark_tags: list[str] = field(default_factory=list)
    song_feature: Any | None = None


@dataclass
class TrackAudioInfo:
    url: str
    sample_rate: int = 0


@dataclass
class TrackLyricsInfo:
    lyric: str
    translated_lyric: str
    yrc_lyric: str
    ytlrc_lyric: str


@dataclass
class BackendSessionSnapshot:
    session: str
    login_status: dict | None


@dataclass
class BackendAccountInfo:
    user_id: int | str | None
    nickname: str
    avatar_url: str
    logged_in: bool
    vip_type: int | str


@dataclass
class LoginQRCodeInfo:
    key: str
    url: str


@dataclass
class UserInfo:
    id: str
    avatar_url: str
    nickname: str


@dataclass
class BeReplyComment:
    id: str
    publisher: UserInfo
    content: str


@dataclass
class Comment:
    id: str
    publisher: UserInfo
    content: str
    likes: int
    date: datetime

    be_replied: list[BeReplyComment] | None


@dataclass
class CommentInfo:
    comments: list[Comment]
    total: int
    cursor: str


@dataclass
class QualityLevelInfo:
    br: int
    charge_type: bool
    display_text: str


@dataclass
class QualityPrivilegeInfo:
    max_br: int
    max_display_text: str
    levels: list[QualityLevelInfo]


class MusicServiceBackend(ABC):
    @abstractmethod
    def getCurrentLoginStatus(self) -> dict: ...

    @abstractmethod
    def writeLoginInfo(self, login_status: dict | None) -> None: ...

    @abstractmethod
    def currentSessionIsAnonymous(self) -> bool: ...

    @abstractmethod
    def loadSession(self, session: str) -> None: ...

    @abstractmethod
    def dumpSession(self) -> str: ...

    @abstractmethod
    def setRandomDeviceId(self) -> None: ...

    @abstractmethod
    def getSessionBindings(self) -> list[dict[str, Any]]: ...

    @abstractmethod
    def refreshSessionIfNeeded(
        self, expiry_window_seconds: int = 300
    ) -> BackendSessionSnapshot | None: ...

    @abstractmethod
    def getAccountInfo(self) -> BackendAccountInfo: ...

    @abstractmethod
    def logout(self) -> BackendSessionSnapshot: ...

    @abstractmethod
    def createLoginQRCode(self) -> LoginQRCodeInfo: ...

    @abstractmethod
    def checkLoginQRCode(self, key: str) -> int: ...

    @abstractmethod
    def sendCellphoneVerificationCode(self, phone: str, ctcode: int = 86) -> bool: ...

    @abstractmethod
    def verifyCellphoneVerificationCode(
        self, phone: str, captcha: str, ctcode: int = 86
    ) -> bool: ...

    @abstractmethod
    def loginViaCellphone(
        self, phone: str, captcha: str, ctcode: int = 86
    ) -> BackendSessionSnapshot: ...

    @abstractmethod
    def loginViaCookie(self, music_u: str) -> BackendSessionSnapshot: ...

    @abstractmethod
    def searchSong(
        self, keywords: str, offset: int = 0, limit: int = 30
    ) -> list[SearchSongInfo]: ...

    @abstractmethod
    def searchPlaylist(
        self, keywords: str, offset: int = 0, limit: int = 30
    ) -> list[SearchCloudFolderInfo]: ...

    @abstractmethod
    def getTrackDetail(self, track_id: int | str) -> TrackDetailInfo: ...

    @abstractmethod
    def getTrackAudio(
        self, track_id: int | str, bitrate: int = 999000
    ) -> TrackAudioInfo: ...

    @abstractmethod
    def getTrackLyrics(self, track_id: int | str) -> TrackLyricsInfo: ...

    @abstractmethod
    def userPrivilegeLevel(self) -> int: ...

    @abstractmethod
    def getUserPlaylists(self) -> list[CloudFolderInfo]: ...

    @abstractmethod
    def loggedIn(self) -> bool: ...

    @abstractmethod
    def createPlaylist(self, name: str) -> str: ...

    @abstractmethod
    def removePlaylist(self, id: str) -> None: ...

    @abstractmethod
    def editPlaylist(
        self, option: Literal['add', 'del'], song_ids: list[str], folder_id: str
    ) -> bool: ...

    @abstractmethod
    def getPlaylistTracks(self, playlist_id: str) -> list[SongStorable]: ...

    @abstractmethod
    def getUserVipType(self) -> int | str: ...

    @abstractmethod
    def getDailyRecommendSongs(self) -> list[SongStorable]: ...

    @abstractmethod
    def getDailyRecommendFolders(self) -> list[CloudFolderInfo]: ...

    @abstractmethod
    def getLikedPlaylist(self) -> CloudFolderInfo | None: ...

    @abstractmethod
    def getHeartModeSongs(
        self,
        seed_song_id: int | str,
        playlist_id: int | str,
        start_music_id: int | str | None = None,
        count: int = 20,
    ) -> list[SongStorable]: ...

    @abstractmethod
    def getPersonalFMSongs(self) -> list[SongStorable]: ...

    @abstractmethod
    def getPrivateRadarSongs(self) -> list[SongStorable]: ...

    @abstractmethod
    def getSimilarFMSongs(self) -> list[SongStorable]: ...

    @abstractmethod
    def recordPlayed(self, song: SongStorable, played: float) -> None: ...

    @abstractmethod
    def recordPlay(self, song: SongStorable) -> None: ...

    @abstractmethod
    def getComments(
        self,
        song_id: str,
        page: int = 1,
        limit: int = 20,
        sort: Literal['recommend', 'time', 'hot'] = 'time',
        cursor: str = '-1',
    ) -> CommentInfo: ...

    @abstractmethod
    def addComment(self, song_id: str, content: str) -> None: ...

    @abstractmethod
    def getSongQualityPrivilege(self, song_id: str) -> QualityPrivilegeInfo: ...


@dataclass
class AnimatingObject:
    total: float
    elapsed: float
    duration: float
    last_progress: float
