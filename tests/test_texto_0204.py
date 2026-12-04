"""0.20.4 (en pruebas): guía de tiempos para la letra sin tiempos (alignment.TEXT_GUIDE)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from karaoke_app import alignment  # noqa: E402
from karaoke_app.lyrics import Line, Word, from_text  # noqa: E402
from test_lyrics import VOCAB, fake_emissions  # noqa: E402

LYRIC = [("quiero", 1.0, 1.6), ("cantar", 2.0, 2.6), ("contigo", 6.0, 6.8), ("hoy", 7.2, 7.6)]


def test_spread_follows_voice_and_size():
    active = np.zeros(100, bool)
    active[20:40] = True   # voz de 2 a 4 s
    active[60:80] = True   # y de 6 a 8 s
    w = alignment._spread([10, 10], 0.0, 10.0, active)
    assert w[0][0] == pytest.approx(2.0, abs=0.15) and w[1][0] == pytest.approx(6.0, abs=0.15)
    assert alignment._spread([1, 3], 0.0, 4.0, None)[1][0] == pytest.approx(1.0, abs=0.15)


def test_anchor_windows_keep_sure_lines_and_spread_the_rest():
    lines = [Line(t, [Word(t)]) for t in ("uno", "dos", "tres")]
    units = [(l, l.words) for l in lines]
    for l, (s, sc) in zip(lines, [(1.0, 0.9), (50.0, 0.9), (9.0, 0.9)]):
        l.words[0].start, l.words[0].end, l.words[0].score = s, s + 0.5, sc
    even = [(1.0, 4.0), (5.0, 8.0), (9.0, 12.0)]
    w = alignment._anchor_windows(units, even, 20.0, None)
    assert w[0] == (1.0, 1.5) and w[2] == (9.0, 9.5)
    assert 1.5 <= w[1][0] < 9.0  # la que saltó a 50 s vuelve entre sus vecinas


@pytest.mark.parametrize("guide", ["reparto", "anclas"])
def test_guides_keep_a_clean_alignment(monkeypatch, guide):
    lp, spf = fake_emissions(LYRIC, 10.0)
    vocab = alignment.Vocab(VOCAB)
    ref = from_text("quiero cantar\ncontigo hoy")
    alignment.align_lyrics(ref, lp, spf, vocab, 10.0)
    monkeypatch.setattr(alignment, "TEXT_GUIDE", guide)
    lyr = from_text("quiero cantar\ncontigo hoy")
    alignment.align_lyrics(lyr, lp, spf, vocab, 10.0)
    for a, b in zip(ref.words, lyr.words):
        assert b.start == pytest.approx(a.start, abs=0.05), b.text


def test_voice_pieces_cut_at_silences_and_stay_short():
    sr = alignment.SAMPLE_RATE
    audio = np.zeros(int(70 * sr), np.float32)
    rng = np.random.default_rng(0)
    for a, b in [(1, 10), (12, 20), (25, 66)]:  # el último, 41 s seguidos
        audio[a * sr:b * sr] = rng.normal(0, 0.3, (b - a) * sr)
    p = alignment.voice_pieces(audio)
    assert all(b - a <= alignment.PIECE_MAX + 0.5 for a, b in p)
    assert p[0][0] == pytest.approx(0.8, abs=0.15) and p[0][1] == pytest.approx(20.2, abs=0.15)
    assert p[-1][1] == pytest.approx(66.2, abs=0.15)
    voiced = sum(b - a for a, b in p)
    assert voiced >= 9 + 8 + 41


def test_whisper_times_are_offset_by_piece():
    t = alignment.WhisperTranscriber.__new__(alignment.WhisperTranscriber)
    t.device, t.batch_size = "cpu", 4
    sr = alignment.SAMPLE_RATE
    audio = np.zeros(int(40 * sr), np.float32)
    audio[2 * sr:5 * sr] = 0.3
    audio[30 * sr:33 * sr] = 0.3

    def pipe(inp, batch_size, **kw):
        return [{"chunks": [{"timestamp": (0.5, 1.5), "text": f"frase {k}"}]} for k in range(len(inp))]

    t.pipe = pipe
    segs = t(audio, "es")
    assert [round(a, 1) for a, _b, _t in segs] == [2.3, 30.3]
