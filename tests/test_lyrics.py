"""Pruebas de la fase 2: letra (texto, LRC), búsqueda online, alineado y cola de trabajos."""
import io
import json
import os
import sqlite3
import sys
import threading
import urllib.error
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from karaoke_app import alignment, lyrics_search, model_store  # noqa: E402
from karaoke_app.lyrics import (  # noqa: E402
    Line, Lyrics, Word, detect_language, from_text, parse_lrc, to_lrc,
)


@pytest.fixture()
def libdir(tmp_path, monkeypatch):
    from karaoke_app import config

    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "biblioteca")
    monkeypatch.setattr(config, "SONGS_DIR", tmp_path / "biblioteca" / "canciones")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "biblioteca" / "karaoke.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "biblioteca" / "ajustes.json")
    monkeypatch.setenv("KARAOKE_MODELS", str(tmp_path / "modelos"))
    return tmp_path


# ---- texto y LRC -------------------------------------------------------------------
def test_from_text_lines_stanzas_and_section_labels():
    lyr = from_text("[Estribillo]\nHola mundo cruel\r\nAdiós\n\n\n(Coro)\nOtra vez\n")
    assert [l.text for l in lyr.lines] == ["Hola mundo cruel", "Adiós", "Otra vez"]
    assert [w.text for w in lyr.lines[0].words] == ["Hola", "mundo", "cruel"]
    assert lyr.lines[2].stanza and not lyr.lines[0].stanza and not lyr.lines[1].stanza
    assert lyr.text == "Hola mundo cruel\nAdiós\n\nOtra vez"
    assert not lyr.is_synced()


def test_chinese_and_japanese_split_by_character():
    lyr = from_text("我爱你，中国", language="zh")
    assert [w.text for w in lyr.lines[0].words] == ["我", "爱", "你", "中", "国"]


def test_parse_plain_lrc_with_offset_and_repeated_tags():
    text = ("[ar:Artista]\n[offset:500]\n[00:10.00]Primera línea\n[00:12.50][00:30.00]Coro\n"
            "[00:15.00]\n[00:20.00]Después de la pausa\n")
    lyr = parse_lrc(text)
    assert [l.text for l in lyr.lines] == ["Primera línea", "Coro", "Después de la pausa", "Coro"]
    assert lyr.lines[0].start == pytest.approx(9.5)  # offset de +500 ms adelanta
    assert lyr.lines[0].end == pytest.approx(12.0)
    assert lyr.lines[1].end == pytest.approx(14.5)  # la línea vacía cierra la anterior
    assert lyr.lines[2].stanza
    assert lyr.has_line_times() and not lyr.is_synced()


def test_parse_enhanced_lrc_gives_word_times_and_round_trips():
    text = "[00:01.00]<00:01.00>Hola <00:01.50>mundo <00:02.20>\n[00:03.00]<00:03.00>Adiós <00:03.80>\n"
    lyr = parse_lrc(text)
    assert lyr.is_synced()
    w = lyr.lines[0].words
    assert (w[0].text, w[0].start, w[0].end) == ("Hola", 1.0, 1.5)
    assert (w[1].text, w[1].start, w[1].end) == ("mundo", 1.5, pytest.approx(2.2))
    again = parse_lrc(to_lrc(lyr, "T", "A"))
    assert [(x.text, round(x.start, 2), round(x.end, 2)) for x in again.words] == \
        [(x.text, round(x.start, 2), round(x.end, 2)) for x in lyr.words]
    assert "[ti:T]" in to_lrc(lyr, "T", "A")


def test_lyrics_json_round_trip_and_queries(tmp_path):
    lyr = Lyrics([Line("a b", [Word("a", 1.0, 1.4, 0.9), Word("b", 1.6, 2.0, 0.1)], 1.0, 2.0),
                  Line("c", [Word("c", 5.0, 5.5)], 5.0, 5.5, stanza=True)], "es", "manual")
    lyr.save(tmp_path)
    back = Lyrics.load(tmp_path)
    assert back.to_dict() == lyr.to_dict()
    assert back.word_at(1.2) == (0, 0)
    assert back.word_at(1.5) == (0, 0)  # pausa dentro de la línea: sigue la última cantada
    assert back.word_at(1.7) == (0, 1)
    assert back.word_at(3.0) is None
    assert back.line_at(3.0) == 0 and back.line_at(0.5) is None
    back.shift(0.5, from_line=1)
    assert back.lines[1].words[0].start == 5.5 and back.lines[0].words[0].start == 1.0


