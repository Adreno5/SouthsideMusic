from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from statistics import mean

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))

from harness.environment import Sandbox
from harness.session import ApplicationSession


def main() -> int:
    name = (
        sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime('%Y%m%d-%H%M%S')
    )
    output = ROOT / '.harness-results' / 'ui-frames' / name
    print(output, flush=True)
    failed = False
    with closing(Sandbox(ROOT, 'http://127.0.0.1', native=True)) as sandbox:
        with closing(
            ApplicationSession(
                ROOT, 'http://127.0.0.1', output / 'audio', sandbox=sandbox
            )
        ) as session:
            actions = ['start', 'resume', 'preloaded', 'previous', 'stream']
            rows = session.request('audio_latency', {'actions': actions})
            assert not session.request('snapshot')['errors']
            (output / 'audio' / 'latency.json').write_text(json.dumps(rows, indent=2))
            for row in rows:
                failed |= row['net_pcm_ms'] > 100
                print(
                    f'{row["action"]:16} virtual PCM={row["pcm_ms"]:.2f} request={row["request_ms"]:.2f} net={row["net_pcm_ms"]:.2f} ms peak={row["frequency"]:.1f} Hz',
                    flush=True,
                )
    with closing(Sandbox(ROOT, 'http://127.0.0.1', native=True)) as sandbox:
        config_file = sandbox.root / 'config.json'
        config = json.loads(config_file.read_text(encoding='utf-8'))
        config.update(
            language='zh_CN', show_advanced_settings=True, show_translation=True
        )
        config_file.write_text(json.dumps(config), encoding='utf-8')
        media = sandbox.root / 'fixtures'
        for i, color in enumerate(('#3a7698', '#ab4f35', '#23b889')):
            Image.new('RGB', (1200, 1200), color).save(media / f'cover-{i}.jpg')
            subprocess.run(
                [
                    'ffmpeg',
                    '-v',
                    'error',
                    '-stream_loop',
                    '9',
                    '-i',
                    str(media / f'track-{i}.wav'),
                    str(media / f'long-{i}.flac'),
                ],
                check=True,
                env=sandbox.environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            )
        session = ApplicationSession(ROOT, 'http://127.0.0.1', output, sandbox=sandbox)
        try:
            env = session.request('ui_frames', {'action': 'prepare'})
            print('Window', env, flush=True)
            (output / 'env.json').write_text(json.dumps(env))
            for action in (
                'settings',
                'next',
                'search',
                'clear',
                'home',
                'expand',
                'next_expanded',
                'previous_expanded',
                'rapid_switch',
                'pause',
                'resume',
                'collapse',
                'queue',
                'queue_scroll',
                'queue_select',
                'queue_close',
                'music_search',
                'search_select',
            ):
                result = session.request('ui_frames', {'action': action})
                assert not session.request('snapshot')['errors']
                (output / f'{action}.json').write_text(json.dumps(result))
                if len(result['display']) > 1:
                    print(
                        f'{action:18} display changed {result["display"]}', flush=True
                    )
                if result['underruns'] or result['underflows']:
                    print(
                        f'{action:18} underruns={result["underruns"]} underflows={result["underflows"]}',
                        flush=True,
                    )
                if result['pcm_ms']:
                    failed |= max(result['pcm_ms']) > 100
                    values = ', '.join(f'{ms:.2f}' for ms in result['pcm_ms'])
                    print(f'{action:18} virtual PCM={values} ms', flush=True)
                for key in ('frames', 'swaps'):
                    frames = result[key]
                    assert len(frames) == 1000
                    average = mean(sorted(frames)[-10:]) / 1e6
                    failed |= average > 100
                    print(
                        f'{action:18} {key:6} worst10={average:.2f} max={max(frames) / 1e6:.2f} >100={sum(n > 1e8 for n in frames)} mean={mean(frames) / 1e6:.2f} ms',
                        flush=True,
                    )
        finally:
            session.close()
        return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
