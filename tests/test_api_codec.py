from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.api_codec import fromWire, toWire
from core.models import (
    AlbumInfo,
    ArtistInfo,
    BackendAccountInfo,
    BackendSessionSnapshot,
    BeReplyComment,
    Comment,
    CommentInfo,
    PrivilegeInfo,
    QualityLevelInfo,
    QualityPrivilegeInfo,
    SearchSongInfo,
    SongStorable,
    TrackDetailInfo,
    UserInfo,
)
from harness.api_fake import makeSong


class CodecTests(unittest.TestCase):
    def roundTrip(self, value: object) -> object:
        return fromWire(json.loads(json.dumps(toWire(value))))

    def testSongStorableRoundTrip(self) -> None:
        song = makeSong('456')
        decoded = self.roundTrip(song)
        self.assertIsInstance(decoded, SongStorable)
        assert isinstance(decoded, SongStorable)
        self.assertEqual(decoded.id, song.id)
        self.assertEqual(decoded.name, song.name)
        self.assertEqual(decoded.artists, song.artists)
        self.assertEqual(decoded.duration, song.duration)
        self.assertEqual(decoded.loudness_gain, song.loudness_gain)
        self.assertEqual(decoded.target_lufs, song.target_lufs)
        self.assertEqual(decoded.image_cache_hash, song.image_cache_hash)
        self.assertEqual(decoded.content_cache_hash, song.content_cache_hash)

    def testNestedModelsAndDatetime(self) -> None:
        info = CommentInfo(
            comments=[
                Comment(
                    id='c1',
                    publisher=UserInfo(
                        id='u1', avatar_url='https://avatar', nickname='tester'
                    ),
                    content='hello',
                    likes=2,
                    date=datetime(2024, 1, 2, 3, 4, 5),
                    be_replied=[
                        BeReplyComment(
                            id='r1',
                            publisher=UserInfo(
                                id='u2', avatar_url='https://avatar2', nickname='other'
                            ),
                            content='reply',
                        )
                    ],
                )
            ],
            total=1,
            cursor='1',
        )
        self.assertEqual(self.roundTrip(info), info)

    def testNestedModelFields(self) -> None:
        detail = TrackDetailInfo(
            cover_url='https://cover',
            album_name='Album',
            cd='1',
            track_no=2,
            publish_time=1700000000000,
            artists=[ArtistInfo(id=7, name='Artist')],
            duration=180000,
            name='Song',
            aliases=['Alias'],
            display_tags=['Tag'],
            entertainment_tags=['Entertainment'],
            award_tags=['Award'],
            mark_tags=['Mark'],
            song_feature={'key': [1, 2, {'nested': True}]},
        )
        self.assertEqual(self.roundTrip(detail), detail)

    def testSearchAndAccountModels(self) -> None:
        search = SearchSongInfo(
            id=123,
            name='Song',
            artists=[ArtistInfo(id=7, name='Artist')],
            album=AlbumInfo(id=3, name='Album', cover_url='https://cover'),
            privilege=PrivilegeInfo(fee=0, max_br=320000, is_vip_only=False),
            duration=180000,
        )
        decoded = self.roundTrip(search)
        self.assertEqual(decoded.id, 123)
        self.assertEqual(decoded.privilege.max_br, 320000)
        account = BackendAccountInfo(
            user_id=None,
            nickname='tester',
            avatar_url='',
            logged_in=False,
            vip_type='0',
        )
        self.assertEqual(self.roundTrip(account), account)

    def testSessionSnapshot(self) -> None:
        snapshot = BackendSessionSnapshot(
            session='long-session-data', login_status={'code': 200}
        )
        self.assertEqual(self.roundTrip(snapshot), snapshot)
        self.assertEqual(self.roundTrip(None), None)

    def testBytesAndQuality(self) -> None:
        self.assertEqual(self.roundTrip(b'\x00binary\xff'), b'\x00binary\xff')
        quality = QualityPrivilegeInfo(
            max_br=999000,
            max_display_text='lossless',
            levels=[QualityLevelInfo(br=999000, charge_type=False, display_text='x')],
        )
        self.assertEqual(self.roundTrip(quality), quality)

    def testUnknownTypeIsRejected(self) -> None:
        with self.assertRaises(ValueError):
            fromWire({'__type__': 'MissingModel', 'value': {}})

    def testUnsupportedValueIsRejected(self) -> None:
        with self.assertRaises(TypeError):
            toWire(object())

    def testNonStringDictKeyIsRejected(self) -> None:
        with self.assertRaises(TypeError):
            toWire({1: 'value'})


if __name__ == '__main__':
    unittest.main()
