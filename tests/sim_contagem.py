"""Cenas sintéticas de pessoas cruzando uma linha, para medir rastreamento + contagem.

Usado por tests/test_contagem.py. Cada cena é uma lista de quadros; cada quadro é uma lista de
(caixa, classe, nota) como o detector entregaria, com ruído e falhas controlados (semente fixa).
"""
from datetime import datetime, timedelta

import numpy as np

from ppsecurity.ai import counting, geometry
from ppsecurity.ai.tracker import ByteTracker, IoUTracker

W, H = 640, 360
LINE = [(100 / W, 200 / H), (540 / W, 200 / H)]  # horizontal; descer = A→B = entrada
PW, PH = 50, 130
CONF = 0.45  # nota mínima do detector usada até agora


def _box(cx, feet):
    return (cx - PW / 2, feet - PH, cx + PW / 2, feet)


def _walk(rng, x0, y0, dx, dy, n, noise=3.0):
    return [(x0 + dx * i + rng.normal(0, noise), y0 + dy * i + rng.normal(0, noise))
            for i in range(n)]


def scenes(seed: int = 3) -> dict:
    """nome -> (quadros, entradas esperadas, saídas esperadas)."""
    rng = np.random.default_rng(seed)
    out = {}

    def person_frames(paths, score_fn=lambda p, i: 0.85, drop_fn=lambda p, i: False):
        n = max(start + len(path) for start, path in paths)
        frames = [[] for _ in range(n)]
        for pid, (start, path) in enumerate(paths):
            for i, (x, y) in enumerate(path):
                if drop_fn(pid, i):
                    continue
                frames[start + i].append((_box(x, y), 0, score_fn(pid, i)))
        return frames

    # 1) dez pessoas descendo em fila, passo normal
    paths = [(i * 6, _walk(rng, 200 + 25 * (i % 8), 120, 0, 22, 12)) for i in range(10)]
    out["caminhada normal"] = (person_frames(paths), 10, 0)

    # 2) meio encobertas ao passar pela linha: o detector dá nota baixa por 3 quadros
    paths = [(i * 7, _walk(rng, 150 + 30 * (i % 10), 120, 0, 22, 12)) for i in range(10)]
    out["encoberta na linha"] = (person_frames(
        paths, score_fn=lambda p, i: 0.3 if 3 <= i <= 5 else 0.8), 10, 0)

    # 3) para na porta (em cima da linha) balançando, depois entra
    path = (_walk(rng, 320, 120, 0, 20, 4) + _walk(rng, 320, 200, 0, 0, 30, noise=7)
            + _walk(rng, 320, 210, 0, 20, 6))
    out["parada na linha"] = (person_frames([(0, path)]), 1, 0)

    # 4) andando rápido na diagonal (a 6 quadros/s a caixa pula muito entre quadros)
    paths = [(i * 8, _walk(rng, 120 + 10 * i, 110, 28, 26, 7)) for i in range(8)]
    out["rápido na diagonal"] = (person_frames(paths), 8, 0)

    # 5) uma entra e outra sai, cruzando-se perto da linha
    paths = [(0, _walk(rng, 300, 120, 2, 20, 9)), (0, _walk(rng, 330, 290, -2, -20, 9))]
    out["duas se cruzando"] = (person_frames(paths), 1, 1)

    # 6) detector falha em ~30% dos quadros
    paths = [(i * 6, _walk(rng, 160 + 35 * (i % 10), 110, 0, 18, 14)) for i in range(10)]
    drops = rng.random((10, 14)) < 0.3
    out["detector falhando"] = (person_frames(paths, drop_fn=lambda p, i: bool(drops[p, i])), 10, 0)
    return out


def run_old(frames) -> tuple[int, int]:
    """Como era: IoU simples, travessia entre dois pontos seguidos, detecções < 0,45 somem."""
    tr = IoUTracker(min_iou=0.2, max_missed=6)
    fired, ins, outs = set(), 0, 0
    a, b = geometry.to_pixels(LINE, W, H)
    for dets in frames:
        tracks = tr.update([(d[0], d[1]) for d in dets if d[2] >= CONF])
        for t in tracks:
            if len(t.points) < 2:
                continue
            d = geometry.crossing(t.points[-2], t.points[-1], a, b)
            if not d:
                continue
            direction = "Entrada" if d == "A→B" else "Saída"
            if (t.id, direction) in fired:
                continue
            fired.add((t.id, direction))
            ins += direction == "Entrada"
            outs += direction == "Saída"
        ended = {t.id for t in tr.ended}
        fired = {k for k in fired if k[0] not in ended}
    return ins, outs


def run_new(frames, tracker="byte") -> tuple[int, int]:
    """Motor novo (faixa morta na linha) com o rastreador escolhido."""
    if tracker == "byte":
        tr = ByteTracker(min_iou=0.2, max_missed=6)
        prep = lambda dets: [d for d in dets if d[2] >= 0.15]  # noqa: E731
    else:
        tr = IoUTracker(min_iou=0.2, max_missed=6)
        prep = lambda dets: [(d[0], d[1]) for d in dets if d[2] >= CONF]  # noqa: E731
    eng = counting.CounterEngine({"id": 1, "points": LINE, "entry_direction": "A→B",
                                  "mode": "Entradas e saídas", "exclude_uniform": False})
    frame = np.zeros((H, W, 3), np.uint8)
    now = datetime(2026, 11, 12, 10, 0)
    ins = outs = 0
    for i, dets in enumerate(frames):
        now += timedelta(seconds=1 / 6)
        tracks = tr.update(prep(dets))
        for t in tracks:
            t.data.setdefault("first_seen", now)
        results = eng.update(frame, tracks, now, i, [])
        results += eng.finish(tr.ended, now, (W, H))
        for r in results:
            if r["counted"]:
                ins += r["direction"] == "Entrada"
                outs += r["direction"] == "Saída"
    return ins, outs


def table(seed: int = 3) -> list[tuple]:
    rows = []
    for name, (frames, gin, gout) in scenes(seed).items():
        rows.append((name, (gin, gout), run_old(frames), run_new(frames, "iou"),
                     run_new(frames, "byte")))
    return rows


if __name__ == "__main__":
    for name, gt, old, iou_new, byte in table():
        print(f"{name:22s} esperado={gt} antigo={old} novo+IoU={iou_new} novo+Byte={byte}")
