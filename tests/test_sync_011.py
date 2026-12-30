"""Pruebas de la 0.11: sincronización de letras más fiable."""
import os
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from karaoke_app import alignment, lyrics_verify  # noqa: E402
from karaoke_app.lyrics import Line, Lyrics, Word, from_text, parse_lrc  # noqa: E402
from test_lyrics import VOCAB, FakeEmitter, fake_emissions, libdir, write_vocals  # noqa: E402,F401

def window_emitter(start):
    """Emisor de prueba para un trozo de canción que empieza en `start` segundos."""
    return FakeEmitter([(t, a - start, b - start) for t, a, b in LYRIC])


LYRIC = [("quiero", 2.0, 2.5), ("cantar", 2.7, 3.3), ("contigo", 6.0, 6.8), ("hoy", 7.0, 7.3)]
ADLIBS = [("yeah", 3.6, 4.2), ("uooh", 4.4, 5.4)]


def noisy(lp, sigma, seed=0):
    rng = np.random.default_rng(seed)
    lp = lp + rng.normal(0, sigma, lp.shape).astype(np.float32)
    return lp - np.log(np.exp(lp).sum(1, keepdims=True))


@pytest.mark.parametrize("sharp", [8.0, 3.0, 1.5])
def test_star_absorbs_adlibs_not_in_the_lyrics(sharp):
    lp, spf = fake_emissions(LYRIC + ADLIBS, 10.0, sharp=sharp)
    lp = noisy(lp, sharp * 0.3)
    vocab = alignment.Vocab(VOCAB)

    old = from_text("Quiero cantar contigo hoy")
    alignment.align_lyrics(old, lp, spf, vocab, 10.0, star_penalty=None)
    assert abs(old.words[2].start - 6.0) > 1.0  # sin comodín, «contigo» se adelanta al «uooh»

    lyr = from_text("Quiero cantar contigo hoy")
    alignment.align_lyrics(lyr, lp, spf, vocab, 10.0)
    for w, (_t, a, _b) in zip(lyr.words, LYRIC):
        assert w.start == pytest.approx(a, abs=0.06), w.text


def test_star_does_not_change_clean_alignment():
    lp, spf = fake_emissions(LYRIC, 10.0)
    vocab = alignment.Vocab(VOCAB)
    tokens, starts = [], []
    for t, _a, _b in LYRIC:
        starts.append(len(tokens))
        tokens += vocab.encode_word(t)
    plain = alignment.ctc_align(lp, tokens, vocab.blank)
    star = alignment.ctc_align(lp, tokens, vocab.blank, starts, alignment.STAR_PENALTY)
    assert [a for a, _b, _c in plain] == [a for a, _b, _c in star]


def test_lrc_line_off_by_two_seconds_is_found_with_wider_window():
    shifted = [(t, a + 2.0, b + 2.0) for t, a, b in LYRIC]
    lp, spf = fake_emissions(shifted, 12.0)
    lrc = parse_lrc("[00:02.00]Quiero cantar\n[00:06.00]Contigo hoy\n")
    alignment.align_lyrics(lrc, lp, spf, alignment.Vocab(VOCAB), 12.0)
    assert [round(w.start, 1) for w in lrc.words] == [4.0, 4.7, 8.0, 9.0]
    assert all(w.score > 0.5 for w in lrc.words)


def _transcript(lines_with_times):
    out = []
    for text, a, b in lines_with_times:
        out.append(Line(text, [Word(w) for w in text.split()], start=a, end=b))
    return Lyrics(out, "es", "transcripcion")


