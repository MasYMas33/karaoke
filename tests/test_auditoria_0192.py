"""0.19.2: pendientes de la auditoría (memoria de la GPU, pausa al cantar, correcciones a mano,
una sola ventana, alineado en grupos, tabla por filas, versiones fijas del instalador)."""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))
from test_core import libdir, make_song  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent


def _wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# ---- memoria de la GPU ------------------------------------------------------------------
class _FakeCuda:
    def __init__(self, free_gb):
        self.free = free_gb * 2**30
        self.emptied = 0

    def is_available(self):
        return True

    def mem_get_info(self):
        return self.free, 8 * 2**30

    def memory_reserved(self):
        return 0

    def memory_allocated(self):
        return 0

    def empty_cache(self):
        self.emptied += 1
        self.free = 7 * 2**30  # al soltar los modelos queda sitio


class _FakeTorch:
    def __init__(self, free_gb):
        self.cuda = _FakeCuda(free_gb)


def test_make_room_releases_the_other_step_only_when_needed(monkeypatch):
    from karaoke_app import alignment, gpu_memory, separation

    monkeypatch.setattr(gpu_memory, "ENABLED", True)
    separation._model_cache[("htdemucs_ft", "cuda")] = object()
    alignment._cache["whisper:x:cuda"] = object()
    try:
        # Hay sitio: no se suelta nada
        monkeypatch.setattr(gpu_memory, "_torch", lambda: _FakeTorch(6.0))
        assert gpu_memory.make_room("letra") == "nada"
        assert separation._model_cache and alignment._cache
        # Poco sitio antes de la letra: se sueltan los de separar y se quedan los de la letra
        fake = _FakeTorch(1.0)
        monkeypatch.setattr(gpu_memory, "_torch", lambda: fake)
        assert gpu_memory.make_room("letra") == "soltados"
        assert not separation._model_cache and alignment._cache
        assert fake.cuda.emptied == 1
        # Poco sitio antes de separar: se sueltan los de la letra
        monkeypatch.setattr(gpu_memory, "_torch", lambda: _FakeTorch(1.0))
        assert gpu_memory.make_room("separar") == "soltados"
        assert not alignment._cache
        # Con la CPU elegida en Ajustes no hace nada
        assert gpu_memory.make_room("separar", "cpu") == "nada"
    finally:
        separation._model_cache.clear()
        alignment._cache.clear()


def test_make_room_without_gpu_is_harmless(monkeypatch):
    from karaoke_app import gpu_memory

    monkeypatch.setattr(gpu_memory, "_torch", lambda: None)
    assert gpu_memory.make_room("separar") == "nada"
    assert gpu_memory.free_gb() is None


# ---- pausa mientras se canta ----------------------------------------------------------------
def test_pause_interrupts_lyrics_and_puts_it_back_first(libdir, monkeypatch):
    pytest.importorskip("PySide6")
    from karaoke_app import alignment, config
    from karaoke_app import library as lib
    from karaoke_app.jobs import LYRICS, JobQueue

    L = lib.Library()
    src = libdir / "a.flac"
    make_song(src)
    song = L.import_file(src)
    q = JobQueue(L, config.Settings())
    calls = []
    started = threading.Event()

    def fake_lyrics(s, force_transcribe=False):
        calls.append(s.id)
        started.set()
        if len(calls) == 1:  # la primera vez se queda trabajando hasta que la paren
            while not q._cancel.is_set():
                time.sleep(0.01)
            raise alignment.Cancelled()

    monkeypatch.setattr(q, "_lyrics", fake_lyrics)
    monkeypatch.setattr("karaoke_app.gpu_memory.make_room", lambda *a, **k: "nada")
    try:
        q.enqueue_lyrics(song.id)
        assert started.wait(5)
        q.pause()
        assert q.paused
        # Vuelve a la cola, delante, y no se repite mientras siga en pausa
        assert _wait(lambda: q.current_job is None and q.pending_jobs() == [(LYRICS, song.id)])
        assert L.get(song.id).lyrics_status == lib.LYR_QUEUED
        time.sleep(0.2)
        assert calls == [song.id]
        q.resume()
        assert _wait(lambda: len(calls) == 2 and q.current_job is None)
        assert not q.pending_jobs()
    finally:
        q.shutdown()
        L.close()


