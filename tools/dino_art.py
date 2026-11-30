"""Рисует динозавра — пиксельного зелёного тираннозавра — и пишет его пакет.

    uv run python tools/dino_art.py src/clodick/assets/characters/dino/character.toml

Динозавр стоит мордой влево, наклонившись вперёд: толстый хвост с загибом вверх, тёмные
полосы на спине, светлый живот, белые зубы и когти. Фигура не набрана по клеткам руками:
тело собирается из кругов и овалов на сетке 32×28, потом вокруг добавляется контур.
Так позу легко менять: поднять хвост, опустить голову, переставить ноги.

Кадры walk отражены: движок ждёт, что на них персонаж идёт вправо.
"""

from __future__ import annotations

import itertools
import math
import sys
from dataclasses import dataclass, replace
from pathlib import Path

# Сетка тела и запас сверху под подпрыгивание и буквы сна.
W, BODY_H, PAD = 32, 28, 2
H = BODY_H + PAD

PALETTE = {
    "K": "#173d12",  # контур
    "G": "#4cbb27",  # тело
    "L": "#a9e03a",  # светлый живот и блики
    "g": "#2c8a20",  # полосы, тень, дальняя нога
    "E": "#ffffff",  # зубы, когти, блик в глазу
    "I": "#10160e",  # глаз
    "M": "#9c2f35",  # пасть
    "Z": "#7fb3ff",  # буквы сна, ноты
    "C": "#d9a066",  # печенька
    "c": "#6b4226",  # крошки, шоколад
}


@dataclass(frozen=True)
class Pose:
    eye: str = "open"  # open, closed, happy
    mouth: str = "shut"  # shut, open
    head: int = 0  # голова опущена на столько пикселей
    arm: float = 0.0  # лапка поднята на столько пикселей
    tail: float = 0.0  # кончик хвоста выше на столько пикселей
    near: tuple[float, float] = (0.0, 0.0)  # ближняя нога: шаг вперёд и подъём ступни
    far: tuple[float, float] = (0.0, 0.0)
    hop: int = 0  # подпрыгнул на столько пикселей
    extra: str = ""  # z1, z2, note1, note2, cookie, crumbs


class Grid:
    """Пиксели одного слоя: клетка → символ палитры."""

    def __init__(self) -> None:
        self.px: dict[tuple[int, int], str] = {}

    def set(self, x: int, y: int, char: str) -> None:
        if 0 <= x < W and 0 <= y < BODY_H:
            self.px[(x, y)] = char

    def ellipse(self, cx, cy, rx, ry, char: str, only: set | None = None) -> None:
        for y in range(BODY_H):
            for x in range(W):
                dx, dy = (x + 0.5 - cx) / rx, (y + 0.5 - cy) / ry
                if dx * dx + dy * dy <= 1.0 and (only is None or (x, y) in only):
                    self.px[(x, y)] = char

    def stamps(self, points, char: str, only: set | None = None) -> None:
        """Круги вдоль ломаной: points — (x, y, радиус), между точками плавный переход."""
        for (x0, y0, r0), (x1, y1, r1) in itertools.pairwise(points):
            steps = max(2, int(math.dist((x0, y0), (x1, y1)) * 3))
            for i in range(steps + 1):
                t = i / steps
                r = r0 + (r1 - r0) * t
                self.ellipse(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, r, r, char, only)

    def cells(self) -> set[tuple[int, int]]:
        return set(self.px)


def bezier(p0, p1, p2, r0: float, r2: float, n: int = 14) -> list[tuple[float, float, float]]:
    points = []
    for i in range(n + 1):
        t = i / n
        x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0]
        y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]
        points.append((x, y, r0 + (r2 - r0) * t))
    return points


def inner_edge(layer: set, inside: set) -> set:
    """Пиксели слоя на границе с остальным телом: по ним идёт внутренняя линия."""
    return {
        (x, y)
        for x, y in layer
        for a, b in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))
        if (a, b) not in layer and (a, b) in inside
    }


