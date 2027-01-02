from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast
from weakref import WeakSet

import shiboken6

from core.config import cfg

Language = Literal['en_US', 'zh_CN']
LANGUAGES: tuple[Language, ...] = ('en_US', 'zh_CN')


class _TextWidget(Protocol):
    def setText(self, text: str) -> None: ...


@dataclass(frozen=True)
class BoundText:
    key: str
    kwargs: dict[str, Any]


_bound_widgets: WeakSet[object] = WeakSet()


def _isValidWidget(widget: object) -> bool:
    try:
        return shiboken6.isValid(widget)
    except TypeError:
        return True


TRANSLATIONS: dict[str, list[str]] = {
    'playlist_import.title': ['Import playlist', '导入歌单'],
    'playlist_import.description': [
        'Paste a public playlist link or one song per line. Review NetEase matches before saving.',
        '粘贴公开歌单链接或每行一首的曲目清单，核对网易云匹配结果后再保存。',
    ],
    'playlist_import.placeholder': [
        'Paste a link or share message, or press Enter to import',
        '粘贴链接或分享文字，也可以输入后按回车',
    ],
    'playlist_import.platforms': [
        'Bilibili Spotify Kugou Kuwo Apple Music QQ Music NetEase Deezer YouTube',
        'B站 哔哩哔哩 收藏夹 Bilibili Spotify 酷狗 酷我 Apple Music 苹果音乐 QQ音乐 网易云 Deezer YouTube',
    ],
    'playlist_import.bilibili': ['Bilibili favorites', '哔哩哔哩公开收藏夹'],
    'playlist_import.spotify': ['Spotify', 'Spotify'],
    'playlist_import.kugou': ['Kugou', '酷狗音乐'],
    'playlist_import.kuwo': ['Kuwo', '酷我音乐'],
    'playlist_import.apple': ['Apple Music', 'Apple Music'],
    'playlist_import.qq': ['QQ Music', 'QQ 音乐'],
    'playlist_import.netease': ['NetEase CloudMusic', '网易云音乐'],
    'playlist_import.deezer': ['Deezer', 'Deezer'],
    'playlist_import.youtube': ['YouTube / YouTube Music', 'YouTube / YouTube Music'],
    'playlist_import.text': ['Song list', '曲目清单'],
    'playlist_import.source': ['Source', '来源平台'],
    'playlist_import.choose': ['Choose a source', '请选择平台'],
    'playlist_import.retry': ['Retry', '重新读取'],
    'playlist_import.pause': ['Pause', '暂停搜索'],
    'playlist_import.resume': ['Resume', '继续搜索'],
    'playlist_import.keywords': ['Select a row to edit keywords', '选择一行修改关键词'],
    'playlist_import.search': ['Search again', '重新搜索'],
    'playlist_import.alternatives': ['Choose another match', '选择其他匹配结果'],
    'playlist_import.destination': ['Save to', '保存到'],
    'playlist_import.local': ['New local folder', '新建本地收藏夹'],
    'playlist_import.name': ['Folder name', '收藏夹名称'],
    'playlist_import.cloud': ['NetEase · {name}', '网易云 · {name}'],
    'playlist_import.login': [
        'Sign in to use NetEase playlists',
        '登录后可选网易云歌单',
    ],
    'playlist_import.no_cloud': [
        'No editable playlists available',
        '暂无可选的网易云歌单',
    ],
    'playlist_import.confirm': ['Import {count} selected', '导入已选的 {count} 首'],
    'playlist_import.unknown': [
        'Unknown link. Choose the source above or paste the full playlist link.',
        '未识别出平台。请在上方选择来源，或重新粘贴完整歌单链接。',
    ],
    'playlist_import.loading': ['Reading playlist…', '正在读取歌单…'],
    'playlist_import.failed': [
        'No tracks found. Check the source, network and link. The playlist may be private or empty.',
        '未读到曲目。请检查来源平台、网络和链接，确认歌单已公开且不为空。',
    ],
    'playlist_import.incomplete': [
        'Only {count} of {total} tracks were available. Paste a full track list to match the rest.',
        '仅能读取 {count} / {total} 首。可返回设置页粘贴完整曲目清单。',
    ],
    'playlist_import.preview': [
        'The public page shows {count} tracks. Longer playlists may be incomplete.',
        '公开页面提供了 {count} 首，较长的歌单可能只显示部分曲目。',
    ],
    'playlist_import.waiting': ['Pending', '待搜索'],
    'playlist_import.missing': ['No match', '未找到'],
    'playlist_import.search_failed': ['Search failed', '搜索失败'],
    'playlist_import.matching': [
        'Searching NetEase · {done} / {count} · {checked} selected',
        '正在搜索网易云 · {done} / {count} · 已选 {checked} 首',
    ],
    'playlist_import.review': [
        '{checked} of {count} selected. Check each match or select a row to search again.',
        '共 {count} 首，已选 {checked} 首。请核对勾选结果，选中一行可换歌或重搜。',
    ],
    'playlist_import.paused': [
        'Paused · {done} / {count} searched · {checked} selected',
        '已暂停 · 已搜索 {done} / {count} 条 · 已选 {checked} 首',
    ],
    'playlist_import.rename': [
        'Enter a new, unused folder name.',
        '请填写收藏夹名称，不能与已有收藏夹重名。',
    ],
    'playlist_import.saving': ['Saving to NetEase…', '正在保存到网易云…'],
    'playlist_import.write_failed': [
        'NetEase confirmed {count} additions before the error. Check your playlist and try again.',
        '网易云已确认添加 {count} 首，其余未能确认。请检查歌单后重试。',
    ],
    'playlist_import.duplicates': [
        'All selected songs are already in this playlist.',
        '所选歌曲都已在这个歌单里。',
    ],
    'playlist_import.saved': [
        'Added {count} songs to {name}.',
        '已将 {count} 首歌曲添加到「{name}」。',
    ],
    'rediscovery.title': ['Rediscover your favorites', '重新发现收藏'],
    'rediscovery.entry_button': ['Rediscover', '重新发现'],
    'rediscovery.entry_description': [
        'Find overlooked favorites and songs you have not heard in a while.',
        '听听一直没轮到的收藏，找回很久没听的好歌。',
    ],
    'rediscovery.entry_hint': [
        'Browse your favorites in a fresh order',
        '点击进入，换个顺序听收藏',
    ],
    'rediscovery.back': ['Back', '返回'],
    'rediscovery.all_favorites': ['All local favorites', '全部本地收藏'],
    'rediscovery.folder_scope': ['From {name}', '来自收藏夹：{name}'],
    'rediscovery.loaded': [
        '{loaded} / {count} songs · Scroll for more',
        '已显示 {loaded} / {count} 首 · 向下滚动继续加载',
    ],
    'rediscovery.loaded_all': [
        'All {count} songs loaded',
        '已显示全部 {count} 首收藏',
    ],
    'rediscovery.balanced': ['A fresh mix', '换个顺序'],
    'rediscovery.rare': ['Rarely heard', '很少听到'],
    'rediscovery.forgotten': ['Long time no listen', '很久没听'],
    'rediscovery.balanced_description': [
        'Give overlooked favorites a turn, with fewer recent repeats.',
        '让收藏夹后面的歌也有机会，少一点最近听过的重复。',
    ],
    'rediscovery.rare_description': [
        'Start with the favorites you have played the least.',
        '从播放次数最少的收藏开始，听听那些一直没轮到的歌。',
    ],
    'rediscovery.forgotten_description': [
        'Bring back songs you have heard before, starting with older listens.',
        '找回以前听过的歌，优先播放更久没有听到的收藏。',
    ],
    'rediscovery.play': ['Play all', '播放全部'],
    'rediscovery.refresh': ['Refresh order', '换个排序'],
    'rediscovery.history_tip': [
        'Listening dates start with this update, after 30 seconds of playback (half for short songs). Older playback counts are used immediately.',
        '旧播放次数会立即参与挑选。听歌时间从本次更新起记录，听满 30 秒记一次，短歌听满一半。',
    ],
    'rediscovery.empty': [
        'Add songs to a local favorite folder to discover a fresh mix.',
        '把歌曲加入本地收藏夹，就能从收藏里换一组来听。',
    ],
    'rediscovery.no_history': [
        'No previously played songs here yet. Try Rarely heard first.',
        '这里还没有听过的歌曲，先试试“很少听到”。',
    ],
    'rediscovery.play_from': ['Play from {name}', '从《{name}》开始听'],
    'rediscovery.days_ago': ['{days} days ago', '{days} 天前听过'],
    'rediscovery.today': ['Heard within 24 hours', '24 小时内听过'],
    'rediscovery.unplayed': ['Not played yet', '还没听过'],
    'rediscovery.unknown_date': ['Last listen not recorded', '上次听歌时间未记录'],
    'rediscovery.song_stats': ['{count} plays · {reason}', '{count} 次播放 · {reason}'],
    'dependences_window.audio_output_checking': [
        'Audio Output: Checking',
        '音频输出：检查中',
    ],
    'dependences_window.available': ['available', '可用'],
    'dependences_window.count_device_s': ['{count} device(s)', '{count} 个设备'],
    'dependences_window.dependences_checking': ['Dependences Checking', '依赖检查'],
    'dependences_window.failed': ['Failed', '失败'],
    'dependences_window.ffmpeg_checking': ['FFmpeg: Checking', 'FFmpeg：检查中'],
    'dependences_window.ffmpeg_checking_2': [
        'FFmpeg: Checking...',
        'FFmpeg：检查中...',
    ],
    'dependences_window.ffmpeg_download_failed': [
        'FFmpeg: Download failed',
        'FFmpeg：下载失败',
    ],
    'dependences_window.ffmpeg_downloading': [
        'FFmpeg: Downloading...',
        'FFmpeg：下载中...',
    ],
    'dependences_window.ffmpeg_downloading_percent': [
        'FFmpeg: Downloading... ({percent:.2f}%)',
        'FFmpeg：下载中...（{percent:.2f}%）',
    ],
    'dependences_window.ffmpeg_extracting': [
        'FFmpeg: Extracting...',
        'FFmpeg：解压中...',
    ],
    'dependences_window.ffmpeg_extraction_failed': [
        'FFmpeg: Extraction failed',
        'FFmpeg：解压失败',
    ],
    'dependences_window.ffmpeg_install_required': [
        'FFmpeg: Install ffmpeg with your package manager',
        'FFmpeg：请使用系统包管理器安装 ffmpeg',
    ],
    'dependences_window.name_status_detail': [
        '{name}: {status} ({detail})',
        '{name}：{status}（{detail}）',
    ],
    'dependences_window.network_checking': ['Network: Checking', '网络：检查中'],
    'dependences_window.no_output_device': ['no output device', '没有输出设备'],
    'dependences_window.no_valid_context': ['no valid context', '没有可用上下文'],
    'dependences_window.ok': ['OK', '正常'],
    'dependences_window.opengl_checking': ['OpenGL: Checking', 'OpenGL：检查中'],
    'dependences_window.python_runtime_checking': [
        'Python Runtime: Checking',
        'Python 运行时：检查中',
    ],
    'desktop_lyrics.building_settings_panel': [
        '  Building settings panel...',
        '  正在构建设置面板...',
    ],
    'desktop_lyrics.creating_desktop_lyrics_viewer': [
        '  Creating desktop lyrics viewer...',
        '  正在创建桌面歌词查看器...',
    ],
    'desktop_lyrics.desktop_lyrics': ['Desktop Lyrics', '桌面歌词'],
    'desktop_lyrics.enable_desktop_lyrics': ['Enable Desktop Lyrics', '启用桌面歌词'],
    'desktop_lyrics.initializing_desktop_lyrics_page': [
        'Initializing desktop lyrics page...',
        '正在初始化桌面歌词页面...',
    ],
    'desktop_lyrics.reset_position': ['Reset Position', '重置位置'],
    'dialog.yes': ['OK', '确定'],
    'dialog.no': ['Cancel', '取消'],
    'dialog.back': ['Back', '返回'],
    'dialogs.i_scanned': ['I scanned', '我已扫码'],
    'dialogs.login_anomaly_risk_control': [
        'Login anomaly risk control',
        '登录异常风控',
    ],
    'dialogs.login_via_qr_code': ['Login via QRCode', '二维码登录'],
    'dialogs.qr_code_expired_or_not_exist': [
        'QRCode expired or not exist',
        '二维码已过期或不存在',
    ],
    'dialogs.use_your_cloudmusic_app_to_scan_the_qr_code_and_click_i_scanned_button': [
        "use your CloudMusic app to scan the QRCode and click 'I scanned' button",
        '使用网易云音乐 App 扫描二维码，然后点击“我已扫码”按钮',
    ],
    'error_popup.copy_details': ['Copy details', '复制详情'],
    'error_popup.copy_details_above_and_paste_it_to_the_issue_page_below': [
        'Copy details above and paste it to the issue page below',
        '复制上方详情并粘贴到下面的问题页面',
    ],
    'error_popup.describe_the_error_you_encountered_in_the_title_and_paste_the_details_': [
        'Describe '
        'the '
        'error '
        'you '
        'encountered '
        'in '
        'the '
        'title, '
        'and '
        'paste '
        'the '
        'details '
        'into '
        'the '
        'description',
        '请在标题中描述遇到的错误，并将详情粘贴到描述中',
    ],
    'error_popup.details': ['Details:', '详情：'],
    'error_popup.oops_something_went_wrong': [
        'Oops! Something went wrong',
        '糟糕！发生了一些错误',
    ],
    'error_popup.report_this_problem': ['Report this Problem', '报告此问题'],
    'error_popup.southside_music_encountered_some_errors': [
        'SouthsideMusic encountered some errors',
        'SouthsideMusic 遇到了一些错误',
    ],
    'error_popup.tip': ['tip', '提示'],
    'events_services.are_you_sure_to_remove_folder': [
        "Are you sure to remove folder '{folder_name}'?",
        "确定要移除文件夹 '{folder_name}' 吗？",
    ],
    'events_services.cancel': ['Cancel', '取消'],
    'events_services.enter_new_name_of_your_folder': [
        'enter new name of your folder',
        '输入文件夹的新名称',
    ],
    'events_services.folder_added_to_cloud': [
        'Folder {folder_name} was added to cloud',
        '文件夹 {folder_name} 已添加到云端',
    ],
    'events_services.folder_added_to_local': [
        'Folder {folder_name} was added to local',
        '文件夹 {folder_name} 已添加到本地',
    ],
    'events_services.folder_renamed_to': [
        'Folder {folder_name} was renamed to {new_name}',
        '文件夹 {folder_name} 已重命名为 {new_name}',
    ],
    'events_services.imported_successfully': ['Imported successfully', '导入成功'],
    'events_services.my_folder': ['my folder', '我的文件夹'],
    'events_services.rename_folder': ['Rename Folder', '重命名文件夹'],
    'events_services.renamed_successfully': ['Renamed successfully', '重命名成功'],
    'events_services.remove': ['Remove', '移除'],
    'events_services.remove_folder': ['Remove Folder', '移除文件夹'],
    'favorites_page.add_to_folder': ['Add to Folder', '添加到文件夹'],
    'favorites_page.add_to_playlist': ['Add to Playlist', '添加到播放列表'],
    'favorites_page.added_added_count_selected_songs_to_folder_name': [
        'Added {added_count} selected songs to {folder_name}',
        '已将 {added_count} 首选中歌曲添加到 {folder_name}',
    ],
    'favorites_page.added_added_count_selected_songs_to_playlist': [
        'Added {added_count} selected songs to playlist',
        '已将 {added_count} 首选中歌曲添加到播放列表',
    ],
    'favorites_page.added_added_count_songs_from_favorites_to_playlist': [
        'Added {added_count} songs from favorites to playlist',
        '已将收藏中的 {added_count} 首歌曲添加到播放列表',
    ],
    'favorites_page.added_count_selected_songs_to_folder_name': [
        'Added {count} selected songs to {folder_name}',
        '已将 {count} 首选中歌曲添加到 {folder_name}',
    ],
    'favorites_page.are_you_sure_you_want_to_delete_count_selected_songs_from_folder_name': [
        "Are you sure you want to delete {count} selected songs from '{folder_name}'?",
        "确定要从 '{folder_name}' 中删除 {count} 首选中歌曲吗？",
    ],
    'favorites_page.are_you_sure_you_want_to_delete_song_song_name_from_cloud_folder_folde': [
        'Are '
        'you '
        'sure '
        'you '
        'want '
        'to '
        'delete '
        'song '
        '{song_name} '
        'from '
        'cloud '
        'folder '
        "'{folder_name}'?",
        "确定要从云端文件夹 '{folder_name}' 中删除歌曲 {song_name} 吗？",
    ],
    'favorites_page.are_you_sure_you_want_to_delete_song_song_name_from_favorites': [
        'Are you sure you want to delete song {song_name} from favorites?',
        '确定要从收藏中删除歌曲 {song_name} 吗？',
    ],
    'favorites_page.clear': ['Clear', '清除'],
    'favorites_page.confirm_delete': ['Confirm Delete', '确认删除'],
    'favorites_page.create_new_folder': ['Create New Folder', '新建文件夹'],
    'favorites_page.deleted_count_selected_songs': [
        'Deleted {count} selected songs',
        '已删除 {count} 首选中歌曲',
    ],
    'favorites_page.enter_name_of_your_new_folder': [
        'enter name of your new folder',
        '输入新文件夹名称',
    ],
    'favorites_page.initializing_favorites_page': [
        'Initializing favorites page...',
        '正在初始化收藏页面...',
    ],
    'favorites_page.multiple_selection': ['Multiple selection', '多选'],
    'favorites_page.my_folder': ['my folder', '我的文件夹'],
    'favorites_page.none': ['None', '无'],
    'favorites_page.playlist_replaced': ['Playlist replaced', '播放列表已替换'],
    'favorites_page.playlist_replaced_with_folder_name': [
        'Playlist replaced with {folder_name}',
        '播放列表已替换为 {folder_name}',
    ],
    'favorites_page.please_re_login_to_perform_this_action': [
        'Please re-login to perform this action',
        '请重新登录后再执行此操作',
    ],
    'favorites_page.remove': ['Remove', '移除'],
    'favorites_page.play_all': ['Play', '播放全部'],
    'favorites_page.select_all': ['Select All', '全选'],
    'favorites_page.search_placeholder': ['Search songs', '搜索歌单歌曲'],
    'favorites_page.session_expired': ['Session expired', '会话已过期'],
    'favorites_page.song_deleted': ['Song deleted', '歌曲已删除'],
    'favorites_page.song_song_name_deleted': [
        'Song {song_name} deleted',
        '歌曲 {song_name} 已删除',
    ],
    'favorites_page.song_song_name_removed_from_cloud_folder': [
        'Song {song_name} removed from cloud folder',
        '歌曲 {song_name} 已从云端文件夹移除',
    ],
    'favorites_page.songs_added': ['Songs added', '歌曲已添加'],
    'favorites_page.songs_deleted': ['Songs deleted', '歌曲已删除'],
    'favorites_page.delete': ['Delete', '删除'],
    'favorites_page.cancel': ['Cancel', '取消'],
    'folder_card.add_to_cloud': ['Add to Cloud', '添加到云端'],
    'folder_card.add_to_local': ['Add to Local', '添加到本地'],
    'folder_card.remove': ['Remove', '移除'],
    'folder_card.rename': ['Rename', '重命名'],
    'language.en_US': ['English', '英文'],
    'language.zh_CN': ['Simplified Chinese', '简体中文'],
    'launch_window.launching': ['Launching...', '启动中...'],
    'main_window.add_folder': ['Add folder', '添加文件夹'],
    'main_window.add_new_folder': ['Add New Folder', '新建文件夹'],
    'main_window.enter_name_of_your_new_folder': [
        'enter name of your new folder',
        '输入新文件夹名称',
    ],
    'main_window.local': ['Local', '本地'],
    'main_window.cloud': ['Cloud', '云端'],
    'main_window.daily_recommend': ['Daily Recommend', '每日推荐'],
    'main_window.my_folder': ['my folder', '我的文件夹'],
    'main_window.refresh': ['Refresh', '刷新'],
    'main_window.search_failed': ['Search failed', '搜索失败'],
    'main_window.settings': ['Settings', '设置'],
    'main_window.llm_ask_onerad': ['Ask Onerad', '问 Onerad'],
    'main_window.llm_cancel': ['Cancel', '取消'],
    'main_window.llm_clear_chat': ['Clear chat', '清空聊天'],
    'main_window.llm_confirm_execute': ['Confirm', '确认执行'],
    'main_window.llm_confirm_then_execute': [
        'Confirm to execute these actions.',
        '确认后执行这些操作。',
    ],
    'main_window.llm_copy_chat': ['Copy chat', '复制聊天'],
    'main_window.llm_done': ['Done.', '完成。'],
    'main_window.llm_needs_confirmation': ['Needs confirmation', '需要确认'],
    'main_window.llm_no_pending_tools_parsed': [
        'No pending tools were parsed',
        '没有解析到待执行工具',
    ],
    'main_window.llm_no_tools_executed': ['No tools executed.', '没有执行工具。'],
    'main_window.llm_send': ['Send', '发送'],
    'main_window.llm_stop': ['Stop', '停止'],
    'main_window.llm_tools_failed': ['Failed: {error}', '执行失败：{error}'],
    'main_window.llm_tools_prefix': ['Tools: ', '工具: '],
    'main_window.southside_client_connection': [
        'SouthsideClient connection',
        'SouthsideClient 连接',
    ],
    'main_window.southside_music_was_been_disconnected_from_southsidclient': [
        'SouthsideMusic was been disconnected from SouthsidClient',
        'SouthsideMusic 已与 SouthsideClient 断开连接',
    ],
    'main_window.southside_music_was_connected_to_southsidclient': [
        'SouthsideMusic was connected to SouthsidClient',
        'SouthsideMusic 已连接到 SouthsideClient',
    ],
    'main_window.the_keyword_is_empty': ['the keyword is empty!', '关键词为空！'],
    'main_window.char_outputed_suffix': ['chars', '字'],
    'main_window.tool_calls_suffix': ['tool calls', '工具调用'],
    'playlist_page.are_you_sure_you_want_to_remove_all_songs_from_playlist': [
        'Are you sure you want to remove all songs from playlist?',
        '确定要移除播放列表中的所有歌曲吗？',
    ],
    'playlist_page.confirm_delete': ['Confirm Delete', '确认删除'],
    'playlist_page.initializing_sidebar': [
        'Initializing sidebar...',
        '正在初始化侧边栏...',
    ],
    'playlist_page.remove_all': ['Remove All', '全部移除'],
    'playlist_page.removed': ['Removed', '已移除'],
    'playlist_page.removed_all_songs': ['Removed all songs', '已移除所有歌曲'],
    'playing_manager.failed_to_download_missing_cached_files': [
        'Failed to download missing cached files.',
        '下载缺失的缓存文件失败。',
    ],
    'playing_manager.failed_to_download_song_assets': [
        'Failed to download song assets.',
        '下载歌曲资源失败。',
    ],
    'playing_manager.failed_to_start_streaming_playback': [
        'Failed to start streaming playback.',
        '启动流式播放失败。',
    ],
    'playing_manager.first_song_in_playlist': [
        'This song is the first song in the playlist.',
        '这已经是播放列表中的第一首歌。',
    ],
    'playing_manager.last_song_in_playlist': [
        'This song is the last song in the playlist.',
        '这已经是播放列表中的最后一首歌。',
    ],
    'playing_manager.playback_failed': ['Playback failed', '播放失败'],
    'playing_manager.warning': ['Warning', '警告'],
    'playing_page.export': ['Export', '导出'],
    'playing_page.export_alignment': ['Lyrics alignment', '歌词对齐'],
    'playing_page.export_align_center': ['Center', '居中'],
    'playing_page.export_align_left': ['Left', '居左'],
    'playing_page.export_align_right': ['Right', '居右'],
    'playing_page.export_background_color': ['Background color', '背景颜色'],
    'playing_page.export_complete': ['Export complete', '导出完成'],
    'playing_page.export_display_line_count': ['Visible lines', '显示行数'],
    'playing_page.export_failed': ['Export failed', '导出失败'],
    'playing_page.export_fps': ['Frame rate', '帧率'],
    'playing_page.export_fps_status': ['{value} frames/s', '{value} 帧/秒'],
    'playing_page.export_frame_status': [
        '{current}/{total} Frame',
        '{current}/{total} 帧',
    ],
    'playing_page.export_lyric_video': ['Export lyric video', '导出歌词动画'],
    'playing_page.export_eta_status': ['{value} s', '{value} 秒'],
    'playing_page.export_progress_percent': ['Progress: {value}%', '进度：{value}%'],
    'playing_page.export_pure_color': [
        'Use pure text color',
        '导出纯色歌词',
    ],
    'playing_page.export_scroll_animation': [
        'Enable scroll animation',
        '启用滚动动画',
    ],
    'playing_page.export_video_bitrate': ['Video bitrate', '视频码率'],
    'playing_page.export_video_type': ['Video type', '视频类型'],
    'playing_page.export_with_audio': ['Export with audio', '带音频导出'],
    'playing_page.export_with_translation': ['Export translation', '带翻译'],
    'playing_page.export_word_by_word': [
        'Enable word-by-word lyrics',
        '启用逐字歌词',
    ],
    'playing_page.exporting_lyric_video': [
        'Rendering lyric video',
        '正在渲染歌词动画',
    ],
    'playing_page.merging_lyric_video': [
        'Merging lyric video',
        '正在融合歌词动画片段',
    ],
    'playing_page.exported_lyric_video_song_name': [
        'Exported lyric video {song_name}',
        '已导出歌词动画 {song_name}',
    ],
    'playing_page.lyric_video_files': [
        'Video Files (*.mp4 *.av1 *.mkv *.webm)',
        '视频文件 (*.mp4 *.av1 *.mkv *.webm)',
    ],
    'playing_page.no_song_to_export': [
        'No song is playing.',
        '当前没有正在播放的歌曲。',
    ],
    'lyric_editor.edit_lyrics': ['Edit lyrics', '编辑歌词'],
    'lyric_editor.next_step': ['Next', '下一步'],
    'lyric_editor.back_to_edit': ['Back to edit', '返回编辑'],
    'lyric_editor.save': ['Save', '保存'],
    'lyric_editor.rewrite_lyrics': ['Rewrite lyrics', '重新写歌词'],
    'lyric_editor.retry_beats': ['Retry beats', '重新打节拍'],
    'lyric_editor.no_editable_song': [
        'No editable song is playing.',
        '当前没有可编辑的歌曲。',
    ],
    'lyric_editor.save_success': ['Lyrics saved.', '歌词已保存。'],
    'lyric_editor.save_failed': ['Failed to save lyrics.', '歌词保存失败。'],
    'lyric_editor.empty_lyrics': ['Paste or type lyrics here.', '在此输入歌词。'],
    'lyric_editor.beat_ready': [
        'Ready - press Space to start',
        '准备 - 按下空格开始',
    ],
    'lyric_editor.beat_holding': [
        'Pressed for {seconds}s',
        '已按下 {seconds} 秒',
    ],
    'lyric_editor.beat_waiting': ['Waiting for Space', '等待空格'],
    'lyric_editor.beat_finished': [
        'Song finished - choose what to do',
        '歌曲播放完毕 - 选择下一步',
    ],
    'update.failed_try_again_later': [
        'Failed to update. Please try again later.',
        '更新失败，请稍后重试。',
    ],
    'update.skip': ['Skip', '跳过'],
    'update.update': ['Update', '更新'],
    'update.update_available': ['Update Available', '发现更新'],
    'update.update_complete': ['Update Complete', '更新完成'],
    'update.update_completed_restart': [
        'Update completed. Click OK to restart.',
        '更新已完成，点击 OK 重启。',
    ],
    'update.update_failed': ['Update Failed', '更新失败'],
    'update.version_available': [
        '{tag_name} is available! Do you want to update now?',
        '{tag_name} 可用，要现在更新吗？',
    ],
    'search_page.search_type.playlists': ['Playlists', '歌单'],
    'search_page.search_type.songs': ['Songs', '单曲'],
    'main_window.anonymous_user': ['Click me to Login', '点我登录'],
    'main_window.cell_phone': ['Cell Phone', '手机号'],
    'main_window.choose_method_to_log_into_an_account': [
        'choose method to log into an account',
        '选择账号登录方式',
    ],
    'main_window.enter_the_verification_code': [
        'enter the verification code',
        '输入验证码',
    ],
    'main_window.enter_your_cell_phone_number': [
        'enter your cell phone number',
        '输入手机号',
    ],
    'main_window.logged_in_via_method_method': [
        'logged in via method {method}',
        '已通过 {method} 登录',
    ],
    'main_window.login': ['Login', '登录'],
    'main_window.login_successful': ['Login successful', '登录成功'],
    'main_window.qr_code': ['QR Code', '二维码'],
    'main_window.cookie': ['Cookie', 'Cookie'],
    'dialogs.login_via_cookie': ['Login via Cookie', 'Cookie 登录'],
    'dialogs.cookie_login_desc': [
        '1. Open https://music.163.com in your browser and log in\n'
        '2. Press F12 → Application → Cookies → music.163.com\n'
        '3. Copy the value of MUSIC_U and paste it below',
        '1. 浏览器打开 https://music.163.com 并登录\n'
        '2. 按 F12 → Application → Cookies → music.163.com\n'
        '3. 复制 MUSIC_U 的值并粘贴到下方',
    ],
    'dialogs.enter_music_u_cookie': [
        'Enter MUSIC_U cookie value',
        '请输入 MUSIC_U Cookie 值',
    ],
    'main_window.verification_code_sent': ['Verification Code Sent', '验证码已发送'],
    'main_window.logout': ['Log out', '登出账号'],
    'main_window.logout_successful': ['Logged out successfully', '已成功登出账号'],
    'main_window.home': ['Home', '首页'],
    'home_page.title': ['Home', '首页'],
    'home_page.not_logged_in': ["You're currently not logged in!", '你现在还没有登录!'],
    'home_page.login': ['Login', '登录'],
    'home_page.recommend_folders': ['Recommend Folders', '推荐歌单'],
    'home_page.welcome_back': ['Welcome back,', '欢迎回来，'],
    'home_page.heart_mode': ['HeartBeat Mode', '心动模式'],
    'home_page.heart_mode_subtitle': [
        'From the song beneath your feet, catch the next one that moves your heart.',
        '从脚下的音乐出发，接住下一首心动。',
    ],
    'home_page.heart_mode_hint': ['Click to start', '点击开启'],
    'home_page.heart_mode_login_required': [
        'Please log in before starting HeartBeat Mode.',
        '登录后才能开启 心动模式。',
    ],
    'home_page.heart_mode_no_seed': [
        'No song is available to start HeartBeat Mode.',
        '还没有能用来开启 心动模式的歌曲。',
    ],
    'home_page.heart_mode_empty': [
        'HeartBeat Mode returned no songs.',
        '心动模式暂时没有拿到歌曲。',
    ],
    'home_page.heart_mode_failed': [
        'Failed to start HeartBeat Mode.',
        '心动模式启动失败。',
    ],
    'home_page.private_roam': ['Private Roam', '私人漫游'],
    'home_page.private_roam_subtitle': [
        'Roam through your taste — every next song, a new surprise.',
        '丈量你的口味，给你下一首的惊喜。',
    ],
    'home_page.private_roam_hint': ['Click to roam', '点击漫游'],
    'home_page.private_roam_login_required': [
        'Please log in before starting Private Roam.',
        '登录后才能开启 私人漫游。',
    ],
    'home_page.private_roam_empty': [
        'Private Roam returned no songs.',
        '私人漫游暂时没有拿到歌曲。',
    ],
    'home_page.private_roam_failed': [
        'Failed to start Private Roam.',
        '私人漫游启动失败。',
    ],
    'home_page.private_radar': ['Private Radar', '私人雷达'],
    'home_page.private_radar_subtitle': [
        'Light up today from the songs that keep finding you.',
        '从反复撞见你的旋律里，点亮今天的雷达。',
    ],
    'home_page.private_radar_hint': ['Click to scan', '点击扫描'],
    'home_page.private_radar_login_required': [
        'Please log in before starting Private Radar.',
        '登录后才能开启 私人雷达。',
    ],
    'home_page.private_radar_empty': [
        'Private Radar returned no songs.',
        '私人雷达暂时没有拿到歌曲。',
    ],
    'home_page.private_radar_failed': [
        'Failed to start Private Radar.',
        '私人雷达启动失败。',
    ],
    'home_page.similar_songs': ['Similar Songs', '相似歌曲'],
    'home_page.similar_songs_subtitle': [
        'Start from a familiar song, then drift into nearby melodies.',
        '从熟悉的一首歌出发，漂进相近的旋律。',
    ],
    'home_page.similar_songs_hint': ['Click to discover', '点击发现'],
    'home_page.similar_songs_login_required': [
        'Please log in before starting Similar Songs.',
        '登录后才能开启 相似歌曲。',
    ],
    'home_page.similar_songs_empty': [
        'Similar Songs returned no songs.',
        '相似歌曲暂时没有拿到歌曲。',
    ],
    'home_page.similar_songs_failed': [
        'Failed to start Similar Songs.',
        '相似歌曲启动失败。',
    ],
    'setting_page.acceleration_smooth_factor': [
        'Acceleration Smooth Factor',
        '加速度平滑系数',
    ],
    'setting_page.lyrics_scroll_duration': [
        'Lyrics scrolling animation duration (ms)',
        '歌词滚动动画时间 (MS)',
    ],
    'setting_page.lyrics_scroll_duration_desc': [
        "the duration of lyrics' scrolling",
        '歌词滚动动画的时长',
    ],
    'setting_page.scroll_duration': [
        'List scrolling animation duration (ms)',
        '列表滚动动画时间 (MS)',
    ],
    'setting_page.scroll_duration_desc': [
        "control the animation duration of list's scroll",
        '列表滚动动画的时长',
    ],
    'setting_page.lyrics_title': [
        'Lyrics',
        '歌词',
    ],
    'setting_page.lyrics_title_desc': [
        "lyrics' settings",
        '关于歌词的设置项',
    ],
    'setting_page.lyrics_spacing': [
        'Lyrics Line Spacing',
        '歌词行间距',
    ],
    'setting_page.lyrics_spacing_desc': [
        'the spacing between two lines of lyrics',
        '两行歌词之间的间距',
    ],
    'setting_page.adjust_the_right_channel_delay_of_stereo_haas_effect': [
        'adjust the right-channel delay of stereo Haas effect',
        '调整立体声 Haas 效果的右声道延迟',
    ],
    'setting_page.adjust_the_strength_of_the_reverb_effect': [
        'adjust the strength of the reverb effect',
        '调整混响效果强度',
    ],
    'setting_page.app': ['App', '应用'],
    'setting_page.app_easy': ['Basic', '基础'],
    'setting_page.change_the_display_language_immediately': [
        'change the display language immediately',
        '立即切换显示语言',
    ],
    'setting_page.change_the_display_language_immediately_easy': [
        'choose the language used by the app',
        '选择软件显示的语言',
    ],
    'setting_page.cache_storage': ['Cache Storage', '缓存存储'],
    'setting_page.cache_storage_easy': ['Storage', '存储空间'],
    'setting_page.cache_storage_description': [
        'Controls for downloaded music, images, and other redownloadable files.',
        '控制下载歌曲、图片和其他可重新下载文件的保留方式。',
    ],
    'setting_page.cache_storage_description_easy': [
        'Choose how much downloaded song data the app keeps.',
        '选择软件保留多少已下载的歌曲数据。',
    ],
    'setting_page.data_cleanup_enabled': [
        'Enable Data Cache Cleanup',
        '启用数据缓存清理',
    ],
    'setting_page.data_cleanup_enabled_easy': [
        'Auto Clear Old Downloads',
        '自动清理旧下载',
    ],
    'setting_page.data_cleanup_enabled_description': [
        'automatically remove redownloadable cache files when they are old or the data folder is over limit',
        '当可重新下载的缓存文件太旧，或 data 文件夹超过上限时自动清理。',
    ],
    'setting_page.data_cleanup_enabled_description_easy': [
        'Keep the app from filling your disk with old song files.',
        '防止旧歌曲文件一直堆满磁盘。',
    ],
    'setting_page.data_cache_max_age_minutes': [
        'Cache Max Age (minutes)',
        '缓存最长保留时间（分钟）',
    ],
    'setting_page.data_cache_max_age_minutes_easy': [
        'Keep Old Downloads (minutes)',
        '旧下载保留分钟数',
    ],
    'setting_page.data_cache_max_age_minutes_description': [
        'delete cached music and images that have not been used for this many minutes',
        '删除这么多分钟内没有再次使用过的歌曲和图片缓存。',
    ],
    'setting_page.data_cache_max_age_minutes_description_easy': [
        'If a downloaded song is not played again for this many minutes, it can be removed.',
        '已下载歌曲这么多分钟没再播放，就可以被清掉。',
    ],
    'setting_page.data_cache_max_mb': [
        'Cache Size Limit (MB)',
        '缓存大小上限（MB）',
    ],
    'setting_page.data_cache_max_mb_easy': ['Space Limit (MB)', '占用空间上限（MB）'],
    'setting_page.data_cache_max_mb_description': [
        'when music and image cache is bigger than this, oldest unused files are removed first',
        '当歌曲和图片缓存超过这个大小时，优先清理最久没用的文件。',
    ],
    'setting_page.data_cache_max_mb_description_easy': [
        'When saved song data grows past this limit, old unused files are cleared first.',
        '已保存的歌曲数据超过这个上限后，会先清理旧文件。',
    ],
    'setting_page.changed_output_device_to_device': [
        'changed output device to {device}',
        '已将输出设备切换为 {device}',
    ],
    'setting_page.connected': ['Connected', '已连接'],
    'setting_page.connection': ['Connection', '连接'],
    'setting_page.connection_status_span_style_color_color_status_span': [
        "Connection Status: <span style='color: {color};'>{status}</span>",
        "连接状态：<span style='color: {color};'>{status}</span>",
    ],
    'setting_page.current_volume': ['Current Volume', '当前音量'],
    'setting_page.current_volume_db_value': [
        'Current volume(db): {value}',
        '当前音量(db)：{value}',
    ],
    'setting_page.desktop_lyrics': ['Desktop Lyrics', '桌面歌词'],
    'setting_page.desktop_lyrics_easy': ['Floating Lyrics', '悬浮歌词'],
    'setting_page.device_changed': ['Device changed', '设备已切换'],
    'setting_page.disconnect': ['Disconnect', '断开连接'],
    'setting_page.disconnected': ['Disconnected', '未连接'],
    'setting_page.enable_desktop_lyrics': ['Enable Desktop Lyrics', '启用桌面歌词'],
    'setting_page.enable_desktop_lyrics_easy': [
        'Show Floating Lyrics',
        '显示悬浮歌词',
    ],
    'setting_page.enable_advanced_settings': [
        'Enable Advanced Settings',
        '启用高级设置项',
    ],
    'setting_page.enable_advanced_settings_description': [
        'show every setting, including options for tuning audio, model providers and client links',
        '显示全部设置，包括音效调节、模型服务和客户端连接等高级选项',
    ],
    'setting_page.search_placeholder': [
        'Search settings by name or description',
        '搜索设置名称或说明',
    ],
    'setting_page.search_no_results': [
        'No matching settings. Try another keyword or enable advanced settings.',
        '没有找到匹配的设置。试试其他关键词，或启用高级设置项。',
    ],
    'setting_page.group_general': ['General', '通用'],
    'setting_page.group_general_desc': [
        'App preferences, system integration, and cache storage.',
        '应用偏好、系统媒体联动与缓存管理。',
    ],
    'setting_page.group_audio': ['Playback & Audio', '播放与音频'],
    'setting_page.group_audio_desc': [
        'Playback controls, song transitions, effects, and loudness.',
        '播放控制、歌曲交接、音效与响度调节。',
    ],
    'setting_page.group_visuals': ['Interface & Lyrics', '界面与歌词'],
    'setting_page.group_visuals_desc': [
        'Window appearance, lyrics, animations, and spectrum visualization.',
        '窗口外观、歌词排版、动画与频谱可视化。',
    ],
    'setting_page.group_services': ['Services & Connections', '服务与连接'],
    'setting_page.group_services_desc': [
        'AI model providers and the SouthsideClient music bridge.',
        'AI 模型服务与 SouthsideClient 音乐联动。',
    ],
    'setting_page.group_experimental': ['Experimental', '实验性'],
    'setting_page.group_experimental_desc': [
        'Features in development, including beat detection and visual reactions.',
        '仍在打磨中的功能，包括节拍检测与视觉响应。',
    ],
    'setting_page.debug_mode': ['Debug mode', '调试模式'],
    'setting_page.debug_mode_description': [
        (
            'Enable the F3 debug panel. Starting with the next launch, save startup '
            'timings as PNG and JSON in data/debug/launch.'
        ),
        (
            '允许通过 F3 打开调试面板。下次启动起，将启动阶段耗时以 PNG 和 JSON '
            '保存到 data/debug/launch。'
        ),
    ],
    'setting_page.EQ': ['EQ', '均衡器'],
    'setting_page.reset_eq_curve': ['Reset Curve', '重置曲线'],
    'setting_page.enable_smtc': ['SMTC Service', 'SMTC 服务'],
    'setting_page.enable_smtc_description': [
        'show and control playback in the Windows media overlay',
        '在 Windows 媒体浮出控件中显示并控制播放',
    ],
    'setting_page.afk_secs': ['AFK Timeout (secs)', 'AFK 时长（秒）'],
    'setting_page.afk_secs_desc': [
        'weaken animations after specified seconds of inactivity to save resources',
        '在无操作指定秒数后削弱动画效果，以节省资源',
    ],
    'setting_page.enable_fft_driven_visual_effects': [
        'enable FFT-driven visual effects',
        '启用 FFT 驱动的视觉效果',
    ],
    'setting_page.enable_frequency_graphics': [
        'Enable Frequency Graphics',
        '启用频谱图形',
    ],
    'setting_page.enable_crossfade': ['Enable Crossfade', '启用交叉淡化'],
    'setting_page.crossfade': ['Handoff', '交接'],
    'setting_page.crossfade_easy': ['Handoff', '交接'],
    'setting_page.lyric_handoff': ['Lyric Handoff', '歌词交接'],
    'setting_page.lyric_handoff_easy': ['Seamless Lyrics', '无缝歌词'],
    'setting_page.lyric_handoff_description': [
        'Keep lyrics between songs and preview the next song for continuous scrolling.',
        '保留上一首歌词并追加下一首歌词，让歌词连续滚动交接。',
    ],
    'setting_page.lyric_handoff_description_easy': [
        'Continue scrolling into the next song and preview its lyrics.',
        '歌词顺着滚动到下一首，还能提前查看下一首歌词。',
    ],
    'setting_page.crossfade_settings_description': [
        'Audio and lyric handoff between adjacent songs.',
        '设置相邻歌曲之间的音频和歌词交接。',
    ],
    'setting_page.crossfade_settings_description_easy': [
        'Smooth transitions for music and lyrics.',
        '让歌曲和歌词平滑地衔接到下一首。',
    ],
    'setting_page.enable_crossfade_easy': [
        'Enable Seamless Transition',
        '启用无缝过渡',
    ],
    'setting_page.enable_crossfade_effect': [
        'blend the end of the current song into the next preloaded song',
        '将当前歌曲结尾与下一首预加载歌曲混合播放',
    ],
    'setting_page.enable_crossfade_effect_easy': [
        'make the next song fade in smoothly instead of stopping suddenly',
        '让下一首歌平滑接上，不会突然切断',
    ],
    'setting_page.enable_reverb': ['Enable Reverb', '启用混响'],
    'setting_page.enable_reverb_effect': ['enable reverb effect', '启用混响效果'],
    'setting_page.enable_stereo': ['Enable Stereo', '启用立体声'],
    'setting_page.enable_stereo_effect': ['enable stereo effect', '启用立体声效果'],
    'setting_page.fft': ['FFT', 'FFT'],
    'setting_page.fft_filtering_window_size': [
        'FFT Filtering Window size',
        'FFT 滤波窗口大小',
    ],
    'setting_page.fft_smoothing_factor': ['FFT Smoothing Factor', 'FFT 平滑系数'],
    'setting_page.floating_lyrics_window_controls': [
        'Floating lyrics window controls.',
        '悬浮歌词窗口控制。',
    ],
    'setting_page.floating_lyrics_window_controls_easy': [
        'Show lyrics in a small floating window.',
        '把歌词显示在一个悬浮小窗口里。',
    ],
    'setting_page.frequency_graphics': ['Frequency Graphics', '频谱图形'],
    'setting_page.frequency_visualization_tuning_for_local_and_client_output': [
        'Frequency visualization tuning for local and client output.',
        '本地和客户端输出的频谱可视化调节。',
    ],
    'setting_page.language': ['Language', 'Language(语言)'],
    'setting_page.language_easy': ['Language', '语言'],
    'setting_page.font': ['Font', '字体'],
    'setting_page.font_desc': [
        'Choose a font for the interface and lyrics.',
        '选择界面和歌词使用的字体。',
    ],
    'setting_page.font_search': ['Search fonts', '搜索字体'],
    'setting_page.font_empty': ['No matching fonts', '没有找到匹配的字体'],
    'setting_page.font_reset': ['Restore default', '恢复默认'],
    'setting_page.language_and_application_behavior': [
        'Language and application behavior.',
        '语言和应用行为。',
    ],
    'setting_page.language_and_application_behavior_easy': [
        'Common app preferences.',
        '常用的软件偏好。',
    ],
    'setting_page.larger_value_make_color_of_backgound_nearly_to_image_of_playing_song': [
        'larger value make color of backgound nearly to image of playing song',
        '数值越大，背景颜色越接近正在播放歌曲的封面',
    ],
    'setting_page.larger_value_means_a_more_sudden_change': [
        'larger value means a more sudden change',
        '数值越大变化越突然',
    ],
    'setting_page.larger_value_means_more_intense_changing_only_on_southside_client_side': [
        'larger value means more intense changing(only on SouthsideClient side)',
        '数值越大变化越强（仅 SouthsideClient 侧）',
    ],
    'setting_page.larger_value_means_more_intense_changing_only_on_southside_music_side': [
        'larger value means more intense changing(only on SouthsideMusic side)',
        '数值越大变化越强（仅 SouthsideMusic 侧）',
    ],
    'setting_page.larger_value_means_more_smoothing': [
        'larger value means more smoothing',
        '数值越大越平滑',
    ],
    'setting_page.live_playback_volume_in_db': [
        'live playback volume in db',
        '实时播放音量(db)',
    ],
    'setting_page.loudness': ['Loudness', '响度'],
    'setting_page.animations': ['Animations', '动画'],
    'setting_page.lyrics_smooth_factor': ['Lyrics Smooth Factor', '歌词平滑系数'],
    'setting_page.move_the_desktop_lyrics_window_back_to_the_origin': [
        'move the desktop lyrics window back to the origin',
        '将桌面歌词窗口移回初始位置',
    ],
    'setting_page.need_restart': ['Need Restart', '需要重启'],
    'setting_page.output_device': ['Output Device', '输出设备'],
    'setting_page.output_device_easy': ['Play Sound Through', '声音从哪里播放'],
    'setting_page.play_method.play_in_order': ['Play in order', '顺序播放'],
    'setting_page.play_method.repeat_list': ['Repeat list', '列表循环'],
    'setting_page.play_method.repeat_one': ['Repeat one', '单曲循环'],
    'setting_page.play_method.shuffle': ['Shuffle', '随机播放'],
    'setting_page.play_order': ['Play order', '播放顺序'],
    'setting_page.play_order_easy': ['Song Order', '歌曲播放方式'],
    'setting_page.pitch_shift_in_semitones': [
        'pitch shift in semitones',
        '按半音调整音调',
    ],
    'setting_page.playback_order_stereo_output_speed_and_skip_behavior': [
        'Playback order, output device, speed and skip behavior.',
        '播放顺序、输出设备、速度和跳过行为。',
    ],
    'setting_page.playback_order_stereo_output_speed_and_skip_behavior_easy': [
        'Everyday playback preferences.',
        '日常听歌设置。',
    ],
    'setting_page.crossfade_time': ['Crossfade Time', '交叉淡化时长'],
    'setting_page.crossfade_time_description': [
        'seconds used for mixing two adjacent songs',
        '两首相邻歌曲混合播放的秒数',
    ],
    'setting_page.crossfade_strength': ['Crossfade Strength', '交叉淡化强度'],
    'setting_page.crossfade_strength_description': [
        'larger value makes the transition start earlier and blend more strongly',
        '数值越大，过渡越早开始且混合感越强',
    ],
    'setting_page.crossfade_curve': ['Crossfade Curve', '淡化曲线'],
    'setting_page.crossfade_curve_description': [
        'choose the amplitude curve used during the transition',
        '选择过渡期间使用的振幅曲线',
    ],
    'setting_page.crossfade_max_duration': [
        'Maximum Crossfade Duration',
        '最大淡化时长',
    ],
    'setting_page.crossfade_max_duration_description': [
        'cap automatically selected crossfade duration in seconds',
        '限制自动选择的交叉淡化最大秒数',
    ],
    'setting_page.crossfade_bpm_window': [
        'BPM Analysis Window',
        'BPM 分析窗口',
    ],
    'setting_page.crossfade_bpm_window_description': [
        'seconds of audio used for BPM detection',
        '用于 BPM 检测的音频秒数',
    ],
    'setting_page.crossfade_tempo_match': [
        'Match Crossfade Tempo',
        '匹配交叉淡化速度',
    ],
    'setting_page.crossfade_tempo_match_description': [
        'align beats and ease small tempo differences when both tracks have a clear pulse',
        '两首歌的节拍都清晰时对齐鼓点，只微调接近的速度',
    ],
    'setting_page.crossfade_use_beat_this': [
        'Use Beat This! output for beat alignment',
        '使用 Beat This! 输出进行节拍对齐',
    ],
    'setting_page.crossfade_use_beat_this_description': [
        'With beat detection and tempo matching enabled, align the first beat of each bar when possible. Otherwise use the audio waveform.',
        '需开启节拍检测和匹配交叉淡化速度。优先对齐两首歌的小节第一拍，缺少拍点时按波形估拍。',
    ],
    'setting_page.crossfade_agc': [
        'Crossfade Gain Compensation',
        '交叉淡化增益补偿',
    ],
    'setting_page.crossfade_agc_description': [
        'smooth local volume dips and swells without boosting the entire transition',
        '只修正交接处的音量起伏，不整体放大过渡段',
    ],
    'setting_page.playback_pitch': ['Playback Pitch', '播放音调'],
    'setting_page.playback_speed': ['Playback Speed', '播放速度'],
    'setting_page.playback_speed_easy': ['Playback Speed', '播放速度'],
    'setting_page.playing': ['Playing', '播放'],
    'setting_page.playback': ['Playback', '播放'],
    'setting_page.playback_easy': ['Playback', '播放'],
    'setting_page.playback_effects': ['Playback Effects', '播放效果'],
    'setting_page.playback_effects_easy': ['Playback Effects', '播放效果'],
    'setting_page.playback_effects_description': [
        'Stereo width and reverb for local playback.',
        '本机播放的立体声宽度与混响。',
    ],
    'setting_page.playback_effects_description_easy': [
        'Make the sound wider or add a little reverb.',
        '让声音更宽广，或者加上一点混响。',
    ],
    'setting_page.playing_easy': ['Playback', '听歌'],
    'setting_page.llm': ['LLM', 'LLM'],
    'setting_page.llm_provider_model_and_authentication': [
        'OpenAI-compatible provider, model and authentication.',
        'OpenAI 兼容服务、模型和认证配置。',
    ],
    'setting_page.llm_base_url': ['Base URL', 'Base URL'],
    'setting_page.openai_compatible_base_url': [
        'OpenAI-compatible API base URL',
        'OpenAI 兼容 API Base URL',
    ],
    'setting_page.llm_api_key': ['Api Key', 'Api Key'],
    'setting_page.llm_api_key_stored_encrypted': [
        'stored encrypted in config.json',
        '加密存储在 config.json 中',
    ],
    'setting_page.llm_model': ['Model', 'Model'],
    'setting_page.select_model_after_refreshing_models': [
        'select a model after refreshing the model list',
        '刷新模型列表后选择模型',
    ],
    'setting_page.refresh_models': ['Refresh Models', '刷新模型'],
    'setting_page.llm_refresh_models': ['Refresh model list', '刷新模型列表'],
    'setting_page.fetch_models_from_the_configured_base_url': [
        'fetch models from the configured Base URL',
        '从当前 Base URL 获取模型列表',
    ],
    'setting_page.llm_models_refresh_failed': [
        'Failed to fetch models',
        '获取模型列表失败',
    ],
    'setting_page.llm_base_url_required': ['Base URL is required', 'Base URL 不能为空'],
    'setting_page.llm_models_refreshed': ['Models refreshed', '模型已刷新'],
    'setting_page.loaded_model_count': [
        'Loaded {count} model(s)',
        '已加载 {count} 个模型',
    ],
    'setting_page.add_provider': ['Add Provider', '添加提供商'],
    'setting_page.provider_model_count': ['{count} Model(s)', '{count} 个模型'],
    'setting_page.edit': ['Edit', '编辑'],
    'setting_page.delete': ['Delete', '删除'],
    'setting_page.provider_name': ['Provider Name', '供应商名称'],
    'setting_page.api_format': ['API Format', 'API 格式'],
    'setting_page.fetch_models': ['Fetch Models', '获取模型列表'],
    'setting_page.model_id': ['Model ID', 'Model ID'],
    'setting_page.display_name': ['Display Name', '显示名称'],
    'setting_page.add_model_mapping': ['Add', '添加'],
    'setting_page.cancel': ['Cancel', '取消'],
    'setting_page.add': ['Add', '添加'],
    'setting_page.save': ['Save', '保存'],
    'setting_page.provider_name_required': [
        'Provider name is required',
        '供应商名称不能为空',
    ],
    'setting_page.provider_name_duplicated': [
        'Provider name already exists',
        '供应商名称已存在',
    ],
    'setting_page.model_mapping_required': [
        'Model ID and display name are required',
        'Model ID 和显示名称不能为空',
    ],
    'setting_page.model_mapping_duplicated': [
        'Model ID or display name is duplicated',
        'Model ID 或显示名称重复',
    ],
    'setting_page.range_60_quietest_0_loudest_recommend_16_18_youtube_14_lufs_netflix_27': [
        'Range: '
        '-60(quietest)~0(loudest)\n'
        'Recommend: '
        '-16~-18\n'
        'Youtube: '
        '-14 '
        'LUFS\n'
        'Netflix: '
        '-27 '
        'LUFS\n'
        'TikTok '
        '/ '
        'Instagram '
        'Reels: '
        '-13 '
        'LUFS\n'
        'Apple '
        'Music '
        '(Video): '
        '-16 '
        'LUFS\n'
        'Spotify '
        '(Video): '
        '-14 '
        'LUFS '
        '/ '
        '-16 '
        'LUFS',
        '范围：-60（最安静）~0（最响）\n'
        '推荐：-16~-18\n'
        'YouTube：-14 '
        'LUFS\n'
        'Netflix：-27 '
        'LUFS\n'
        'TikTok '
        '/ '
        'Instagram '
        'Reels：-13 '
        'LUFS\n'
        'Apple '
        'Music（视频）：-16 '
        'LUFS\n'
        'Spotify（视频）：-14 '
        'LUFS '
        '/ '
        '-16 '
        'LUFS',
    ],
    'setting_page.reference': ['Reference', '参考'],
    'setting_page.remain_time_to_skip': ['Remain time to Skip', '跳过检测剩余时间'],
    'setting_page.reset_position': ['Reset Position', '重置位置'],
    'setting_page.reset_position_easy': [
        'Move Back to Default Position',
        '移回默认位置',
    ],
    'setting_page.restart_the_application_to_apply_the_new_lufs': [
        'Restart the application to apply the new LUFS',
        '重启应用以应用新的 LUFS',
    ],
    'setting_page.apply_loudness_desc': [
        'apply new loudness immediately',
        '立即应用新的响度',
    ],
    'setting_page.reverb_intensity': ['Reverb Intensity', '混响强度'],
    'setting_page.show_lyrics_in_a_floating_always_on_top_window': [
        'show lyrics in a floating always-on-top window',
        '在置顶悬浮窗口中显示歌词',
    ],
    'setting_page.show_lyrics_in_a_floating_always_on_top_window_easy': [
        'show lyrics above other windows',
        '在其他窗口上方显示歌词',
    ],
    'setting_page.skip_the_no_sound_section_when_song_ends': [
        'Skip the no sound section when song ends',
        '歌曲结尾时跳过无声片段',
    ],
    'setting_page.skip_the_no_sound_section_when_song_ends_easy': [
        'skip long silence at the end of a song',
        '自动跳过歌曲末尾的空白',
    ],
    'setting_page.skip_threshold': ['Skip Threshold', '跳过阈值'],
    'setting_page.smaller_value_means_a_more_bounce_effect': [
        'smaller value means a more bounce effect',
        '数值越小弹性效果越明显',
    ],
    'setting_page.smart_skip': ['Smart Skip', '智能跳过'],
    'setting_page.smart_skip_easy': ['Skip Silence', '跳过空白'],
    'setting_page.animations_desc': [
        'Controls for the animations.',
        '动画的控制。',
    ],
    'setting_page.lyrics_animation_type': ['Lyrics Animation Type', '歌词动画类型'],
    'setting_page.lyrics_animation_type_desc': [
        'decides motion of lyrics',
        '决定歌词的运动',
    ],
    'setting_page.southside_client_side_fft_multiple_factor': [
        'SouthsideClient side FFT Multiple Factor',
        'SouthsideClient 侧 FFT 放大系数',
    ],
    'setting_page.southside_client_websocket_status_and_controls': [
        'SouthsideClient websocket status and controls.',
        'SouthsideClient WebSocket 状态和控制。',
    ],
    'setting_page.southside_music_side_fft_multiple_factor': [
        'SouthsideMusic side FFT Multiple Factor',
        'SouthsideMusic 侧 FFT 放大系数',
    ],
    'setting_page.speed_of_playing': ['speed of playing', '播放速度'],
    'setting_page.speed_of_playing_easy': [
        'make songs play faster or slower',
        '让歌曲播放得更快或更慢',
    ],
    'setting_page.start_detecting_volume_during_the_remaining_specified_seconds': [
        'start detecting volume during the remaining specified seconds',
        '在剩余指定秒数内开始检测音量',
    ],
    'setting_page.stereo_haas_index_ms': [
        'Stereo Haas Index (ms)',
        '立体声 Haas 延迟(ms)',
    ],
    'setting_page.target_lufs': ['Target LUFS', '目标 LUFS'],
    'setting_page.target_lufs_value': ['Target LUFS: ', '目标 LUFS: '],
    'setting_page.target_volume_normalization_for_playback': [
        'Target volume normalization for playback.',
        '播放目标响度标准化。',
    ],
    'setting_page.the_device_to_output_audio': [
        'the device to output audio',
        '音频输出设备',
    ],
    'setting_page.the_device_to_output_audio_easy': [
        'choose speakers or headphones',
        '选择音箱、耳机或其他播放设备',
    ],
    'setting_page.the_order_of_play': ['the order of play', '播放顺序'],
    'setting_page.the_order_of_play_easy': [
        'choose how songs move to the next one',
        '选择歌曲按什么顺序继续播放',
    ],
    'setting_page.the_threshold_of_the_skip': [
        'the threshold of the skip',
        '跳过检测阈值',
    ],
    'setting_page.theme_sensitive_background_mixing': [
        'Theme-sensitive background mixing.',
        '随主题变化的背景混合。',
    ],
    'setting_page.theme_sensitive_background_mixing_easy': [
        'Adjust how much the song cover affects the window color.',
        '调节窗口背景受歌曲封面影响的程度。',
    ],
    'setting_page.try_connect': ['Try connect', '尝试连接'],
    'setting_page.sent_size': ['Sent', '已发送'],
    'setting_page.received_size': ['Received', '已接收'],
    'setting_page.latency': ['Latency', '延迟'],
    'setting_page.window': ['Window', '窗口'],
    'setting_page.window_easy': ['Appearance', '外观'],
    'setting_page.window_background_mix_ratio': [
        'Window Background Mix Ratio',
        '窗口背景混合比例',
    ],
    'setting_page.window_background_mix_ratio_easy': [
        'Cover Color Strength',
        '封面颜色强度',
    ],
    'setting_page.download_concurrent_threads': [
        'Download Concurrent Threads',
        '下载并发线程数',
    ],
    'setting_page.download_concurrent_threads_description': [
        'the number of threads that launch when download(larger is NOT better)',
        '下载时启动的线程数量(并不是越大越好)',
    ],
    'setting_page.fft_buffer_seconds': [
        'FFT Normalization Peak-Hold Duration (Seconds)',
        'FFT 归一化峰值保持时长（秒）',
    ],
    'setting_page.fft_buffer_seconds_desc': [
        'How long recent peak amplitudes are retained for normalization. Longer durations make the display adapt more slowly when the peak level drops.',
        '用于归一化的近期峰值保留时长。时长越长，频谱对峰值下降的适应越慢。',
    ],
    'setting_page.expand_section': ['Expand section', '展开设置'],
    'setting_page.collapse_section': ['Collapse section', '收起设置'],
    'setting_page.whisper': ['Whisper lyrics recognition', 'Whisper歌词识别'],
    'setting_page.whisper_description': [
        'Recognize word-by-word lyrics locally with Whisper.',
        '使用 Whisper 在本地识别逐字歌词。',
    ],
    'setting_page.whisper_enabled': ['Enable Whisper lyrics', '启用 Whisper 歌词'],
    'setting_page.whisper_enabled_description': [
        'Install the runtime and selected model first. Recognition runs locally and replaces online lyrics while enabled.',
        '请先安装运行时和所选模型。启用后在本地识别歌词，替代在线歌词。',
    ],
    'setting_page.whisper_installation': ['Local installation', '本地安装'],
    'setting_page.whisper_hardware': ['Hardware information', '硬件信息'],
    'setting_page.whisper_hardware_value': [
        'Hardware information: {description}',
        '硬件信息：{description}',
    ],
    'setting_page.whisper_runtime': ['Recommended ONNX runtime', '推荐 ONNX 运行时'],
    'setting_page.whisper_runtime_value': [
        'Recommended ONNX runtime: {runtime}',
        '推荐 ONNX 运行时：{runtime}',
    ],
    'setting_page.whisper_model': ['Whisper model', 'Whisper 模型'],
    'setting_page.whisper_model_auto': [
        'Auto (recommended: {model})',
        '自动（推荐：{model}）',
    ],
    'setting_page.whisper_model_installed': ['{model} · Installed', '{model} · 已安装'],
    'setting_page.whisper_model_size': [
        '{model} · Download: {size} MB · Recommended RAM: {ram} GB',
        '{model} · 下载大小：{size} MB · 推荐内存：{ram} GB',
    ],
    'setting_page.whisper_install_required': [
        'The runtime or selected model is not installed yet.',
        '运行时或所选模型尚未安装。',
    ],
    'setting_page.install_waiting': [
        'Waiting for another installation · {percent}%',
        '正在排队，等待其他安装完成 · {percent}%',
    ],
    'setting_page.install_queue_timeout': [
        'Another installation is still running. Retry after it finishes.',
        '排队已超过 5 分钟。请等其他安装完成后重试。',
    ],
    'setting_page.install_silent': [
        'No new progress for 30 seconds. Check the last step and network or disk activity.',
        '已连续 30 秒没有新进度。请查看上一步，并检查网络或磁盘是否仍有活动。',
    ],
    'setting_page.install_pip_timeout': [
        'No pip output for 5 minutes. Check the network and free disk space, then retry.',
        '依赖安装连续 5 分钟没有新输出，已停止。请检查网络和磁盘空间后重试。',
    ],
    'setting_page.install_pip_limit': [
        'Dependency installation exceeded one hour. Please retry.',
        '依赖安装已超过一小时，请重试。',
    ],
    'setting_page.model_proxy': ['Model download proxy', '模型下载代理'],
    'setting_page.model_proxy_description': [
        'Only for ONNX Runtime, Whisper, Beat This and their dependencies. For Shadowsocks, select SOCKS5 and enter the local listening address and port.',
        '仅用于 ONNX Runtime、Whisper、Beat This 和相关依赖。使用 Shadowsocks 时，选择 SOCKS5 并填写本地监听地址和端口。',
    ],
    'setting_page.proxy_auto': ['System (automatic)', '跟随系统（自动）'],
    'setting_page.proxy_test': ['Test connection', '测试连接'],
    'setting_page.proxy_testing': [
        'Testing PyPI and Hugging Face…',
        '正在测试 PyPI、依赖文件站和 Hugging Face…',
    ],
    'setting_page.proxy_direct': ['Direct', '直连'],
    'setting_page.proxy_result': ['{result}', '{result}'],
    'setting_page.proxy_auto_hint': [
        'If the test shows Direct, select the local proxy manually.',
        '如果测试显示直连，可以手动选择本地代理。',
    ],
    'setting_page.proxy_manual_hint': [
        'Use the local port shown in your proxy app. Test before installing.',
        '端口以代理软件显示的本地端口为准。建议先测试连接，再安装。',
    ],
    'setting_page.proxy_invalid': [
        'Enter a host and port, e.g. 127.0.0.1:1080. Do not enter passwords.',
        '请填写地址和端口，例如 127.0.0.1:1080，不要填写密码。',
    ],
    'setting_page.transfer_file': ['Current file', '当前文件进度'],
    'setting_page.transfer_speed': ['Average speed', '平均下载速度'],
    'setting_page.transfer_eta': ['File ETA', '本文件预计剩余'],
    'setting_page.transfer_elapsed': ['Elapsed {duration}', '已用时 {duration}'],
    'setting_page.transfer_start': ['Downloading {filename}', '开始下载 {filename}'],
    'setting_page.whisper_install': ['Install runtime and model', '安装运行时和模型'],
    'setting_page.whisper_installing': ['Installing…', '正在安装…'],
    'setting_page.whisper_installed': ['Installed', '已安装'],
    'setting_page.whisper_ready': ['Whisper is ready', 'Whisper 已就绪'],
    'setting_page.whisper_retry': ['Retry installation', '重试安装'],
    'setting_page.whisper_install_failed': [
        'Installation failed: {error}',
        '安装失败：{error}',
    ],
    'setting_page.whisper_install_incomplete': [
        'Runtime or model validation did not complete. Retry installation.',
        '运行时或模型校验未完成，请重试安装。',
    ],
    'setting_page.whisper_progress': [
        '{message} · {percent}%',
        '{message} · {percent}%',
    ],
    'setting_page.whisper_progress_runtime_download': [
        'Downloading runtime installer · {percent}%',
        '正在下载运行时安装程序 · {percent}%',
    ],
    'setting_page.whisper_progress_dependencies': [
        'Installing ONNX Runtime and Whisper dependencies · {percent}%',
        '正在安装 ONNX 运行时和 Whisper 依赖 · {percent}%',
    ],
    'setting_page.whisper_progress_runtime_check': [
        'Checking local runtime · {percent}%',
        '正在检查本地运行时 · {percent}%',
    ],
    'setting_page.whisper_progress_model_check': [
        'Checking Whisper model · {percent}%',
        '正在检查 Whisper 模型 · {percent}%',
    ],
    'setting_page.whisper_progress_ready': [
        'Whisper is ready · {percent}%',
        'Whisper 已就绪 · {percent}%',
    ],
    'setting_page.whisper_progress_model_download': [
        'Downloading Whisper {model} · {percent}%',
        '正在下载 Whisper {model} · {percent}%',
    ],
    'setting_page.whisper_progress_model_file': [
        'Downloading Whisper {model}: {filename} · {percent}%',
        '正在下载 Whisper {model}：{filename} · {percent}%',
    ],
    'setting_page.whisper_progress_runtime_ready': [
        'ONNX Runtime is ready · {percent}%',
        'ONNX 运行时已就绪 · {percent}%',
    ],
    'setting_page.onnx_runtime': ['ONNX Runtime', 'ONNX 运行时'],
    'setting_page.onnx_runtime_description': [
        'Shared runtime used by Whisper and Beat This!.',
        '供 Whisper 与 Beat This! 共用的运行时。',
    ],
    'setting_page.onnx_runtime_installation': [
        'Shared runtime installation',
        '共享运行时安装',
    ],
    'setting_page.onnx_runtime_hardware': ['Hardware information', '硬件信息'],
    'setting_page.onnx_runtime_hardware_value': [
        'Hardware information: {description}',
        '硬件信息：{description}',
    ],
    'setting_page.onnx_runtime_runtime': ['Selected runtime', '选择的运行时'],
    'setting_page.onnx_runtime_runtime_value': [
        'Runtime: {runtime}',
        '运行时：{runtime}',
    ],
    'setting_page.onnx_runtime_status_ready': [
        'ONNX Runtime is ready',
        'ONNX 运行时已就绪',
    ],
    'setting_page.onnx_runtime_status_required': [
        'The shared ONNX Runtime is not installed yet.',
        '共享 ONNX 运行时尚未安装。',
    ],
    'setting_page.onnx_runtime_install': [
        'Install ONNX Runtime',
        '安装 ONNX Runtime',
    ],
    'setting_page.onnx_runtime_installing': ['Installing…', '正在安装…'],
    'setting_page.onnx_runtime_installed': ['Installed', '已安装'],
    'setting_page.onnx_runtime_retry': ['Retry installation', '重试安装'],
    'setting_page.onnx_runtime_install_failed': [
        'Installation failed: {error}',
        '安装失败：{error}',
    ],
    'setting_page.onnx_runtime_install_incomplete': [
        'Runtime validation did not complete. Retry installation.',
        '运行时校验未完成，请重试安装。',
    ],
    'setting_page.onnx_runtime_progress': [
        '{message} · {percent}%',
        '{message} · {percent}%',
    ],
    'setting_page.onnx_runtime_progress_download': [
        'Downloading runtime installer · {percent}%',
        '正在下载运行时安装程序 · {percent}%',
    ],
    'setting_page.onnx_runtime_progress_install': [
        'Installing ONNX Runtime · {percent}%',
        '正在安装 ONNX Runtime · {percent}%',
    ],
    'setting_page.onnx_runtime_progress_check': [
        'Checking ONNX Runtime · {percent}%',
        '正在检查 ONNX Runtime · {percent}%',
    ],
    'setting_page.onnx_runtime_progress_ready': [
        'ONNX Runtime is ready · {percent}%',
        'ONNX Runtime 已就绪 · {percent}%',
    ],
    'setting_page.beat_this_installation': [
        'Beat This! installation',
        'Beat This! 安装',
    ],
    'setting_page.beat_this_hardware': ['Hardware information', '硬件信息'],
    'setting_page.beat_this_hardware_value': [
        'Hardware information: {description}',
        '硬件信息：{description}',
    ],
    'setting_page.beat_this_runtime': ['Shared ONNX runtime', '共享 ONNX 运行时'],
    'setting_page.beat_this_runtime_value': [
        'Shared ONNX runtime: {runtime}',
        '共享 ONNX 运行时：{runtime}',
    ],
    'setting_page.beat_this_model': ['Beat This! model', 'Beat This! 模型'],
    'setting_page.beat_this_model_auto': [
        'Auto (recommended: {model})',
        '自动（推荐：{model}）',
    ],
    'setting_page.beat_this_model_installed': [
        '{model} · Installed',
        '{model} · 已安装',
    ],
    'setting_page.beat_this_model_final0': ['Final0 · Full', 'Final0 · 完整版'],
    'setting_page.beat_this_model_small0': ['Small0 · Light', 'Small0 · 轻量版'],
    'setting_page.beat_this_model_info': [
        '{model} · Download: {size} MB · Recommended RAM: {ram} GB · Speed: {speed} · Quality: {quality}',
        '{model} · 下载大小：{size} MB · 推荐内存：{ram} GB · 速度：{speed} · 质量：{quality}',
    ],
    'setting_page.beat_this_speed_fast': ['Fast', '快'],
    'setting_page.beat_this_speed_medium': ['Medium', '中等'],
    'setting_page.beat_this_quality_good': ['Good', '良好'],
    'setting_page.beat_this_quality_high': ['High', '高'],
    'setting_page.beat_this_install_required': [
        'The runtime or selected model is not installed yet.',
        '运行时或所选模型尚未安装。',
    ],
    'setting_page.beat_this_install': [
        'Install runtime and model',
        '安装运行时和模型',
    ],
    'setting_page.beat_this_installing': ['Installing…', '正在安装…'],
    'setting_page.beat_this_installed': ['Installed', '已安装'],
    'setting_page.beat_this_ready': ['Beat This! is ready', 'Beat This! 已就绪'],
    'setting_page.beat_this_retry': ['Retry installation', '重试安装'],
    'setting_page.beat_this_install_failed': [
        'Installation failed: {error}',
        '安装失败：{error}',
    ],
    'setting_page.beat_this_install_incomplete': [
        'Model validation did not complete. Retry installation.',
        '模型校验未完成，请重试安装。',
    ],
    'setting_page.beat_this_progress': [
        '{message} · {percent}%',
        '{message} · {percent}%',
    ],
    'setting_page.beat_this_progress_model_download': [
        'Downloading Beat This model · {percent}%',
        '正在下载 Beat This 模型 · {percent}%',
    ],
    'setting_page.beat_this_progress_model_check': [
        'Checking Beat This model · {percent}%',
        '正在检查 Beat This 模型 · {percent}%',
    ],
    'setting_page.beat_this_progress_ready': [
        'Beat This! is ready · {percent}%',
        'Beat This! 已就绪 · {percent}%',
    ],
    'setting_page.beat_detection': [
        'Enable Beat This! beat detection',
        '启用 Beat This! 节拍检测',
    ],
    'setting_page.beat_detection_description': [
        'Install the runtime and model first. Beat This! detects beats in the background for visual effects, diagnostics and crossfades.',
        '请先安装运行时和模型。Beat This! 会在后台检测节拍，供视觉效果、调试窗口和交叉淡化使用。',
    ],
    'setting_page.ws_lyrics_interval_title': ['Lyrics Send Interval', '歌词发送间隔'],
    'setting_page.ws_lyrics_interval_desc': [
        'The interval between send a lyrics information to Southside Legacy',
        '向 Southside Legacy 发送歌词信息的间隔',
    ],
    'setting_page.ws_fft_interval_title': ['FFT Send Interval', 'FFT 发送间隔'],
    'setting_page.ws_fft_interval_desc': [
        'The interval between send FFT information to Southside Legacy',
        '向 Southside Legacy 发送 FFT 信息的间隔',
    ],
    'setting_page.ws_interval_tip': [
        "Notice: shorter interval can cuase CPU too busy, make your other applications lagging or make SouthsideMusic's itself busy",
        '注意：间隔过短可能导致 CPU 占用过高，使其他应用程序卡顿，或使 SouthsideMusic 本身运行繁忙',
    ],
    'setting_page.fft_size': ['FFT Sampling Size', 'FFT 采样大小'],
    'setting_page.fft_size_desc': [
        'larger value makes more data points on',
        '更大的值代表更密集的数据点',
    ],
    'setting_page.beat': ['Beat This! beat detection', 'Beat This! 节拍检测'],
    'setting_page.beat_description': [
        'Detect beats and downbeats locally with the Beat This! model.',
        '使用 Beat This! 模型在本地检测节拍与重拍（downbeat）。',
    ],
    'setting_page.beat_effects': ['Beat visual effects', '节拍视觉特效'],
    'setting_page.beat_effects_description': [
        'Visual effects driven by the Beat This! visual intensity curve. Each effect has its own switch and parameters.',
        '由 Beat This! 视觉效果强度曲线驱动的视觉特效。每个特效都有独立开关和参数。',
    ],
    'setting_page.beat_effect_bg_flash': [
        'Background flash white',
        '背景颜色闪白',
    ],
    'setting_page.beat_effect_bg_flash_description': [
        'Flash the window background white on beats. Louder beats and downbeats flash stronger.',
        '在拍点上让窗口背景闪白，吵度越高的拍和重拍闪得越亮。',
    ],
    'setting_page.beat_effect_bg_flash_intensity': [
        'Flash intensity',
        '闪白强度',
    ],
    'setting_page.beat_effect_bg_flash_intensity_description': [
        'Maximum whiteness of the background flash, from 0 to 1.',
        '背景闪白时的最大白度，范围 0 到 1。',
    ],
    'setting_page.beat_effect_wave': ['Beat ripple', '节拍涟漪'],
    'setting_page.beat_effect_wave_description': [
        'Each beat sends a ripple from the current word or line, moving and tilting nearby controls.',
        '每一拍从正在唱的词或当前歌词行向外扩散，带动播放页的封面、文字和按钮轻轻偏转，再弹回原位。',
    ],
    'setting_page.beat_effect_wave_intensity': ['Ripple strength', '涟漪强度'],
    'setting_page.beat_effect_wave_intensity_description': [
        'Adjust how far controls move and tilt with each beat.',
        '调整控件随节拍移动和旋转的幅度。',
    ],
    'setting_page.beat_effect_wave_bounce': ['Ripple rebound', '涟漪回弹程度'],
    'setting_page.beat_effect_wave_bounce_description': [
        'Adjust how much controls bounce on return. Set to 0 for a smooth return or 1 for the strongest rebound.',
        '控制回位时的摆动幅度。0 平稳归位，1 回弹最明显。',
    ],
    'setting_page.beat_effect_wave_stiffness': ['Spring stiffness', '弹簧强度'],
    'setting_page.beat_effect_wave_stiffness_description': [
        'Set how quickly the ripple settles. Higher values pull controls back faster. The default is 1.',
        '控制节拍涟漪的回位速度。数值越高，控件归位越快，默认值为 1。',
    ],
    'setting_page.fft_min_frequency_hz': [
        'Visual Range Low (Hz)',
        '可视化低频下限（Hz）',
    ],
    'setting_page.fft_min_frequency_hz_description': [
        'Lowest frequency drawn in the spectrum.',
        '频谱图显示的最低频率。',
    ],
    'setting_page.fft_max_frequency_hz': [
        'Visual Range High (Hz)',
        '可视化高频上限（Hz）',
    ],
    'setting_page.fft_max_frequency_hz_description': [
        'Highest frequency drawn in the spectrum.',
        '频谱图显示的最高频率。',
    ],
    'setting_page.desktop_lyrics_anchor': ['Lyrics Position', '歌词位置'],
    'setting_page.desktop_lyrics_anchor_easy': ['Where the Lyrics Are', '歌词放在哪里'],
    'setting_page.desktop_lyrics_anchor_description': [
        'Pin the window to the top center of the screen, or keep it free to drag.',
        '把窗口固定在屏幕顶部居中，或者保持自由拖动。',
    ],
    'setting_page.desktop_lyrics_anchor_description_easy': [
        'keep the window centered at the top of your screen, or drag it anywhere',
        '让窗口固定在屏幕顶部居中，或者随手拖到任意位置',
    ],
    'setting_page.desktop_lyrics_anchor_top_center': ['Top Center', '屏幕顶部居中'],
    'setting_page.desktop_lyrics_anchor_normal': ['Free', '自由拖动'],
    'setting_page.notice': ['Notice', '注意'],
    'setting_page.crossfade_strength_easy': ['Transition Strength', '过渡强度'],
    'setting_page.crossfade_strength_description_easy': [
        'how much the two songs overlap',
        '两首歌重叠的程度',
    ],
    'setting_page.enable_stereo_easy': ['Wider Sound', '声音更宽广'],
    'setting_page.enable_stereo_effect_easy': [
        'spread the sound a bit left and right',
        '让左右声道稍微拉开一点',
    ],
    'setting_page.enable_reverb_easy': ['Add Reverb', '添加混响'],
    'setting_page.enable_reverb_effect_easy': [
        'add a little room echo to the sound',
        '给声音加上一点空间回响',
    ],
    'song_card.add_to': ['Add to ...', '添加到...'],
    'song_card.add_to_folder': ['Add to Folder', '添加到文件夹'],
    'song_card.added': ['Added', '已添加'],
    'song_card.added_song_name_to_cloud_playlist_folder_name': [
        "Added {song_name} to cloud playlist '{folder_name}'",
        "已将 {song_name} 添加到云端歌单 '{folder_name}'",
    ],
    'song_card.added_song_name_to_folder_name': [
        "Added {song_name} to '{folder_name}'",
        "已将 {song_name} 添加到 '{folder_name}'",
    ],
    'song_card.already_saved': ['Already saved', '已保存'],
    'song_card.cloud': ['Cloud', '云端'],
    'song_card.create_new_folder': ['Create New Folder...', '新建文件夹...'],
    'song_card.create_new_folder_2': ['Create New Folder', '新建文件夹'],
    'song_card.export': ['Export', '导出'],
    'song_card.export_song': ['Export song', '导出歌曲'],
    'song_card.exported_song_song_name': [
        'Exported song {song_name}',
        '已导出歌曲 {song_name}',
    ],
    'song_card.failed_to_load': ['Failed to load', '加载失败'],
    'song_card.favorited': ['Favorited', '已收藏'],
    'song_card.folder_folder_name_may_have_been_removed': [
        "Folder '{folder_name}' may have been removed",
        "文件夹 '{folder_name}' 可能已被删除",
    ],
    'song_card.folder_not_found': ['Folder not found', '未找到文件夹'],
    'song_card.loading': ['Loading...', '加载中...'],
    'song_card.local': ['Local', '本地'],
    'song_card.my_first_folder': ['My first folder', '我的第一个文件夹'],
    'song_card.please_re_login_to_perform_this_action': [
        'Please re-login to perform this action',
        '请重新登录后再执行此操作',
    ],
    'song_card.remove': ['Remove', '移除'],
    'song_card.repeat': ['Repeat', '重复'],
    'song_card.session_expired': ['Session expired', '会话已过期'],
    'song_card.song_files_mp3_m4a_flac_wav_ogg_opus': [
        'Song Files (*.mp3, *.m4a, *.flac, *.wav, *.ogg, *.opus)',
        '歌曲文件 (*.mp3, *.m4a, *.flac, *.wav, *.ogg, *.opus)',
    ],
    'song_card.song_song_name_has_been_added_to_folder_name': [
        'Song {song_name} has been added to {folder_name}',
        '歌曲 {song_name} 已添加到 {folder_name}',
    ],
    'song_card.this_song_is_already_in_all_folders': [
        'This song is already in all folders',
        '这首歌已在所有文件夹中',
    ],
    'song_card.played_times': ['times', '次'],
    'song_export.exporting': [
        'Exporting with playback effects',
        '正在应用播放效果导出',
    ],
    'song_export.original': ['Keep original file', '原文件导出'],
    'song_export.question': [
        'Apply the playback effects in settings (speed, pitch, stereo, reverb, equalizer) to the exported file?',
        '是否附带设置里的播放效果（速度、音调、立体声、混响、均衡器）导出？',
    ],
    'song_export.time_status': ['{current} s / {total} s', '{current} 秒 / {total} 秒'],
    'song_export.title': ['Export playback effects', '播放效果导出'],
    'song_export.with_effects': ['Export with effects', '附带效果导出'],
    'playing_controller.crossfading_tip': ['Crossfading', '正在交叉淡化'],
    'playing_controller.crossfading_tip_easy': [
        'Seamless Transition',
        '无缝过渡中',
    ],
    'comments_page.title': ['Comments', '评论'],
    'comments_page.say_sth': ['Say something...', '说点什么...'],
    'quality_dialog.null_song': ["There's no any song...", '还没有任何歌曲...'],
    'quality_display.96000': ['Standard', '标准'],
    'quality_display.128000': ['Standard', '标准'],
    'quality_display.192000': ['High', '高'],
    'quality_display.320000': ['Extra High', '极高'],
    'quality_display.999000': ['Lossless', '无损'],
    'quality_display.1900000': ['Hi-Res', 'Hi-Res 高解析'],
    'quality_display.1999000': ['Hi-Res', 'Hi-Res 高解析'],
    'quality_display.2999000': ['Dolby Atmos', 'Dolby Atmos 杜比全景声'],
    'quality_display.3999000': ['Surround Audio', '沉浸环绕声 Surround Audio'],
    'quality_display.4999000': ['Master', '超清母带 Master'],
    'quality_display.5999000': ['Hi-Def Vivid', '高清臻音'],
    'quality_display.6999000': ['Immersive Auto Vivid', '臻音全景声 Auto Vivid'],
    'quality_dialog.switch_title': ['Quality Switch', '音质切换'],
    'quality_dialog.switch_content': ['Switching to {quality}', '正在切换到 {quality}'],
    'quality_dialog.p_title': ['Qualities', '音质'],
    'quality_dialog.failed': ['Switch Failed', '切换失败'],
    'quality_dialog.failed_content': [
        'Error switching to {quality}',
        '切换到 {quality} 失败',
    ],
    'quality_dialog.success': ['Switched Successfully', '切换成功'],
    'quality_dialog.success_content': [
        'Switched to {quality}',
        '成功切换到 {quality}',
    ],
}