def test_cancel_during_pause_really_cancels(libdir, monkeypatch):
    pytest.importorskip("PySide6")
    from karaoke_app import alignment, config
    from karaoke_app import library as lib
    from karaoke_app.jobs import JobQueue

    L = lib.Library()
    src = libdir / "b.flac"
    make_song(src)
    song = L.import_file(src)
    q = JobQueue(L, config.Settings())
    started = threading.Event()

    def fake_lyrics(s, force_transcribe=False):
        started.set()
        while not q._cancel.is_set():
            time.sleep(0.01)
        raise alignment.Cancelled()

    monkeypatch.setattr(q, "_lyrics", fake_lyrics)
    monkeypatch.setattr("karaoke_app.gpu_memory.make_room", lambda *a, **k: "nada")
    try:
        q.enqueue_lyrics(song.id)
        assert started.wait(5)
        q.pause()
        q.cancel(song.id)  # cancelar a propósito: no vuelve a la cola
        assert _wait(lambda: q.current_job is None)
        time.sleep(0.1)
        assert not q.pending_jobs()
    finally:
        q.shutdown()
        L.close()


def test_karaoke_screen_pauses_the_queue(libdir, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])  # noqa: F841
    L = Library()
    settings = config.Settings(bgm_enabled=False, party_port=18851)
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    try:
        w.open_karaoke()
        assert jobs.paused
        w.karaoke.close()
        assert not jobs.paused
        settings.pause_while_singing = False
        w.open_karaoke()
        assert not jobs.paused
        w.karaoke.close()
    finally:
        jobs.shutdown()
        w.close()
        L.close()


# ---- correcciones a mano ----------------------------------------------------------------------
def _lyrics():
    from karaoke_app.lyrics import from_text

    lyr = from_text("hola que tal\nmuy bien gracias", "es")
    t = 1.0
    for w in lyr.words:
        w.start, w.end, w.score = t, t + 0.4, 0.9
        t += 0.5
    for line in lyr.lines:
        line.update_bounds()
    return lyr


def test_manual_flag_survives_save_and_load(tmp_path):
    from karaoke_app.lyrics import Lyrics

    lyr = _lyrics()
    lyr.words[1].manual = True
    lyr.save(tmp_path)
    again = Lyrics.load(tmp_path) if hasattr(Lyrics, "load") else Lyrics.from_dict(lyr.to_dict())
    assert [w.manual for w in again.words] == [False, True, False, False, False, False]
    # Las letras guardadas antes de la 0.19.2 no tienen el campo
    data = lyr.to_dict()
    for line in data["lines"]:
        for w in line["words"]:
            w.pop("manual")
    assert not any(w.manual for w in Lyrics.from_dict(data).words)


def test_resync_keeps_hand_corrections():
    from karaoke_app import alignment

    before = _lyrics()
    before.words[2].start, before.words[2].end = 5.0, 5.6
    before.words[2].manual = True
    saved = alignment.manual_times(before)
    texts = [w.text for w in before.words]
    after = _lyrics()  # la IA lo vuelve a poner en su sitio (1.0 + 0.5 * i)
    after.words[1].end = 5.3  # y una palabra de la IA se mete encima de la corregida
    after.words[3].start = 5.2
    assert alignment.keep_manual(after, saved, texts) == 1
    w = after.words
    assert (w[2].start, w[2].end, w[2].manual) == (5.0, 5.6, True)
    assert w[1].end <= 5.0 and w[3].start >= 5.6
    assert w[1].start < w[1].end and w[3].start < w[3].end


def test_resync_with_different_text_drops_corrections():
    from karaoke_app import alignment
    from karaoke_app.lyrics import from_text

    before = _lyrics()
    before.words[0].manual = True
    saved = alignment.manual_times(before)
    other = from_text("otra letra distinta", "es")
    assert alignment.keep_manual(other, saved, [w.text for w in before.words]) == 0
    assert alignment.manual_times(_lyrics()) is None