def test_line_offset_detects_a_consistent_shift_and_ignores_noise():
    text = ["uno dos tres", "cuatro cinco", "seis siete ocho", "nueve diez", "once doce"]
    lrc = parse_lrc("".join(f"[00:{10 + 5 * i:02d}.00]{t}\n" for i, t in enumerate(text)))
    heard = _transcript([(t, 13.0 + 5 * i, 15.0 + 5 * i) for i, t in enumerate(text)])
    m = lyrics_verify.compare(lrc, heard)
    off = lyrics_verify.line_offset(lrc, heard, m)
    assert off == pytest.approx(3.0)
    lyrics_verify.shift_lines(lrc, off)
    assert lrc.lines[0].start == pytest.approx(13.0)

    # Diferencias pequeñas o sin un patrón común: no se toca
    heard = _transcript([(t, 10.3 + 5 * i, 12.0 + 5 * i) for i, t in enumerate(text)])
    assert lyrics_verify.line_offset(lrc_fresh(text), heard, lyrics_verify.compare(lrc_fresh(text), heard)) == 0.0
    scattered = [10 + 4, 15 - 3, 20 + 6, 25 - 5, 30 + 0]
    heard = _transcript([(t, s, s + 2) for t, s in zip(text, scattered)])
    fresh = lrc_fresh(text)
    assert lyrics_verify.line_offset(fresh, heard, lyrics_verify.compare(fresh, heard)) == 0.0


def lrc_fresh(text):
    return parse_lrc("".join(f"[00:{10 + 5 * i:02d}.00]{t}\n" for i, t in enumerate(text)))


def test_numbers_are_read_as_words_for_alignment():
    pytest.importorskip("num2words")
    v = alignment.Vocab(VOCAB)
    assert v.encode_word("24", "es") == v.encode_word("veinticuatro")
    assert v.encode_word("24") == []  # sin idioma, como antes
    assert alignment.numbers_to_words("3", "xx") == "3"  # idioma que num2words no conoce

    truth = [("tengo", 1.0, 1.4), ("veinte", 1.6, 2.2), ("años", 2.4, 2.9)]
    lp, spf = fake_emissions(truth, 4.0)
    lyr = from_text("Tengo 20 años")
    lyr.language = "es"
    alignment.align_lyrics(lyr, lp, spf, v, 4.0)
    assert lyr.words[1].start == pytest.approx(1.6, abs=0.05) and lyr.words[1].score > 0.5
    assert lyr.words[1].text == "20"


def test_model_choice_per_language_and_mode():
    mms = alignment.MMS_MODEL
    # 0.20.5: inglés con el modelo afinado, el base de reserva y luego MMS
    assert alignment.align_models_for("en") == [alignment.FINETUNED_MODELS["en"], alignment.ALIGN_MODELS["en"], mms]
    assert alignment.FINETUNED_MODELS["en"] not in alignment.align_models_for("es")
    # 0.20.7: español también con su modelo afinado delante (se baja de GitHub)
    assert alignment.align_models_for("es") == [alignment.FINETUNED_MODELS["es"], alignment.ALIGN_MODELS["es"], mms]
    from karaoke_app import model_store
    assert set(alignment.FINETUNED_MODELS.values()) == set(model_store.GITHUB_MODELS)
    assert alignment.align_models_for("es", "mms")[0] == mms
    assert alignment.align_models_for("en", "idioma")[0] == alignment.ALIGN_MODELS["en"]
    assert alignment.align_models_for("sv") == [mms]          # antes: reparto a ojo
    assert alignment.align_models_for("ja") == [alignment.ALIGN_MODELS["ja"]]  # no latino: el suyo
    assert alignment.align_models_for("xx") == []
    assert set(alignment.ALIGN_MODES) == {"auto", "mms", "idioma"}


