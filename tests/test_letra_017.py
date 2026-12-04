"""Pruebas de la 0.17: letra mejor sincronizada y más rápida.

- El LRC guía el alineado de toda la canción de una pasada (en vez de encerrar cada línea).
- La letra se elige colocando cada candidata sobre la voz (sin Whisper).
- El inicio y el final de cada palabra siguen a la voz.
- Las palabras entre paréntesis se buscan en la pista de coros.
"""
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from karaoke_app import alignment  # noqa: E402
from karaoke_app.lyrics import Word, from_text, parse_lrc  # noqa: E402
from test_lyrics import VOCAB, FakeEmitter, fake_emissions, libdir, write_vocals  # noqa: E402,F401

VOC = alignment.Vocab(VOCAB)


def lrc(lines):
    return parse_lrc("".join(f"[{int(t // 60):02d}:{t % 60:05.2f}]{text}\n" for t, text in lines))


def noisy(lp, sigma, seed=0):
    rng = np.random.default_rng(seed)
    lp = lp + rng.normal(0, sigma, lp.shape).astype(np.float32)
    return lp - np.log(np.exp(lp).sum(1, keepdims=True))


def random_song(n_words=300, seed=0):
    rng = np.random.default_rng(seed)
    words, t = [], 3.0
    for i in range(n_words):
        w = "".join(rng.choice(list("abcdefghijklmnoprstuv"), rng.integers(2, 7)))
        d = 0.12 * len(w)
        words.append((w, t, t + d))
        t += d + 0.15 + (2.5 if i % 30 == 29 else 0.0)
    return words, t + 3.0


# ---- Viterbi con banda ------------------------------------------------------------
def test_banded_viterbi_gives_the_same_result_and_is_faster():
    words, dur = random_song()
    lp, spf = fake_emissions(words, dur, sharp=3.0)
    lp = noisy(lp, 1.0)
    toks, starts, lo, hi = [], [], [], []
    for w, a, b in words:
        ids = VOC.encode_word(w)
        starts.append(len(toks))
        toks += ids
        lo += [int((a - 8) / spf)] * len(ids)
        hi += [int((b + 8) / spf)] * len(ids)
    t0 = time.perf_counter()
    full = alignment.ctc_align(lp, toks, VOC.blank, starts, 1.0)
    t1 = time.perf_counter()
    band = alignment.ctc_align(lp, toks, VOC.blank, starts, 1.0, token_bounds=(np.array(lo), np.array(hi)))
    t2 = time.perf_counter()
    assert band == full
    assert (t2 - t1) < (t1 - t0)
    # Una banda imposible (el token no cabe donde se le deja) no rompe: devuelve None
    assert alignment.ctc_align(lp[:100], toks[:3], VOC.blank, [0], 1.0,
                               token_bounds=(np.array([99, 99, 99]), np.array([99, 99, 99]))) is None


# ---- el LRC guía, no encierra --------------------------------------------------------
TRUTH = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("contigo", 9.0, 9.8), ("hoy", 10.0, 10.3),
         ("bailar", 14.0, 14.6), ("siempre", 14.8, 15.4)]


def test_lrc_line_four_seconds_off_is_found_by_the_guided_pass():
    truth = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("contigo", 9.0, 9.8), ("hoy", 10.0, 10.3),
             ("bailar", 18.0, 18.6), ("siempre", 18.8, 19.4)]
    lp, spf = fake_emissions(truth, 25.0)
    lp = noisy(lp, 1.0)
    # La segunda línea en el LRC está 4 s después de cuando se canta (más de lo que buscaba la 0.16)
    text = [(1.9, "Quiero cantar"), (13.0, "Contigo hoy"), (17.9, "Bailar siempre")]
    old = lrc(text)
    alignment.align_lyrics(old, lp, spf, VOC, 25.0, guided=False)
    assert abs(old.words[2].start - 9.0) > 1.0

    new = lrc(text)
    alignment.align_lyrics(new, lp, spf, VOC, 25.0)
    assert [round(w.start, 1) for w in new.words] == [2.0, 2.7, 9.0, 10.0, 18.0, 18.8]


def test_repeated_chorus_goes_where_the_lrc_says():
    """Dos líneas iguales: la voz no sabe cuál es cuál; la hora del LRC desempata."""
    truth = [("hola", 2.0, 2.6), ("amor", 2.8, 3.4), ("hola", 12.0, 12.6), ("amor", 12.8, 13.4)]
    lp, spf = fake_emissions(truth, 20.0)
    lyr = lrc([(2.2, "Hola amor"), (12.3, "Hola amor")])
    alignment.align_lyrics(lyr, lp, spf, VOC, 20.0)
    assert [round(w.start, 1) for w in lyr.words] == [2.0, 2.8, 12.0, 12.8]


