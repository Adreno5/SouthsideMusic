from __future__ import annotations

import html
import json
import re
import unicodedata
from dataclasses import dataclass
from threading import Event
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import requests

from core.backend import getBackend
from core.models import SearchSongInfo, SongInfo, SongStorable, getCachedHashes

PLAYLIST_HOSTS = {
    'bilibili': ('bilibili.com', 'b23.tv', 'bili2233.cn'),
    'spotify': ('spotify.com', 'spotify.link', 'spotify.app.link', 'spoti.fi'),
    'kugou': ('kugou.com',),
    'kuwo': ('kuwo.cn',),
    'apple': ('music.apple.com', 'apple.co'),
    'qq': ('y.qq.com', 'qqmusic.qq.com', 'url.cn'),
    'netease': ('music.163.com', '163cn.tv'),
    'deezer': ('deezer.com', 'deezer.page.link'),
    'youtube': ('youtube.com', 'youtu.be'),
}


@dataclass
class ImportTrack:
    title: str
    artist: str = ''
    song: SongStorable | None = None

    def keywords(self) -> str:
        if self.artist:
            return f'{self.title} {self.artist}'
        quoted = re.findall(r'《([^》]+)》', self.title)
        if quoted:
            return quoted[-1].strip()
        cleaned = re.sub(
            r'【[^】]*】|\[[^\]]*\]|\([^)]*(?:official|lyrics?|MV|4K|cover)[^)]*\)',
            ' ',
            self.title,
            flags=re.I,
        )
        return ' '.join(cleaned.split()) or self.title


@dataclass
class ImportPlaylist:
    name: str
    tracks: list[ImportTrack]
    partial: bool = False
    total: int = 0


def playlistLink(text: str) -> str:
    match = re.search(
        r'https?://[^\s<>"“”【】。，、！）]+|spotify:playlist:[a-z0-9]+',
        html.unescape(text),
        re.I,
    )
    link = match[0].rstrip('.,;!)]}」』》') if match else text.strip()
    if link.lower().startswith('spotify:playlist:'):
        return 'https://open.spotify.com/playlist/' + link.split(':')[-1]
    if '://' not in link and '/' in link and len(link.splitlines()) == 1:
        return 'https://' + link.lstrip('/')
    return link


def detectProvider(link: str) -> str:
    if len(link.strip().splitlines()) > 1 and '://' not in link:
        return 'text'
    try:
        host = urlsplit(link).hostname or ''
    except ValueError:
        return ''
    for provider, domains in PLAYLIST_HOSTS.items():
        if any(host == d or host.endswith('.' + d) for d in domains):
            return provider
    return ''


def playlistId(link: str, provider: str) -> str:
    parts = urlsplit(link)
    if parts.fragment.startswith('/'):
        parts = urlsplit(parts.fragment)
    path = unquote(parts.path).strip('/')
    params = {k.lower(): v[0] for k, v in parse_qs(parts.query).items()}
    keys = {
        'bilibili': ('fid', 'media_id', 'mediaid'),
        'spotify': (),
        'kugou': ('specialid', 'special_id', 'global_collection_id', 'gcid', 'id'),
        'kuwo': ('pid', 'playlistid', 'id'),
        'apple': (),
        'qq': ('disstid', 'dissid', 'id'),
        'netease': ('id',) if 'playlist' in path.lower() else (),
        'deezer': (),
        'youtube': ('list',),
    }
    value = next((params[k] for k in keys[provider] if k in params), '')
    if not value and provider == 'bilibili':
        media = re.search(r'(?:^|/)(?:medialist/play|list)/ml(\d+)(?:/|$)', path)
        if media:
            value = media[1]
    if not value:
        match = re.search(
            r'(?:^|/)(?:playlist|playlists|playlist_detail|songlist|special/single|'
            r'plist/list|favlist|favorite|taoge|list)/([^/]+)$',
            path,
            re.I,
        )
        if match:
            value = match[1].removesuffix('.html')
        elif provider == 'apple':
            value = path.split('/')[-1]
        elif not parts.netloc:
            value = path
    if detectProvider(link) != provider and not value:
        value = next(
            (
                params[k]
                for k in ('id', 'pid', 'fid', 'specialid', 'disstid')
                if k in params
            ),
            path.split('/')[-1],
        )
    pattern = {
        'spotify': r'[a-zA-Z0-9]{22}',
        'apple': r'pl\.[\w-]+',
        'kugou': r'(?:gcid_[a-zA-Z0-9]+|[0-9]+)',
        'youtube': r'[a-zA-Z0-9_-]{10,100}',
    }.get(provider, r'[0-9]{1,20}')
    return value if re.fullmatch(pattern, value) else ''


