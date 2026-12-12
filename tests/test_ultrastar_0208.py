"""0.20.8: un UltraStar junto al audio se usa como letra ya sincronizada."""
from karaoke_app import lyrics_local, ultrastar

TXT = "#TITLE:X\n#ARTIST:Y\n#MP3:cancion.mp3\n#BPM:120\n#GAP:1000\n#LANGUAGE:Spanish\n" \
      ": 0 4 0 Ho\n: 4 4 0 la \n: 8 4 0 mun\n: 12 4 0 do\n- 16\nE\n"


def test_ultrastar_al_lado(tmp_path):
    (tmp_path / "cancion.mp3").write_bytes(b"x")
    (tmp_path / "otro nombre.txt").write_text(TXT, encoding="utf-8")
    lyr = lyrics_local.find_local(tmp_path / "cancion.mp3")
    assert lyr.source == "ultrastar" and lyr.language == "es" and lyr.is_synced()
    assert [w.text for w in lyr.words] == ["Hola", "mundo"]
    assert abs(lyr.words[0].start - 1.0) < 1e-6


def test_txt_de_letra_normal_sigue_igual(tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"x")
    (tmp_path / "a.txt").write_text("hola mundo\nadios", encoding="utf-8")
    assert lyrics_local.find_local(tmp_path / "a.mp3").source == "manual"
    assert ultrastar.for_audio(tmp_path / "a.mp3") is None


def test_sin_mp3_en_cabecera_y_un_solo_audio(tmp_path):
    (tmp_path / "audio.flac").write_bytes(b"x")
    (tmp_path / "letra.txt").write_text(TXT.replace("#MP3:cancion.mp3\n", ""), encoding="utf-8")
    assert lyrics_local.find_local(tmp_path / "audio.flac").source == "ultrastar"
