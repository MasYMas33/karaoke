"""0.20.3: RoFormer con overlap 2 y Demucs en media precisión."""
import sys
import types

from karaoke_app import separation


def test_valores_por_defecto():
    assert separation.ROFORMER_OVERLAP == 2
    assert separation.DEMUCS_AUTOCAST is True


def test_overlap_llega_a_audio_separator(monkeypatch, tmp_path):
    seen = {}

    class FakeSeparator:
        def __init__(self, model_file_dir=None, output_dir=None, output_format=None,
                     normalization_threshold=None, use_soundfile=None, sample_rate=None,
                     use_autocast=False,
                     mdxc_params={"segment_size": 256, "override_model_segment_size": False,
                                  "batch_size": None, "overlap": None, "pitch_shift": 0}):
            seen["mdxc"] = mdxc_params

    pkg = types.ModuleType("audio_separator")
    sub = types.ModuleType("audio_separator.separator")
    sub.Separator = FakeSeparator
    monkeypatch.setitem(sys.modules, "audio_separator", pkg)
    monkeypatch.setitem(sys.modules, "audio_separator.separator", sub)
    separation._new_separator(tmp_path, autocast=True)
    assert seen["mdxc"]["overlap"] == 2
    assert seen["mdxc"]["batch_size"] == 1
    assert seen["mdxc"]["segment_size"] == 256  # el resto de valores de audio-separator se conserva
    # un audio-separator sin mdxc_params no recibe el parámetro
    class OldSeparator:
        def __init__(self, model_file_dir=None, output_dir=None, output_format=None,
                     normalization_threshold=None, use_soundfile=None, sample_rate=None):
            seen["viejo"] = True

    sub.Separator = OldSeparator
    separation._new_separator(tmp_path, autocast=True)
    assert seen["viejo"]
