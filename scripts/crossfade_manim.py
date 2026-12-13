from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import override

import manim as m
import numpy as np
from pydub import AudioSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import crossfade as cf

RATE = 44100
BLUE = '#53d6ff'
GOLD = '#ffb960'
WHITE = '#f6f5eb'
GREY = '#adbed2'
GRID = '#475674'
MINT = '#9affcc'
BG = '#071019'


def instrument(t: np.ndarray, midi: int, bright: bool) -> np.ndarray:
    phase = 2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * t
    if bright:
        signal = np.sin(phase + 1.2 * np.sin(2 * phase) * np.exp(-9 * t))
        signal += 0.31 * np.sin(phase * 2.007) + 0.12 * np.sin(phase * 3.996)
    else:
        signal = np.sin(phase) + 0.33 * np.sin(phase * 1.998)
        signal += 0.08 * np.sin(phase * 3.011)
    return signal * (1 - np.exp(-250 * t)) * np.exp(-(4.6 if bright else 3.2) * t)


def music(period: float, bright: bool) -> np.ndarray:
    rng = np.random.default_rng(21)
    chords = [(45, 52, 55, 60), (53, 57, 60, 64), (48, 55, 59, 62), (55, 59, 62, 69)]
    tune = (
        [81, 76, 72, 76, 79, 74, 71, 74, 79, 76, 74, 71, 72, 76, 81, 83]
        if bright
        else [69, 72, 76, 72, 69, 72, 67, 64, 67, 71, 74, 71, 67, 69, 67, 62]
    )
    track = np.zeros(round(RATE * period * 32) + 3 * RATE)
    t = np.arange(2 * RATE) / RATE
    kick = np.sin(2 * np.pi * (53 * t + 2.3 * (1 - np.exp(-33 * t)))) * np.exp(-16 * t)
    hat = np.diff(rng.normal(size=len(t) + 1)) * np.exp(-63 * t)
    for i in range(32):
        start = round(i * period * RATE)
        bar = chords[([1, 3, 2, 0] if bright else [0, 1, 2, 3])[(i // 4) % 4]]
        sound = 0.40 * kick + 0.021 * hat
        if i % 2:
            sound += 0.053 * rng.normal(size=len(t)) * np.exp(-24 * t)
        bass = 55 * 2 ** ((bar[0] - 45) / 12)
        sound += (
            0.148
            * np.sin(2 * np.pi * bass * t)
            * (1 - np.exp(-32 * t))
            * np.exp(-4 * t)
        )
        if i % 2 == 0:
            for note in bar[1:]:
                sound += 0.045 * instrument(t * 0.5, note + 12, False)
        sound += 0.137 * instrument(t, tune[i % 16], bright)
        track[start : start + len(t)] += sound
        off = round((i + 0.5) * period * RATE)
        track[off : off + len(t)] += 0.023 * hat + 0.078 * instrument(
            t, bar[i % 4] + 12, bright
        )
    track = track[: -3 * RATE]
    track += np.pad(track[:-13230] * 0.13, (13230, 0))
    track[-220:] *= np.linspace(1, 0, 220)
    return track


def segment(samples: np.ndarray) -> AudioSegment:
    return AudioSegment(
        np.rint(32767 * samples).astype('<i2').tobytes(),
        sample_width=2,
        frame_rate=RATE,
        channels=1,
    )


def polyline(
    samples: np.ndarray,
    left: float,
    right: float,
    center: float,
    height: float,
    color: str,
    start: int = 0,
    stop: int | None = None,
    width: float = 3.0,
    scale: float | None = None,
) -> m.VMobject:
    stop = stop or len(samples)
    values = samples[start:stop]
    indexes = np.linspace(0, len(values) - 1, 240).astype(int)
    x = np.linspace(left, right, len(indexes))
    scale = scale or max(float(np.max(np.abs(values))), 1e-6)
    points = np.column_stack((
        x,
        center + height * values[indexes] / scale,
        np.zeros(len(x)),
    ))
    line = m.VMobject(stroke_color=color, stroke_width=width)
    line.set_points_as_corners(points)
    return line


def label(value: str, size: float = 28, color: str = WHITE) -> m.Text:
    return m.Text(value, font='Microsoft YaHei', font_size=size, color=color)


def rule(y: float, opacity: float = 0.55) -> m.Line:
    return m.Line(
        6.55 * m.LEFT + y * m.UP,
        6.55 * m.RIGHT + y * m.UP,
        color=GRID,
        stroke_width=1.5,
        stroke_opacity=opacity,
    )


class CrossfadeExplainer(m.Scene):
    @override
    def construct(self) -> None:
        self.camera.background_color = BG
        first = music(0.53, False)
        second = music(0.50, True)
        next_input = np.pad(second, (RATE, 0))
        info = cf.getCrossfade(
            segment(first),
            segment(next_input),
            crossfade_strength=1.0,
            curve='smart',
            tempo_match=True,
            agc=True,
            max_duration=8.0,
        )
        start = round(info.start_seconds * RATE)
        overlap = info.samples[:, 0]
        final = np.concatenate((
            first[:start],
            overlap,
            next_input[round(info.fade_seconds * RATE) :],
        ))
        audio = segment(np.clip(final * 0.55, -0.95, 0.95))
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as handle:
            audio.export(handle.name, format='wav')
            audio_path = Path(handle.name)
        self.add_sound(str(audio_path))
        audio_path.unlink(missing_ok=True)

        self._opening()
        self._formula()
        self._window(first, next_input)
        self._beats(first, second, info)
        self._mix(first, next_input, info)
        self._ending()

    def _opening(self) -> None:
        title = label('交叉淡化', 54, WHITE).shift(m.UP * 1.75)
        subtitle = label('两首歌，变成一次连续的呼吸', 25, GREY).shift(m.DOWN * 0.15)
        a = polyline(
            np.sin(np.linspace(0, 9 * np.pi, 280)), -5.6, -0.3, -2.0, 0.55, BLUE
        )
        b = polyline(
            np.sin(np.linspace(0, 8 * np.pi, 280) + 0.9), 0.3, 5.6, -2.0, 0.55, GOLD
        )
        self.play(
            m.FadeIn(title, shift=m.UP * 0.25),
            m.FadeIn(subtitle),
            m.Create(a),
            m.Create(b),
            run_time=1.8,
        )
        self.play(m.Indicate(title, color=MINT, scale_factor=1.07), run_time=0.8)
        self.wait(0.4)
        self.play(
            m.FadeOut(title),
            m.FadeOut(subtitle),
            m.FadeOut(a),
            m.FadeOut(b),
            run_time=0.6,
        )

    def _formula(self) -> None:
        formula = label('mix(t) = A(t) · gA(t) + B(t) · gB(t)', 33, WHITE)
        curves = label('gA 下降       gB 上升', 22, GREY).next_to(
            formula, m.DOWN, buff=0.35
        )
        self.play(m.Write(formula), m.FadeIn(curves, shift=m.DOWN * 0.15), run_time=1.2)
        self.wait(0.8)
        self.play(m.FadeOut(formula), m.FadeOut(curves), run_time=0.5)

    def _window(self, first: np.ndarray, second: np.ndarray) -> None:
        heading = label('1  先看尾巴和开头', 32, WHITE).to_edge(m.UP, buff=0.55)
        current_name = (
            label('当前歌曲 A', 22, BLUE).to_edge(m.LEFT, buff=0.65).shift(m.UP * 1.1)
        )
        next_name = (
            label('下一首歌曲 B', 22, GOLD)
            .to_edge(m.LEFT, buff=0.65)
            .shift(m.DOWN * 1.1)
        )
        top = polyline(first, -4.8, 6.1, 1.05, 0.62, BLUE)
        bottom = polyline(second, -4.8, 6.1, -1.25, 0.62, GOLD)
        frame_a = m.SurroundingRectangle(top, color=BLUE, buff=0.12, stroke_width=2)
        frame_b = m.SurroundingRectangle(bottom, color=GOLD, buff=0.12, stroke_width=2)
        tail = m.Rectangle(
            width=3.9,
            height=1.45,
            color=BLUE,
            fill_color=BLUE,
            fill_opacity=0.12,
            stroke_width=2,
        ).move_to(4.13 * m.RIGHT + 1.05 * m.UP)
        head = m.Rectangle(
            width=2.9,
            height=1.45,
            color=GOLD,
            fill_color=GOLD,
            fill_opacity=0.12,
            stroke_width=2,
        ).move_to(-3.35 * m.RIGHT - 1.25 * m.UP)
        marker = label('尾巴', 19, BLUE).next_to(tail, m.UP, buff=0.12)
        marker2 = label('开头', 19, GOLD).next_to(head, m.DOWN, buff=0.12)
        silence = m.Rectangle(
            width=0.78,
            height=1.45,
            color=GOLD,
            fill_color=BG,
            fill_opacity=0.92,
            stroke_width=2,
        ).move_to(-4.08 * m.RIGHT - 1.25 * m.UP)
        silence_text = label('空白', 16, GREY).move_to(silence.get_center())
        self.play(
            m.FadeIn(heading),
            m.FadeIn(current_name),
            m.FadeIn(next_name),
            m.Create(top),
            m.Create(bottom),
            run_time=1.5,
        )
        self.play(
            m.Create(frame_a),
            m.Create(frame_b),
            m.FadeIn(tail),
            m.FadeIn(head),
            m.FadeIn(marker),
            m.FadeIn(marker2),
            run_time=1.0,
        )
        self.play(m.FadeIn(silence), m.FadeIn(silence_text), run_time=0.6)
        self.wait(0.8)
        self.play(
            m.FadeOut(heading),
            m.FadeOut(current_name),
            m.FadeOut(next_name),
            m.FadeOut(top),
            m.FadeOut(bottom),
            m.FadeOut(frame_a),
            m.FadeOut(frame_b),
            m.FadeOut(tail),
            m.FadeOut(head),
            m.FadeOut(marker),
            m.FadeOut(marker2),
            m.FadeOut(silence),
            m.FadeOut(silence_text),
            run_time=0.7,
        )

    def _beats(
        self, first: np.ndarray, second: np.ndarray, info: cf.CrossFadeInfo
    ) -> None:
        bpm_a, _ = cf._analyze_rhythm(first[:, None], RATE, tail=True)
        bpm_b, _ = cf._analyze_rhythm(second[:, None], RATE)
        heading = label('2  拍点慢慢对上', 32, WHITE).to_edge(m.UP, buff=0.55)
        left = -3.35
        base = rule(0.0)
        beats_b = [left + i * 0.95 for i in range(8)]
        beats_a = [left + 0.42 + i * (0.95 / info.target_speed) for i in range(8)]
        dots_a = m.VGroup(*[
            m.Dot(np.array([x, 1.3, 0]), radius=0.08, color=BLUE) for x in beats_a
        ])
        dots_b = m.VGroup(*[
            m.Dot(np.array([x, -1.3, 0]), radius=0.08, color=GOLD) for x in beats_b
        ])
        grid_a = m.VGroup(*[
            m.Line(
                np.array([x, 0.85, 0]),
                np.array([x, 1.7, 0]),
                color=BLUE,
                stroke_opacity=0.35,
            )
            for x in beats_a
        ])
        grid_b = m.VGroup(*[
            m.Line(
                np.array([x, -1.7, 0]),
                np.array([x, -0.85, 0]),
                color=GOLD,
                stroke_opacity=0.35,
            )
            for x in beats_b
        ])
        label_a = label(f'A  {bpm_a:.0f} BPM', 21, BLUE).move_to(
            m.LEFT * 4.9 + m.UP * 2.1
        )
        label_b = label(f'B  {bpm_b:.0f} BPM', 21, GOLD).move_to(
            m.LEFT * 4.9 + m.DOWN * 2.1
        )
        arrow = m.Arrow(m.LEFT * 0.1, m.RIGHT * 0.1, color=MINT, buff=0.1).move_to(
            m.ORIGIN
        )
        speed = label(f'A × {info.target_speed:.2f}', 22, MINT).next_to(
            arrow, m.UP, buff=0.16
        )
        fade = m.VGroup(*[
            m.Line(
                np.array([x, -0.75, 0]),
                np.array([x, 0.75, 0]),
                color=MINT,
                stroke_width=2,
            )
            for x in np.linspace(-2.2, 2.2, 7)
        ])
        self.play(
            m.FadeIn(heading),
            m.Create(base),
            m.Create(grid_a),
            m.Create(grid_b),
            m.FadeIn(dots_a),
            m.FadeIn(dots_b),
            m.FadeIn(label_a),
            m.FadeIn(label_b),
            run_time=1.3,
        )
        self.play(m.FadeIn(arrow), m.FadeIn(speed), run_time=0.55)
        self.play(
            *(
                dot.animate.move_to(np.array([x, 1.3, 0]))
                for dot, x in zip(dots_a, beats_b)
            ),
            m.Transform(
                grid_a,
                m.VGroup(*[
                    m.Line(
                        np.array([x, 0.85, 0]),
                        np.array([x, 1.7, 0]),
                        color=BLUE,
                        stroke_opacity=0.35,
                    )
                    for x in beats_b
                ]),
            ),
            run_time=1.5,
            rate_func=m.rate_functions.ease_in_out_cubic,
        )
        self.play(m.FadeIn(fade), run_time=0.45)
        self.play(
            m.Indicate(dots_a, color=BLUE, scale_factor=1.35),
            m.Indicate(dots_b, color=GOLD, scale_factor=1.35),
            run_time=0.9,
        )
        self.play(
            m.FadeOut(heading),
            m.FadeOut(base),
            m.FadeOut(grid_a),
            m.FadeOut(grid_b),
            m.FadeOut(dots_a),
            m.FadeOut(dots_b),
            m.FadeOut(label_a),
            m.FadeOut(label_b),
            m.FadeOut(arrow),
            m.FadeOut(speed),
            m.FadeOut(fade),
            run_time=0.7,
        )

    def _mix(
        self, first: np.ndarray, second: np.ndarray, info: cf.CrossFadeInfo
    ) -> None:
        heading = label('3  两段波形，合成一段声音', 32, WHITE).to_edge(m.UP, buff=0.55)
        y_a, y_b, y_mix = 1.8, -0.05, -2.45
        left, right = -4.75, 5.95
        count = len(info.samples)
        a_start = max(0, round(info.start_seconds * RATE))
        source_a = first[a_start : a_start + count]
        if len(source_a) < count:
            source_a = np.pad(source_a, (0, count - len(source_a)), mode='edge')
        source_b = second[:count]
        if len(source_b) < count:
            source_b = np.pad(source_b, (0, count - len(source_b)))
        output = info.samples[:, 0]
        profile_a = np.asarray(info.fade_out_profile, dtype=np.float32)
        profile_b = np.asarray(info.fade_in_profile, dtype=np.float32)
        timeline = np.linspace(0.0, 1.0, count)
        gain_a = np.interp(timeline, np.linspace(0.0, 1.0, len(profile_a)), profile_a)
        gain_b = np.interp(timeline, np.linspace(0.0, 1.0, len(profile_b)), profile_b)
        samples_scale = max(
            float(np.percentile(np.abs(source_a), 99)),
            float(np.percentile(np.abs(source_b), 99)),
            float(np.percentile(np.abs(output), 99)),
            1e-6,
        )
        progress = m.ValueTracker(0.0)
        guides = m.VGroup(rule(y_a), rule(y_b), rule(y_mix))
        ghost_a = polyline(
            source_a, left, right, y_a, 0.78, BLUE, scale=samples_scale
        ).set_opacity(0.19)
        ghost_b = polyline(
            source_b, left, right, y_b, 0.78, GOLD, scale=samples_scale
        ).set_opacity(0.19)
        name_a = label('A', 23, BLUE).move_to(m.LEFT * 5.75 + y_a * m.UP)
        name_b = label('B', 23, GOLD).move_to(m.LEFT * 5.75 + y_b * m.UP)
        name_mix = label('MIX', 20, MINT).move_to(m.LEFT * 5.57 + y_mix * m.UP)

        def reveal(
            values: np.ndarray, gain: np.ndarray, center: float, color: str
        ) -> m.VMobject:
            visible = max(2, round(count * float(progress.get_value())))
            edge = left + (right - left) * visible / count
            return polyline(
                values[:visible] * gain[:visible],
                left,
                edge,
                center,
                0.78,
                color,
                scale=samples_scale,
            )

        def reveal_mix() -> m.VMobject:
            visible = max(2, round(count * float(progress.get_value())))
            edge = left + (right - left) * visible / count
            return polyline(
                output[:visible], left, edge, y_mix, 0.88, MINT, scale=samples_scale
            )

        faded_a = m.always_redraw(lambda: reveal(source_a, gain_a, y_a, BLUE))
        faded_b = m.always_redraw(lambda: reveal(source_b, gain_b, y_b, GOLD))
        mixed = m.always_redraw(reveal_mix)
        self.play(
            m.FadeIn(heading),
            m.FadeIn(guides),
            m.FadeIn(name_a),
            m.FadeIn(name_b),
            m.FadeIn(name_mix),
            m.Create(ghost_a),
            m.Create(ghost_b),
            run_time=1.2,
        )
        self.add(faded_a, faded_b, mixed)
        self.play(
            progress.animate.set_value(1.0),
            run_time=5.5,
            rate_func=m.rate_functions.smooth,
        )
        self.play(m.Indicate(mixed, color=WHITE, scale_factor=1.02), run_time=0.8)
        self.play(
            m.FadeOut(heading),
            m.FadeOut(guides),
            m.FadeOut(name_a),
            m.FadeOut(name_b),
            m.FadeOut(name_mix),
            m.FadeOut(ghost_a),
            m.FadeOut(ghost_b),
            m.FadeOut(faded_a),
            m.FadeOut(faded_b),
            m.FadeOut(mixed),
            run_time=0.7,
        )
        self.clear()

    def _ending(self) -> None:
        line = label('没有硬切。只有连续的能量。', 36, WHITE)
        small = label('尾巴  →  重叠  →  开头', 24, MINT)
        self.play(
            m.FadeIn(line, shift=m.UP * 0.2),
            m.FadeIn(small, shift=m.DOWN * 0.2),
            run_time=1.2,
        )
        self.wait(1.1)
        self.play(m.FadeOut(line), m.FadeOut(small), run_time=0.7)


if __name__ == '__main__':
    CrossfadeExplainer().render()
