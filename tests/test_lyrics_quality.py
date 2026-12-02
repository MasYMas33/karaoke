"""Pruebas de la letra con menos errores: archivo local, varias candidatas y comprobación con la voz."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from karaoke_app import alignment, lyrics_local, lyrics_search, lyrics_verify  # noqa: E402
from karaoke_app.lyrics import Line, Lyrics, Word, expand_repeats, from_text, parse_lrc  # noqa: E402
from tests.test_lyrics import _wait, libdir, write_vocals  # noqa: E402,F401


def transcript(lines):
    """Transcripción falsa: [(inicio, fin, "texto")]."""
    return Lyrics([Line(t, [Word(w) for w in t.split()], start=a, end=b) for a, b, t in lines], "es",
                  "transcripcion")


SUNG = transcript([(10, 13, "te quiero mi amor"), (14, 17, "no me dejes nunca"),
                   (20, 23, "te quiero mi amor"), (24, 27, "baila conmigo hoy")])


def test_expand_repeats():
    assert expand_repeats("Te quiero (x2)\nAdiós") == "Te quiero\nTe quiero\nAdiós"
    assert expand_repeats("Ven [3x]") == "Ven\nVen\nVen"
    assert expand_repeats("normal x") == "normal x"
    assert len(from_text("Hola amor (x2)").lines) == 2


def test_compare_prefers_the_lyrics_that_are_sung():
    right = from_text("Te quiero, mi amor\nNo me dejes nunca (x1)\nTe quiero mi amor\nBaila conmigo hoy")
    other = from_text("Esta es otra canción\nque no se parece en nada")
    idx, m = lyrics_verify.choose([other, right], SUNG)
    assert idx == 1 and m.similarity > 0.9
    assert lyrics_verify.compare(other, SUNG).similarity < 0.2
    # Whisper se equivoca en una palabra: sigue cuadrando
    assert lyrics_verify.compare(from_text("te quiero mi amor"), transcript([(0, 2, "te quiere mi amor")])
                                 ).similarity == 0.75


def test_place_lines_follows_the_voice():
    lyr = from_text("Te quiero mi amor\nNo me dejes nunca\nTe quiero mi amor\nBaila conmigo hoy")
    m = lyrics_verify.compare(lyr, SUNG)
    assert lyrics_verify.place_lines(lyr, SUNG, m, margin=1.0)
    assert [l.start for l in lyr.lines] == [9.0, 13.0, 19.0, 23.0]
    assert lyr.has_line_times() and lyr.lines[-1].end is None
    # Sin coincidencias no se inventa nada
    bad = from_text("nada que ver\ncon esto")
    assert not lyrics_verify.place_lines(bad, SUNG, lyrics_verify.compare(bad, SUNG))


def test_sidecar_lrc_and_txt(tmp_path):
    song = tmp_path / "tema.mp3"
    song.write_bytes(b"")
    assert lyrics_local.find_local(song) is None
    (tmp_path / "tema.txt").write_text("Hola mundo\nAdiós", encoding="cp1252")
    assert lyrics_local.find_local(song).source == "manual"
    (tmp_path / "tema.lrc").write_text("[00:01.00]Hola mundo\n[00:03.00]Adiós\n", encoding="utf-8")
    lyr = lyrics_local.find_local(song)
    assert lyr.source == "lrc" and lyr.has_line_times() and lyr.lines[1].start == 3.0


def test_lyrics_inside_flac_and_mp3_tags(tmp_path):
    from mutagen.id3 import ID3, SYLT, USLT
    from tests.test_core import make_song

    flac = make_song(tmp_path / "a.flac", title="A")
    import mutagen

    f = mutagen.File(str(flac))
    f["LYRICS"] = "Primera línea\nSegunda línea"
    f.save()
    lyr = lyrics_local.find_local(flac)
    assert lyr.source == "etiquetas" and [l.text for l in lyr.lines] == ["Primera línea", "Segunda línea"]

    mp3 = tmp_path / "b.mp3"
    mp3.write_bytes(b"")
    tags = ID3()
    tags.add(USLT(encoding=3, lang="spa", desc="", text="[00:02.00]Hola\n[00:04.00]Adiós"))
    tags.save(str(mp3))
    lyr = lyrics_local.embedded(mp3)
    assert lyr.has_line_times() and lyr.lines[1].start == 4.0

    tags = ID3()
    tags.add(SYLT(encoding=3, lang="spa", format=2, type=1, text=[("Hola", 1000), ("mundo", 1500), ("\nAdiós", 3000)]))
    tags.save(str(mp3))
    lyr = lyrics_local.embedded(mp3)
    assert [l.text for l in lyr.lines] == ["Hola mundo", "Adiós"] and lyr.words[1].start == 1.5


def _song_with_stems(library, tmp_path, name="c.flac"):
    from karaoke_app import config
    from karaoke_app import library as lib
    from tests.test_core import make_song

    song = library.import_file(make_song(tmp_path / name, title="Te quiero", artist="Grupo"))
    song.stems_dir.mkdir(parents=True)
    for stem in config.STEM_NAMES:
        write_vocals(song.stem_path(stem), seconds=3.0, active=((0.5, 2.5),))
    library.set_status(song.id, lib.SEPARATED)
    return library.get(song.id)


def _fake_sync(calls):
    def sync(vocals, lyr, language="", device_pref="auto", progress=None, cancel_event=None, whisper_model="", **_k):
        calls["lyrics"], calls["model"] = lyr, whisper_model
        alignment.even_spread(lyr, 30.0)
        return lyr
    return sync


def test_job_picks_the_candidate_that_matches_the_voice(libdir, monkeypatch, tmp_path):
    from karaoke_app import config, jobs as jobs_mod
    from karaoke_app import library as lib

    library = lib.Library()
    song = _song_with_stems(library, tmp_path)
    wrong = lyrics_search.LyricsResult("LRCLIB", "Te quiero", "Grupo", synced="[00:01.00]Otra letra distinta\n")
    right = lyrics_search.LyricsResult("lyrics.ovh", "Te quiero", "Grupo",
                                       plain="Te quiero mi amor\nNo me dejes nunca\nTe quiero mi amor\nBaila conmigo hoy")
    monkeypatch.setattr(lyrics_search, "candidates", lambda *a, **k: [wrong, right])
    heard = []
    monkeypatch.setattr(alignment, "transcribe_vocals",
                        lambda *a, **k: heard.append(a) or transcript(
                            [(a, b, t) for a, b, t in [(10, 13, "te quiero mi amor"), (14, 17, "no me dejes nunca"),
                                                       (20, 23, "te quiero mi amor"), (24, 27, "baila conmigo hoy")]]))
    calls = {}
    monkeypatch.setattr(alignment, "synchronize", _fake_sync(calls))
    # 0.17: aquí se prueba la comprobación con Whisper (cuando ninguna letra encaja con la voz)
    monkeypatch.setattr(alignment, "choose_and_sync", lambda *a, **k: alignment.Choice(-1, None, 0.0, []))
    settings = config.Settings(whisper_model="large-v3")
    q = jobs_mod.JobQueue(library, settings)
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_status == lib.LYR_SYNCED, song.lyrics_error
    assert song.lyrics_source == "lyrics.ovh" and len(heard) == 1 and heard[0][3] == "large-v3"
    assert calls["lyrics"].has_line_times() and calls["model"] == "large-v3"
    assert song.load_lyrics().match == 1.0

    # Si ninguna se parece a lo que se canta, se usa la transcripción
    monkeypatch.setattr(lyrics_search, "candidates", lambda *a, **k: [wrong])
    long_sung = transcript([(i * 3, i * 3 + 2, f"palabra{i} otra{i} mas{i}") for i in range(10)])
    monkeypatch.setattr(alignment, "transcribe_vocals", lambda *a, **k: long_sung)
    library.save_lyrics(song.id, None)
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_source == "transcripcion", song.lyrics_error
    q.shutdown()
    library.close()


def test_job_uses_lyrics_from_the_file_first(libdir, monkeypatch, tmp_path):
    from karaoke_app import config, jobs as jobs_mod
    from karaoke_app import library as lib

    (tmp_path / "c.lrc").write_text("[00:10.00]Te quiero mi amor\n[00:14.00]No me dejes nunca\n", encoding="utf-8")
    library = lib.Library()
    song = _song_with_stems(library, tmp_path)
    monkeypatch.setattr(lyrics_search, "candidates", lambda *a, **k: [])
    monkeypatch.setattr(alignment, "transcribe_vocals", lambda *a, **k: SUNG)
    calls = {}
    monkeypatch.setattr(alignment, "synchronize", _fake_sync(calls))
    # 0.17: aquí se prueba la comprobación con Whisper (cuando ninguna letra encaja con la voz)
    monkeypatch.setattr(alignment, "choose_and_sync", lambda *a, **k: alignment.Choice(-1, None, 0.0, []))
    q = jobs_mod.JobQueue(library, config.Settings())
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_source == "lrc", song.lyrics_error
    q.shutdown()
    library.close()
