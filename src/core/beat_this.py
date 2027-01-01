from __future__ import annotations

import atexit
import hashlib
import json
import logging
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from bisect import bisect_left
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests

from core.config import cfg
from core.downloader import downloadFile
from core.onnx_runtime import (
    getOnnxRuntimeHardware,
    installLock,
    installOnnxRuntime,
    isOnnxRuntimeReady,
    runtimePath,
)
from core.worker_output import cleanOutput, decodeOutput

if TYPE_CHECKING:
    from core.models import SongStorable

_logger = logging.getLogger(__name__)
BEAT_THIS_DATA_DIR = Path(__file__).resolve().parents[2] / 'data' / 'beat_this'
BEAT_THIS_PIPELINE_VERSION = 1
BEAT_THIS_ANALYSIS_VERSION = 2
BEAT_THIS_REPOSITORY = 'nilsbc/beat-this-onnx'
BEAT_THIS_FRONTEND_FILE = 'logmel.onnx'
PROGRESS_DOWNLOAD_MODEL = 'Downloading Beat This model'
PROGRESS_CHECK_MODEL = 'Checking Beat This model'
PROGRESS_READY = 'Beat This is ready'


@dataclass(frozen=True)
class BeatThisModelSpec:
    name: str
    label: str
    file: str
    size_mb: int
    ram_gb: int
    speed: str
    quality: str


BEAT_THIS_MODELS = (
    BeatThisModelSpec(
        'final0',
        'Final0',
        'beat_this_final0.onnx',
        83,
        1,
        'medium',
        'high',
    ),
    BeatThisModelSpec(
        'small0',
        'Small0',
        'beat_this_small0.onnx',
        11,
        1,
        'fast',
        'good',
    ),
)


@dataclass(frozen=True)
class BeatEvent:
    time: float
    downbeat: bool
    duration: float
    noise: float = 0.0


@dataclass(frozen=True)
class BeatThisResult:
    model: str
    duration: float
    beats: tuple[float, ...]
    downbeats: tuple[float, ...]
    events: tuple[BeatEvent, ...]


VISUAL_INTENSITY_BASELINE = 0.12
# 因为视听有延迟，视觉效果强度曲线整体提前 0.02s 到达
VISUAL_INTENSITY_TIME_SHIFT = -0.02


def _eventPeak(event: BeatEvent) -> float:
    noise = min(1.0, max(0.0, event.noise))
    if event.downbeat:
        return min(1.0, 0.55 + 0.45 * noise)
    return 0.32 + 0.48 * noise


def _eventDip(event: BeatEvent) -> float:
    if event.downbeat:
        return 0.12
    return 0.05


def _eventGaps(events: tuple[BeatEvent, ...], index: int) -> tuple[float, float]:
    event = events[index]
    gap_after = event.duration if event.duration > 0.0 else 0.0
    gap_before = (
        events[index - 1].duration
        if index > 0 and events[index - 1].duration > 0.0
        else gap_after
    )
    if gap_after <= 0.0:
        gap_after = gap_before or 0.5
    if gap_before <= 0.0:
        gap_before = 0.5
    return gap_before, gap_after


def _eventDeviation(
    event: BeatEvent,
    time: float,
    gap_before: float,
    gap_after: float,
) -> float:
    peak = _eventPeak(event) - VISUAL_INTENSITY_BASELINE
    trough = -_eventDip(event)
    rise = min(0.2, max(0.05, gap_before * 0.26))
    dip_span = min(0.14, max(0.035, gap_before * 0.18))
    before = event.time - time
    if before > 0.0:
        if before <= rise:
            progress = 1.0 - before / rise
            return trough + (peak - trough) * progress**3.2
        if before <= rise + dip_span:
            progress = (before - rise) / dip_span
            smooth = 3.0 * progress * progress - 2.0 * progress * progress * progress
            return trough * (1.0 - smooth)
        return 0.0
    decay = min(0.045, max(0.018, gap_after * 0.09))
    return peak * math.exp(-(time - event.time) / decay)


def visualIntensityAt(result: BeatThisResult, time: float) -> float:
    time -= VISUAL_INTENSITY_TIME_SHIFT
    events = result.events
    if not events:
        return VISUAL_INTENSITY_BASELINE
    index = bisect_left(result.beats, time)
    value = VISUAL_INTENSITY_BASELINE
    if index < len(events):
        gap_before, gap_after = _eventGaps(events, index)
        value += _eventDeviation(events[index], time, gap_before, gap_after)
    if index > 0:
        gap_before, gap_after = _eventGaps(events, index - 1)
        value += _eventDeviation(events[index - 1], time, gap_before, gap_after)
    return min(1.0, max(0.0, value))