# ---- alineado en grupos ---------------------------------------------------------------------
class _TinyModel:
    """Hace de wav2vec2: un frame cada 320 muestras, normalizando cada audio por separado."""

    def __init__(self):
        import torch

        self.torch = torch
        self.batches = []
        g = torch.Generator().manual_seed(0)
        self.w = torch.randn(320, 6, generator=g)

    def __call__(self, x):
        self.batches.append(x.shape[0])
        frames = x.shape[1] // 320
        feats = x[:, :frames * 320].reshape(x.shape[0], frames, 320)
        feats = (feats - feats.mean(dim=(1, 2), keepdim=True)) / (feats.std(dim=(1, 2), keepdim=True) + 1e-5)

        class Out:
            pass

        o = Out()
        o.logits = feats @ self.w
        return o


def _emitter(device, batch):
    torch = pytest.importorskip("torch")
    from karaoke_app import alignment

    e = alignment.Wav2Vec2Emitter.__new__(alignment.Wav2Vec2Emitter)
    e.device, e.dtype, e.model, e.batch_size = device, torch.float32, _TinyModel(), batch
    e.vocab = type("V", (), {"map": {str(i): i for i in range(6)}})()
    return e


def test_batched_emissions_match_one_by_one():
    rng = np.random.default_rng(1)
    audio = rng.standard_normal(16000 * 95).astype(np.float32)  # 95 s: 5 trozos de 20 s
    one = _emitter("cpu", 1)
    lp1, spf1 = one(audio)
    many = _emitter("cpu", 4)
    many.device = "cuda"  # solo para que use grupos; el modelo de prueba va en la CPU
    many.dtype = one.dtype
    import torch

    orig_to = torch.Tensor.to
    try:
        torch.Tensor.to = lambda self, *a, **k: self  # noqa: E731 - sin GPU en las pruebas
        lp4, spf4 = many(audio)
    finally:
        torch.Tensor.to = orig_to
    assert lp1.shape == lp4.shape and spf1 == spf4
    assert np.allclose(lp1, lp4, atol=1e-5)
    assert max(many.model.batches) > 1  # de verdad fueron juntos
    assert sum(many.model.batches) == 5


# ---- una sola ventana ----------------------------------------------------------------------------
def test_second_instance_brings_the_first_to_front(tmp_path):
    pytest.importorskip("PySide6")
    import subprocess

    from PySide6.QtWidgets import QApplication

    from karaoke_app import single_instance

    app = QApplication.instance() or QApplication([])
    name = single_instance.server_name(tmp_path)
    assert name != single_instance.server_name(tmp_path / "otra")
    assert not single_instance.tell_running(name)
    server = single_instance.InstanceServer(name)
    shown = []
    server.show_requested.connect(lambda: shown.append(1))
    # La "segunda ventana" es otro proceso, como cuando se abre la app dos veces
    code = ("import sys; from PySide6.QtCore import QCoreApplication; a = QCoreApplication([]); "
            "from karaoke_app import single_instance as s; "
            f"sys.exit(0 if s.tell_running({name!r}, 3000) else 1)")
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=str(ROOT))
    end = time.monotonic() + 15
    while time.monotonic() < end and (proc.poll() is None or not shown):
        app.processEvents()
        time.sleep(0.01)
    assert proc.wait(5) == 0 and shown
    server.server.close()
    server.deleteLater()
    app.processEvents()