def _read(url: str, stop: Event, *, mobile: bool = False) -> requests.Response:
    headers = {
        'User-Agent': (
            'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) '
            'AppleWebKit/605.1.15 Version/16.0 Mobile/15E148 Safari/604.1'
            if mobile
            else 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
        ),
    }
    provider = detectProvider(url)
    if provider == 'qq':
        headers['Referer'] = 'https://y.qq.com/'
    if provider == 'bilibili':
        headers['Referer'] = 'https://www.bilibili.com/'
    parts = urlsplit(url)
    if (
        not provider
        or parts.scheme not in ('http', 'https')
        or parts.netloc != parts.hostname
        or '\\' in url
        or stop.is_set()
    ):
        raise ValueError
    response = requests.get(
        parts._replace(scheme='https').geturl(),
        headers=headers,
        timeout=(4, 12),
        allow_redirects=False,
    )
    response.raise_for_status()
    response.encoding = 'utf-8'
    return response


def _embeddedJson(page: str, marker: str) -> Any:
    match = re.search(marker, page)
    if not match:
        raise ValueError
    return json.JSONDecoder().raw_decode(page[match.end() :].lstrip())[0]


def _normalize(text: str) -> str:
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', text).casefold())


def searchMatches(track: ImportTrack, query: str) -> tuple[list[SearchSongInfo], bool]:
    results = getBackend().searchSong(query, limit=8)
    title = _normalize(track.title if track.artist else query)
    source = _normalize(track.title)
    artist = _normalize(track.artist)

    def score(song: SearchSongInfo) -> int:
        name = _normalize(song.name)
        artists = [_normalize(a.name) for a in song.artists if a.name]
        if title == name and (not artist or any(a and a in artist for a in artists)):
            return 2
        if not artist and name:
            if any(title in (a + name, name + a) for a in artists if a):
                return 2
            if name in source and any(
                len(a) >= 2 and a in source.replace(name, '', 1) for a in artists
            ):
                return 2
            if re.search(r'\bfeat\.?', song.name, re.I):
                base = _normalize(re.split(r'\bfeat\.?', song.name, flags=re.I)[0])
                if base and base in source and all(a in source for a in artists if a):
                    return 2
        return int(name == title)

    results.sort(key=score, reverse=True)
    return results, bool(results and score(results[0]) == 2)


def matchedSong(result: SearchSongInfo) -> SongStorable:
    cached = getCachedHashes(str(result.id))
    return SongStorable(
        SongInfo(result.name, result.artists, str(result.id), -1, result.duration),
        image_cache_hash=cached.get('image_cache_hash', ''),
        content_cache_hash=cached.get('content_cache_hash', ''),
    )