def language() -> Language:
    if cfg.language in LANGUAGES:
        return cfg.language
    return 'en_US'


def setLanguage(value: Language) -> None:
    cfg.language = value
    refreshBoundTexts()


def tr(key: str, **kwargs: Any) -> str:
    values = TRANSLATIONS.get(key)
    if values is None:
        text = key
    else:
        lang_index = LANGUAGES.index(language())
        text = values[lang_index] if len(values) > lang_index else None
        if text is None:
            text = values[0] if values else key
    if kwargs:
        return text.format(**kwargs)
    return text


def hasTranslation(key: str) -> bool:
    return key in TRANSLATIONS


def bindText(widget: object, key: str, **kwargs: Any) -> None:
    if not hasattr(widget, 'setText'):
        return
    setattr(widget, '_southside_text_binding', BoundText(key, kwargs))
    cast(_TextWidget, widget).setText(tr(key, **kwargs))
    _bound_widgets.add(widget)


def setBoundText(widget: object, key: str, **kwargs: Any) -> None:
    bindText(widget, key, **kwargs)


def refreshBoundTexts() -> None:
    for widget in list(_bound_widgets):
        if not _isValidWidget(widget):
            _bound_widgets.discard(widget)
            continue
        binding = getattr(widget, '_southside_text_binding', None)
        if binding is None or not hasattr(widget, 'setText'):
            continue
        cast(_TextWidget, widget).setText(tr(binding.key, **binding.kwargs))
