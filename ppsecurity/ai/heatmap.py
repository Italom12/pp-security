"""Mapa de calor: onde as pessoas pisam, somado numa grade de 27 x 48 por câmera e por dia.

A grade fica num arquivo .npy por dia (não no banco), então a thread da câmera pode gravá-lo.
"""
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from .. import config

ROWS, COLS = 27, 48


def folder() -> Path:
    return config.DATA_DIR / "heatmap"


def path_for(channel_id: int, day: date) -> Path:
    return folder() / f"c{channel_id}_{day:%Y%m%d}.npy"


def load(channel_id: int, start: date, end: date) -> tuple[np.ndarray, int]:
    """Soma das grades de start até end (inclusive). Devolve (grade, dias com dados)."""
    total = np.zeros((ROWS, COLS), np.float32)
    days = 0
    day = start
    while day <= end:
        p = path_for(channel_id, day)
        if p.is_file():
            try:
                grid = np.load(p)
            except (OSError, ValueError):
                grid = None
            if grid is not None and grid.shape == (ROWS, COLS):
                total += grid
                days += 1
        day += timedelta(days=1)
    return total, days


class HeatmapAccumulator:
    """Acumula na memória e soma ao arquivo do dia em flush() (troca atômica do arquivo)."""

    def __init__(self, channel_id: int):
        self.channel_id = channel_id
        self.grid = np.zeros((ROWS, COLS), np.float32)
        self.day = date.today()
        self.dirty = False

    def add(self, x: float, y: float, when: datetime | None = None) -> None:
        """x, y de 0 a 1 (posição relativa na imagem)."""
        day = (when or datetime.now()).date()
        if day != self.day:  # virou o dia: o que juntou até agora vai para o arquivo de ontem
            self.flush()
            self.day = day
        r = min(ROWS - 1, max(0, int(y * ROWS)))
        c = min(COLS - 1, max(0, int(x * COLS)))
        self.grid[r, c] += 1.0
        self.dirty = True

    def flush(self) -> None:
        if not self.dirty:
            return
        path = path_for(self.channel_id, self.day)
        path.parent.mkdir(parents=True, exist_ok=True)
        total = self.grid
        if path.is_file():
            try:
                old = np.load(path)
                if old.shape == total.shape:
                    total = total + old
            except (OSError, ValueError):
                pass  # arquivo corrompido: recomeça com o que está na memória
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "wb") as f:
            np.save(f, total.astype(np.float32))
        os.replace(tmp, path)
        self.grid = np.zeros((ROWS, COLS), np.float32)
        self.dirty = False


def render(grid: np.ndarray, base: np.ndarray | None, size: tuple[int, int] = (960, 540),
           alpha: float = 0.65) -> np.ndarray:
    """Imagem BGR com o mapa de calor suave sobre a foto da câmera (ou sobre um fundo escuro)."""
    w, h = size
    if base is None:
        canvas = np.full((h, w, 3), (26, 20, 14), np.uint8)
    else:
        h, w = base.shape[:2]
        canvas = (base.astype(np.float32) * 0.6).astype(np.uint8)  # escurece para o calor aparecer
    peak = float(np.percentile(grid[grid > 0], 98)) if (grid > 0).any() else 0.0
    if peak <= 0:
        return canvas
    norm = np.clip(grid / peak, 0, 1).astype(np.float32)
    big = cv2.resize(norm, (w, h), interpolation=cv2.INTER_CUBIC)
    k = max(3, (min(w, h) // 12) | 1)
    big = np.clip(cv2.GaussianBlur(big, (k, k), 0), 0, 1)
    if big.max() > 0:
        big = big / big.max()
    colored = cv2.applyColorMap((big * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
    a = (np.clip(big * 1.6, 0, 1) * alpha)[..., None]  # pouco movimento fica transparente
    return (canvas * (1 - a) + colored * a).astype(np.uint8)


def legend_colors(steps: int = 256) -> np.ndarray:
    """Faixa 1 x steps (BGR) com as cores do mapa, para a legenda."""
    ramp = np.linspace(0, 255, steps).astype(np.uint8)[None, :]
    return cv2.applyColorMap(ramp, cv2.COLORMAP_TURBO)