def test_mms_style_vocab_uses_blank_token():
    v = alignment.Vocab({"<blank>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3, "a": 4, "b": 5})
    assert v.blank == 0


def test_get_emitter_falls_back_when_download_fails(monkeypatch, tmp_path):
    tried = []

    def download(repo, label, progress=None, cancel_event=None):
        tried.append(repo)
        if repo in (alignment.ALIGN_MODELS["en"], alignment.FINETUNED_MODELS["en"]):
            raise RuntimeError("sin internet")
        return tmp_path

    monkeypatch.setattr(alignment.model_store, "download", download)
    monkeypatch.setattr(alignment, "Wav2Vec2Emitter", lambda folder, device: ("emisor", folder))
    alignment.free_memory()
    assert alignment.get_emitter("en", "cpu") == ("emisor", tmp_path)
    assert tried == [alignment.FINETUNED_MODELS["en"], alignment.ALIGN_MODELS["en"], alignment.MMS_MODEL]
    alignment.free_memory()


def test_review_lines_flags_problems_with_reasons():
    lyr = Lyrics([
        Line("bien", [Word("bien", 1.0, 1.5, 0.9)]),
        Line("mal puesta", [Word("mal", 3.0, 3.2, 0.1), Word("puesta", 3.3, 3.6, 0.2)]),
        Line("perdida", [Word("perdida", 5.0, 5.5, 0.0)]),
        Line("larga", [Word("larga", 7.0, 12.0, 0.5)]),
        Line("a b c", [Word("a", 13.0, 13.08, 0.8), Word("b", 13.08, 13.16, 0.8), Word("c", 13.16, 13.3, 0.8)]),
        Line("a mano", [Word("a", 15.0, 15.2, None), Word("mano", 15.2, 15.5, None)]),
        Line("callada", [Word("callada", 17.0, 17.5, 0.9)]),
    ], "es")
    active = np.zeros(200, bool)
    active[8:16] = True
    review = alignment.review_lines(lyr, active)
    assert 0 not in review and 5 not in review
    assert any("confianza baja" in r for r in review[1])
    assert any("sin encontrar" in r for r in review[2])
    assert any("dura demasiado" in r for r in review[3])
    assert any("aplastadas" in r for r in review[4])
    assert any("silencio" in r for r in review[6])
    assert alignment.line_confidence(lyr.lines[5]) is None


def test_realign_lines_only_touches_chosen_lines(tmp_path):
    vocals = write_vocals(tmp_path / "vocals.flac")
    lyr = from_text("Quiero cantar\nContigo hoy")
    for w, t in zip(lyr.words, [0.5, 0.8, 6.0, 7.0]):  # primera línea mal puesta a mano
        w.start, w.end, w.score = t, t + 0.2, None
    for line in lyr.lines:
        line.update_bounds()
    before = [(w.start, w.end) for w in lyr.lines[1].words]
    score = alignment.realign_lines(vocals, lyr, [0], 1.2, 4.0, device_pref="cpu",
                                    _emitter=window_emitter(1.2))
    assert score is not None and score > 0.5
    assert [round(w.start, 1) for w in lyr.lines[0].words] == [2.0, 2.7]
    assert [(w.start, w.end) for w in lyr.lines[1].words] == before

    # Si en esa ventana no hay nada que se parezca, no se cambia nada
    assert alignment.realign_lines(vocals, lyr, [0], 9.0, 9.1, device_pref="cpu",
                                   _emitter=window_emitter(9.0)) is None


def test_lyrics_job_corrects_shifted_lrc(libdir, monkeypatch, tmp_path):
    """Un LRC de internet 3 s adelantado: el trabajo lo detecta con Whisper y lo corrige."""
    from karaoke_app import config, jobs as jobs_mod, lyrics_local, lyrics_search
    from karaoke_app import library as lib
    from test_lyrics import _wait
    from tests.test_core import make_song

    text = ["uno dos tres", "cuatro cinco", "seis siete ocho", "nueve diez", "once doce"]
    synced = "".join(f"[00:{10 + 5 * i:02d}.00]{t}\n" for i, t in enumerate(text))
    heard = _transcript([(t, 13.0 + 5 * i, 15.0 + 5 * i) for i, t in enumerate(text)])

    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "cancion.flac", title="Tema", artist="Grupo"))
    song.stems_dir.mkdir(parents=True)
    for name in config.STEM_NAMES:
        write_vocals(song.stem_path(name), seconds=3.0, active=((0.5, 2.5),))
    library.set_status(song.id, lib.SEPARATED)

    monkeypatch.setattr(lyrics_local, "find_local", lambda *a, **k: None)
    monkeypatch.setattr(lyrics_search, "candidates",
                        lambda *a, **k: [lyrics_search.LyricsResult("LRCLIB", "Tema", "Grupo", synced=synced)])
    monkeypatch.setattr(alignment, "transcribe_vocals", lambda *a, **k: heard)
    seen = {}

    def fake_sync(vocals, lyr, language="", device_pref="auto", progress=None, cancel_event=None, **k):
        seen["start"], seen["mode"] = lyr.lines[0].start, k.get("align_mode")
        alignment.even_spread(lyr, 40.0)
        return lyr

    monkeypatch.setattr(alignment, "synchronize", fake_sync)
    # 0.17: aquí se prueba la comprobación con Whisper (cuando ninguna letra encaja con la voz)
    monkeypatch.setattr(alignment, "choose_and_sync", lambda *a, **k: alignment.Choice(-1, None, 0.0, []))
    q = jobs_mod.JobQueue(library, config.Settings(align_mode="mms"))
    q.enqueue_lyrics(song.id)
    _wait(q, song.id)
    assert library.get(song.id).lyrics_status == lib.LYR_SYNCED, library.get(song.id).lyrics_error
    assert seen["start"] == pytest.approx(13.0)
    assert seen["mode"] == "mms"
    q.shutdown()
    library.close()