# ---- tabla de la biblioteca ----------------------------------------------------------------------
def test_status_change_updates_only_that_row(libdir, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.jobs import JobQueue
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])  # noqa: F841
    L = lib.Library()
    for name in ("uno", "dos"):
        p = libdir / f"{name}.flac"
        make_song(p, title=name)
        L.import_file(p)
    settings = config.Settings(bgm_enabled=False, party_port=18852)
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    try:
        w.show_view("todo") if hasattr(w, "show_view") else None
        w.refresh()
        assert w.table.rowCount() == 2
        full = []
        monkeypatch.setattr(w, "refresh", lambda: full.append(1))
        song = L.all_songs()[0]
        L.set_status(song.id, lib.QUEUED)
        w._on_status_changed(song.id)
        assert not full  # sin rehacer la tabla
        row = next(r for r in range(2) if w.table.item(r, 0).data(0x0100) == song.id)
        assert w.table.item(row, 3).text().startswith("En cola")
        # Si deja de estar en esta vista, sí se rehace
        monkeypatch.setattr(w, "_passes_filter", lambda s: False)
        w._on_status_changed(song.id)
        assert full
    finally:
        jobs.shutdown()
        w.close()
        L.close()


# ---- instalador ----------------------------------------------------------------------------------
def test_installer_pins_every_library():
    cons = (ROOT / "packaging" / "constraints.txt").read_text(encoding="utf-8")
    pins = {}
    for line in cons.splitlines():
        line = line.split("#")[0].strip()
        if line:
            name, _, ver = line.partition("==")
            assert ver, f"sin versión exacta: {line}"
            pins[name.lower().replace("_", "-")] = ver
    for req in ("requirements-bundle.txt", "requirements-nodeps.txt"):
        for line in (ROOT / "packaging" / req).read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            if not line:
                continue
            name = line.split(">")[0].split("<")[0].split("=")[0].split("[")[0].strip().lower().replace("_", "-")
            assert name in pins, f"{name} no tiene versión fija en constraints.txt"
    assert pins["transformers"] and pins["pyside6-essentials"] and pins["numpy"]
    build = (ROOT / "packaging" / "build_windows.ps1").read_text(encoding="utf-8")
    assert build.count("-c $Constraints") == 2


def test_engine_torch_is_pinned():
    from karaoke_app.engine_setup import TORCH_SPEC

    assert "<2.12" in TORCH_SPEC or "==" in TORCH_SPEC