def test_whole_lrc_shifted_is_corrected(capsys):
    truth = [(w, a + 3.0, b + 3.0) for w, a, b in TRUTH] + [("uno", 20.0, 20.4), ("dos", 20.6, 21.0)]
    lp, spf = fake_emissions(truth, 30.0)
    lyr = lrc([(2.0, "Quiero cantar"), (9.0, "Contigo hoy"), (14.0, "Bailar siempre"), (17.0, "Uno dos")])
    alignment.align_lyrics(lyr, lp, spf, VOC, 30.0)
    assert [round(w.start, 1) for w in lyr.words] == [5.0, 5.7, 12.0, 13.0, 17.0, 17.8, 20.0, 20.6]
    assert "desplazados" in capsys.readouterr().out


# ---- cuánto encaja una letra con la voz -------------------------------------------------
def test_audio_match_separates_right_wrong_and_incomplete_lyrics():
    lp, spf = fake_emissions(TRUTH, 20.0, sharp=4.0)
    lp = noisy(lp, 1.0)
    audio = np.zeros(int(20.0 * 16000), np.float32)
    active = np.zeros(200, bool)
    for _w, a, b in TRUTH:
        active[int(a * 10):int(b * 10)] = True

    def match(text):
        st = {}
        alignment.align_lyrics(from_text(text), lp, spf, VOC, 20.0, active, stats=st)
        return st["match"]

    right = match("Quiero cantar\nContigo hoy\nBailar siempre")
    missing = match("Quiero cantar\nContigo hoy")
    wrong = match("Tengo frio\nMucha lluvia\nPor la tarde")
    # Con un vocabulario de juguete la letra equivocada comparte muchas letras; en canciones
    # reales saca como mucho 0,27 (medido el 01-12)
    assert right >= alignment.AUDIO_MATCH_MIN and right - wrong > 0.3
    assert right >= missing > wrong
    del audio


def test_choose_and_sync_picks_the_right_lyrics_without_whisper(tmp_path):
    vocals = write_vocals(tmp_path / "vocals.flac", active=[(a, b) for _w, a, b in TRUTH], seconds=20.0)
    wrong = lrc([(2.0, "Tengo frio"), (9.0, "Mucha lluvia")])
    right = from_text("Quiero cantar\nContigo hoy\nBailar siempre", source="lyrics.ovh")
    calls = []

    class Counting(FakeEmitter):
        def __call__(self, audio, progress=None, check_cancel=None):
            calls.append(len(audio))
            return super().__call__(audio, progress, check_cancel)

    em = Counting(TRUTH)
    missing = from_text("Quiero cantar\nContigo hoy", source="incompleta")
    choice = alignment.choose_and_sync([wrong, missing, right, right], vocals, "es", "cpu", _emitter=em)
    # A la incompleta le falta voz por explicar: con el mismo % de palabras, gana la completa
    assert choice.index == 2 and choice.lyrics.source == "lyrics.ovh"
    assert choice.match >= alignment.AUDIO_MATCH_MIN > choice.matches[0]
    assert choice.matches[3] == choice.matches[2]  # repetida: no se vuelve a alinear
    assert [round(w.start, 1) for w in choice.lyrics.words] == [2.0, 2.7, 9.0, 10.0, 14.0, 14.8]
    assert choice.lyrics.match == choice.match
    assert len(calls) == 1  # la voz se analiza una sola vez para todas las candidatas
    # La sincronización que viene después de la misma canción no vuelve a analizar la voz
    alignment.synchronize(vocals, right, "es", "cpu", _emitter=em)
    assert len(calls) == 1


# ---- seguir a la voz ------------------------------------------------------------------
def tone(seconds, spans, sr=16000):
    t = np.arange(int(seconds * sr)) / sr
    x = np.zeros_like(t)
    for a, b in spans:
        m = (t >= a) & (t < b)
        x[m] = 0.3 * np.sin(2 * np.pi * 300 * t[m])
    return x.astype(np.float32)


