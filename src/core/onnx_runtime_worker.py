from __future__ import annotations

import json
import os
import sys
import traceback
from contextlib import ExitStack, redirect_stdout


def main() -> int:
    try:
        arguments = sys.argv[1:]
        if arguments[:1] != ['--probe'] or len(arguments) != 3:
            raise ValueError('Usage: --probe RUNTIME_PATH DEVICE')
        runtime_path = os.path.abspath(arguments[1])
        device = arguments[2]
        if device not in ('cpu', 'cuda'):
            raise ValueError('DEVICE must be cpu or cuda')
        if not os.path.isdir(runtime_path):
            raise FileNotFoundError(runtime_path)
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
        output = sys.stdout
        with redirect_stdout(sys.stderr), ExitStack() as dll_directories:
            if device == 'cuda' and hasattr(os, 'add_dll_directory'):
                for directory, _, _ in os.walk(os.path.join(runtime_path, 'nvidia')):
                    if os.path.basename(directory) in ('bin', 'lib'):
                        dll_directories.enter_context(os.add_dll_directory(directory))
                        os.environ['PATH'] = (
                            directory + os.pathsep + os.environ.get('PATH', '')
                        )
            import onnxruntime

            if device == 'cuda':
                preload_dlls = getattr(onnxruntime, 'preload_dlls', None)
                if preload_dlls is not None:
                    preload_dlls(directory='')
                if 'CUDAExecutionProvider' not in onnxruntime.get_available_providers():
                    raise RuntimeError('CUDA execution provider is unavailable')
            if 'CPUExecutionProvider' not in onnxruntime.get_available_providers():
                raise RuntimeError('CPU execution provider is unavailable')
            import onnx_asr

            if not hasattr(onnx_asr, 'load_model'):
                raise RuntimeError('onnx-asr runtime is incomplete')
        print(json.dumps({'ready': True}), file=output, flush=True)
        return 0
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
