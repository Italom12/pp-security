"""Linhas e áreas desenhadas pelo usuário: travessia com sentido e presença dentro de área.

Sentido: olhando do ponto A para o ponto B da linha, "A→B" é atravessar da esquerda para a
direita. A tela de desenho mostra uma seta indicando esse sentido.
"""


def side(a, b, p) -> float:
    """> 0: p à esquerda de A→B; < 0: à direita (em coordenadas de imagem, y para baixo)."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _segments_intersect(p1, p2, q1, q2) -> bool:
    d1, d2 = side(q1, q2, p1), side(q1, q2, p2)
    d3, d4 = side(p1, p2, q1), side(p1, p2, q2)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


def crossing(prev, cur, a, b) -> str | None:
    """Se o movimento prev→cur atravessou o segmento AB, devolve 'A→B' ou 'B→A'."""
    if not _segments_intersect(prev, cur, a, b):
        return None
    # y cresce para baixo: "esquerda" matemática vira direita na tela; normalizamos aqui.
    return "A→B" if side(a, b, prev) < 0 else "B→A"


def direction_matches(wanted: str, actual: str) -> bool:
    return wanted == "Ambos" or wanted == actual


def point_in_polygon(p, poly) -> bool:
    x, y = p
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            x_cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_cross:
                inside = not inside
    return inside


def to_pixels(points, width: int, height: int) -> list[tuple[float, float]]:
    return [(float(x) * width, float(y) * height) for x, y in points]