def test_follow_voice_moves_start_to_the_attack_and_holds_long_notes(monkeypatch):
    monkeypatch.setattr(alignment, "SNAP_ATTACK", True)
    audio = tone(6.0, [(1.00, 2.80), (3.0, 3.5)])
    words = [Word("hola", 1.08, 1.40, 0.8), Word("mundo", 3.0, 3.3, 0.7)]
    alignment.follow_voice(words, audio)
    assert words[0].start == pytest.approx(1.0, abs=0.03)   # empieza con la voz, no 80 ms tarde
    assert words[0].end == pytest.approx(2.8, abs=0.05)     # la nota larga sigue rellenándose
    assert words[1].end == pytest.approx(3.5, abs=0.05)
    # Las palabras puestas a mano (sin confianza) no se tocan
    manual = [Word("hola", 1.08, 1.40, None)]
    alignment.follow_voice(manual, audio)
    assert (manual[0].start, manual[0].end) == (1.08, 1.40)
    # Por defecto (0.17) el inicio no se mueve; solo se alargan las notas largas
    monkeypatch.setattr(alignment, "SNAP_ATTACK", False)
    words = [Word("hola", 1.08, 1.40, 0.8)]
    alignment.follow_voice(words, audio)
    assert words[0].start == 1.08 and words[0].end == pytest.approx(2.8, abs=0.05)


def test_follow_voice_never_overlaps_the_next_word():
    audio = tone(4.0, [(0.5, 3.0)])
    words = [Word("la", 0.5, 0.8, 0.9), Word("la", 1.5, 1.8, 0.9)]
    alignment.follow_voice(words, audio)
    assert words[0].end <= words[1].start


# ---- coros -----------------------------------------------------------------------------
def test_backing_flags_follow_parentheses():
    line = from_text("Te quiero (te quiero) siempre").lines[0]
    assert alignment.backing_flags(line) == [False, False, True, True, False]
    assert alignment.backing_flags(from_text("[Oh oh] ya").lines[0]) == [True, True, False]


def test_words_in_parentheses_are_found_in_the_backing_track():
    lead = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("siempre", 6.0, 6.6)]
    backing = [("cantar", 3.6, 4.2)]  # el coro repite «cantar» mientras la voz calla
    lp, spf = fake_emissions(lead, 10.0)
    blp, _ = fake_emissions(backing, 10.0)
    lyr = from_text("Quiero cantar (cantar)\nSiempre")
    alignment.align_lyrics(lyr, lp, spf, VOC, 10.0, backing_log_probs=blp)
    assert [round(w.start, 1) for w in lyr.words] == [2.0, 2.7, 3.6, 6.0]
    # Sin pista de coros se buscan en la voz principal, como antes
    lyr2 = from_text("Quiero cantar (cantar)\nSiempre")
    alignment.align_lyrics(lyr2, lp, spf, VOC, 10.0)
    assert lyr2.is_synced()


def test_backing_track_silent_is_ignored(tmp_path):
    from karaoke_app import stemfile  # noqa: F401 - asegura que se puede importar

    silent = write_vocals(tmp_path / "backing.flac", active=())
    assert alignment.load_backing_16k(silent) is None
    assert alignment.load_backing_16k(None) is None
    sung = write_vocals(tmp_path / "coros.flac")
    assert alignment.load_backing_16k(sung) is not None


# ---- el trabajo de letra --------------------------------------------------------------
def test_lyrics_job_picks_lyrics_with_the_aligner_and_skips_whisper(libdir, monkeypatch, tmp_path):
    from karaoke_app import config, jobs as jobs_mod, lyrics_local, lyrics_search
    from karaoke_app import library as lib
    from test_lyrics import _wait
    from tests.test_core import make_song

    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "cancion.flac", title="Tema", artist="Grupo"))
    song.stems_dir.mkdir(parents=True)
    for name in config.STEM_NAMES:
        write_vocals(song.stem_path(name), active=[(a, b) for _w, a, b in TRUTH], seconds=20.0)
    library.set_status(song.id, lib.SEPARATED)

    monkeypatch.setattr(lyrics_local, "find_local", lambda *a, **k: None)
    monkeypatch.setattr(lyrics_search, "candidates", lambda *a, **k: [
        lyrics_search.LyricsResult("LRCLIB", "Tema", "Grupo", synced="[00:02.00]Tengo frio\n[00:09.00]Mucha lluvia\n"),
        lyrics_search.LyricsResult("lyrics.ovh", "Tema", "Grupo", plain="Quiero cantar\nContigo hoy\nBailar siempre"),
    ])

    # 0.20.4: la letra elegida no trae tiempos por línea: Whisper solo dice dónde va cada línea
    from karaoke_app.lyrics import Line, Lyrics

    heard = []

    def whisper(*a, **k):
        heard.append(1)
        return Lyrics([Line(" ".join(w for w, *_t in TRUTH[i:i + 2]),
                            [Word(w) for w, *_t in TRUTH[i:i + 2]], TRUTH[i][1], TRUTH[i + 1][2])
                       for i in (0, 2, 4)], "es", "transcripcion")

    monkeypatch.setattr(alignment, "transcribe_vocals", whisper)
    monkeypatch.setattr(alignment, "get_emitter", lambda *a, **k: FakeEmitter(TRUTH))
    q = jobs_mod.JobQueue(library, config.Settings())
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_status == lib.LYR_SYNCED, song.lyrics_error
    lyr = song.load_lyrics()
    assert lyr.source == "lyrics.ovh" and lyr.match >= alignment.AUDIO_MATCH_MIN
    assert [round(w.start, 1) for w in lyr.words] == [2.0, 2.7, 9.0, 10.0, 14.0, 14.8]
    assert heard == [1]
    q.shutdown()
    library.close()