def leg_layer(thigh, shin_end, foot, shift: tuple[float, float]) -> Grid:
    """Нога: бедро на месте, голень и ступня сдвигаются на шаг и поднимаются."""
    dx, lift = -shift[0], -shift[1]
    leg = Grid()
    leg.ellipse(*thigh, "G")
    leg.stamps(
        [
            (thigh[0] - 1.0, thigh[1] + thigh[3] * 0.7, 1.7),
            (shin_end[0] + dx, shin_end[1] + lift, 1.4),
        ],
        "G",
    )
    leg.ellipse(foot[0] + dx, foot[1] + lift, foot[2], 1.1, "G")
    return leg


def claws(grid: Grid, leg: Grid, count: int) -> None:
    """Белые когти под носком ступни: ступня — нижние пиксели ноги, носок слева."""
    bottom = max(y for _, y in leg.cells())
    toe = min(x for x, y in leg.cells() if y == bottom)
    for i in range(count):
        grid.set(toe + 2 * i, bottom + 1, "E")


def body_rows(pose: Pose) -> list[str]:
    g = Grid()
    drop = pose.head

    # Дальняя нога: темнее, за телом.
    far_leg = leg_layer((19.5, 20.5, 2.8, 3.6), (18.8, 24.6), (17.6, 25.6, 3.0), pose.far)
    for cell in far_leg.cells():
        g.px[cell] = "g"
    far = g.cells()

    # Хвост: толстый у тела, уходит вправо и загибается вверх.
    t = pose.tail
    tail = [
        *bezier((19, 18.5), (24.6, 24.2), (27.8, 22.0), 4.0, 1.7),
        (29.3, 20.9 - t * 0.3, 1.35),
        (30.1, 19.3 - t * 0.6, 1.0),
        (29.9, 17.7 - t * 0.9, 0.8),
        (29.0, 16.6 - t, 0.62),
    ]
    g.stamps(tail, "G")
    # Тело: шея, грудь, бёдра.
    g.stamps(
        [(11.5, 9.5 + drop * 0.5, 3.2), (13.0, 12.5, 4.6), (15.2, 15.5, 5.6), (17.2, 17.6, 5.2)],
        "G",
    )
    # Голова и морда.
    g.ellipse(9.2, 5.0 + drop, 5.0, 3.7, "G")
    g.ellipse(6.4, 6.4 + drop, 5.0, 2.9, "G")
    body = g.cells() - far

    # Светлый живот, низ хвоста и нижняя челюсть.
    belly = [(9.6, 10.2 + drop * 0.5, 1.5), (10.4, 13.0, 2.3), (11.8, 16.2, 2.8), (13.5, 19.5, 2.6)]
    g.stamps(belly, "L", only=body)
    under = [(p[0] - 0.6, p[1] + p[2] * 0.75, max(0.8, p[2] * 0.42)) for p in tail[3:15]]
    g.stamps(under, "L", only=body)
    g.ellipse(5.8, 8.2 + drop, 4.2, 1.2, "L", only=body)

    # Тёмные полосы на спине: от края внутрь, наискось вниз и влево.
    for ex, ey in ((16, 9), (19, 12), (21, 15), (23, 19), (26, 22)):
        for dx, dy in ((0, 0), (-1, 0), (-1, 1), (-2, 1), (-2, 2)):
            if (ex + dx, ey + dy) in body:
                g.px[(ex + dx, ey + dy)] = "g"
    for cell in ((12, 2 + drop), (13, 2 + drop), (13, 3 + drop)):
        if cell in body:
            g.px[cell] = "g"

    # Ближняя нога поверх тела: внутренняя линия по границе, блик на бедре.
    near_leg = leg_layer((14.6, 19.4, 3.7, 4.5), (12.6, 24.5), (10.6, 25.6, 3.4), pose.near)
    cells = near_leg.cells()
    edge = inner_edge(cells, body | far)
    for cell in cells:
        g.px[cell] = "g" if cell in edge else "G"
    g.ellipse(14.2, 18.6, 1.7, 2.3, "L", only=cells - edge)
    claws(g, near_leg, 2)
    claws(g, far_leg, 1)

    # Лапка у груди: торчит вперёд, на конце коготь, под ней тень.
    arm = Grid()
    arm.stamps([(11.2, 12.3, 1.0), (8.0, 14.0 - pose.arm, 0.75)], "G")
    for cell in arm.cells():
        g.px[cell] = "G"
    for x, y in arm.cells():
        if (x, y + 1) not in arm.cells() and (x, y + 1) in body:
            g.px[(x, y + 1)] = "g"
    tip = min(arm.cells())
    g.set(tip[0] - 1, tip[1], "E")

    face(g, pose, drop)

    # Контур вокруг всей фигуры.
    filled = g.cells()
    for x, y in filled:
        for a, b in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if (a, b) not in filled:
                g.set(a, b, "K")
    return ["".join(g.px.get((x, y), ".") for x in range(W)) for y in range(BODY_H)]


