from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys as _sys
from threading import Thread
from typing import TYPE_CHECKING


import requests

from core import theme
from core.paths import APP_ROOT
from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import Qt
from PySide6.QtWidgets import QSizePolicy, QSpacerItem, QVBoxLayout, QWidget
from views.widgets.ui import ProgressBar, SubtitleLabel
from core.i18n import bindText, tr

if TYPE_CHECKING:
    from core.app_context import AppContext

_FFMPEG_NAME = 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
_FFPROBE_NAME = 'ffprobe.exe' if os.name == 'nt' else 'ffprobe'


class DependencesWindow(QWidget):
    checkDone = Signal(str, bool, str)
    allChecked = Signal()
    _configurePydub = Signal(str, str)

    updateProgress = Signal(float)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._results: dict[str, bool] = {}
        self.logger = logging.getLogger(__name__)

        self.checkDone.connect(self._onCheckDone, Qt.ConnectionType.QueuedConnection)
        self._configurePydub.connect(
            self._setPydubConfig, Qt.ConnectionType.QueuedConnection
        )

        self.setWindowTitle(tr('dependences_window.dependences_checking'))
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
        )
        self.setStyleSheet(
            f'background-color: {"#111111" if theme.isDark() else "#DDDDDD"};'
        )

        layout = QVBoxLayout()

        self.probar = ProgressBar()
        self.probar.hide()
        layout.addWidget(self.probar)

        self.ffmpeg_label = SubtitleLabel()
        bindText(self.ffmpeg_label, 'dependences_window.ffmpeg_checking')
        layout.addWidget(self.ffmpeg_label)

        self.python_runtime_label = SubtitleLabel()
        bindText(
            self.python_runtime_label, 'dependences_window.python_runtime_checking'
        )
        layout.addWidget(self.python_runtime_label)

        self.audio_output_label = SubtitleLabel()
        bindText(self.audio_output_label, 'dependences_window.audio_output_checking')
        layout.addWidget(self.audio_output_label)

        self.network_label = SubtitleLabel()
        bindText(self.network_label, 'dependences_window.network_checking')
        layout.addWidget(self.network_label)

        self.opengl_label = SubtitleLabel()
        bindText(self.opengl_label, 'dependences_window.opengl_checking')
        layout.addWidget(self.opengl_label)

        layout.addSpacerItem(
            QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
        )

        self.setLayout(layout)
        self.setFixedSize(self.ctx.app.primaryScreen().size() * 0.25)
        self.move(self.ctx.launch_window.geometry().center() - self.rect().center())
        self.startCheck()

    def downloadFFmpeg(self) -> None:
        from core.downloader import asyncDownload, asyncTask

        self.ffmpeg_label.setStyleSheet('')

        if os.name != 'nt':
            self.ffmpeg_label.setText(tr('dependences_window.ffmpeg_install_required'))
            self.show()
            self.raise_()
            self.activateWindow()
            return

        url = 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl-shared.zip'

        self.probar.setRange(0, 1000)
        self.probar.setValue(0)
        self.probar.show()
        self.ctx.launch_window.setDownloadProgress(0)
        self.ffmpeg_label.setText(tr('dependences_window.ffmpeg_downloading'))
        self.ctx.launch_window.subtitle(
            tr('dependences_window.ffmpeg_downloading'),
            process_events=False,
        )

        def _progress(cur: float) -> None:
            self.probar.setValue(int(cur * 1000))
            self.ctx.launch_window.setDownloadProgress(cur)
            self.ffmpeg_label.setText(
                tr('dependences_window.ffmpeg_downloading_percent', percent=cur * 100)
            )
            self.ctx.launch_window.subtitle(
                tr('dependences_window.ffmpeg_downloading_percent', percent=cur * 100),
                process_events=False,
            )

        def _finished(data: bytes) -> None:
            if data:
                self.ctx.launch_window.setDownloadProgress(1)
            self.ctx.launch_window.setDownloadProgress(None)
            if not data:
                self.ffmpeg_label.setText(
                    tr('dependences_window.ffmpeg_download_failed')
                )
                self.show()
                self.raise_()
                self.activateWindow()
                return

            base_dir = str(APP_ROOT)
            zip_path = os.path.join(base_dir, 'ffmpeg_temp.zip')
            ffmpeg_dir = os.path.join(base_dir, 'ffmpeg')
            result: dict[str, object] = {}

            self.ffmpeg_label.setText(tr('dependences_window.ffmpeg_extracting'))
            self.ctx.launch_window.subtitle(
                tr('dependences_window.ffmpeg_extracting'),
                process_events=False,
            )

            def _extract() -> None:
                try:
                    with open(zip_path, 'wb') as f:
                        f.write(data)

                    import zipfile

                    with zipfile.ZipFile(zip_path, 'r') as zf:
                        zf.extractall(base_dir)

                    import shutil

                    for item in os.listdir(base_dir):
                        item_path = os.path.join(base_dir, item)
                        if (
                            os.path.isdir(item_path)
                            and item.startswith('ffmpeg')
                            and item != 'ffmpeg'
                        ):
                            if os.path.exists(ffmpeg_dir):
                                shutil.rmtree(ffmpeg_dir)
                            os.rename(item_path, ffmpeg_dir)
                            break
                    result['ok'] = True
                except Exception as error:
                    result['error'] = error
                finally:
                    if os.path.exists(zip_path):
                        try:
                            os.remove(zip_path)
                        except OSError:
                            pass

            def _applyExtract() -> None:
                error = result.get('error')
                if error is not None:
                    self.logger.exception(error)
                    self.ffmpeg_label.setText(
                        tr('dependences_window.ffmpeg_extraction_failed')
                    )
                    self.show()
                    self.raise_()
                    self.activateWindow()
                    return
                self.ffmpeg_label.setText(tr('dependences_window.ffmpeg_checking_2'))

                def _installAndCheck() -> None:
                    self._addFfmpegToPath(ffmpeg_dir)
                    self.checkFFmpeg()

                Thread(target=_installAndCheck, daemon=True).start()

            asyncTask(_extract, (), self, _applyExtract)

        manager = asyncDownload(url, parent=self, finished=_finished)
        manager.receiveProgress.connect(_progress)

    def _setPydubConfig(self, ffmpeg_exe: str, ffprobe_exe: str) -> None:
        import pydub

        pydub.AudioSegment.converter = ffmpeg_exe
        if os.path.isfile(ffprobe_exe):
            import pydub.utils as _pu

            _pu.get_prober_name = lambda: ffprobe_exe

    def _addFfmpegToPath(self, ffmpeg_dir: str) -> None:
        bin_path = os.path.abspath(os.path.join(ffmpeg_dir, 'bin'))
        ffmpeg_exe = os.path.join(bin_path, _FFMPEG_NAME)
        ffprobe_exe = os.path.join(bin_path, _FFPROBE_NAME)

        self._configurePydub.emit(ffmpeg_exe, ffprobe_exe)

        current_path = os.environ.get('PATH', '')
        normalized = os.path.normcase(bin_path)
        if normalized in (
            os.path.normcase(path) for path in current_path.split(os.pathsep)
        ):
            return
        os.environ['PATH'] = current_path + os.pathsep + bin_path
        if os.name != 'nt':
            return

        try:
            import ctypes
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r'Environment',
                0,
                winreg.KEY_READ | winreg.KEY_SET_VALUE,
            )
            try:
                user_path, _ = winreg.QueryValueEx(key, 'PATH')
            except FileNotFoundError:
                user_path = ''

            if normalized in (
                os.path.normcase(path) for path in user_path.split(os.pathsep)
            ):
                key.Close()
                return

            new_path = (user_path + os.pathsep + bin_path) if user_path else bin_path
            winreg.SetValueEx(key, 'PATH', 0, winreg.REG_EXPAND_SZ, new_path)
            key.Close()

            HWND_BROADCAST = 0xFFFF
            WM_SETTINGCHANGE = 0x001A
            SMTO_ABORTIFHUNG = 0x0002
            ctypes.windll.user32.SendMessageTimeoutW(
                HWND_BROADCAST,
                WM_SETTINGCHANGE,
                0,
                'Environment',
                SMTO_ABORTIFHUNG,
                5000,
                None,
            )
        except Exception:
            self.logger.exception('Failed to add FFmpeg to PATH')

    def _onCheckDone(self, name: str, ok: bool, detail: str) -> None:
        key = name.lower().replace(' ', '_')
        label = getattr(self, f'{key}_label')
        status = tr('dependences_window.ok') if ok else tr('dependences_window.failed')
        label.setText(
            tr(
                'dependences_window.name_status_detail',
                name=tr(name),
                status=status,
                detail=detail,
            )
        )
        label.setStyleSheet(f'color: {"green" if ok else "red"}')
        self._results[name] = ok
        if self.ctx.launch_window:
            self.ctx.launch_window.subtitle(
                f'{tr(name)}: {status}' + (f' ({detail})' if detail else ''),
                process_events=False,
            )
        if not all(self._results.values()):
            self.ctx.dependences_available = False
        if (
            len(self._results) == 5
            and self.ctx is not None
            and all(self._results.values())
        ):
            self.ctx.dependences_available = True
            self.hide()
            self.allChecked.emit()
            return

        if not ok and name != 'FFmpeg' and not self.isVisible():
            self.show()
            self.raise_()
            self.activateWindow()

        if name == 'FFmpeg' and not ok:
            self.ctx.launch_window.setDownloadProgress(0)
            QTimer.singleShot(300, self.downloadFFmpeg)

        self.updatePosition()

    def updatePosition(self) -> None:
        launch_window = self.ctx.launch_window
        if launch_window is None:
            return
        self.move(launch_window.geometry().center() - self.rect().center())

    def checkFFmpeg(self) -> None:
        try:
            base_dir = str(APP_ROOT)
            bundled_dir = os.path.join(base_dir, 'ffmpeg')
            ffmpeg_exe = shutil.which(
                'ffmpeg',
                path=os.path.join(bundled_dir, 'bin'),
            )
            if ffmpeg_exe is None:
                ffmpeg_exe = shutil.which('ffmpeg') or ''
            if not ffmpeg_exe:
                raise FileNotFoundError('ffmpeg is not installed')
            ffprobe_exe = shutil.which(
                'ffprobe',
                path=os.path.dirname(ffmpeg_exe),
            )
            if ffprobe_exe is None:
                ffprobe_exe = shutil.which('ffprobe') or ''
            output = subprocess.run(
                [ffmpeg_exe, '-version'],
                text=True,
                capture_output=True,
                creationflags=(subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0),
            )
            output.check_returncode()
            version = (
                output.stdout
                .splitlines()[0]
                .removeprefix('ffmpeg version ')
                .split(' ')[0]
            )
            self.logger.info(f'FFmpeg found version: {version}')
            if os.path.dirname(ffmpeg_exe) == os.path.join(bundled_dir, 'bin'):
                self._addFfmpegToPath(bundled_dir)
            else:
                self._configurePydub.emit(ffmpeg_exe, ffprobe_exe)
            self.checkDone.emit('FFmpeg', True, '')
        except Exception as e:
            self.logger.warning(f'FFmpeg not found: {e}')
            self.checkDone.emit('FFmpeg', False, str(e))

    def checkRuntime(self) -> None:
        version = f'{_sys.version_info.major}.{_sys.version_info.minor}.{_sys.version_info.micro}'
        self.logger.info(f'Python Runtime found version: {version}')
        self.checkDone.emit('Python Runtime', True, version)

    def checkAudio(self) -> None:
        try:
            import sounddevice

            count = sum(
                device['max_output_channels'] > 0
                for device in sounddevice.query_devices()
            )
            if count:
                self.logger.info(f'Audio Output found: {count} device(s)')
                self.checkDone.emit(
                    'Audio Output',
                    True,
                    tr('dependences_window.count_device_s', count=count),
                )
            else:
                self.logger.warning('Audio Output not found: no output device')
                self.checkDone.emit(
                    'Audio Output', False, tr('dependences_window.no_output_device')
                )
        except Exception as e:
            self.logger.warning(f'Audio Output not found: {e}')
            self.checkDone.emit('Audio Output', False, str(e))

    def checkNetwork(self) -> None:
        try:
            r = requests.head('https://music.163.com', timeout=8)
            ms = r.elapsed.total_seconds() * 1000
            self.logger.info(f'Network found latency: {ms:.0f}ms')
            self.checkDone.emit('Network', True, f'{ms:.0f}ms')
        except Exception as e:
            self.logger.warning(f'Network not found: {e}')
            self.checkDone.emit('Network', False, str(e))

    def checkOpenGL(self) -> None:
        from PySide6.QtGui import QOpenGLContext, QOffscreenSurface

        try:
            surface = QOffscreenSurface()
            surface.create()
            gl_ctx = QOpenGLContext()
            gl_ctx.create()
            gl_ctx.makeCurrent(surface)
            valid = gl_ctx.isValid()
            gl_ctx.doneCurrent()
            if valid:
                self.logger.info('OpenGL found: available')
                self.checkDone.emit('OpenGL', True, tr('dependences_window.available'))
            else:
                self.logger.warning('OpenGL not found: no valid context')
                self.checkDone.emit(
                    'OpenGL', False, tr('dependences_window.no_valid_context')
                )
        except Exception as e:
            self.logger.warning(f'OpenGL not found: {e}')
            self.checkDone.emit('OpenGL', False, str(e))

    def startCheck(self) -> None:
        self.updatePosition()

        for check in (
            self.checkFFmpeg,
            self.checkRuntime,
            self.checkAudio,
            self.checkNetwork,
        ):
            Thread(target=check, daemon=True).start()

        QTimer.singleShot(0, self.checkOpenGL)
