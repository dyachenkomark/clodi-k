"""Рисует динозавра — круглого зелёного тираннозавра, похожего на эмодзи — и пишет его пакет.

    uv run python tools/dino_art.py src/clodick/assets/characters/dino

В отличие от енота это не пиксель-арт, а гладкая картинка: кадры рисуются QPainter со
сглаживанием и сохраняются PNG-листами. В character.toml стоит detail: кадр вдвое подробнее
экранного размера, чтобы на экранах с масштабом 200% он оставался чётким.

Динозавр нарисован мордой влево, как на эмодзи. Кадры walk зеркалятся: движок ждёт, что
на них персонаж идёт вправо.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QTransform

# Холст в условных единицах и размер кадра в пикселях. На экране кадр — FRAME / DETAIL
# клеток обычного пиксель-арта, при масштабе 3 это 84 пикселя.
UNITS = 96
FRAME = 168
DETAIL = 6
GROUND = 90.0

GREEN = "#7ac74f"
GREEN_DARK = "#56a83a"  # дальняя лапа, пятна, гребень
OUTLINE = "#2f6b2b"
BELLY = "#f6ecb0"
MOUTH = "#a8323a"
TONGUE = "#f08a94"
BLUSH = "#f4a38c"
WHITE = "#ffffff"
INK = "#1f2a1c"
SLEEP = "#7fb3ff"
COOKIE = "#d9a066"
CRUMB = "#6b4226"
LINE = 2.2


@dataclass(frozen=True)
class Pose:
    bob: float = 0.0  # всё тело выше на столько единиц
    tilt: float = 0.0  # наклон вокруг ног, градусы
    squash: float = 1.0  # сжатие по вертикали от земли
    head: float = 0.0  # голова опущена на столько единиц
    eye: str = "open"  # open, closed, happy
    mouth: str = "smile"  # smile, open, wide
    arm: float = 0.0  # лапка поднята на столько градусов
    tail: float = 0.0  # хвост поднят на столько градусов
    near: tuple[float, float] = (0.0, 0.0)  # ближняя нога: сдвиг вперёд и подъём
    far: tuple[float, float] = (0.0, 0.0)
    extra: str = ""  # z1, z2, note1, note2, cookie, crumbs


def ellipse(cx: float, cy: float, rx: float, ry: float) -> QPainterPath:
    path = QPainterPath()
    path.addEllipse(QPointF(cx, cy), rx, ry)
    return path


def pen(color: str = OUTLINE, width: float = LINE) -> QPen:
    line = QPen(QColor(color), width)
    line.setCapStyle(Qt.PenCapStyle.RoundCap)
    line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return line


def fill(painter: QPainter, path: QPainterPath, color: str, outline: bool = True) -> None:
    painter.setPen(pen() if outline else Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawPath(path)


def leg(painter: QPainter, x: float, shift: tuple[float, float], color: str) -> None:
    """Короткая нога со ступнёй, носок влево. shift — шаг вперёд (влево) и подъём."""
    dx, lift = -shift[0], -shift[1]
    thigh = ellipse(x + dx, 80 + lift, 8.5, 9.5)
    foot = ellipse(x - 5 + dx, 86.6 + lift, 10, 3.6)
    fill(painter, thigh.united(foot).simplified(), color)


def tail_path(raise_deg: float) -> QPainterPath:
    path = QPainterPath()
    path.moveTo(62, 50)
    path.cubicTo(78, 52, 88, 58, 94, 66)
    path.cubicTo(86, 74, 76, 80, 60, 82)
    path.closeSubpath()
    turn = QTransform()
    turn.translate(66, 68)
    turn.rotate(-raise_deg)
    turn.translate(-66, -68)
    return turn.map(path)


def draw(painter: QPainter, pose: Pose) -> None:
    painter.save()
    # Наклон и сжатие считаются от земли: ступни остаются на месте.
    painter.translate(50, GROUND)
    painter.rotate(pose.tilt)
    painter.scale(1.0, pose.squash)
    painter.translate(-50, -GROUND - pose.bob)

    drop = pose.head
    head = ellipse(36, 27 + drop, 21, 17).united(ellipse(22, 31.5 + drop, 17, 12.5))
    body = ellipse(52, 60, 21, 25)
    silhouette = tail_path(pose.tail).united(body).united(head).simplified()

    leg(painter, 61, pose.far, GREEN_DARK)
    # Гребень: тёмные бугорки вдоль спины, из-под тела торчат только макушки.
    for cx, cy, r in (
        (51, 13 + drop, 4),
        (57.5, 21 + drop, 4),
        (63, 40, 3.6),
        (70, 47, 4),
        (74, 57, 3.6),
    ):
        fill(painter, ellipse(cx, cy, r, r), GREEN_DARK)
    fill(painter, silhouette, GREEN)

    painter.save()
    painter.setClipPath(silhouette)
    fill(painter, ellipse(39, 66, 13.5, 20), BELLY, outline=False)
    fill(painter, ellipse(20, 41.5 + drop, 16, 6.5), BELLY, outline=False)
    for cx, cy, r in ((63, 50, 3.0), (67, 61, 2.4), (79, 64, 2.2), (47, 14 + drop, 2.2)):
        fill(painter, ellipse(cx, cy, r, r), GREEN_DARK, outline=False)
    painter.restore()
    painter.setPen(pen())
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(silhouette)

    leg(painter, 45, pose.near, GREEN)
    arm(painter, pose.arm)
    face(painter, pose, drop)
    extras(painter, pose.extra)
    painter.restore()


def arm(painter: QPainter, raise_deg: float) -> None:
    """Маленькая лапка у груди. Плечо на месте, лапка поворачивается вверх."""
    painter.save()
    painter.translate(38, 55)
    painter.rotate(25 + raise_deg)
    path = QPainterPath()
    path.addRoundedRect(QRectF(-12, -3.2, 13, 6.4), 3.2, 3.2)
    fill(painter, path, GREEN)
    painter.restore()


def face(painter: QPainter, pose: Pose, drop: float) -> None:
    painter.save()
    painter.translate(0, drop)
    fill(painter, ellipse(28.5, 33, 3.6, 2.2), BLUSH, outline=False)
    fill(painter, ellipse(9.5, 26.5, 1.2, 1.5), OUTLINE, outline=False)

    if pose.eye == "open":
        painter.setPen(pen(width=1.4))
        painter.setBrush(QColor(WHITE))
        painter.drawEllipse(QPointF(35, 22), 6.6, 6.9)
        fill(painter, ellipse(33.4, 22.6, 3.7, 4.0), INK, outline=False)
        fill(painter, ellipse(32.2, 20.8, 1.4, 1.4), WHITE, outline=False)
    else:
        curve = QPainterPath()
        if pose.eye == "happy":  # дуга вверх: улыбается глазами
            curve.moveTo(29.5, 24)
            curve.quadTo(35, 17, 40.5, 24)
        else:  # закрыт: дуга вниз
            curve.moveTo(29.5, 21.5)
            curve.quadTo(35, 27, 40.5, 21.5)
        painter.setPen(pen(INK, 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(curve)

    if pose.mouth == "smile":
        smile = QPainterPath()
        smile.moveTo(7, 35)
        smile.quadTo(20, 39.5, 30.5, 36.5)
        smile.quadTo(32.5, 35.6, 33, 33.4)
        painter.setPen(pen(width=1.8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(smile)
        teeth(painter, ((12, 36.4), (17.5, 37.6), (23, 37.8)), 2.6)
    else:
        deep = 15.0 if pose.mouth == "wide" else 9.0
        inside = QPainterPath()
        inside.moveTo(6.5, 34.5)
        inside.quadTo(19, 37.5, 31.5, 35)
        inside.quadTo(24, 35 + deep, 10, 36 + deep * 0.62)
        inside.quadTo(5.5, 36 + deep * 0.3, 6.5, 34.5)
        fill(painter, inside, MOUTH)
        painter.save()
        painter.setClipPath(inside)
        fill(painter, ellipse(19, 36 + deep * 0.72, 7, 3.4), TONGUE, outline=False)
        painter.restore()
        teeth(painter, ((11.5, 35.8), (17, 36.8), (22.5, 36.9), (27.5, 36.2)), 3.0)
    painter.restore()


def teeth(painter: QPainter, tops: tuple[tuple[float, float], ...], size: float) -> None:
    painter.setPen(pen(width=0.9))
    painter.setBrush(QColor(WHITE))
    for x, y in tops:
        tooth = QPainterPath()
        tooth.moveTo(x - size * 0.62, y - 0.4)
        tooth.lineTo(x + size * 0.62, y)
        tooth.lineTo(x, y + size)
        tooth.closeSubpath()
        painter.drawPath(tooth)


def letter_z(painter: QPainter, x: float, y: float, size: float) -> None:
    path = QPainterPath()
    path.moveTo(x, y)
    path.lineTo(x + size, y)
    path.lineTo(x, y + size)
    path.lineTo(x + size, y + size)
    painter.setPen(pen(SLEEP, max(1.4, size * 0.24)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)


def note(painter: QPainter, x: float, y: float) -> None:
    fill(painter, ellipse(x, y, 2.6, 2.0), SLEEP, outline=False)
    painter.setPen(pen(SLEEP, 1.5))
    painter.drawLine(QPointF(x + 2.2, y), QPointF(x + 2.2, y - 9))
    painter.drawLine(QPointF(x + 2.2, y - 9), QPointF(x + 6.2, y - 7.4))


def extras(painter: QPainter, kind: str) -> None:
    if kind == "z1":
        letter_z(painter, 64, 10, 7)
    elif kind == "z2":
        letter_z(painter, 62, 14, 6)
        letter_z(painter, 73, 3, 8.5)
    elif kind == "note1":
        note(painter, 4, 16)
    elif kind == "note2":
        note(painter, 2, 9)
        note(painter, 11, 19)
    elif kind == "cookie":
        cookie = ellipse(5.5, 45, 5.2, 5.2)
        painter.setPen(pen(CRUMB, 1.2))
        painter.setBrush(QColor(COOKIE))
        painter.drawPath(cookie)
        for cx, cy in ((4, 43.5), (7, 46.5), (6.5, 43)):
            fill(painter, ellipse(cx, cy, 0.9, 0.9), CRUMB, outline=False)
    elif kind == "crumbs":
        for cx, cy in ((5, 46), (9, 49.5), (3.5, 51)):
            fill(painter, ellipse(cx, cy, 1.0, 1.0), COOKIE, outline=False)


def render(pose: Pose, *, mirror: bool = False) -> QImage:
    image = QImage(FRAME, FRAME, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(FRAME / UNITS, FRAME / UNITS)
    draw(painter, pose)
    painter.end()
    return image.transformed(QTransform().scale(-1, 1)) if mirror else image


SIT = Pose()
HAPPY = Pose(eye="happy", mouth="open")

# Имя анимации → кадры. Кадр — поза или (поза, зеркально).
ANIMATIONS: dict[str, list] = {
    # Сидит и изредка моргает.
    "sit": [SIT, replace(SIT, eye="closed")],
    # Смотрит на курсор: кадр 0 — влево, кадр 1 — вправо.
    "look": [SIT, (SIT, True)],
    # Спит стоя: осел, голова опущена, над ним буквы z.
    "sleep": [
        Pose(squash=0.93, head=6, eye="closed", tail=-6, extra="z1"),
        Pose(squash=0.90, head=7, eye="closed", tail=-8, extra="z2"),
    ],
    "wave": [replace(HAPPY, arm=95), replace(HAPPY, arm=60, bob=1.5)],
    # Шаг вправо: кадры зеркалятся.
    "walk": [
        (Pose(near=(5, 0), far=(-5, 0), tail=4), True),
        (Pose(near=(0, 3), far=(0, 0), bob=1.5, tail=-2), True),
        (Pose(near=(-5, 0), far=(5, 0), tail=4), True),
        (Pose(near=(0, 0), far=(0, 3), bob=1.5, tail=-2), True),
    ],
    # Награда за сделанное дело: печенька.
    "eat": [
        Pose(mouth="open", extra="cookie", arm=20),
        Pose(eye="happy", extra="crumbs", bob=1),
        Pose(mouth="open", extra="crumbs"),
        Pose(eye="happy", bob=1),
    ],
    "clap": [replace(HAPPY, arm=70, bob=2), replace(HAPPY, arm=35)],
    "dance": [
        replace(HAPPY, tilt=-7, arm=70, tail=10),
        replace(HAPPY, bob=3, arm=40),
        replace(HAPPY, tilt=7, arm=70, tail=-8),
        replace(HAPPY, bob=3, arm=40),
    ],
    "tailwag": [Pose(tail=14), Pose(tail=-10)],
    "doze": [
        Pose(head=2, eye="closed", extra="z1"),
        Pose(head=5, eye="closed", squash=0.97, extra="z2"),
    ],
    # Зевает и тянется.
    "stretch": [Pose(eye="closed", arm=30), Pose(eye="closed", mouth="wide", arm=110, squash=1.03)],
    # Поёт: то есть негромко рычит под нос.
    "sing": [
        Pose(mouth="open", eye="happy", extra="note1", bob=1),
        Pose(mouth="wide", eye="happy", extra="note2"),
    ],
    "hiccup": [SIT, Pose(bob=4, eye="closed", mouth="open")],
}

HEADER = f"""# Персонаж cloDICK. Сгенерирован tools/dino_art.py — правьте генератор, не этот файл.
id = "dino"
name = "Dino"
author = "cloDICK"
description = "A round green T-rex, friendly like the emoji."
size = [{FRAME}, {FRAME}]
# Гладкая картинка, не пиксель-арт: кадр подробнее экранного размера.
detail = {DETAIL}
"""


def write_package(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    lines = [HEADER]
    for name, frames in ANIMATIONS.items():
        sheet = QImage(FRAME * len(frames), FRAME, QImage.Format.Format_ARGB32_Premultiplied)
        sheet.fill(0)
        painter = QPainter(sheet)
        for index, frame in enumerate(frames):
            pose, mirror = frame if isinstance(frame, tuple) else (frame, False)
            painter.drawImage(index * FRAME, 0, render(pose, mirror=mirror))
        painter.end()
        sheet.save(str(folder / f"{name}.png"))
        lines.append(f'[animations.{name}]\nsheet = "{name}.png"\ncount = {len(frames)}\n')
    (folder / "character.toml").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dino")
    write_package(folder)
    print(f"{folder}: {len(ANIMATIONS)} animations")
    del app


if __name__ == "__main__":
    main()
