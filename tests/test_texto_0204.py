"""0.20.4: letra sin tiempos guiada por Whisper (trozos de voz, líneas fiables y sueltas)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from karaoke_app import alignment  # noqa: E402
from karaoke_app.lyrics import Word, from_text  # noqa: E402
from test_lyrics import VOCAB, fake_emissions  # noqa: E402

LYRIC = [("quiero", 1.0, 1.6), ("cantar", 2.0, 2.6), ("contigo", 6.0, 6.8), ("hoy", 7.2, 7.6)]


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


def test_place_lines_marks_repeated_and_unheard_lines_loose(monkeypatch):
    from karaoke_app import lyrics_verify
    from karaoke_app.lyrics import Line, Lyrics

    monkeypatch.setattr(lyrics_verify, "FIRM_UNIQUE", True)

    cand = from_text("hola que tal\nuooh\nme voy a casa\nuooh\nnada que ver aqui")
    heard = Lyrics([Line("hola que tal", [Word(w) for w in "hola que tal".split()], 1.0, 2.0),
                    Line("uooh", [Word("uooh")], 3.0, 3.5),
                    Line("me voy a casa", [Word(w) for w in "me voy a casa".split()], 5.0, 7.0)])
    m = lyrics_verify.compare(cand, heard)
    assert lyrics_verify.place_lines(cand, heard, m)
    assert [l.loose for l in cand.lines] == [False, True, False, True, True]


def test_loose_lines_are_free_between_firm_neighbours():
    lp, spf = fake_emissions(LYRIC, 10.0)
    vocab = alignment.Vocab(VOCAB)
    lyr = from_text("quiero cantar\ncontigo hoy")
    lyr.lines[0].start, lyr.lines[0].end = 0.5, 3.0
    lyr.lines[1].start, lyr.lines[1].end = 0.5, 1.0  # hora muy mal puesta, pero suelta
    lyr.lines[1].loose = True
    alignment.align_lyrics(lyr, lp, spf, vocab, 10.0)
    assert lyr.lines[1].words[0].start == pytest.approx(6.0, abs=0.1)


def test_whisper_that_barely_understands_does_not_guide():
    from karaoke_app import lyrics_verify
    from karaoke_app.lyrics import Line, Lyrics

    cand = from_text("hola que tal\nme voy a casa\nnada que ver aqui\notra cosa distinta")
    heard = Lyrics([Line("hola", [Word("hola")], 1.0, 2.0), Line("blabla", [Word("blabla")], 5.0, 6.0)])
    m = lyrics_verify.compare(cand, heard)
    assert m.similarity < lyrics_verify.GUIDE_MIN_SIMILARITY
    assert not lyrics_verify.place_lines(cand, heard, m)
    assert not cand.has_line_times()


def test_whisper_retry_after_oom_gets_fresh_audio(monkeypatch):
    from karaoke_app import gpu_memory

    monkeypatch.setattr(gpu_memory, "release_separation", lambda: True)
    t = alignment.WhisperTranscriber.__new__(alignment.WhisperTranscriber)
    t.device, t.batch_size = "cuda", 8
    calls = []

    def pipe(inp, batch_size, **kw):
        inp.pop("raw")  # como el pipeline de transformers
        calls.append(batch_size)
        if len(calls) == 1:
            raise RuntimeError("CUDA out of memory. Tried to allocate 1.00 GiB")
        return {"chunks": [{"timestamp": (0.0, 0.5), "text": "hola"}]}

    t.pipe = pipe
    audio = np.full(alignment.SAMPLE_RATE * 2, 0.3, np.float32)
    assert [x[2] for x in t(audio, "es")] == ["hola"] and calls == [8, 4]


def test_lost_lines_are_spread_over_the_voice_between_good_lines():
    """Líneas que la IA no oyó, apiñadas: se reparten por la voz entre las líneas bien oídas."""
    lyr = from_text("hola amor\nuno dos\ntres cuatro\nadios ya")
    w = lyr.words
    times = [(1.0, 1.4, 0.9), (1.5, 1.9, 0.9),       # bien oída
             (2.0, 2.1, 0.0), (2.1, 2.2, 0.0),       # perdidas, apiñadas al principio del hueco
             (2.2, 2.3, 0.02), (2.3, 2.4, 0.0),
             (20.0, 20.4, 0.9), (20.5, 20.9, 0.9)]   # bien oída
    for word, (a, b, c) in zip(w, times):
        word.start, word.end, word.score = a, b, c
    active = np.zeros(250, dtype=bool)
    active[100:180] = True  # se canta de 10 a 18 s
    assert alignment.spread_lost_lines(lyr, active) == 2
    assert 10.0 <= w[2].start < w[3].start < w[4].start < w[5].start < 18.0
    assert w[0].start == 1.0 and w[6].start == 20.0
    # Si ya cubren la voz de su hueco, no se tocan
    assert alignment.spread_lost_lines(lyr, active) == 0


def test_squeezed_lines_count_as_lost():
    lyr = from_text("uno dos tres cuatro")
    for k, w in enumerate(lyr.words):
        w.start, w.end, w.score = 5.0 + 0.1 * k, 5.1 + 0.1 * k, 0.9
    assert alignment._squeezed(lyr.lines[0], 4.0)          # 4 palabras en 0,4 s
    assert not alignment._squeezed(lyr.lines[0], None)
    assert not alignment._squeezed(lyr.lines[0], 20.0)