def face(g: Grid, pose: Pose, drop: int) -> None:
    if pose.eye == "open":
        for cell in ((10, 3), (11, 3), (10, 4), (11, 4)):
            g.px[(cell[0], cell[1] + drop)] = "I"
        g.px[(10, 3 + drop)] = "E"
    elif pose.eye == "happy":  # дуга вверх
        for cell in ((9, 4), (10, 3), (11, 3), (12, 4)):
            g.px[(cell[0], cell[1] + drop)] = "I"
    else:  # закрыт: черта
        for x in (9, 10, 11):
            g.px[(x, 4 + drop)] = "I"
    g.px[(3, 5 + drop)] = "g"  # ноздря
    if pose.mouth == "shut":
        for x in range(2, 11):
            g.px[(x, 7 + drop)] = "g"
        g.px[(11, 6 + drop)] = "g"
        for x in (3, 5, 7):
            g.px[(x, 8 + drop)] = "E"
        return
    for x in range(2, 11):
        for y in (7, 8, 9):
            if (x, y + drop) in g.px:
                g.px[(x, y + drop)] = "M"
    for x in (3, 5, 7):
        g.px[(x, 7 + drop)] = "E"
    g.ellipse(5.8, 10.3 + drop, 4.2, 1.1, "L")


# Мелочи вокруг: буквы сна и ноты справа над спиной, печенька под мордой.
STAMPS = {
    "z": ("ZZZ", ".Z.", "ZZZ"),
    "Z": ("ZZZZ", "..Z.", ".Z..", "ZZZZ"),
    "note": (".ZZ", ".Z.", ".Z.", "ZZ.", "ZZ."),
    "cookie": (".CC.", "CcCC", "CCcC", ".CC."),
}
EXTRAS = {
    "z1": (("z", 20, 5),),
    "z2": (("z", 19, 7), ("Z", 24, 1)),
    "note1": (("note", 19, 3),),
    "note2": (("note", 18, 6), ("note", 24, 2)),
    "cookie": (("cookie", 1, 13),),
    "crumbs": (),
}
CRUMBS = ((2, 14, "C"), (4, 16, "c"), (1, 17, "C"))


def frame(pose: Pose | None = None, *, mirror: bool = False) -> list[str]:
    pose = pose or Pose()
    rows = ["." * W] * (PAD - pose.hop) + body_rows(pose) + ["." * W] * pose.hop
    cells = [list(row) for row in rows]
    for name, left, top in EXTRAS.get(pose.extra, ()):
        for dy, line in enumerate(STAMPS[name]):
            for dx, char in enumerate(line):
                if char != "." and cells[top + dy][left + dx] == ".":
                    cells[top + dy][left + dx] = char
    if pose.extra == "crumbs":
        for x, y, char in CRUMBS:
            if cells[y][x] == ".":
                cells[y][x] = char
    rows = ["".join(row) for row in cells]
    return [row[::-1] for row in rows] if mirror else rows


SIT = Pose()
GLAD = Pose(eye="happy", mouth="open")


