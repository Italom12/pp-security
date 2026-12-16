"""Contagem de pessoas: travessia da linha, horário, e quem não deve ser contado.

Sem banco de dados e sem Qt: o analisador (thread da câmera) usa `CounterEngine` e a tela usa
as funções de horário e de perfil. Tudo aqui é testável com imagens sintéticas.

Quem não é contado (cada exclusão fica registrada com o motivo):
- criança de colo (pessoa pequena quase toda dentro de um adulto);
- pessoa pequena demais (longe, reflexo, cartaz);
- pouco tempo na cena (passou num relance, falso positivo do detector);
- quem nasce ou cruza dentro de uma zona ignorada (ex.: atrás do balcão);
- quem combina com um perfil "Quem não contar" (fardamento, segurança, colete laranja…);
- a mesma pessoa entrando de novo em N minutos (roupa parecida, mesmo trecho da linha).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import cv2
import numpy as np

from . import appearance, geometry

H_BINS, S_BINS, V_BINS = 18, 6, 4

COUNT_IN, COUNT_OUT = "Entrada", "Saída"
COUNT_MODES = ["Só entradas", "Só saídas", "Entradas e saídas"]
WEEKDAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]

# O que a pessoa precisa "bater" com as fotos do perfil.
REQUIRE = {"Cima e baixo": "both", "Só a roupa de cima": "upper", "Só a roupa de baixo": "lower"}
COLOR_REGIONS = {"Roupa de cima": "upper", "Roupa de baixo": "lower", "Cima ou baixo": "any"}

# Motivos gravados em CountRecord.reason (no máximo 40 letras).
# Só em registros antigos: a opção "criança de colo" saiu (pedido do cliente, 13/11/2026).
R_CARRIED = "Criança de colo"
R_SMALL = "Pessoa pequena"
R_SHORT = "Pouco tempo na cena"
R_ZONE = "Zona ignorada"
R_PROFILE = "Quem não contar"
R_REPEAT = "Já contada"
R_UNIFORM_OLD = "Fardamento"  # registros antigos
REASONS = [R_PROFILE, R_CARRIED, R_ZONE, R_REPEAT, R_SMALL, R_SHORT]

DESC_EVERY = 2         # quadros analisados entre duas descrições da roupa do mesmo rastro
DESC_KEEP = 6          # descrições guardadas por rastro (a decisão usa a mediana)
DESC_MIN_HEIGHT = 60   # px: abaixo disso a roupa não é confiável (pessoa em pé)...
DESC_MIN_TOP = 36      # ...vista de cima a pessoa é bem menor na imagem e a camisa ainda aparece
REPEAT_SIMILARITY = 0.80
BAND_OF_HEIGHT = 0.12  # faixa morta da linha: 12% da altura da pessoa para cada lado
CONFIRM = 2            # quadros seguidos do outro lado para valer a travessia
FAR_OF_HEIGHT = 0.6    # ... ou um quadro só, se já passou 60% da altura da pessoa além da linha
# Pessoa achada pela primeira vez logo depois da linha (até BORN_NEAR alturas dela) e que se
# afasta dela (AWAY alturas): veio do outro lado e a detecção só a pegou depois (PC lento).
# Ninguém surge do nada no meio do corredor; quem fica parado ali (funcionário) não conta.
BORN_NEAR = 1.0
AWAY = 0.6
# A caixa inteira precisa ter andado (as duas bordas no mesmo sentido) pelo menos isto da altura
# da pessoa. Pessoa impressa no totem em cima da linha: a caixa ora pega o corpo todo, ora só a
# metade de cima, os pés "pulam" a linha e virava travessia (campo con4, 14/11/2026).
STILL_OF_HEIGHT = 0.15


# --- horário ------------------------------------------------------------------
def minutes(hhmm: str) -> int:
    try:
        h, m = (int(x) for x in (hhmm or "0:0").split(":")[:2])
    except ValueError:
        return 0
    return max(0, min(24 * 60, h * 60 + m))


def _window(start: str, end: str) -> tuple[int, int]:
    s, e = minutes(start), minutes(end)
    if e == 23 * 60 + 59:  # "até 23:59" quer dizer até o fim do dia
        e = 24 * 60
    return s, e


def in_schedule(now: datetime, start: str = "00:00", end: str = "23:59",
                days: str = "1111111") -> bool:
    """O contador está no horário? Início incluído, fim excluído (08:00–21:00 conta até 20:59).

    Horário que passa da meia-noite (22:00–06:00): os dias marcados são os dias em que o turno
    começa. Sexta marcada e sábado não: conta sexta 22:00 até sábado 06:00.
    """
    days = (days or "1111111").ljust(7, "0")
    s, e = _window(start, end)
    m = now.hour * 60 + now.minute
    wd = now.weekday()
    if s == e or (s == 0 and e >= 24 * 60):
        return days[wd] == "1"
    if s < e:
        return days[wd] == "1" and s <= m < e
    if m >= s:
        return days[wd] == "1"
    if m < e:
        return days[(wd - 1) % 7] == "1"
    return False


def schedule_hours(start: str = "00:00", end: str = "23:59") -> list[int]:
    """Horas do dia (0–23) que têm algum minuto dentro do horário."""
    s, e = _window(start, end)
    if s == e:
        return list(range(24))
    if s < e:
        return [h for h in range(24) if h * 60 < e and (h + 1) * 60 > s]
    return [h for h in range(24) if (h + 1) * 60 > s or h * 60 < e]


def schedule_text(start: str, end: str, days: str) -> str:
    days = (days or "1111111").ljust(7, "0")
    s, e = _window(start, end)
    hours = "o dia todo" if s == e or (s == 0 and e >= 24 * 60) else f"das {start} às {end}"
    if days == "1111111":
        when = "todos os dias"
    elif days == "1111100":
        when = "de segunda a sexta"
    elif days == "0000000":
        when = "nenhum dia"
    else:
        when = ", ".join(n for n, d in zip(WEEKDAYS, days) if d == "1")
    return f"Conta {hours}, {when}."


# --- perfis "Quem não contar" -----------------------------------------------
CORD_SHARE = 0.25


def threshold(strictness: float) -> float:
    """Rigor 0 aceita roupas só parecidas (0,45); rigor 1 exige quase idênticas (0,90)."""
    return 0.45 + 0.45 * max(0.0, min(1.0, strictness))


def color_threshold(strictness: float) -> float:
    """Fração mínima da região com a cor da regra (um colete cobre parte do tronco)."""
    return 0.12 + 0.43 * max(0.0, min(1.0, strictness))


@dataclass
class Profile:
    id: int
    name: str
    strictness: float = 0.5
    require: str = "both"                 # both | upper | lower
    samples: list = field(default_factory=list)   # descrições (appearance.describe)
    color: str = ""                       # regra de cor sem foto, ex.: "laranja"
    color_region: str = "upper"           # upper | lower | any
    cord: str = ""                        # cor do cordão do crachá, ex.: "vermelho"

    @property
    def has_clothes(self) -> bool:
        return bool(self.samples or self.color)

    def photo_score(self, desc: dict) -> float | None:
        scores = [appearance.person_similarity(desc, s, self.require) for s in self.samples]
        scores = [s for s in scores if s is not None]
        return max(scores) if scores else None

    def score(self, desc: dict) -> tuple[float, bool]:
        """(nota de 0 a 1, combinou?) da roupa. Fotos e regra de cor: basta uma das duas.

        O cordão não entra aqui: ele aparece só em alguns quadros (ver best_profile)."""
        if not self.has_clothes:
            return 0.0, True  # perfil só de cordão: a roupa não decide
        best, matched = 0.0, False
        photo = self.photo_score(desc)
        if photo is not None:
            best, matched = photo, photo >= threshold(self.strictness)
        if self.color:
            cover = appearance.color_coverage(desc, self.color, self.color_region)
            need = color_threshold(self.strictness)
            best = max(best, min(1.0, cover / need))  # 100% = cobre o mínimo pedido
            matched = matched or cover >= need
        return best, matched


def best_profile(descs: list[dict], profiles: list[Profile]) -> tuple[Profile | None, float]:
    """Perfil que combina com a pessoa (mediana das notas das várias descrições do rastro).

    Devolve (perfil, nota) do que combinou com a maior nota, ou (None, maior nota vista).
    """
    if not descs or not profiles:
        return None, 0.0
    best, best_score, seen = None, 0.0, 0.0
    for p in profiles:
        results = [p.score(d) for d in descs]
        score = float(np.median([s for s, _ in results]))
        votes = sum(1 for _, ok in results if ok)
        ok = votes * 2 > len(results)  # maioria dos quadros combinou
        if p.cord:
            # O cordão some quando a pessoa vira ou o cabelo cobre: basta 1 em cada 4 quadros.
            cords = sum(1 for d in descs if appearance.has_cord(d, p.cord))
            ok = ok and cords >= max(1, round(CORD_SHARE * len(descs)))
            if not p.has_clothes:
                score = cords / len(descs)
        seen = max(seen, score)
        if ok and score >= best_score:
            best, best_score = p, score
    return best, (best_score if best else seen)


def self_test(profile: Profile) -> tuple[int, int, list[float]]:
    """Confere o perfil com as próprias fotos: cada foto contra as outras (deixa uma de fora).

    Devolve (fotos reconhecidas, total, notas). Com uma foto só não há o que comparar.
    """
    scores = []
    for i, s in enumerate(profile.samples):
        others = Profile(profile.id, profile.name, profile.strictness, profile.require,
                         profile.samples[:i] + profile.samples[i + 1:], profile.color,
                         profile.color_region)
        if not others.has_clothes:
            continue
        scores.append(others.score(s))
    hits = sum(1 for _, ok in scores if ok)
    return hits, len(scores), [round(s, 3) for s, _ in scores]


# --- compatibilidade: fardamento por foto (versão anterior) -----------------------
def torso_region(bgr: np.ndarray, box) -> np.ndarray:
    """Recorte do tronco (entre ombros e cintura), onde o uniforme aparece melhor."""
    x1, y1, x2, y2 = (int(v) for v in box)
    w, h = x2 - x1, y2 - y1
    tx1, tx2 = x1 + int(w * 0.2), x2 - int(w * 0.2)
    ty1, ty2 = y1 + int(h * 0.18), y1 + int(h * 0.55)
    H, W = bgr.shape[:2]
    return bgr[max(0, ty1):min(H, ty2), max(0, tx1):min(W, tx2)]


def color_signature(region: np.ndarray) -> np.ndarray | None:
    if region is None or region.size == 0 or min(region.shape[:2]) < 8:
        return None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], None, [H_BINS, S_BINS, V_BINS],
                        [0, 180, 0, 256, 0, 256]).flatten()
    total = hist.sum()
    return (hist / total).astype(np.float32) if total > 0 else None


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    """1 = cores idênticas, 0 = nada em comum (1 − distância de Bhattacharyya)."""
    return 1.0 - float(cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))


def threshold_from_sensitivity(sensitivity: float) -> float:
    return 0.45 + 0.40 * max(0.0, min(1.0, sensitivity))


def wears_uniform(bgr, box, samples: list[np.ndarray], sensitivity: float) -> bool:
    sig = color_signature(torso_region(bgr, box))
    if sig is None or not samples:
        return False
    limit = threshold_from_sensitivity(sensitivity)
    return max(similarity(sig, s) for s in samples) >= limit


def signature_from_photo(bgr: np.ndarray, person_box=None) -> np.ndarray | None:
    if person_box is not None:
        region = torso_region(bgr, person_box)
    else:
        h, w = bgr.shape[:2]
        region = bgr[int(h * 0.15):int(h * 0.85), int(w * 0.15):int(w * 0.85)]
    return color_signature(region)


# --- motor de um contador -----------------------------------------------------
def moved(t, w: int, h: int) -> bool:
    """A caixa andou desde que o rastro começou (não só cresceu ou encolheu)?

    Por eixo, o deslocamento é o da borda que menos andou, se as duas foram para o mesmo lado.
    Borda encostada na beira da imagem (pessoa cortada) não vale: usa a outra.
    """
    first = t.data.get("first_box")
    if first is None:
        return True
    shift = 0.0
    for lo, hi, size in ((0, 2, w), (1, 3, h)):
        moves = [t.box[i] - first[i] for i in (lo, hi)
                 if 2 < t.box[i] < size - 2 and 2 < first[i] < size - 2]
        if not moves:
            return True  # cortada dos dois lados: não dá para saber
        if len(moves) == 1 or moves[0] * moves[1] > 0:
            shift = max(shift, min(abs(m) for m in moves))
    return shift >= STILL_OF_HEIGHT * (t.box[3] - t.box[1])


def update_appearance(frame: np.ndarray, tracks, frame_no: int, now: datetime) -> None:
    """Guarda no rastro as descrições da roupa (algumas, espaçadas) e dados de quando surgiu.

    Chamado uma vez por quadro para todos os contadores da câmera.
    """
    h = frame.shape[0]
    for t in tracks:
        if t.cls != 0:
            continue
        d = t.data
        d.setdefault("first_seen", now)
        d.setdefault("first_anchor", t.anchor)
        d.setdefault("first_box", t.box)
        bh = t.box[3] - t.box[1]
        d["max_h"] = max(d.get("max_h", 0.0), bh / max(1, h))
        if appearance.is_overhead(t.box):  # vista de cima: o lado maior (ombro a ombro)
            small = max(bh, t.box[2] - t.box[0]) < DESC_MIN_TOP
        else:
            small = bh < DESC_MIN_HEIGHT
        if small or frame_no - d.get("desc_no", -99) < DESC_EVERY:
            continue
        d["desc_no"] = frame_no
        descs = d.setdefault("descs", [])
        descs.append(appearance.describe(frame, t.box))
        del descs[:-DESC_KEEP]


class CounterEngine:
    """Um contador (linha) numa câmera. Recebe os rastros a cada quadro e devolve as contagens.

    cfg: dicionário com points, entry_direction, mode, exclude_uniform (usar
    perfis), profile_ids (vazio = todos), ignore_zones, dedupe_minutes, min_height (0–1 da
    altura da imagem), min_seconds e o horário (schedule_start/end/days).
    """

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.side: dict[int, int] = {}     # rastro -> lado da linha em que está (-1/+1)
        self.flip: dict[int, int] = {}     # rastro -> quadros seguidos do outro lado
        self.fired: set = set()            # (rastro, sentido) já contados
        self.pending: dict = {}            # (rastro, sentido) -> travessia esperando o tempo mínimo
        self.recent: deque = deque()       # pessoas contadas (para não contar de novo)
        self.born: dict[int, float] = {}   # rastro achado logo depois da linha -> distância

    # configuração
    def _get(self, key, default):
        v = self.cfg.get(key, default)
        return default if v is None else v

    def active(self, now: datetime) -> bool:
        return in_schedule(now, self._get("schedule_start", "00:00"),
                           self._get("schedule_end", "23:59"), self._get("schedule_days", "1111111"))

    def _line(self, w, h):
        pts = geometry.to_pixels(self.cfg["points"], w, h)
        return (pts[0], pts[1]) if len(pts) >= 2 else (None, None)

    def update(self, frame, tracks, now: datetime, frame_no: int,
               profiles: list[Profile]) -> list[dict]:
        h, w = frame.shape[:2]
        a, b = self._line(w, h)
        out: list[dict] = []
        if a is None:
            return out
        active = self.active(now)
        seg = np.subtract(b, a)
        seg_len2 = float(seg @ seg) or 1.0
        seg_len = seg_len2 ** 0.5
        for t in tracks:
            if t.cls != 0:
                continue
            p = np.asarray(t.anchor, np.float32)
            u = float((p - a) @ seg) / seg_len2
            if u < -0.05 or u > 1.05:
                self.side.pop(t.id, None)  # passou por fora da linha: não é travessia
                self.flip.pop(t.id, None)
                continue
            # Faixa morta em volta da linha, proporcional ao tamanho da pessoa: os pés de quem
            # está parado na porta "tremem" alguns pixels e isso não pode virar entrada/saída.
            band = max(3.0, 0.02 * h, BAND_OF_HEIGHT * (t.box[3] - t.box[1]))
            dist = geometry.side(a, b, p) / seg_len
            if abs(dist) < band:
                self.flip.pop(t.id, None)
                continue
            s = 1 if dist > 0 else -1
            prev = self.side.get(t.id)
            if prev is None:
                # Rastro novo: o lado de partida é o do primeiro ponto conhecido (PC lento: a
                # pessoa pode ter sido detectada antes da linha e só entrar no rastro depois).
                first = np.asarray(t.points[0], np.float32) if t.points else p
                d0 = geometry.side(a, b, first) / seg_len
                u0 = float((first - a) @ seg) / seg_len2
                if abs(d0) < band or (d0 > 0) == (dist > 0) or not -0.05 <= u0 <= 1.05:
                    self.side[t.id] = s
                    if abs(d0 if abs(d0) >= band else dist) < BORN_NEAR * (t.box[3] - t.box[1]):
                        self.born[t.id] = abs(dist)
                    continue
                prev = self.side[t.id] = 1 if d0 > 0 else -1
            inferred = False
            if prev == s:
                self.flip.pop(t.id, None)
                start = self.born.get(t.id)
                if start is None or abs(dist) - start < AWAY * (t.box[3] - t.box[1]):
                    continue
                del self.born[t.id]  # afastou-se da linha: veio do outro lado
                prev, inferred = -s, True
            else:
                self.born.pop(t.id, None)
            # Só vale depois de CONFIRM quadros seguidos do outro lado, ou de uma vez se já
            # está bem longe da linha (PC lento: entre dois quadros a pessoa anda muito).
            seen = self.flip.get(t.id, 0) + 1
            if not inferred and seen < CONFIRM and                     abs(dist) < FAR_OF_HEIGHT * (t.box[3] - t.box[1]):
                self.flip[t.id] = seen
                continue
            self.flip.pop(t.id, None)
            self.side[t.id] = s
            if not moved(t, w, h):
                continue  # não andou: só a caixa mudou de tamanho
            d = "A→B" if prev < 0 else "B→A"
            direction = COUNT_IN if d == self._get("entry_direction", "A→B") else COUNT_OUT
            mode = self._get("mode", "Só entradas")
            if (mode == "Só entradas" and direction == COUNT_OUT) or \
                    (mode == "Só saídas" and direction == COUNT_IN):
                continue
            key = (t.id, direction)
            if key in self.fired or key in self.pending or not active:
                continue  # fora do horário nada é contado (nem registrado)
            self.pending[key] = {"time": now, "u": u, "point": (float(p[0] / w), float(p[1] / h))}

        by_id = {t.id: t for t in tracks}
        min_s = float(self._get("min_seconds", 0))
        for key in list(self.pending):
            t = by_id.get(key[0])
            if t is None:
                continue
            first = t.data.get("first_seen", now)
            if (now - first).total_seconds() < min_s:
                continue
            out.append(self._decide(t, key, self.pending.pop(key), frame_no, profiles,
                                    w, h, now))
        return out

    def finish(self, ended, now: datetime, frame_size) -> list[dict]:
        """Rastros que sumiram: travessias que não chegaram ao tempo mínimo ficam registradas."""
        out = []
        ended_ids = {t.id for t in ended}
        for key in list(self.pending):
            if key[0] in ended_ids:
                info = self.pending.pop(key)
                out.append(self._result(key[1], info["time"], R_SHORT))
        for tid in ended_ids:
            self.side.pop(tid, None)
            self.flip.pop(tid, None)
            self.born.pop(tid, None)
        self.fired = {k for k in self.fired if k[0] not in ended_ids}
        return out

    def _result(self, direction, when, reason="", detail="", profile_id=None, score=None) -> dict:
        return {"type": "count", "counter_id": self.cfg["id"], "direction": direction,
                "counted": not reason, "reason": reason, "detail": detail,
                "profile_id": profile_id, "score": score, "time": when}

    def _in_zone(self, point_norm) -> bool:
        return any(len(z) >= 3 and geometry.point_in_polygon(point_norm, z)
                   for z in self._get("ignore_zones", []))

    def _decide(self, t, key, info, frame_no, profiles, w, h, now) -> dict:
        direction = key[1]
        self.fired.add(key)
        when = info["time"]
        d = t.data
        min_h = float(self._get("min_height", 0))
        if min_h and d.get("max_h", 1.0) < min_h:
            return self._result(direction, when, R_SMALL, f"{d.get('max_h', 0):.0%} da altura")
        fa = d.get("first_anchor")
        if self._get("ignore_zones", []) and (
                self._in_zone(info["point"]) or (fa and self._in_zone((fa[0] / w, fa[1] / h)))):
            return self._result(direction, when, R_ZONE)
        descs = d.get("descs", [])
        if self._get("exclude_uniform", True) and profiles:
            wanted = self._get("profile_ids", [])
            use = [p for p in profiles if not wanted or p.id in wanted]
            prof, score = best_profile(descs, use)
            if prof is not None:
                return self._result(direction, when, R_PROFILE, prof.name, prof.id, round(score, 3))
        minutes_ = float(self._get("dedupe_minutes", 0))
        if minutes_ > 0:
            limit = when - timedelta(minutes=minutes_)
            while self.recent and self.recent[0]["time"] < limit:
                self.recent.popleft()
            if descs:
                for prev in self.recent:
                    if prev["direction"] != direction or not prev["descs"]:
                        continue
                    sim = repeat_similarity(descs, prev["descs"], info["u"], prev["u"])
                    if sim >= REPEAT_SIMILARITY:
                        return self._result(direction, when, R_REPEAT,
                                            f"vista às {prev['time']:%H:%M}", None, round(sim, 3))
            self.recent.append({"time": when, "direction": direction, "descs": descs[-3:],
                                "u": info["u"]})
        return self._result(direction, when)


def repeat_similarity(descs_a, descs_b, u_a: float, u_b: float) -> float:
    """Mesma pessoa? Roupa (as duas partes) e, em menor peso, o trecho da linha onde cruzou."""
    sims = [appearance.person_similarity(x, y, "both") for x in descs_a for y in descs_b]
    sims = [s for s in sims if s is not None]
    if not sims:
        return 0.0
    # Cruzar a linha bem longe de onde cruzou antes tira um pouco da certeza.
    return float(np.median(sims)) - 0.08 * min(1.0, abs(u_a - u_b) / 0.5)