def fetchPlaylist(link: str, provider: str, stop: Event) -> ImportPlaylist:
    if provider == 'text':
        if '://' in link:
            raise ValueError
        lines = [line.strip() for line in link.splitlines() if line.strip()]
        return ImportPlaylist('', [ImportTrack(line) for line in lines])
    for _ in range(6):
        key = playlistId(link, provider)
        if key:
            break
        if detectProvider(link) != provider or urlsplit(link).hostname not in (
            'b23.tv',
            'bili2233.cn',
            'spotify.link',
            'spotify.app.link',
            'spoti.fi',
            '163cn.tv',
            'apple.co',
            'url.cn',
            'c6.y.qq.com',
            'i.y.qq.com',
            't1.kugou.com',
            't2.kugou.com',
            't3.kugou.com',
            'kugou.com',
            'h5.kuwo.cn',
            'kuwo.cn',
            'deezer.page.link',
            'link.deezer.com',
        ):
            raise ValueError
        response = _read(link, stop)
        if not response.is_redirect:
            raise ValueError
        link = urljoin(link, response.headers['Location'])
        if detectProvider(link) != provider:
            raise ValueError
    else:
        raise ValueError

    tracks: list[ImportTrack] = []
    total = 0
    name = ''
    partial = False
    if provider == 'netease':
        originals = getBackend().getPlaylistTracks(key)
        tracks = [
            ImportTrack(song.name, ', '.join(a.name for a in song.artists), song)
            for song in originals
        ]
    elif provider == 'spotify':
        page = _read(f'https://open.spotify.com/embed/playlist/{key}', stop).text
        data = _embeddedJson(page, r'<script[^>]*id="__NEXT_DATA__"[^>]*>')
        entity = data['props']['pageProps']['state']['data']['entity']
        name = entity.get('title') or entity.get('name')
        tracks = [
            ImportTrack(item['title'], item.get('subtitle') or '')
            for item in entity['trackList']
            if item.get('title')
        ]
        partial = len(tracks) >= 50
    elif provider == 'apple':
        country = urlsplit(link).path.split('/')[1:2]
        region = (
            country[0] if country and re.fullmatch('[a-z]{2}', country[0]) else 'us'
        )
        url = f'https://music.apple.com/{region}/playlist/{key}'
        for _ in range(5):
            response = _read(url, stop)
            if not response.is_redirect:
                break
            url = urljoin(url, response.headers['Location'])
            if urlsplit(url).hostname != 'music.apple.com':
                raise ValueError
            if re.fullmatch('/[a-z]{2}/?', urlsplit(url).path):
                url = url.rstrip('/') + '/playlist/' + key
        page = response.text
        if 'id="serialized-server-data"' in page:
            data = _embeddedJson(page, r'<script[^>]*id="serialized-server-data"[^>]*>')
            sections = data['data'][0]['data']['sections']
            header = sections[0]['items'][0]
            name = header.get('title')
            total = int(header.get('trackCount') or 0)
            tracks = [
                ImportTrack(item['title'], item.get('artistName') or '')
                for section in sections
                if section.get('itemKind') == 'trackLockup'
                for item in section['items']
                if item.get('title')
            ]
        if not tracks:
            data = _embeddedJson(page, r'<script[^>]*type="application/ld\+json"[^>]*>')
            name = data['name']
            total = int(data.get('numTracks') or 0)
            for item in data['track']:
                artists = item.get('byArtist', [])
                if isinstance(artists, dict):
                    artists = [artists]
                tracks.append(
                    ImportTrack(item['name'], ', '.join(a['name'] for a in artists))
                )
    elif provider == 'qq':
        data = _read(
            'https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg'
            f'?type=1&json=1&onlysong=0&disstid={key}&format=json'
            '&inCharset=utf8&outCharset=utf-8',
            stop,
        ).json()['cdlist'][0]
        name = html.unescape(data['dissname'])
        total = int(data.get('songnum') or 0)
        tracks = [
            ImportTrack(
                html.unescape(song['songname']),
                ', '.join(html.unescape(a['name']) for a in song['singer']),
            )
            for song in data['songlist']
        ]
    elif provider == 'youtube':
        page = _read(f'https://www.youtube.com/playlist?list={key}', stop).text
        data = _embeddedJson(page, r'var ytInitialData\s*=')
        name = data['metadata']['playlistMetadataRenderer']['title']
        tab = data['contents']['twoColumnBrowseResultsRenderer']['tabs'][0][
            'tabRenderer'
        ]
        sections = tab['content']['sectionListRenderer']['contents']
        for section in sections:
            for item in section.get('itemSectionRenderer', {}).get('contents', []):
                entries = item.get('playlistVideoListRenderer', {}).get(
                    'contents', [item]
                )
                for entry in entries:
                    if 'playlistVideoRenderer' in entry:
                        video = entry['playlistVideoRenderer']
                        tracks.append(ImportTrack(video['title']['runs'][0]['text']))
                    elif 'lockupViewModel' in entry:
                        meta = entry['lockupViewModel']['metadata'][
                            'lockupMetadataViewModel'
                        ]
                        tracks.append(ImportTrack(meta['title']['content']))
                    elif 'continuationItemRenderer' in entry:
                        partial = True
        partial = partial or any('continuationItemRenderer' in s for s in sections)
    else:
        preview: list[dict] = []
        if provider == 'kugou' and key.startswith('gcid_'):
            page = _read(f'https://m.kugou.com/songlist/{key}/', stop, mobile=True).text
            info = _embeddedJson(page, r'window\.\$output\s*=')['info']
            name = info['listinfo']['name']
            total = int(info['listinfo'].get('count') or 0)
            key = str(info['listinfo'].get('specialid') or 0)
            preview = info.get('songs', [])
        for page_number in range(1, 501):
            if stop.is_set():
                raise ValueError
            before = len(tracks)
            if provider == 'bilibili':
                data = _read(
                    'https://api.bilibili.com/x/v3/fav/resource/list'
                    f'?media_id={key}&pn={page_number}&ps=20&platform=web',
                    stop,
                ).json()['data']
                name = data['info']['title']
                total = int(data['info'].get('media_count') or 0)
                tracks.extend(
                    ImportTrack(video['title'])
                    for video in data['medias'] or []
                    if video.get('title') and video['title'] != '已失效视频'
                )
                if not data.get('has_more'):
                    break
                continue
            if provider == 'kuwo':
                data = _read(
                    'https://nplserver.kuwo.cn/pl.svc?op=getlistinfo'
                    f'&pid={key}&pn={page_number - 1}&rn=100&encode=utf8'
                    '&keyset=pl2012&identity=kuwo&pcmp4=1&client=kt&ft=music'
                    '&vipver=MUSIC_8.0.3.0_BCS2&newver=1',
                    stop,
                ).json()
                name = data['title']
                total = int(data['total'])
                tracks.extend(
                    ImportTrack(song['name'], song.get('artist') or '')
                    for song in data['musiclist']
                )
            elif provider == 'kugou':
                songs = []
                if key.isdigit() and key != '0':
                    data = _read(
                        'https://mobiles.kugou.com/api/v3/special/song'
                        f'?specialid={key}&page={page_number}&pagesize=50',
                        stop,
                    ).json()['data']
                    songs = data['info']
                    total = max(total, int(data['total']))
                if not songs and not tracks:
                    songs = preview
                for song in songs:
                    text = song.get('filename') or song['name']
                    artist, _, title = text.rpartition(' - ')
                    tracks.append(ImportTrack(title, artist))
                if songs is preview:
                    break
            else:
                data = _read(
                    f'https://api.deezer.com/playlist/{key}/tracks?index={before}&limit=100'
                    if before
                    else f'https://api.deezer.com/playlist/{key}',
                    stop,
                ).json()
                if not before:
                    name = data['title']
                    total = int(data['nb_tracks'])
                    data = data['tracks']
                tracks.extend(
                    ImportTrack(song['title'], song['artist']['name'])
                    for song in data['data']
                )
            if len(tracks) >= total or len(tracks) == before:
                break
    if not tracks:
        raise ValueError
    return ImportPlaylist(name or key, tracks, partial or len(tracks) < total, total)