def animations() -> dict[str, tuple[str, list[list[str]]]]:
    def step(near, far, hop=0, tail=0.0):
        return frame(Pose(near=near, far=far, hop=hop, tail=tail), mirror=True)

    return {
        "sit": ("Стоит и изредка моргает.", [frame(SIT), frame(replace(SIT, eye="closed"))]),
        "look": (
            "Смотрит на курсор: кадр 0 — влево, кадр 1 — вправо.",
            [frame(SIT), frame(SIT, mirror=True)],
        ),
        "sleep": (
            "Спит стоя: голова опущена, над спиной буквы z.",
            [
                frame(Pose(eye="closed", head=2, tail=-1.5, extra="z1")),
                frame(Pose(eye="closed", head=3, tail=-2.0, extra="z2")),
            ],
        ),
        "wave": (
            "Машет лапкой.",
            [frame(replace(GLAD, arm=3.5)), frame(replace(GLAD, arm=1.5, tail=1.5))],
        ),
        "walk": (
            "Шагает вправо: ноги по очереди, хвост покачивается.",
            [
                step((2.5, 0), (-2.0, 0), tail=1.0),
                step((0.5, 1.5), (0, 0), hop=1),
                step((-2.0, 0), (2.5, 0), tail=1.0),
                step((0, 0), (0.5, 1.5), hop=1),
            ],
        ),
        "eat": (
            "Награда за сделанное дело: печенька.",
            [
                frame(Pose(mouth="open", extra="cookie")),
                frame(Pose(eye="happy", extra="crumbs")),
                frame(Pose(mouth="open", extra="crumbs")),
                frame(Pose(eye="happy")),
            ],
        ),
        "clap": (
            "Радуется.",
            [frame(replace(GLAD, arm=3.0, hop=1)), frame(replace(GLAD, arm=0.5))],
        ),
        "dance": (
            "Танцует: подпрыгивает и машет хвостом.",
            [
                frame(replace(GLAD, hop=2, arm=3.0, tail=2.5)),
                frame(replace(GLAD, arm=1.0, tail=-1.0)),
                frame(replace(GLAD, hop=2, arm=3.0, tail=-1.0, near=(1.5, 1.0))),
                frame(replace(GLAD, arm=1.0, tail=2.5)),
            ],
        ),
        "tailwag": ("Виляет хвостом.", [frame(Pose(tail=3.0)), frame(Pose(tail=-2.0))]),
        "doze": (
            "Дремлет: клюёт носом.",
            [
                frame(Pose(eye="closed", head=1, extra="z1")),
                frame(Pose(eye="closed", head=2, extra="z2")),
            ],
        ),
        "stretch": (
            "Зевает и тянется.",
            [
                frame(Pose(eye="closed", arm=1.0)),
                frame(Pose(eye="closed", mouth="open", arm=4.0, tail=3.0)),
            ],
        ),
        "sing": (
            "Поёт: негромко рычит под нос.",
            [
                frame(Pose(eye="happy", mouth="open", extra="note1")),
                frame(Pose(eye="happy", mouth="open", extra="note2", tail=1.5)),
            ],
        ),
        "hiccup": ("Икает.", [frame(SIT), frame(Pose(eye="closed", mouth="open", hop=2))]),
    }


def character_toml() -> str:
    lines = [
        "# Персонаж cloDICK. Сгенерирован tools/dino_art.py — правьте генератор, не этот файл.",
        'id = "dino"',
        'name = "Dino"',
        'author = "cloDICK"',
        'description = "A pixel T-rex: leaning forward, curled tail, white teeth and claws."',
        f"size = [{W}, {H}]",
        "",
        "[palette]",
        *(f'{k} = "{v}"' for k, v in PALETTE.items()),
    ]
    for name, (comment, frames) in animations().items():
        for rows in frames:
            assert len(rows) == H and all(len(r) == W for r in rows), name
        body = ",\n".join("'''\n" + "\n".join(f) + "\n'''" for f in frames)
        lines += ["", f"# {comment}", f"[animations.{name}]", f"frames = [\n{body},\n]"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("character.toml")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(character_toml(), encoding="utf-8", newline="\n")
    print(out)
