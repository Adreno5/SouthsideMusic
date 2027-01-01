from __future__ import annotations

import json
import os
import queue
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable
from contextlib import ExitStack, redirect_stdout
from typing import Any

SAMPLE_RATE = 22050
FPS = 50
HOP_SAMPLES = SAMPLE_RATE // FPS
CHUNK_FRAMES = 1500
BORDER_FRAMES = 6
LOG_MEL_CONTEXT_FRAMES = 6


def _setupRuntime(
    runtime_path: str, device: str, dll_stack: ExitStack
) -> tuple[Any, list[str]]:
    cpu_threads = max(1, min(8, (os.cpu_count() or 2) // 2))
    sys.path.insert(0, runtime_path)
    for name in (
        'HF_HUB_OFFLINE',
        'TRANSFORMERS_OFFLINE',
        'HF_HUB_DISABLE_TELEMETRY',
        'DO_NOT_TRACK',
    ):
        os.environ[name] = '1'
    for name in (
        'OMP_NUM_THREADS',
        'OPENBLAS_NUM_THREADS',
        'MKL_NUM_THREADS',
        'NUMEXPR_NUM_THREADS',
    ):
        os.environ[name] = str(cpu_threads)
    if device == 'cuda' and hasattr(os, 'add_dll_directory'):
        for directory, _, _ in os.walk(os.path.join(runtime_path, 'nvidia')):
            if os.path.basename(directory) in ('bin', 'lib'):
                dll_stack.enter_context(os.add_dll_directory(directory))
                os.environ['PATH'] = directory + os.pathsep + os.environ.get('PATH', '')
    import onnxruntime

    if device == 'cuda':
        preload_dlls = getattr(onnxruntime, 'preload_dlls', None)
        if preload_dlls is not None:
            preload_dlls(directory='')
        if 'CUDAExecutionProvider' not in onnxruntime.get_available_providers():
            raise RuntimeError('CUDA execution provider is unavailable')
        providers = ['CUDAExecutionProvider', 'CPUExecutionProvider']
    else:
        providers = ['CPUExecutionProvider']
    if 'CPUExecutionProvider' not in onnxruntime.get_available_providers():
        raise RuntimeError('CPU execution provider is unavailable')
    return onnxruntime, providers


def _createSession(
    onnxruntime: Any,
    path: str,
    providers: list[str],
    cpu_threads: int,
) -> Any:
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = cpu_threads
    return onnxruntime.InferenceSession(path, options, providers=providers)


def _decodeAudio(path: str, cancelled: Callable[[], bool] | None = None) -> Any | None:
    import av
    import numpy as np

    parts: list[Any] = []
    with av.open(path) as container:
        stream = next(
            (item for item in container.streams if item.type == 'audio'), None
        )
        if stream is None:
            raise ValueError('Audio stream is unavailable')
        resampler = av.AudioResampler(format='flt', layout='mono', rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            if cancelled is not None and cancelled():
                return None
            frame.pts = None
            for output in resampler.resample(frame):
                parts.append(output.to_ndarray().reshape(-1))
        for output in resampler.resample(None):
            parts.append(output.to_ndarray().reshape(-1))
    if not parts:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(parts).astype(np.float32)


def _chunkStarts(n: int, np: Any) -> Any:
    if n <= 0:
        return np.empty(0, dtype=np.int64)
    starts = np.arange(
        -BORDER_FRAMES, n - BORDER_FRAMES, CHUNK_FRAMES - 2 * BORDER_FRAMES
    )
    if n > CHUNK_FRAMES - 2 * BORDER_FRAMES and len(starts):
        starts[-1] = n - (CHUNK_FRAMES - BORDER_FRAMES)
    return starts


def _chunkSpect(frontend: Any, audio: Any, start: int, n: int, np: Any) -> Any:
    spect = np.zeros((CHUNK_FRAMES, 128), dtype=np.float32)
    low = max(0, start)
    high = min(n, start + CHUNK_FRAMES)
    if high <= low:
        return spect
    context_low = max(0, low - LOG_MEL_CONTEXT_FRAMES)
    context_high = min(n, high + LOG_MEL_CONTEXT_FRAMES)
    sample_low = context_low * HOP_SAMPLES
    sample_high = len(audio) if context_high >= n else context_high * HOP_SAMPLES
    input_info = frontend.get_inputs()[0]
    samples = audio[sample_low:sample_high]
    value = samples[None, :] if len(input_info.shape) == 2 else samples
    frames = frontend.run(None, {input_info.name: value.astype(np.float32)})[0]
    if len(frames.shape) == 3:
        frames = frames[0]
    frames = frames.astype(np.float32)
    offset = low - context_low
    count = high - low
    spect[low - start : low - start + count] = frames[offset : offset + count]
    return spect


def _deduplicatePeaks(frames: Any, np: Any) -> Any:
    result: list[float] = []
    if len(frames) == 0:
        return np.asarray(result)
    peak = float(frames[0])
    count = 1
    for raw in frames[1:]:
        value = float(raw)
        if value - peak <= 1:
            count += 1
            peak += (value - peak) / count
        else:
            result.append(peak)
            peak = value
            count = 1
    result.append(peak)
    return np.asarray(result)


def _pickPeaks(logits: Any, np: Any) -> Any:
    if len(logits) == 0:
        return np.empty(0)
    padded = np.pad(logits, 3, mode='constant', constant_values=-1000.0)
    windows = np.lib.stride_tricks.sliding_window_view(padded, 7)
    local = windows.max(axis=1)
    frames = np.flatnonzero((logits == local) & (logits > 0))
    return _deduplicatePeaks(frames, np)


def _beats(
    beat_logits: Any,
    downbeat_logits: Any,
    np: Any,
) -> list[dict[str, Any]]:
    beat_times = _pickPeaks(beat_logits, np) / FPS
    downbeat_times = _pickPeaks(downbeat_logits, np) / FPS
    downbeat_indices: set[int] = set()
    if len(beat_times):
        for time in downbeat_times:
            index = int(np.argmin(np.abs(beat_times - time)))
            downbeat_indices.add(index)
    return [
        {'time': float(beat_times[index]), 'downbeat': index in downbeat_indices}
        for index in range(len(beat_times))
    ]


def _beatNoise(audio: Any, time: float, np: Any) -> float:
    size = 2048
    if len(audio) == 0:
        return 0.0
    center = int(round(time * SAMPLE_RATE))
    start = max(0, center - size // 2)
    end = min(len(audio), start + size)
    start = max(0, end - size)
    if end - start < 64:
        return 0.0
    segment = np.asarray(audio[start:end], dtype=np.float64)
    rms = float(np.sqrt(np.mean(segment * segment)))
    if rms <= 1e-6:
        return 0.0
    window = np.hanning(len(segment))
    spectrum = np.abs(np.fft.rfft(segment * window))
    magnitudes = spectrum[1:]
    energy = magnitudes * magnitudes
    total = float(energy.sum())
    if total <= 0.0:
        return 0.0
    shares = energy / total
    shares = shares[shares > 0.0]
    entropy = float(-(shares * np.log(shares)).sum())
    normalized = float(np.clip(entropy / np.log(energy.size), 0.0, 1.0))
    loudness = float(np.clip((20.0 * np.log10(rms) + 55.0) / 45.0, 0.0, 1.0))
    return float(min(1.0, normalized * normalized * loudness * 2.5))


def _trackerNames(tracker: Any) -> tuple[str, str, str]:
    names = [item.name for item in tracker.get_outputs()]
    beat_name = next(
        (
            name
            for name in names
            if 'downbeat' not in name.lower() and 'beat' in name.lower()
        ),
        names[0],
    )
    downbeat_name = next(
        (name for name in names if 'downbeat' in name.lower()),
        names[1] if len(names) > 1 else names[0],
    )
    return tracker.get_inputs()[0].name, beat_name, downbeat_name


def _writeResult(
    result_path: str, duration: float, beats: list[dict[str, Any]]
) -> None:
    with tempfile.NamedTemporaryFile(
        mode='w',
        encoding='utf-8',
        dir=os.path.dirname(result_path),
        prefix=os.path.basename(result_path) + '.',
        suffix='.tmp',
        delete=False,
    ) as result_file:
        temporary_path = result_file.name
        try:
            json.dump(
                {'duration': float(duration), 'beats': beats},
                result_file,
                ensure_ascii=False,
            )
        except BaseException:
            result_file.close()
            try:
                os.remove(temporary_path)
            except (FileNotFoundError, PermissionError):
                pass
            raise
    try:
        os.replace(temporary_path, result_path)
    except BaseException:
        try:
            os.remove(temporary_path)
        except (FileNotFoundError, PermissionError):
            pass
        raise


def _processAudio(
    frontend: Any,
    tracker: Any,
    audio_path: str,
    emit: Callable[[dict[str, Any]], None],
    cancelled: Callable[[], bool],
    np: Any,
    result_path: str | None = None,
) -> bool:
    audio = _decodeAudio(audio_path, cancelled)
    if audio is None:
        return False
    duration = float(len(audio)) / SAMPLE_RATE
    n = len(audio) // HOP_SAMPLES + 1 if len(audio) else 0
    input_name, beat_name, downbeat_name = _trackerNames(tracker)
    beat_logits = np.full(n, -1000.0, dtype=np.float32)
    downbeat_logits = np.full(n, -1000.0, dtype=np.float32)
    covered = 0
    beats: list[dict[str, Any]] = []
    noise_cache: dict[float, float] = {}

    def _annotate(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        annotated: list[dict[str, Any]] = []
        for entry in entries:
            time = float(entry['time'])
            noise = noise_cache.get(time)
            if noise is None:
                noise = _beatNoise(audio, time, np)
                noise_cache[time] = noise
            annotated.append({**entry, 'noise': noise})
        return annotated

    for raw_start in _chunkStarts(n, np):
        if cancelled():
            return False
        start = int(raw_start)
        chunk = _chunkSpect(frontend, audio, start, n, np)
        beat_value, downbeat_value = tracker.run(
            [beat_name, downbeat_name], {input_name: chunk[None, :, :]}
        )
        beat_chunk = np.asarray(beat_value)[0]
        downbeat_chunk = np.asarray(downbeat_value)[0]
        begin = start + BORDER_FRAMES
        low = max(begin, covered, 0)
        high = min(begin + (CHUNK_FRAMES - 2 * BORDER_FRAMES), n)
        if high > low:
            piece_low = low - begin + BORDER_FRAMES
            beat_logits[low:high] = beat_chunk[piece_low : piece_low + high - low]
            downbeat_logits[low:high] = downbeat_chunk[
                piece_low : piece_low + high - low
            ]
            covered = max(covered, high)
        beats = _annotate(_beats(beat_logits[:covered], downbeat_logits[:covered], np))
        emit({'event': 'partial', 'duration': duration, 'beats': beats})
    if n == 0:
        beats = []
        emit({'event': 'partial', 'duration': duration, 'beats': beats})
    if result_path is not None:
        _writeResult(result_path, duration, beats)
    emit({'event': 'done', 'duration': duration, 'beats': beats})
    return True


def _serve(frontend: Any, tracker: Any, output: Any, np: Any) -> int:
    def write(record: dict[str, Any]) -> None:
        print(json.dumps(record), file=output, flush=True)

    write({'event': 'ready'})
    requests: queue.Queue[dict[str, Any] | None] = queue.Queue()
    lock = threading.Lock()
    cancelled_ids: set[int] = set()
    closing = False

    def _readStdin() -> None:
        nonlocal closing
        try:
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get('op') == 'shutdown':
                    break
                cancel_id = message.get('cancel')
                if cancel_id is not None:
                    with lock:
                        cancelled_ids.add(int(cancel_id))
                    continue
                requests.put(message)
        finally:
            with lock:
                closing = True
            requests.put(None)

    threading.Thread(target=_readStdin, daemon=True, name='beat-this-stdin').start()
    while True:
        request = requests.get()
        if request is None or closing:
            return 0
        request_id = int(request.get('id', 0))
        audio_value = request.get('audio')
        if not isinstance(audio_value, str):
            write({'id': request_id, 'event': 'error', 'message': 'Missing audio path'})
            continue
        audio_path = os.path.abspath(audio_value)
        if not os.path.isfile(audio_path):
            write({
                'id': request_id,
                'event': 'error',
                'message': f'File not found: {audio_path}',
            })
            continue

        def _cancelled(request_id: int = request_id) -> bool:
            if closing:
                return True
            with lock:
                return request_id in cancelled_ids

        def _emit(record: dict[str, Any], request_id: int = request_id) -> None:
            write({'id': request_id, **record})

        try:
            completed = _processAudio(
                frontend, tracker, audio_path, _emit, _cancelled, np
            )
        except Exception:
            with lock:
                cancelled_ids.discard(request_id)
            write({
                'id': request_id,
                'event': 'error',
                'message': traceback.format_exc()[-6000:],
            })
            continue
        with lock:
            cancelled_ids.discard(request_id)
        if not completed:
            write({'id': request_id, 'event': 'cancelled'})


def main() -> int:
    try:
        arguments = sys.argv[1:]
        probe = arguments[:1] == ['--probe']
        serve = arguments[:1] == ['--serve']
        if probe or serve:
            arguments = arguments[1:]
        expected = 4 if (probe or serve) else 6
        if len(arguments) != expected:
            raise ValueError(
                'Usage: --probe RUNTIME_PATH FRONTEND_PATH MODEL_PATH DEVICE or '
                '--serve RUNTIME_PATH FRONTEND_PATH MODEL_PATH DEVICE or '
                'RUNTIME_PATH FRONTEND_PATH MODEL_PATH DEVICE AUDIO_PATH RESULT_PATH'
            )
        runtime_path = os.path.abspath(arguments[0])
        frontend_path = os.path.abspath(arguments[1])
        model_path = os.path.abspath(arguments[2])
        device = arguments[3]
        if device not in ('cpu', 'cuda'):
            raise ValueError('DEVICE must be cpu or cuda')
        for path in (runtime_path, frontend_path, model_path):
            if not os.path.exists(path):
                raise FileNotFoundError(path)
        cpu_threads = max(1, min(8, (os.cpu_count() or 2) // 2))
        output = sys.stdout
        with redirect_stdout(sys.stderr), ExitStack() as dll_directories:
            onnxruntime, providers = _setupRuntime(
                runtime_path, device, dll_directories
            )
            frontend = _createSession(
                onnxruntime, frontend_path, providers, cpu_threads
            )
            tracker = _createSession(onnxruntime, model_path, providers, cpu_threads)
            if not frontend.get_inputs() or not frontend.get_outputs():
                raise RuntimeError('Beat This frontend model is incomplete')
            if not tracker.get_inputs() or not tracker.get_outputs():
                raise RuntimeError('Beat This tracker model is incomplete')
            if probe:
                print(json.dumps({'ready': True}), file=output, flush=True)
                return 0
            import numpy as np

            if serve:
                return _serve(frontend, tracker, output, np)
            audio_path = os.path.abspath(arguments[4])
            if not os.path.isfile(audio_path):
                raise FileNotFoundError(audio_path)
            result_path = os.path.abspath(arguments[5])

            def emit(record: dict[str, Any]) -> None:
                print(json.dumps(record), file=output, flush=True)

            completed = _processAudio(
                frontend, tracker, audio_path, emit, lambda: False, np, result_path
            )
        return 0 if completed else 1
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
