"""Troca do modelo de reconhecimento facial.

As assinaturas de um modelo não servem para o outro. Ao trocar (ou ao abrir o programa, se o
cadastro tiver sido feito com outro modelo), as assinaturas das pessoas são refeitas a partir das
fotos guardadas (PersonFace.image_path), numa thread, e substituem as antigas no mesmo registro.
Fotos que sumiram ou em que o rosto não é achado ficam com a assinatura antiga (e o modelo
antigo): não entram na comparação do modelo novo, mas voltam a valer se o modelo antigo voltar.
"""
import threading

import cv2
import numpy as np
from PySide6.QtCore import QObject, Signal
from sqlalchemy import select

from ..core.db import PersonFace, get_setting, session, set_setting

SETTING = "face_model"


def saved_model() -> str:
    """Modelo escolhido na configuração (ou o padrão), já conferido contra os arquivos."""
    from ..ai import face
    return face.resolve(get_setting(SETTING, "") or face.default_model())


def load_face_model() -> str:
    """Na abertura: aplica a configuração ao módulo de IA (antes de criar as threads)."""
    from ..ai import face
    return face.set_active_model(saved_model())


def pending(model_tag: str) -> list[tuple[int, str]]:
    """Fotos do cadastro cuja assinatura é de outro modelo: (id do PersonFace, caminho)."""
    return [(pf.id, pf.image_path) for pf in
            session().scalars(select(PersonFace).where(PersonFace.model != model_tag))]


def _read(path: str):
    try:
        data = np.fromfile(path, dtype=np.uint8)  # funciona com caminhos acentuados
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def compute(items: list[tuple[int, str]], model: str, progress=None,
            cancelled=lambda: False) -> dict[int, bytes | None]:
    """Sem banco de dados (roda na thread). None = foto ausente ou sem rosto."""
    from ..ai.face import FaceEngine, to_bytes
    engine = FaceEngine(model)
    out: dict[int, bytes | None] = {}
    for i, (face_id, path) in enumerate(items):
        if cancelled():
            break
        img = _read(path) if path else None
        vec = None
        if img is not None and img.size:
            try:
                used, face, _pad = engine.find_main_face(img)
                if face is not None:
                    vec = to_bytes(engine.embed(used, face))
            except (ValueError, cv2.error):
                vec = None
        out[face_id] = vec
        if progress:
            progress(i + 1, len(items))
    return out


def apply(results: dict[int, bytes | None], model_tag: str) -> tuple[int, int]:
    """Grava as assinaturas novas. Devolve (refeitas, sem rosto ou sem foto)."""
    done = failed = 0
    for face_id, data in results.items():
        pf = session().get(PersonFace, face_id)
        if pf is None:
            continue
        if data is None:
            failed += 1
            continue
        pf.model, pf.embedding = model_tag, data
        done += 1
    session().commit()
    return done, failed


class FaceReenroller(QObject):
    """Refaz o cadastro facial com o modelo em uso, numa thread, avisando o progresso."""
    started = Signal(int)            # total de fotos
    progress = Signal(int, int)      # feitas, total
    finished = Signal(int, int)      # refeitas, sem rosto ou sem foto
    _done = Signal(int, str, object)

    def __init__(self, manager=None, parent=None):
        super().__init__(parent)
        self.manager = manager
        self._gen = 0
        self._thread: threading.Thread | None = None
        self.last = (0, 0)
        self._done.connect(self._on_done)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Começa se houver fotos de outro modelo. Uma troca no meio cancela a anterior."""
        from ..ai import face
        try:
            model = face.active_model()
            tag = face.model_name(model)
        except FileNotFoundError:
            return False
        items = pending(tag)
        self._gen += 1
        if not items:
            return False
        gen = self._gen
        self.started.emit(len(items))

        def run():
            try:
                res = compute(items, model, lambda d, t: self.progress.emit(d, t),
                              lambda: gen != self._gen)
            except Exception:  # noqa: BLE001 — modelo ausente/corrompido: nada muda no banco
                res = {}
            self._done.emit(gen, tag, res)

        self._thread = threading.Thread(target=run, name="recadastro-facial", daemon=True)
        self._thread.start()
        return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _on_done(self, gen: int, tag: str, results: dict) -> None:
        if gen != self._gen:
            return  # trocaram o modelo no meio: o resultado é de um modelo que não vale mais
        self.last = apply(results, tag)
        if self.manager is not None:
            self.manager.reload_gallery()
        self.finished.emit(*self.last)


def switch_face_model(manager, model: str) -> str:
    """Troca o modelo (configuração, galeria, câmeras) e refaz o cadastro em segundo plano."""
    from ..ai import face
    model = face.set_active_model(model)
    set_setting(SETTING, model)
    manager.reload_gallery()
    manager.sync()  # o modelo entra na configuração da câmera: as análises reiniciam
    manager.face_reenroll.start()
    return model