def test_queue_file_saved_one_at_a_time(libdir, monkeypatch):
    """0.20.1: guardar la cola desde dos hilos a la vez no choca al renombrar cola.tmp."""
    pytest.importorskip("PySide6")
    from pathlib import Path as _P

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library

    L = Library()
    q = JobQueue(L, config.Settings())
    inside = []
    overlap = []
    real_replace = _P.replace

    def slow_replace(self, target):
        if self.name == "cola.tmp":
            inside.append(1)
            if len(inside) > 1:
                overlap.append(1)
            time.sleep(0.02)
            inside.pop()
        return real_replace(self, target)

    monkeypatch.setattr(_P, "replace", slow_replace)
    try:
        threads = [threading.Thread(target=lambda: [q._save() for _ in range(10)]) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not overlap
        assert JobQueue.queue_path().exists()
    finally:
        q.shutdown()
        L.close()


# ---- 0.20.1: Whisper se salía de la GPU (medido en la RTX 5060) ------------------------------
class _OOM(RuntimeError):
    def __init__(self):
        super().__init__("CUDA out of memory. Tried to allocate 1.00 GiB")


def test_whisper_halves_batch_when_gpu_is_full(monkeypatch):
    from karaoke_app import alignment, gpu_memory

    released = []
    monkeypatch.setattr(gpu_memory, "release_separation", lambda: released.append(1) or True)
    t = alignment.WhisperTranscriber.__new__(alignment.WhisperTranscriber)
    t.device, t.batch_size = "cuda", 8
    sizes = []

    def pipe(inp, batch_size, **kw):
        sizes.append(batch_size)
        if batch_size > 2:
            raise _OOM()
        return {"chunks": [{"timestamp": (0.0, 1.0), "text": "hola"}]}

    t.pipe = pipe
    assert t(np.zeros(16000, np.float32), "es") == [(0.0, 1.0, "hola")]
    assert sizes == [8, 4, 2] and len(released) == 2
    assert t.batch_size == 8  # 0.20.2: la siguiente canción vuelve a empezar con el lote normal


def test_whisper_other_errors_are_not_retried():
    from karaoke_app import alignment

    t = alignment.WhisperTranscriber.__new__(alignment.WhisperTranscriber)
    t.device, t.batch_size = "cuda", 8

    def pipe(inp, batch_size, **kw):
        raise ValueError("audio roto")

    t.pipe = pipe
    with pytest.raises(ValueError):
        t(np.zeros(16000, np.float32))


def test_emitter_goes_one_by_one_when_gpu_is_full(monkeypatch):
    torch = pytest.importorskip("torch")
    from karaoke_app import gpu_memory

    monkeypatch.setattr(gpu_memory, "release_separation", lambda: True)
    rng = np.random.default_rng(2)
    audio = rng.standard_normal(16000 * 95).astype(np.float32)
    ref, _ = _emitter("cpu", 1)(audio)
    e = _emitter("cpu", 4)
    e.device = "cuda"
    real = e.model.__call__

    def model(x):
        if x.shape[0] > 1:
            raise _OOM()
        return real(x)

    e.model = type("M", (), {"__call__": staticmethod(model)})()
    orig_to = torch.Tensor.to
    try:
        torch.Tensor.to = lambda self, *a, **k: self  # noqa: E731
        lp, _ = e(audio)
    finally:
        torch.Tensor.to = orig_to
    assert np.allclose(ref, lp, atol=1e-5) and e.batch_size == 4


def test_limit_process_caps_pytorch(monkeypatch):
    from karaoke_app import gpu_memory

    fake = _FakeTorch(6.0)
    fractions = []
    fake.cuda.set_per_process_memory_fraction = lambda f: fractions.append(f)
    monkeypatch.setattr(gpu_memory, "ENABLED", True)
    monkeypatch.setattr(gpu_memory, "_limited", False)
    assert gpu_memory.limit_process(fake)
    assert gpu_memory.limit_process(fake)  # solo una vez
    assert fractions == [gpu_memory.PROCESS_FRACTION]
    # Con el límite, lo libre no pasa de la parte permitida
    fake.cuda.free = 8 * 2**30
    assert gpu_memory.free_gb(fake) <= gpu_memory.PROCESS_FRACTION * 8 + 1e-6
    assert gpu_memory.is_oom(_OOM()) and not gpu_memory.is_oom(ValueError("x"))


def test_job_retried_once_after_out_of_memory(libdir, monkeypatch):
    pytest.importorskip("PySide6")
    from karaoke_app import config, gpu_memory
    from karaoke_app import library as lib
    from karaoke_app.jobs import JobQueue

    L = lib.Library()
    src = libdir / "c.flac"
    make_song(src)
    song = L.import_file(src)
    q = JobQueue(L, config.Settings())
    calls, cleared = [], []
    monkeypatch.setattr(gpu_memory, "release_all", lambda: cleared.append(1))

    def flaky(s, force_transcribe=False):
        calls.append(1)
        if len(calls) == 1:
            raise _OOM()

    monkeypatch.setattr(q, "_lyrics", flaky)
    try:
        q._do_job("letra", song)
        assert calls == [1, 1] and cleared == [1]
        calls.clear()
        monkeypatch.setattr(q, "_lyrics", lambda s, force_transcribe=False: (calls.append(1), (_ for _ in ()).throw(_OOM())))
        with pytest.raises(RuntimeError):
            q._do_job("letra", song)
        assert len(calls) == 2  # solo un reintento
    finally:
        q.shutdown()
        L.close()


def test_wrapped_out_of_memory_is_recognised():
    """0.20.2: Demucs envuelve el error de memoria en un RuntimeError en español; el reintento
    de la cola tiene que reconocerlo igual."""
    from karaoke_app import gpu_memory

    try:
        try:
            raise _OOM()
        except RuntimeError:
            raise RuntimeError("La GPU se quedó sin memoria. Cierra otros programas o usa el modelo rápido.")
    except RuntimeError as exc:
        wrapped = exc
    assert gpu_memory.is_oom(wrapped)
    try:
        try:
            raise ValueError("otra cosa")
        except ValueError:
            raise RuntimeError("La GPU se quedó sin memoria")
    except RuntimeError as exc:
        assert not gpu_memory.is_oom(exc)