def getRecommendedBeatThisModel() -> str:
    hardware = getOnnxRuntimeHardware()
    if hardware.device == 'cuda' or hardware.ram_gb >= 8:
        return 'final0'
    return 'small0'


def getBeatThisModel(name: str | None = None) -> BeatThisModelSpec:
    selected = name if name is not None else cfg.beat_this_model
    for model in BEAT_THIS_MODELS:
        if model.name == selected:
            return model
    recommended = getRecommendedBeatThisModel()
    return next(model for model in BEAT_THIS_MODELS if model.name == recommended)


def _frontendPath() -> Path:
    return BEAT_THIS_DATA_DIR / 'models' / BEAT_THIS_FRONTEND_FILE


def _modelDir(spec: BeatThisModelSpec) -> Path:
    return BEAT_THIS_DATA_DIR / 'models' / spec.name


def _modelPath(spec: BeatThisModelSpec) -> Path:
    return _modelDir(spec) / spec.file


def _modelReady(spec: BeatThisModelSpec) -> bool:
    directory = _modelDir(spec)
    model_path = directory / spec.file
    try:
        manifest = json.loads((directory / '.ready.json').read_text(encoding='utf-8'))
        files = manifest['files']
        size = files.get(spec.file)
        return (
            manifest['pipeline'] == BEAT_THIS_PIPELINE_VERSION
            and manifest['model'] == spec.name
            and isinstance(size, int)
            and size > 0
            and model_path.stat().st_size == size
            and isinstance(manifest['frontend'], int)
            and manifest['frontend'] > 0
            and _frontendPath().stat().st_size == manifest['frontend']
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def isBeatThisModelReady(model_name: str | None = None) -> bool:
    return _modelReady(getBeatThisModel(model_name))


def isBeatThisReady(model_name: str | None = None) -> bool:
    spec = getBeatThisModel(model_name)
    return isOnnxRuntimeReady() and _modelReady(spec)


def _sha256File(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _hfSiblings(repository: str) -> tuple[str, dict[str, dict[str, Any]]]:
    with requests.get(
        f'https://huggingface.co/api/models/{repository}',
        params={'blobs': 'true'},
        timeout=30,
    ) as response:
        response.raise_for_status()
        info = response.json()
    return str(info['sha']), {
        str(item['rfilename']): item for item in info.get('siblings', [])
    }


def _downloadModelFile(
    repository: str,
    revision: str,
    entry: dict[str, Any],
    filename: str,
    destination: Path,
    progress: Callable[[float], None],
) -> int:
    size = int(entry.get('size', 0))
    lfs = entry.get('lfs') or {}
    sha256 = lfs.get('sha256')
    if (
        destination.is_file()
        and (not size or destination.stat().st_size == size)
        and (not sha256 or _sha256File(destination) == sha256)
    ):
        return destination.stat().st_size
    destination.parent.mkdir(parents=True, exist_ok=True)
    downloadFile(
        f'https://huggingface.co/{repository}/resolve/{revision}/{filename}',
        destination,
        progress,
        sha256=sha256,
        size=size or None,
    )
    return destination.stat().st_size


def _installModel(
    spec: BeatThisModelSpec,
    progress: Callable[[str, float], None],
    start: float,
    end: float,
) -> None:
    revision, siblings = _hfSiblings(BEAT_THIS_REPOSITORY)
    required = (BEAT_THIS_FRONTEND_FILE, spec.file)
    for filename in required:
        if filename not in siblings:
            raise ValueError(f'Beat This repository is missing {filename}')
    sizes = {filename: int(siblings[filename].get('size', 0)) for filename in required}
    total = sum(sizes.values()) or (spec.size_mb + 5) * 1024**2
    download_end = start + (end - start) * 0.85
    completed = 0
    progress(PROGRESS_DOWNLOAD_MODEL, start)

    def report(base: int, file_size: int) -> Callable[[float], None]:
        def write(value: float) -> None:
            fraction = min(1.0, value)
            progress(
                PROGRESS_DOWNLOAD_MODEL,
                start
                + min(1.0, (base + fraction * file_size) / total)
                * (download_end - start),
            )

        return write

    file_size = sizes[BEAT_THIS_FRONTEND_FILE]
    _downloadModelFile(
        BEAT_THIS_REPOSITORY,
        revision,
        siblings[BEAT_THIS_FRONTEND_FILE],
        BEAT_THIS_FRONTEND_FILE,
        _frontendPath(),
        report(completed, file_size),
    )
    completed += file_size
    model_path = _modelPath(spec)
    file_size = sizes[spec.file]
    _downloadModelFile(
        BEAT_THIS_REPOSITORY,
        revision,
        siblings[spec.file],
        spec.file,
        model_path,
        report(completed, file_size),
    )
    progress(PROGRESS_CHECK_MODEL, start + (end - start) * 0.95)
    _runWorker([
        '--probe',
        str(runtimePath()),
        str(_frontendPath()),
        str(model_path),
        getOnnxRuntimeHardware().device,
    ])
    manifest = {
        'pipeline': BEAT_THIS_PIPELINE_VERSION,
        'model': spec.name,
        'repository': BEAT_THIS_REPOSITORY,
        'revision': revision,
        'files': {spec.file: model_path.stat().st_size},
        'frontend': _frontendPath().stat().st_size,
    }
    temporary = _modelDir(spec) / '.ready.json.tmp'
    temporary.write_text(json.dumps(manifest), encoding='utf-8')
    os.replace(temporary, _modelDir(spec) / '.ready.json')


def installBeatThis(model_name: str, progress: Callable[[str, float], None]) -> None:
    spec = getBeatThisModel(model_name)
    hardware = getOnnxRuntimeHardware()
    with installLock:
        if isBeatThisReady(spec.name):
            progress(PROGRESS_READY, 1.0)
            return
        BEAT_THIS_DATA_DIR.mkdir(parents=True, exist_ok=True)
        runtime_missing = not isOnnxRuntimeReady()
        needed = (spec.size_mb + 8) * 1024**2
        if runtime_missing:
            needed += (4500 if hardware.device == 'cuda' else 700) * 1024**2
        if shutil.disk_usage(BEAT_THIS_DATA_DIR).free < needed:
            raise OSError(
                f'Beat This needs at least {needed / 1024**3:.1f} GB free space'
            )
        if runtime_missing:
            installOnnxRuntime(
                lambda message, fraction: progress(message, fraction * 0.3)
            )
        if not _modelReady(spec):
            shutdownBeatThisWorker()
            _installModel(spec, progress, 0.3 if runtime_missing else 0.0, 1.0)
        progress(PROGRESS_READY, 1.0)


def _runWorker(
    arguments: list[str],
    cancelled: Callable[[], bool] | None = None,
) -> str | None:
    environment = os.environ.copy()
    environment.update({
        'HF_HUB_OFFLINE': '1',
        'TRANSFORMERS_OFFLINE': '1',
        'HF_HUB_DISABLE_TELEMETRY': '1',
        'DO_NOT_TRACK': '1',
        'PYTHONIOENCODING': 'utf-8',
    })
    worker = Path(__file__).with_name('beat_this_worker.py')
    with subprocess.Popen(
        [sys.executable, '-I', str(worker), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    ) as process:
        if process.stdout is None:
            raise RuntimeError('Beat This worker output is unavailable')
        lines: queue.Queue[bytes | None] = queue.Queue()

        def _readOutput() -> None:
            try:
                for line in process.stdout:  # type: ignore[union-attr]
                    lines.put(line)
            finally:
                lines.put(None)

        reader = threading.Thread(target=_readOutput, daemon=True)
        reader.start()
        output: list[bytes] = []

        def _stopWorker() -> None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

        while True:
            if cancelled is not None and cancelled():
                _stopWorker()
                reader.join(timeout=1)
                return None
            try:
                raw = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if raw is None:
                break
            output.append(raw)
        process.wait()
        reader.join()
        worker_output = cleanOutput(decodeOutput(b''.join(output)))
        if process.returncode:
            raise RuntimeError(
                worker_output[-6000:].strip() or 'Beat This worker failed'
            )
        return worker_output


class _BeatWorkerClient:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closing = False
        self._process: subprocess.Popen[str] | None = None
        self._key: tuple[str, str, str, str] | None = None
        self._events: queue.Queue[dict[str, Any] | None] | None = None
        self._errors: deque[str] = deque(maxlen=100)
        self._next_id = 0

    def shutdown(self) -> None:
        self._closing = True
        with self._lock:
            self._stop()

    def warm(self, key: tuple[str, str, str, str]) -> bool:
        with self._lock:
            if self._closing:
                return False
            try:
                if (
                    self._process is not None
                    and self._process.poll() is None
                    and self._key == key
                ):
                    return True
                self._stop()
                self._start(key)
            except Exception:
                _logger.debug('Beat This worker warmup failed', exc_info=True)
                return False
            return not self._closing

    def analyze(
        self,
        key: tuple[str, str, str, str],
        audio_path: str,
        cancelled: Callable[[], bool],
        on_partial: Callable[[dict[str, Any]], None] | None,
    ) -> dict[str, Any] | None:
        with self._lock:
            if cancelled():
                return None
            if (
                self._process is None
                or self._process.poll() is not None
                or self._key != key
            ):
                self._stop()
                self._start(key)
            process = self._process
            events = self._events
            if process is None or events is None or cancelled():
                return None
            self._next_id += 1
            request_id = self._next_id
            if not self._send(process, {'id': request_id, 'audio': audio_path}):
                self._stop()
                raise RuntimeError(self._errorMessage())
            cancel_sent = False
            cancel_deadline = 0.0
            while True:
                if not cancel_sent and cancelled():
                    cancel_sent = True
                    cancel_deadline = time.monotonic() + 10.0
                    self._send(process, {'cancel': request_id})
                try:
                    record = events.get(timeout=0.2)
                except queue.Empty:
                    if cancel_sent and time.monotonic() >= cancel_deadline:
                        self._stop()
                        return None
                    continue
                if record is None:
                    self._stop()
                    raise RuntimeError(self._errorMessage())
                if record.get('id') != request_id:
                    continue
                event = record.get('event')
                if event == 'partial':
                    if on_partial is not None and not cancel_sent:
                        on_partial(record)
                elif event == 'done':
                    return {
                        'duration': record.get('duration', 0.0),
                        'beats': record.get('beats', []),
                    }
                elif event == 'cancelled':
                    return None
                elif event == 'error':
                    raise RuntimeError(
                        str(record.get('message', 'Beat This worker failed'))
                    )

    def _send(self, process: subprocess.Popen[str], message: dict[str, Any]) -> bool:
        if process.stdin is None:
            return False
        try:
            process.stdin.write(json.dumps(message) + '\n')
            process.stdin.flush()
        except (OSError, ValueError):
            return False
        return True

    def _errorMessage(self) -> str:
        text = '\n'.join(self._errors).strip()
        return text[-6000:] if text else 'Beat This worker failed'

    def _stop(self) -> None:
        process = self._process
        self._process = None
        self._key = None
        self._events = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.write(json.dumps({'op': 'shutdown'}) + '\n')
                process.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except (OSError, ValueError):
                pass

    def _start(self, key: tuple[str, str, str, str]) -> None:
        runtime, frontend, model, device = key
        environment = os.environ.copy()
        environment.update({
            'HF_HUB_OFFLINE': '1',
            'TRANSFORMERS_OFFLINE': '1',
            'HF_HUB_DISABLE_TELEMETRY': '1',
            'DO_NOT_TRACK': '1',
            'PYTHONIOENCODING': 'utf-8',
        })
        worker = Path(__file__).with_name('beat_this_worker.py')
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        if os.name == 'nt':
            creationflags |= getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)
        process = subprocess.Popen(
            [
                sys.executable,
                '-I',
                str(worker),
                '--serve',
                runtime,
                frontend,
                model,
                device,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding='utf-8',
            errors='replace',
            env=environment,
            creationflags=creationflags,
        )
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        errors: deque[str] = deque(maxlen=100)
        self._errors = errors

        def _readStdout() -> None:
            try:
                if process.stdout is None:
                    return
                for line in process.stdout:
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        record = json.loads(text)
                    except ValueError:
                        errors.append(text)
                        continue
                    if isinstance(record, dict):
                        events.put(record)
            except (OSError, ValueError):
                pass
            finally:
                events.put(None)

        def _readStderr() -> None:
            try:
                if process.stderr is None:
                    return
                for line in process.stderr:
                    text = line.rstrip()
                    if text:
                        errors.append(text)
            except (OSError, ValueError):
                pass

        threading.Thread(
            target=_readStdout, daemon=True, name='southside-beat-this-stdout'
        ).start()
        threading.Thread(
            target=_readStderr, daemon=True, name='southside-beat-this-stderr'
        ).start()
        self._process = process
        self._events = events
        deadline = time.monotonic() + 300.0
        while True:
            if self._closing:
                self._stop()
                raise RuntimeError('Beat This worker stopped')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._stop()
                raise RuntimeError('Beat This worker did not become ready in time')
            try:
                record = events.get(timeout=min(0.5, remaining))
            except queue.Empty:
                continue
            if record is None:
                self._stop()
                raise RuntimeError(self._errorMessage())
            if record.get('event') == 'ready':
                self._key = key
                return


_worker_client = _BeatWorkerClient()


def shutdownBeatThisWorker() -> None:
    _worker_client.shutdown()


def warmBeatThisWorker() -> bool:
    if not cfg.beat_detection_enabled:
        return False
    spec = getBeatThisModel()
    if not isBeatThisReady(spec.name):
        return False
    return _worker_client.warm((
        str(runtimePath()),
        str(_frontendPath()),
        str(_modelPath(spec)),
        getOnnxRuntimeHardware().device,
    ))


atexit.register(shutdownBeatThisWorker)


def _cacheDir(spec: BeatThisModelSpec) -> Path:
    return BEAT_THIS_DATA_DIR / 'analysis' / spec.name


def _cachePath(song: SongStorable, spec: BeatThisModelSpec) -> Path:
    key = hashlib.sha256(str(song.id).encode('utf-8')).hexdigest()
    return _cacheDir(spec) / f'{key}.json'


def _resultFromData(spec: BeatThisModelSpec, data: dict[str, Any]) -> BeatThisResult:
    duration = max(0.0, float(data.get('duration', 0.0)))
    pairs: list[tuple[float, bool, float]] = []
    for entry in data.get('beats', []):
        try:
            time = float(entry['time'])
            downbeat = bool(entry.get('downbeat', False))
            noise = float(entry.get('noise', 0.0))
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(time) or time < 0:
            continue
        if not math.isfinite(noise):
            noise = 0.0
        pairs.append((time, downbeat, min(1.0, max(0.0, noise))))
    pairs.sort(key=lambda item: item[0])
    times = [item[0] for item in pairs]
    events: list[BeatEvent] = []
    for index, (time, downbeat, noise) in enumerate(pairs):
        if index + 1 < len(times):
            beat_duration = max(0.0, times[index + 1] - time)
        else:
            beat_duration = 0.0
        events.append(BeatEvent(time, downbeat, beat_duration, noise))
    downbeats = tuple(time for time, downbeat, _ in pairs if downbeat)
    return BeatThisResult(
        spec.name,
        duration,
        tuple(times),
        downbeats,
        tuple(events),
    )


def _readCache(song: SongStorable, spec: BeatThisModelSpec) -> BeatThisResult | None:
    try:
        data = json.loads(_cachePath(song, spec).read_text(encoding='utf-8'))
        if (
            data['pipeline'] != BEAT_THIS_PIPELINE_VERSION
            or data.get('analysis') != BEAT_THIS_ANALYSIS_VERSION
            or data['model'] != spec.name
            or data['song_id'] != str(song.id)
            or data['audio_hash'] != song.content_cache_hash
            or not isinstance(data['beats'], list)
        ):
            return None
        return _resultFromData(spec, data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _writeCache(
    song: SongStorable, spec: BeatThisModelSpec, data: dict[str, Any]
) -> BeatThisResult:
    path = _cachePath(song, spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(
        json.dumps(
            {
                'pipeline': BEAT_THIS_PIPELINE_VERSION,
                'analysis': BEAT_THIS_ANALYSIS_VERSION,
                'model': spec.name,
                'song_id': str(song.id),
                'audio_hash': song.content_cache_hash,
                'duration': float(data.get('duration', 0.0)),
                'beats': data.get('beats', []),
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )
    os.replace(temporary, path)
    return _resultFromData(spec, data)


def analyzeBeatThis(
    song: SongStorable,
    model_name: str,
    cancelled: Callable[[], bool],
    on_update: Callable[[BeatThisResult], None] | None = None,
) -> BeatThisResult | None:
    if cancelled():
        return None
    spec = getBeatThisModel(model_name)
    cached = _readCache(song, spec)
    if cached is not None:
        return cached
    if not isBeatThisReady(spec.name):
        raise RuntimeError('Install the ONNX Runtime and Beat This model first')
    source = song.getMusicPath()

    def _onPartial(record: dict[str, Any]) -> None:
        if on_update is not None and not cancelled():
            on_update(_resultFromData(spec, record))

    data = _worker_client.analyze(
        (
            str(runtimePath()),
            str(_frontendPath()),
            str(_modelPath(spec)),
            getOnnxRuntimeHardware().device,
        ),
        str(source),
        cancelled,
        _onPartial,
    )
    if data is None or cancelled():
        return None
    return _writeCache(song, spec, data)