# ---- 0.17.1: letra dudosa → repaso con Whisper avisando, y se queda la mejor --------------
def test_doubtful_lyrics_go_slow_with_notice_and_keep_the_better(libdir, monkeypatch, tmp_path):
    from karaoke_app import config, jobs as jobs_mod, lyrics_local, lyrics_search
    from karaoke_app import library as lib
    from test_lyrics import _wait
    from tests.test_core import make_song

    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "cancion.flac", title="Tema", artist="Grupo"))
    song.stems_dir.mkdir(parents=True)
    for name in config.STEM_NAMES:
        write_vocals(song.stem_path(name), active=[(a, b) for _w, a, b in TRUTH], seconds=20.0)
    library.set_status(song.id, lib.SEPARATED)

    monkeypatch.setattr(lyrics_local, "find_local", lambda *a, **k: None)
    monkeypatch.setattr(lyrics_search, "candidates", lambda *a, **k: [
        lyrics_search.LyricsResult("LRCLIB", "Tema", "Grupo", synced="[00:02.00]Tengo frio\n[00:09.00]Mucha lluvia\n"),
        lyrics_search.LyricsResult("lyrics.ovh", "Tema", "Grupo", plain="Quiero cantar\nContigo hoy\nBailar siempre"),
    ])
    # Todo cuenta como dudoso, y Whisper "oye" mal (la letra equivocada): el repaso no mejora
    monkeypatch.setattr(alignment, "AUDIO_MATCH_SURE", 1.01)
    calls = []

    def bad_whisper(*a, **k):
        calls.append(1)
        tr = from_text("Tengo frio\nMucha lluvia")
        for w, t in zip(tr.words, (2.0, 2.7, 9.0, 10.0)):
            w.start, w.end = t, t + 0.5
        for line in tr.lines:
            line.start, line.end = line.words[0].start, line.words[-1].end
        return tr

    monkeypatch.setattr(alignment, "transcribe_vocals", bad_whisper)
    monkeypatch.setattr(alignment, "get_emitter", lambda *a, **k: FakeEmitter(TRUTH))
    q = jobs_mod.JobQueue(library, config.Settings())
    notices = []
    q.slow_notice.connect(lambda sid, msg: notices.append(msg))
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert calls, "la letra dudosa se repasa con Whisper"
    assert notices and "s más" in notices[0]
    assert song.lyrics_status == lib.LYR_SYNCED, song.lyrics_error
    lyr = song.load_lyrics()
    assert lyr.source == "lyrics.ovh"  # se queda la rápida, que encaja mejor
    assert [round(w.start, 1) for w in lyr.words] == [2.0, 2.7, 9.0, 10.0, 14.0, 14.8]
    q.shutdown()
    library.close()


def test_slow_pass_estimate():
    assert alignment.slow_pass_seconds(240, "turbo") == 20
    assert alignment.slow_pass_seconds(240, "large-v3") == 50


def test_whisper_guided_lines_are_not_taken_for_a_shifted_lrc(capsys):
    """0.20.4: con la guía de Whisper las líneas empiezan antes a propósito; no es un desfase."""
    truth = [(w, a + 3.0, b + 3.0) for w, a, b in TRUTH] + [("uno", 20.0, 20.4), ("dos", 20.6, 21.0)]
    lp, spf = fake_emissions(truth, 30.0)
    lyr = lrc([(2.0, "Quiero cantar"), (9.0, "Contigo hoy"), (14.0, "Bailar siempre"), (17.0, "Uno dos")])
    lyr.whisper_guided = True
    alignment.align_lyrics(lyr, lp, spf, VOC, 30.0)
    assert "desplazados" not in capsys.readouterr().out
