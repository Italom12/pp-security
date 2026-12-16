"""Rastreamento simples por sobreposição (IoU): dá a cada pessoa/veículo um número entre quadros."""
from dataclasses import dataclass, field


def iou(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return inter / (area_a + area_b - inter)


OVERHEAD_ASPECT = 1.4  # altura/largura abaixo disto: pessoa vista de cima (câmera de teto)


def is_overhead(box) -> bool:
    return box[3] - box[1] < OVERHEAD_ASPECT * max(box[2] - box[0], 1e-6)


def anchor_of(box, overhead: bool | None = None) -> tuple[float, float]:
    if overhead is None:
        overhead = is_overhead(box)
    if overhead:
        return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return (box[0] + box[2]) / 2, box[3]


def _center_dist(a, b) -> float:
    return (((a[0] + a[2]) - (b[0] + b[2])) ** 2 + ((a[1] + a[3]) - (b[1] + b[3])) ** 2) ** 0.5 / 2


def _size(box) -> float:
    """Tamanho típico da caixa (média geométrica de largura e altura)."""
    return max(1.0, ((box[2] - box[0]) * (box[3] - box[1])) ** 0.5)


NEAR_NEW = 2.0    # rastro de um quadro só (sem velocidade): até 2 tamanhos da pessoa
NEAR_STILL = 1.0  # rastro parado: até 1 tamanho


def _speed(vel) -> float:
    return (((vel[0] + vel[2]) / 2) ** 2 + ((vel[1] + vel[3]) / 2) ** 2) ** 0.5


def _moved_back(old, new, vel) -> bool:
    vx, vy = (vel[0] + vel[2]) / 2, (vel[1] + vel[3]) / 2
    if vx * vx + vy * vy < 4.0:
        return False  # quase parado: qualquer sentido serve
    dx = (new[0] + new[2] - old[0] - old[2]) / 2
    dy = (new[1] + new[3] - old[1] - old[3]) / 2
    return dx * vx + dy * vy < 0


def containment(inner, outer) -> float:
    """Fração da caixa `inner` que está dentro de `outer`."""
    x1, y1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    x2, y2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area = max(1e-6, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return inter / area


@dataclass
class Track:
    id: int
    box: tuple
    cls: int
    hits: int = 1
    missed: int = 0
    points: list = field(default_factory=list)  # ponto de referência (base da caixa) a cada quadro
    data: dict = field(default_factory=dict)    # uso livre (melhor rosto, leituras de placa…)

    @property
    def anchor(self) -> tuple[float, float]:
        """Ponto usado para cruzar linhas: os pés (meio da base da caixa).

        Câmera de teto: a pessoa vista de cima dá caixa quase quadrada e a base fica meio corpo
        à frente dela; aí vale o centro da caixa. A escolha é feita uma vez por rastro (trocar no
        meio faria o ponto pular e "cruzar" a linha sem a pessoa andar).
        """
        top = self.data.get("overhead")
        if top is None:
            top = self.data["overhead"] = is_overhead(self.box)
        return anchor_of(self.box, top)


class IoUTracker:
    def __init__(self, min_iou: float = 0.25, max_missed: int = 8):
        self.min_iou = min_iou
        self.max_missed = max_missed
        self.tracks: list[Track] = []
        self.ended: list[Track] = []
        self._next = 1

    def update(self, detections: list[tuple[tuple, int]]) -> list[Track]:
        """detections: lista de (caixa, classe) ou (caixa, classe, nota). Devolve os rastros ativos."""
        self.ended = []
        unmatched = list(range(len(detections)))
        pairs = []
        for t in self.tracks:
            for i, (box, cls, *_score) in enumerate(detections):
                if self._same_kind(t.cls, cls):
                    score = iou(t.box, box)
                    if score >= self.min_iou:
                        pairs.append((score, t, i))
        pairs.sort(key=lambda p: -p[0])
        used_tracks = set()
        for _score, t, i in pairs:
            if t.id in used_tracks or i not in unmatched:
                continue
            used_tracks.add(t.id)
            unmatched.remove(i)
            t.box, t.cls = detections[i][:2]
            t.data["det"] = i  # índice da detecção deste quadro
            t.hits += 1
            t.missed = 0
            t.points.append(t.anchor)
            del t.points[:-30]
        for t in self.tracks:
            if t.id not in used_tracks:
                t.missed += 1
        for i in unmatched:
            box, cls = detections[i][:2]
            t = Track(self._next, box, cls)
            t.data["det"] = i
            t.points.append(t.anchor)
            self._next += 1
            self.tracks.append(t)
        alive = []
        for t in self.tracks:
            (alive if t.missed <= self.max_missed else self.ended).append(t)
        self.tracks = alive
        return [t for t in self.tracks if t.missed == 0]

    @staticmethod
    def _same_kind(a: int, b: int) -> bool:
        # Carro/caminhão/ônibus se confundem entre quadros; pessoa só com pessoa.
        return a == b or (a != 0 and b != 0)


class ByteTracker(IoUTracker):
    """Rastreamento no estilo ByteTrack: previsão do movimento + duas rodadas de associação.

    1ª rodada: detecções fortes (nota ≥ high) contra a posição PREVISTA de cada rastro (caixa
       andando com a velocidade recente), então quem anda rápido a 6 quadros/s não perde o número.
    2ª rodada: detecções fracas (low ≤ nota < high), típicas de pessoa meio encoberta, só podem
       continuar rastros que já existem; nunca criam rastro novo (evita "fantasmas").
    Rastros perdidos seguem previstos por até max_missed quadros e podem ser retomados.

    Aceita detecções (caixa, classe) ou (caixa, classe, nota). Mesma interface do IoUTracker.
    """

    def __init__(self, min_iou: float = 0.2, max_missed: int = 8, high: float = 0.45,
                 low: float = 0.15, low_iou: float = 0.3, near: float = 2.5):
        super().__init__(min_iou, max_missed)
        self.high, self.low, self.low_iou = high, low, low_iou
        self.near = near  # distância máxima entre centros (em tamanhos da pessoa) por quadro

    @staticmethod
    def predicted(t: Track) -> tuple:
        v = t.data.get("vel")
        if v is None:
            return t.box
        k = t.missed + 1
        return tuple(b + dv * k for b, dv in zip(t.box, v))

    def _match(self, tracks, dets, idx, min_iou):
        pairs = []
        for t in tracks:
            pbox = self.predicted(t)
            for i in idx:
                box, cls = dets[i][0], dets[i][1]
                if self._same_kind(t.cls, cls):
                    score = max(iou(pbox, box), iou(t.box, box) * 0.9)
                    if score >= min_iou:
                        pairs.append((score, t, i))
        pairs.sort(key=lambda p: -p[0])
        used_t, used_d, out = set(), set(), []
        for _s, t, i in pairs:
            if t.id in used_t or i in used_d:
                continue
            used_t.add(t.id)
            used_d.add(i)
            out.append((t, i))
        return out

    def _match_near(self, tracks, dets, idx):
        pairs = []
        for t in tracks:
            if t.missed > 1:
                continue  # sumiu faz tempo: não puxa uma pessoa nova longe dali
            pbox = self.predicted(t)
            size = _size(t.box)
            v = t.data.get("vel")
            # Até onde pode "pular": quem anda vai longe; quem acabou de aparecer, menos; quem
            # está parado (ex.: funcionário na porta) não pula para uma pessoa que chega.
            if v is None:
                reach = NEAR_NEW
            elif t.hits >= 3 and _speed(v) < 0.2 * size:
                reach = NEAR_STILL
            else:
                reach = self.near
            for i in idx:
                box, cls = dets[i][0], dets[i][1]
                if not self._same_kind(t.cls, cls):
                    continue
                if not 0.5 <= _size(box) / size <= 2.0:
                    continue  # tamanho muito diferente: outra pessoa/objeto
                if v is not None and _moved_back(t.box, box, v):
                    continue  # quem já andava não volta de repente (é outra pessoa)
                dist = _center_dist(pbox, box) / size
                if dist <= reach:
                    pairs.append((dist, t, i))
        pairs.sort(key=lambda p: p[0])
        used_t, used_d, out = set(), set(), []
        for _d, t, i in pairs:
            if t.id in used_t or i in used_d:
                continue
            used_t.add(t.id)
            used_d.add(i)
            out.append((t, i))
        return out

    def _apply(self, t: Track, det, i: int) -> None:
        box, cls = det[0], det[1]
        steps = t.missed + 1
        new_v = tuple((nb - ob) / steps for nb, ob in zip(box, t.box))
        old_v = t.data.get("vel")
        t.data["vel"] = new_v if old_v is None else tuple(0.6 * n + 0.4 * o
                                                          for n, o in zip(new_v, old_v))
        t.box, t.cls = tuple(box), cls
        t.data["det"] = i
        t.hits += 1
        t.missed = 0
        t.points.append(t.anchor)
        del t.points[:-30]

    def update(self, detections) -> list[Track]:
        self.ended = []
        dets = [(d[0], d[1], d[2] if len(d) > 2 else 1.0) for d in detections]
        high = [i for i, d in enumerate(dets) if d[2] >= self.high]
        low = [i for i, d in enumerate(dets) if self.low <= d[2] < self.high]
        matched = self._match(self.tracks, dets, high, self.min_iou)
        for t, i in matched:
            self._apply(t, dets[i], i)
        done = {t.id for t, _ in matched}
        rest = [t for t in self.tracks if t.id not in done]
        for t, i in self._match(rest, dets, low, self.low_iou):
            self._apply(t, dets[i], i)
            done.add(t.id)
        # 3ª rodada: PC lento analisa poucos quadros por segundo e a pessoa anda mais que o
        # próprio corpo entre dois quadros (caixas sem sobreposição). Liga pelo centro mais perto.
        used_now = {t.data.get("det") for t in self.tracks if t.id in done}
        rest = [t for t in self.tracks if t.id not in done]
        for t, i in self._match_near(rest, dets, [i for i in high if i not in used_now]):
            self._apply(t, dets[i], i)
            done.add(t.id)
        for t in self.tracks:
            if t.id not in done:
                t.missed += 1
        used = {t.data.get("det") for t in self.tracks if t.id in done}
        for i in high:
            if i in used:
                continue
            box, cls, _score = dets[i]
            t = Track(self._next, tuple(box), cls)
            t.data["det"] = i
            t.points.append(t.anchor)
            self._next += 1
            self.tracks.append(t)
        alive = []
        for t in self.tracks:
            (alive if t.missed <= self.max_missed else self.ended).append(t)
        self.tracks = alive
        return [t for t in self.tracks if t.missed == 0]