def test_timing_editor_review_next_and_realign(libdir, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.ui import lyrics_ui
    from tests.test_core import make_song

    app = QApplication.instance() or QApplication([])
    library = lib.Library()
    song = library.import_file(make_song(tmp_path / "cancion.flac", title="Tema", artist="Grupo"))
    song.stems_dir.mkdir(parents=True)
    for name in config.STEM_NAMES:
        write_vocals(song.stem_path(name))
    library.set_status(song.id, lib.SEPARATED)
    song = library.get(song.id)

    lyr = from_text("Quiero cantar\nContigo hoy")
    # La primera línea quedó aplastada justo antes de donde se canta
    for w, t, sc in zip(lyr.words, [1.6, 1.7, 6.0, 7.0], [0.1, 0.1, 0.9, 0.9]):
        w.start, w.end, w.score = t, t + 0.2, sc
    for line in lyr.lines:
        line.update_bounds()

    class Player:
        time, playing = 0.0, False

    real = alignment.realign_lines
    monkeypatch.setattr(alignment, "realign_lines",
                        lambda *a, **k: real(*a, **{**k, "_emitter": window_emitter(a[3])}))
    dlg = lyrics_ui.TimingEditor(song, lyr, Player(), lambda: True)
    assert "1 línea para revisar" in dlg.review_label.text()
    assert dlg.tree.topLevelItem(0).toolTip(0).startswith("Revisar")
    dlg.next_review()
    assert dlg._selected()[0] == (0, -1)
    dlg.realign()
    for _ in range(200):
        app.processEvents()
        if dlg.btn_realign.isEnabled():
            break
        import time
        time.sleep(0.02)
    assert [round(w.start, 1) for w in dlg.lyrics.lines[0].words] == [2.0, 2.7]
    assert dlg.changed and "Todo parece bien" in dlg.review_label.text()
    dlg.changed = False
    dlg.reject()
    library.close()


def test_github_model_download_checks_size_and_hash(monkeypatch, tmp_path):
    import hashlib
    import io
    import zipfile

    from karaoke_app import model_store

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("vocab.json", "{}")
        z.writestr("../mala.txt", "x")
    data = buf.getvalue()
    repo = "org/propio"
    monkeypatch.setenv("KARAOKE_MODELS", str(tmp_path))
    monkeypatch.setitem(model_store.GITHUB_MODELS, repo,
                        {"url": "u", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with pytest.raises(RuntimeError):
        model_store.download(repo, "x", opener=lambda url: Resp(data[:-1] + b"z"))
    assert not model_store.is_downloaded(repo)
    folder = model_store.download(repo, "x", opener=lambda url: Resp(data))
    assert (folder / "vocab.json").exists() and not (tmp_path / "mala.txt").exists()
    assert model_store.is_downloaded(repo)