def test_detect_language():
    es = "Quiero que sepas que yo te quiero\ncuando la noche llega y no estás aquí"
    en = "I know that you love me baby\nand when the night is over I'm still here with you"
    assert detect_language(es) == "es"
    assert detect_language(en) == "en"
    assert detect_language("Привет мой друг как дела") == "ru"
    assert detect_language("") == ""


# ---- búsqueda en internet ------------------------------------------------------------
class FakeHTTP:
    """Simula urlopen: responde según el trozo de URL."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        assert "KaraokeIA" in req.headers["User-agent"]
        for key, value in self.routes.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return io.BytesIO(json.dumps(value).encode())
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


LRC = "[00:10.00]Hola mundo\n[00:14.00]Adiós amigo\n"


def test_lrclib_get_exact_match_wins():
    http = FakeHTTP({
        "/api/get": {"trackName": "Canción", "artistName": "Grupo", "albumName": "Disco", "duration": 201,
                     "plainLyrics": "Hola mundo\nAdiós amigo", "syncedLyrics": LRC},
        "/api/search": [{"trackName": "Canción (Live)", "artistName": "Grupo", "duration": 260,
                         "plainLyrics": "otra", "syncedLyrics": None}],
    })
    best = lyrics_search.best_match("Canción (Remastered 2011)", "Grupo", "Disco", 200.4, opener=http)
    assert best and best.synced == LRC and best.source == "LRCLIB"
    assert "track_name=Canci%C3%B3n&" in http.calls[0] and "duration=200" in http.calls[0]


def test_search_falls_back_to_lyrics_ovh_and_rejects_bad_matches():
    http = FakeHTTP({"/api/search": [], "lyrics.ovh/v1/Grupo/Tema": {"lyrics": "Paroles de la chanson X\nLa la la"}})
    results = lyrics_search.search_all("Tema", "Grupo", opener=http)
    assert results[0].source == "lyrics.ovh" and results[0].plain == "La la la"
    # Un resultado de otro artista y otra duración no se usa automáticamente
    http2 = FakeHTTP({"/api/search": [{"trackName": "Tema", "artistName": "Otro", "duration": 400,
                                      "plainLyrics": "x"}]})
    assert lyrics_search.best_match("Tema", "Grupo", duration=180, opener=http2) is None


def test_search_without_internet_raises_clear_error():
    http = FakeHTTP({"lrclib": urllib.error.URLError("sin red"), "lyrics.ovh": urllib.error.URLError("x")})
    with pytest.raises(lyrics_search.SearchError, match="conexión"):
        lyrics_search.search_all("Tema", "Grupo", opener=http)


# ---- descarga de modelos ---------------------------------------------------------------
def test_pick_files_prefers_safetensors():
    sib = [{"rfilename": n, "size": s} for n, s in [
        ("config.json", 10), ("vocab.json", 5), ("pytorch_model.bin", 900), ("model.safetensors", 800),
        ("tf_model.h5", 900), ("README.md", 1), (".gitattributes", 1), ("onnx/model.onnx", 5),
        ("language_model/lm.binary", 99)]]
    assert model_store.pick_files(sib) == [("config.json", 10), ("vocab.json", 5), ("model.safetensors", 800)]
    sib2 = [{"rfilename": "config.json"}, {"rfilename": "pytorch_model.bin"}]
    assert [n for n, _ in model_store.pick_files(sib2)] == ["config.json", "pytorch_model.bin"]


def test_download_reports_progress_and_is_cached(libdir):
    payload = b"x" * (3 << 20)

    def opener(url, timeout=30):
        if "/api/models/" in url:
            return io.BytesIO(json.dumps({"siblings": [
                {"rfilename": "config.json", "size": 2}, {"rfilename": "model.safetensors", "size": len(payload)}
            ]}).encode())
        return io.BytesIO(b"{}" if url.endswith("config.json") else payload)

    seen = []
    path = model_store.download("org/modelo", "modelo de prueba", lambda f, m: seen.append((f, m)), opener=opener)
    assert (path / "model.safetensors").stat().st_size == len(payload)
    assert model_store.is_downloaded("org/modelo")
    assert seen[-1][0] == 1.0 and "MB" in seen[-1][1]
    # Segunda vez no descarga nada
    assert model_store.download("org/modelo", "x", opener=lambda *a, **k: 1 / 0) == path

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(model_store.DownloadCancelled):
        model_store.download("org/otro", "x", cancel_event=cancel, opener=opener)
    assert not list((model_store.local_path("org/otro")).glob("*.part"))


# ---- alineado CTC --------------------------------------------------------------------------
VOCAB = {"<pad>": 0, "|": 1, "'": 2, **{c: i + 3 for i, c in enumerate("abcdefghijklmnopqrstuvwxyzñ")}}


def fake_emissions(words_with_times, total_s, fps=50, vocab=VOCAB, sharp=8.0):
    """Log-probs sintéticas: cada letra de cada palabra es la más probable en su tramo de tiempo."""
    T = int(total_s * fps)
    logits = np.zeros((T, len(vocab)), np.float32)
    logits[:, vocab["<pad>"]] = sharp
    for text, a, b in words_with_times:
        chars = [c for c in text.lower() if c in vocab]
        fa, fb = int(a * fps), int(b * fps)
        step = (fb - fa) / len(chars)
        for k, c in enumerate(chars):
            f0, f1 = int(fa + k * step), int(fa + (k + 1) * step)
            logits[f0:max(f0 + 1, f1 - 1), vocab[c]] = sharp + 4  # deja un hueco para repeticiones
    logits -= logits.max(axis=1, keepdims=True)
    lp = logits - np.log(np.exp(logits).sum(axis=1, keepdims=True))
    return lp, 1.0 / fps


def test_ctc_align_finds_known_positions():
    lp, _ = fake_emissions([("hola", 1.0, 1.4), ("llamas", 2.0, 2.6)], 3.0)
    vocab = alignment.Vocab(VOCAB)
    tokens = vocab.encode_word("hola") + vocab.encode_word("llamas")
    spans = alignment.ctc_align(lp, tokens, vocab.blank)
    assert spans[0][0] == 50 and abs(spans[3][1] - 70) <= 2
    assert spans[4][0] == 100  # "l" de llamas; la doble "ll" se separa con un blank
    assert all(0 < c <= 1 for _a, _b, c in spans)
    assert alignment.ctc_align(lp[:3], tokens, vocab.blank) is None  # audio demasiado corto


def test_vocab_handles_accents_case_and_unknown_symbols():
    v = alignment.Vocab(VOCAB)
    assert v.encode_word("¡Corazón!") == v.encode_word("corazon")
    assert v.encode_word("año") == [VOCAB["a"], VOCAB["ñ"], VOCAB["o"]]
    assert v.encode_word("1999") == []
    up = alignment.Vocab({"<pad>": 0, "A": 1, "B": 2, "C": 3, "'": 4})
    assert up.upper and up.encode_word("Cab's") == [3, 1, 2, 4]


def test_align_lyrics_whole_song_and_per_line():
    truth = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("contigo", 6.0, 6.8), ("hoy", 7.0, 7.3),
             ("1999", None, None)]
    lp, spf = fake_emissions([t for t in truth if t[1] is not None], 10.0)
    vocab = alignment.Vocab(VOCAB)

    lyr = from_text("Quiero cantar\nContigo hoy 1999")
    alignment.align_lyrics(lyr, lp, spf, vocab, 10.0)
    got = [(w.text, w.start) for w in lyr.words]
    for (text, a, _b), (_t, start) in zip(truth[:4], got):
        assert start == pytest.approx(a, abs=0.05), text
    # "1999" no se puede alinear: se le da un tiempo después de "hoy", con confianza 0
    last = lyr.words[-1]
    assert last.start >= lyr.words[-2].start and last.score == 0.0
    assert lyr.is_synced() and lyr.lines[1].start == pytest.approx(6.0, abs=0.05)

    # Con tiempos por línea (LRC) cada línea se busca solo en su ventana
    lrc = parse_lrc("[00:01.80]Quiero cantar\n[00:05.90]Contigo hoy\n")
    alignment.align_lyrics(lrc, lp, spf, vocab, 10.0)
    assert [round(w.start, 1) for w in lrc.words] == [2.0, 2.7, 6.0, 7.0]


def test_even_spread_for_languages_without_model():
    lyr = parse_lrc("[00:01.00]uno dos\n[00:04.00]tres\n")
    alignment.even_spread(lyr, 8.0)
    assert lyr.is_synced()
    assert lyr.words[0].start == pytest.approx(0.4) and lyr.words[2].start >= 3.4


class FakeEmitter:
    def __init__(self, truth):
        self.truth = truth
        self.vocab = alignment.Vocab(VOCAB)

    def __call__(self, audio, progress=None, check_cancel=None):
        if progress:
            progress(1.0)
        return fake_emissions(self.truth, len(audio) / 16000)


def write_vocals(path: Path, active=((2.0, 3.3), (6.0, 7.3)), seconds=10.0, sr=44100):
    t = np.arange(int(seconds * sr)) / sr
    x = np.zeros_like(t)
    for a, b in active:
        m = (t >= a) & (t < b)
        x[m] = 0.3 * np.sin(2 * np.pi * 300 * t[m])
    sf.write(str(path), np.stack([x, x], 1).astype(np.float32), sr)
    return path


def test_synchronize_with_given_lyrics(tmp_path):
    truth = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("contigo", 6.0, 6.8), ("hoy", 7.0, 7.3)]
    vocals = write_vocals(tmp_path / "vocals.flac")
    steps = []
    out = alignment.synchronize(vocals, from_text("Quiero cantar\nContigo hoy"), device_pref="cpu",
                                progress=lambda f, m: steps.append(f), _emitter=FakeEmitter(truth))
    assert out.language == "es" and out.is_synced()
    assert [round(w.start, 1) for w in out.words] == [2.0, 2.7, 6.0, 7.0]
    assert steps == sorted(steps) and steps[-1] == 1.0

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(alignment.Cancelled):
        alignment.synchronize(vocals, from_text("hola"), device_pref="cpu", cancel_event=cancel,
                              _emitter=FakeEmitter(truth))


def test_synchronize_transcribes_when_there_are_no_lyrics(tmp_path):
    truth = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("contigo", 6.0, 6.8), ("hoy", 7.0, 7.3)]
    vocals = write_vocals(tmp_path / "vocals.flac")

    def transcriber(audio, language=""):
        # La última frase cae en silencio (inventada por Whisper) y debe descartarse
        return [(1.8, 3.5, "Quiero cantar"), (5.8, 7.5, "contigo hoy"), (8.5, 9.5, "Gracias por ver")]

    out = alignment.synchronize(vocals, None, language="es", device_pref="cpu",
                                _emitter=FakeEmitter(truth), _transcriber=transcriber)
    assert out.source == "transcripcion"
    assert [l.text for l in out.lines] == ["Quiero cantar", "contigo hoy"]
    assert [round(w.start, 1) for w in out.words] == [2.0, 2.7, 6.0, 7.0]


def test_real_wav2vec2_code_path_with_tiny_random_model(tmp_path):
    """Comprueba la carga y el cálculo con transformers usando un modelo diminuto aleatorio."""
    pytest.importorskip("transformers")
    from transformers import Wav2Vec2Config, Wav2Vec2ForCTC

    cfg = Wav2Vec2Config(vocab_size=len(VOCAB), hidden_size=32, num_hidden_layers=2, num_attention_heads=2,
                         intermediate_size=37, conv_dim=(32, 32, 32, 32, 32, 32, 32),
                         num_conv_pos_embeddings=16, num_conv_pos_embedding_groups=2, pad_token_id=0)
    folder = tmp_path / "w2v"
    Wav2Vec2ForCTC(cfg).save_pretrained(folder)
    (folder / "vocab.json").write_text(json.dumps(VOCAB))
    emitter = alignment.Wav2Vec2Emitter(folder, "cpu")
    audio = np.random.default_rng(0).normal(0, 0.1, 16000 * 45).astype(np.float32)
    lp, spf = emitter(audio)
    assert lp.shape[1] == len(VOCAB)
    assert spf == pytest.approx(0.02, rel=0.02)
    assert np.allclose(np.exp(lp).sum(1), 1, atol=1e-3)
    lyr = from_text("hola que tal\nmuy bien")
    alignment.align_lyrics(lyr, lp, spf, emitter.vocab, 45.0)
    assert lyr.is_synced()


# ---- biblioteca y cola de trabajos ---------------------------------------------------------
PHASE1_SCHEMA = """CREATE TABLE songs (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
 artist TEXT NOT NULL DEFAULT '', album TEXT NOT NULL DEFAULT '', duration REAL NOT NULL DEFAULT 0,
 folder TEXT NOT NULL, original_file TEXT NOT NULL, source_path TEXT NOT NULL,
 file_hash TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, model TEXT NOT NULL DEFAULT '',
 error TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT '', lyrics_text TEXT NOT NULL DEFAULT '',
 lyrics_synced INTEGER NOT NULL DEFAULT 0, video_file TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO songs (title, folder, original_file, source_path, status, created_at, updated_at)
 VALUES ('Vieja', '0001_vieja', 'original.mp3', 'x', 'separada', 'a', 'a');"""


def test_phase1_library_is_upgraded_and_lyrics_saved(libdir):
    from karaoke_app import config
    from karaoke_app import library as lib

    config.LIBRARY_DIR.mkdir(parents=True)
    con = sqlite3.connect(config.DB_PATH)
    con.executescript(PHASE1_SCHEMA)
    con.close()
    library = lib.Library()
    song = library.all_songs()[0]
    assert song.title == "Vieja" and song.lyrics_status == lib.LYR_NONE
    song.folder_path.mkdir(parents=True)
    lyr = parse_lrc("[00:01.00]<00:01.00>hola <00:01.50>mundo <00:02.00>\n", "es")
    library.save_lyrics(song.id, lyr)
    song = library.get(song.id)
    assert song.lyrics_status == lib.LYR_SYNCED and song.lyrics_synced == 1 and song.language == "es"
    assert song.load_lyrics().to_dict() == lyr.to_dict()
    assert [s.id for s in library.all_songs("mundo")] == [song.id]  # busca también en la letra
    library.save_lyrics(song.id, None)
    assert library.get(song.id).lyrics_status == lib.LYR_NONE and song.load_lyrics() is None
    library.close()


def _wait(jobs, song_id, timeout=20):
    from PySide6.QtCore import QCoreApplication
    import time

    app = QCoreApplication.instance() or QCoreApplication([])
    end = time.time() + timeout
    while time.time() < end and (jobs.is_busy(song_id)):
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()


def test_lyrics_job_searches_and_synchronizes(libdir, monkeypatch, tmp_path):
    from karaoke_app import config, jobs as jobs_mod
    from karaoke_app import library as lib
    from tests.test_core import make_song

    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "cancion.flac", title="Tema", artist="Grupo"))
    song.stems_dir.mkdir(parents=True)
    for name in config.STEM_NAMES:
        write_vocals(song.stem_path(name), seconds=3.0, active=((0.5, 2.5),))
    library.set_status(song.id, lib.SEPARATED)

    found = lyrics_search.LyricsResult("LRCLIB", "Tema", "Grupo", synced=LRC)
    monkeypatch.setattr(lyrics_search, "best_match", lambda *a, **k: found)
    calls = {}

    def fake_sync(vocals, lyr, language="", device_pref="auto", progress=None, cancel_event=None, **k):
        calls["lyrics"], calls["language"] = lyr, language
        progress(0.5, "Analizando la voz…")
        alignment.even_spread(lyr, 20.0)
        return lyr

    monkeypatch.setattr(alignment, "synchronize", fake_sync)
    q = jobs_mod.JobQueue(library, config.Settings(verify_lyrics=False))
    progress = []
    q.progress.connect(lambda sid, kind, f, m: progress.append((kind, m)))
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_status == lib.LYR_SYNCED, song.lyrics_error
    assert song.lyrics_source == "LRCLIB" and calls["lyrics"].has_line_times()
    assert ("letra", "Buscando la letra en internet…") in progress

    # Si falla, queda el error en la canción
    def broken(*a, **k):
        raise RuntimeError("GPU sin memoria")

    monkeypatch.setattr(alignment, "synchronize", broken)
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_status == lib.LYR_ERROR and "GPU" in song.lyrics_error
    q.shutdown()
    library.close()


def test_lyrics_job_without_stems_keeps_found_text(libdir, monkeypatch, tmp_path):
    from karaoke_app import config, jobs as jobs_mod
    from karaoke_app import library as lib
    from tests.test_core import make_song

    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "c.flac", title="Tema", artist="Grupo"))
    monkeypatch.setattr(lyrics_search, "best_match",
                        lambda *a, **k: lyrics_search.LyricsResult("lyrics.ovh", "Tema", "Grupo", plain="la la"))
    q = jobs_mod.JobQueue(library, config.Settings())
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    song = library.get(song.id)
    assert song.lyrics_status == lib.LYR_TEXT and song.lyrics_text == "la la"
    q.shutdown()
    library.close()


# ---- interfaz ------------------------------------------------------------------------
class FakePlayer:
    def __init__(self):
        self.time = 0.0
        self.playing = False

    def seek(self, t):
        self.time = t

    def play(self):
        self.playing = True

    def pause(self):
        self.playing = False


def test_timing_editor_mark_nudge_and_shift(libdir):
    from PySide6.QtWidgets import QApplication
    from karaoke_app import library as lib
    from karaoke_app.ui.lyrics_ui import TimingEditor, parse_ts, fmt_ts

    app = QApplication.instance() or QApplication([])
    assert parse_ts("1:02,5") == 62.5 and parse_ts("3.25") == 3.25 and fmt_ts(62.5) == "1:02.50"
    lyr = Lyrics([Line("a b", [Word("a", 1.0, 1.5, 0.9), Word("b", 2.0, 2.5, 0.1)], 1.0, 2.5),
                  Line("c", [Word("c", 4.0, 4.5)], 4.0, 4.5)], "es", "manual")
    song = lib.Song(1, "T", "A", "", 10, "x", "o.mp3", "", "", "separada", "", "", "es", "", 1, "",
                    "", "")
    player = FakePlayer()
    dlg = TimingEditor(song, lyr, player, lambda: True)
    dlg._select(0, 1)
    player.time = 1.8
    dlg.mark()  # "b" empieza en 1.8 y "a" termina ahí
    assert dlg.lyrics.lines[0].words[1].start == 1.8 and dlg.lyrics.lines[0].words[0].end == 1.8
    assert dlg.tree.currentItem().text(0) == "c"  # pasa a la siguiente palabra
    dlg.nudge(0.05)
    assert dlg.lyrics.lines[1].words[0].start == pytest.approx(4.05)
    dlg._select(1, -1)
    dlg.shift.setValue(-1.0)
    dlg.apply_shift()
    assert dlg.lyrics.lines[1].start == pytest.approx(3.05) and dlg.lyrics.lines[0].start == 1.0
    item = dlg.tree.topLevelItem(0).child(0)
    item.setText(1, "0:00.80")
    assert dlg.lyrics.lines[0].words[0].start == pytest.approx(0.8)
    assert lyr.lines[0].words[0].start == 1.0  # el original no se toca hasta guardar
    dlg._select(0, 0)
    dlg.listen()
    assert player.playing and player.time == pytest.approx(0.0)
    dlg.accept()
    assert dlg.changed


def test_main_window_lyrics_panel(libdir, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.jobs import JobQueue
    from karaoke_app.ui.main_window import MainWindow
    from tests.test_core import make_song

    app = QApplication.instance() or QApplication([])
    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "c.flac", title="Tema", artist="Grupo"))
    library.save_lyrics(song.id, parse_lrc("[00:00.50]<00:00.50>hola <00:01.00>mundo <00:01.50>\n", "es"))
    settings = config.Settings()
    q = JobQueue(library, settings)
    win = MainWindow(library, settings, q)
    assert win.table.columnCount() == 5
    assert win.table.item(0, 4).text() == "Sincronizada"
    win.table.selectRow(0)
    panel = win.lyrics_panel
    assert panel.song.id == song.id and "2 palabras sincronizadas" in panel.info.text()
    assert panel.btn_timing.isVisibleTo(panel) and not panel.btn_sync.isVisibleTo(panel)  # sin pistas aún
    panel.update_time(1.2)
    assert "#ffd24a" in panel.preview.text() and "mundo" in panel.preview.text()
    win.close()
    q.shutdown()
    library.close()


def test_ctc_align_long_song_size():
    """Una canción entera: miles de frames y cientos de letras (más de 127 estados)."""
    rng = np.random.default_rng(1)
    lp = np.log(rng.dirichlet(np.ones(len(VOCAB)), 6000)).astype(np.float32)
    tokens = list(rng.integers(1, len(VOCAB), 800))
    spans = alignment.ctc_align(lp, tokens, 0)
    assert len(spans) == 800
    assert all(a < b for a, b, _c in spans)
    assert all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1))
