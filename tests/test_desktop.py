import dataclasses
import random
import re
import sys
from datetime import datetime, timedelta

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPoint, QPointF, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from clodick.core.reminders import DONE_TEXT
from clodick.core.tracker import Tracker
from clodick.desktop import controller
from clodick.desktop.brain import Mode
from clodick.desktop.controller import DesktopApp
from clodick.desktop.themes import THEMES
from clodick.storage.state import StateStore


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def make_desktop(qapp, config, repo):
    created = []
    state = StateStore(repo.conn)
    state.set("onboarding_done", True)  # мастер первого запуска проверяется в test_onboarding
    state.set("move_breaks", False)  # разминка проверяется отдельно, своими часами
    idle = {"seconds": 0.0}

    def factory(clock=None, theme="classic"):
        clock = clock or Clock(datetime(2026, 9, 26, 9, 0))
        cfg = dataclasses.replace(config, desktop=dataclasses.replace(config.desktop, theme=theme))
        tracker = Tracker(cfg, repo, clock=clock)
        desktop = DesktopApp(
            qapp,
            cfg,
            tracker,
            state,
            ram_reader=lambda: 42,
            clock=clock,
            rng=random.Random(3),
            idle_reader=lambda: idle["seconds"],
        )
        desktop.idle = idle  # тесты разминки двигают «сколько не трогали мышь»
        desktop.start()
        created.append(desktop)
        return desktop, tracker, clock

    yield factory
    for desktop in created:
        for window in (desktop.pet, desktop.bubble, desktop.checklist, desktop.now_tag):
            window.close()
            window.deleteLater()
    qapp.processEvents()


def test_starts_with_raccoon_above_taskbar(make_desktop):
    desktop, _, _ = make_desktop()
    assert desktop.pet.isVisible()
    area = desktop._screen_rect()
    assert desktop.pet.geometry().bottom() == area.bottom()
    assert desktop.pet.geometry().right() < area.right()
    assert desktop._ram == 42
    if desktop.tray is not None:
        assert "RAM 42%" in desktop.tray.toolTip()


def test_checklist_marks_task(make_desktop):
    desktop, tracker, _ = make_desktop()
    desktop.open_checklist()
    assert desktop.checklist.isVisible()
    assert set(desktop.checklist.boxes) == {"sport", "study", "language"}

    desktop.checklist.boxes["sport"].setChecked(True)
    assert tracker.status().done_count == 1

    desktop.checklist.boxes["sport"].setChecked(False)
    assert tracker.status().done_count == 0


def test_all_done_celebrates(make_desktop):
    desktop, _, _ = make_desktop()
    desktop.open_checklist()
    for box in desktop.checklist.boxes.values():
        box.setChecked(True)
    assert desktop.bubble.isVisible()
    assert desktop.bubble.text == DONE_TEXT
    assert desktop.brain.mode is Mode.WAVE


def test_reminder_shows_pending(make_desktop):
    desktop, tracker, clock = make_desktop()
    tracker.mark_done("sport")
    clock.now = datetime(2026, 9, 26, 10, 0, 30)
    desktop.check_reminders_now()
    assert desktop.bubble.isVisible()
    assert desktop.bubble.text == "Hey! Still to do: Study, Language."


def test_reminders_can_be_turned_off(make_desktop):
    desktop, _, clock = make_desktop()
    desktop.set_reminders(False)
    clock.now = datetime(2026, 9, 26, 10, 0, 30)
    desktop.check_reminders_now()
    assert not desktop.bubble.isVisible()


def test_hide_and_show(make_desktop):
    desktop, _, _ = make_desktop()
    desktop.set_visible(False)
    assert not desktop.pet.isVisible()
    desktop.set_visible(True)
    assert desktop.pet.isVisible()


def test_dragged_raccoon_stays_and_is_remembered(make_desktop):
    first, _, _ = make_desktop()
    first.brain._walk_to(first.brain.x - 200, first.brain.y)
    first.brain._outside = True
    first.pet.move(100, 200)
    first.pet.drag_moved.emit()
    first.pet.drag_finished.emit()
    assert first.brain.at_home
    assert first.brain.mode is Mode.SIT
    assert (first.pet.x(), first.pet.y()) == (100, 200)

    second, _, _ = make_desktop()
    assert (second.pet.x(), second.pet.y()) == (100, 200)
    assert second.brain.home == (100, 200 + second.pet.sprite_offset)


def test_raccoon_moves_to_where_old_house_stood(make_desktop):
    first, _, _ = make_desktop()
    first._state.set("house_pos", [100, 200])
    second, _, _ = make_desktop()
    scale = second._scale
    sprite = second._sprite_pos()
    assert sprite.x() == 100 + 36 * scale
    assert sprite.y() + second.character.height * scale == 200 + 30 * scale


def test_walking_moves_window(make_desktop):
    desktop, _, _ = make_desktop()
    desktop.brain._walk_to(desktop.brain.x - 200, desktop.brain.y - 100)
    desktop.brain._outside = True
    start = desktop.pet.x()
    for _ in range(10):
        desktop.brain.tick(0.1)
        desktop._after_brain_change()
    assert desktop.pet.x() < start


@pytest.mark.parametrize("theme", list(THEMES))
def test_every_theme_starts(make_desktop, theme):
    desktop, _, _ = make_desktop(theme=theme)
    assert desktop.theme.key == theme
    desktop.open_checklist()
    desktop.say("проверка")
    assert not desktop.pet.grab().isNull()
    assert not desktop.checklist.grab().isNull()


def _write_blob(folder):
    folder.mkdir(parents=True)
    frame = "'''\n.KK.\nKKKK\nKKKK\n.KK.\n'''"
    animations = "\n".join(
        f"[animations.{name}]\nframes = [{frame}]" for name in ("sit", "sleep", "wave", "walk")
    )
    (folder / "character.toml").write_text(
        f'id = "blob"\nname = "Капля"\nsize = [4, 4]\n[palette]\nK = "#d97757"\n{animations}',
        encoding="utf-8",
    )


def test_switch_character_at_runtime(make_desktop):
    from clodick import paths

    _write_blob(paths.data_dir() / "characters" / "blob")
    desktop, _, _ = make_desktop()
    assert "blob" in desktop.characters
    feet = desktop.pet.y() + desktop.pet.height()
    desktop.set_character("blob")
    assert desktop.character.id == "blob"
    assert desktop.pet.size().width() == 4 * desktop._scale
    assert desktop.pet.y() + desktop.pet.height() == feet

    again, _, _ = make_desktop()
    assert again.character.id == "blob"


def test_unknown_character_falls_back_to_raccoon(make_desktop):
    desktop, _, _ = make_desktop()
    desktop._state.set("character", "nobody")
    again, _, _ = make_desktop()
    assert again.character.id == "raccoon"


def test_png_sheet_character(qapp, tmp_path):
    from PySide6.QtGui import QColor, QImage

    from clodick.characters import load_character
    from clodick.desktop.sprites import SpriteBook

    sheet = QImage(6, 3, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#d97757"))
    sheet.setPixelColor(3, 0, QColor("#141413"))
    sheet.save(str(tmp_path / "all.png"))
    blocks = "\n".join(
        f'[animations.{name}]\nsheet = "all.png"\ncount = 2'
        for name in ("sit", "sleep", "wave", "walk")
    )
    (tmp_path / "character.toml").write_text(f'id = "png"\nsize = [3, 3]\n{blocks}')

    book = SpriteBook(2, character=load_character(tmp_path))
    first = book.character_frame("walk", 0).toImage()
    second = book.character_frame("walk", 1).toImage()
    assert first.size().width() == 6
    assert first.pixelColor(0, 0) == QColor("#d97757")
    assert second.pixelColor(0, 0) == QColor("#141413")


def test_add_and_remove_task_from_checklist(make_desktop):
    desktop, tracker, _ = make_desktop()
    desktop.open_checklist()
    assert desktop.checklist._title.text() == "Today, Sep 26"
    desktop.checklist.new_task.setText("Buy milk")
    desktop.checklist.new_task.returnPressed.emit()
    assert desktop.checklist.new_task.text() == ""
    key = next(k for k in desktop.checklist.boxes if k.startswith("task:"))
    assert desktop.checklist.boxes[key].text() == "Buy milk"
    assert set(desktop.checklist.remove_buttons) == {key}

    desktop.checklist.boxes[key].setChecked(True)
    assert tracker.status().done_count == 1

    desktop.checklist.remove_buttons[key].click()
    assert key not in desktop.checklist.boxes
    assert tracker.status().total == 3


class FakeCursor:
    def __init__(self):
        self.pos = QPoint(0, 0)

    def __call__(self):
        return self.pos


@pytest.fixture
def playful_desktop(qapp, config, repo):
    state = StateStore(repo.conn)
    state.set("onboarding_done", True)
    cursor = FakeCursor()
    desktop = DesktopApp(
        qapp,
        config,
        Tracker(config, repo),
        state,
        ram_reader=lambda: 42,
        rng=random.Random(3),
        cursor=cursor,
    )
    desktop.start()
    desktop._cursor_timer.stop()
    yield desktop, cursor
    for window in (desktop.pet, desktop.bubble, desktop.checklist):
        window.close()
        window.deleteLater()
    qapp.processEvents()


def test_ram_is_written_on_belly(playful_desktop):
    desktop, _ = playful_desktop
    assert desktop.pet.belly_text == "42%"
    desktop.brain._walk_to(desktop.brain.x - 100, desktop.brain.y)
    desktop._apply_frame(restart=True)
    assert desktop.pet.belly_text is None
    desktop.brain._sit()
    desktop._apply_frame(restart=True)
    desktop.set_belly_ram(False)
    assert desktop.pet.belly_text is None


def test_slow_cursor_does_not_scare_and_pets(playful_desktop):
    desktop, cursor = playful_desktop
    center = desktop.pet.geometry().center()
    cursor.pos = center
    for step in range(20):
        desktop._watch_cursor(now=10.0 + step * 0.1)
    assert desktop.brain.at_home
    assert desktop.pet.heart_visible


def test_playful_off_stops_watching(playful_desktop):
    desktop, _ = playful_desktop
    desktop.set_playful(False)
    assert not desktop._cursor_timer.isActive()
    desktop.set_playful(True)
    assert desktop._cursor_timer.isActive()


def test_checking_a_task_makes_raccoon_hop(playful_desktop):
    desktop, _ = playful_desktop
    home_y = desktop.pet.y()
    assert desktop.pet._lift == 0
    desktop.open_checklist()
    desktop.checklist.boxes["sport"].setChecked(True)
    assert desktop.pet._lift > 0
    assert desktop.pet.y() == home_y  # окно на месте, отрывается только кадр от тени
    for _ in range(10):
        desktop._hop_step()
    assert desktop.pet._lift == 0


def test_raccoon_has_many_actions(playful_desktop):
    desktop, _ = playful_desktop
    actions = set(desktop.brain.actions)
    assert len(actions) >= 20
    assert {"wash", "dance", "trash", "read", "spin", "zoomies"} <= actions
    assert "eat" not in actions  # только в награду


@pytest.mark.parametrize(
    ("key", "action"), [("sport", "flex"), ("study", "read"), ("language", "sing")]
)
def test_checking_a_task_gets_its_own_reaction(playful_desktop, key, action):
    desktop, _ = playful_desktop
    desktop.open_checklist()
    desktop.checklist.boxes[key].setChecked(True)
    assert (desktop.brain.mode, desktop.brain.action) == (Mode.ACT, action)
    assert desktop._shown_anim == (action, 1)
    assert desktop.pet.belly_text is None


def test_own_task_gets_a_happy_reaction(playful_desktop):
    desktop, _ = playful_desktop
    desktop._tracker.add_task("Buy milk")
    desktop.open_checklist()
    key = next(k for k in desktop.checklist.boxes if k.startswith("task:"))
    desktop.checklist.boxes[key].setChecked(True)
    assert desktop.brain.action in ("clap", "dance", "eat")


def test_raccoon_chats_but_not_during_focus(playful_desktop):
    desktop, _ = playful_desktop
    desktop._next_chat = 0
    desktop._after_tick(1.0)
    assert desktop.bubble.isVisible()
    assert desktop.brain.mode is not Mode.WAVE  # болтовня не отвлекает от занятия
    desktop.bubble.hide()

    desktop.start_focus()
    desktop.bubble.hide()
    desktop._next_chat = 0
    desktop._after_tick(2.0)
    assert not desktop.bubble.isVisible()


def test_chatty_can_be_turned_off(playful_desktop):
    desktop, _ = playful_desktop
    desktop.set_chatty(False)
    desktop._next_chat = 0
    desktop._after_tick(1.0)
    assert not desktop.bubble.isVisible()


def test_curious_raccoon_comes_to_resting_cursor(playful_desktop):
    desktop, cursor = playful_desktop
    rect = desktop.pet.geometry()
    cursor.pos = rect.center() + QPoint(-250, 0)
    for step in range(80):
        desktop._watch_cursor(now=100.0 + step * 0.1)
    assert desktop.brain.mode is Mode.WALK
    assert desktop.brain.facing == "left"


def test_raccoon_looks_at_nearby_cursor(playful_desktop):
    desktop, cursor = playful_desktop
    rect = desktop.pet.geometry()
    sit_frame = desktop.pet._pixmap.toImage()
    cursor.pos = rect.center() + QPoint(-rect.width(), 0)
    desktop._watch_cursor(now=10.0)
    desktop._watch_cursor(now=12.0)
    assert desktop._look == 0
    assert desktop.pet._pixmap.toImage() != sit_frame
    cursor.pos = rect.center() + QPoint(2000, 0)
    desktop._watch_cursor(now=14.0)
    assert desktop._look is None


@pytest.mark.parametrize(
    ("dx", "dy", "animation"),
    [
        (0, 200, ("walk_down", 1)),
        (0, -200, ("walk_up", 1)),
        (-200, 0, ("walk", -1)),
        (200, 200, ("walk_down_right", 1)),
        (-200, 200, ("walk_down_right", -1)),
        (-200, -200, ("walk_up_right", -1)),
    ],
)
def test_walk_animation_follows_direction(playful_desktop, dx, dy, animation):
    desktop, _ = playful_desktop
    desktop.brain._walk_to(desktop.brain.x + dx, desktop.brain.y + dy)
    desktop._after_brain_change()
    assert desktop._shown_anim == animation


def test_raccoon_has_shadow_under_feet(playful_desktop):
    desktop, _ = playful_desktop
    feet = desktop.pet._feet
    assert feet is not None
    left, width = feet
    assert left >= 0 and left + width <= desktop.character.width
    image = desktop.pet.grab().toImage()
    ground = desktop.pet.sprite_offset + desktop.character.height * desktop._scale
    center_x = (left + width // 2) * desktop._scale
    assert image.pixelColor(center_x, ground + 1).alpha() > 0


def test_pomodoro_focus_marks_task_and_starts_break(make_desktop):
    desktop, tracker, clock = make_desktop()
    desktop.open_checklist()
    desktop.checklist.focus_buttons["sport"].click()
    assert desktop.pomodoro.phase.value == "focus"
    assert not desktop.brain.walks
    assert desktop.pet.belly_text == "25"
    assert desktop.checklist.focus_line.text() == "Focus · 25 min left"
    assert desktop.checklist.now_title.text() == "Sport"

    clock.now = datetime(2026, 9, 26, 9, 10, 30)
    desktop._check_pomodoro()
    assert desktop.pet.belly_text == "15"

    clock.now = datetime(2026, 9, 26, 10, 0, 30)
    desktop.check_reminders_now()
    assert desktop.bubble.text != "Hey! Still to do: Sport, Study, Language."

    clock.now = datetime(2026, 9, 26, 9, 25)
    desktop._check_pomodoro()
    assert desktop.pomodoro.phase.value == "break"
    assert tracker.status().items[0].done
    assert tracker.focus_count() == 1
    assert desktop.brain.walks
    assert desktop.bubble.text == "Focus done! Take a 5 min break."

    clock.now = datetime(2026, 9, 26, 9, 30)
    desktop._check_pomodoro()
    assert not desktop.pomodoro.active
    assert desktop.bubble.text == "Break's over. Another round?"
    assert desktop.pet.belly_text == "42%"


def test_pomodoro_survives_restart_and_can_be_stopped(make_desktop):
    first, _, _ = make_desktop()
    first.start_focus()
    second, _, _ = make_desktop()
    assert second.pomodoro.phase.value == "focus"
    assert not second.brain.walks
    second.checklist.stop_button.click()
    assert not second.pomodoro.active
    assert second.brain.walks


def test_checklist_opens_above_raccoon_without_covering_it(playful_desktop):
    desktop, _ = playful_desktop
    desktop.start_focus("sport")
    desktop.open_checklist()
    assert desktop.checklist.geometry().bottom() < desktop.pet.geometry().top()


def test_summon_brings_raccoon_to_cursor_screen(playful_desktop):
    from PySide6.QtGui import QGuiApplication

    desktop, cursor = playful_desktop
    desktop.pet.move(-5000, -5000)
    desktop.pet.drag_moved.emit()
    desktop.set_visible(False)
    screen = QGuiApplication.primaryScreen().availableGeometry()
    cursor.pos = screen.center()
    desktop.summon()
    assert desktop.pet.isVisible()
    assert screen.contains(desktop.pet.geometry())
    assert screen.contains(QPoint(*desktop._state.get("pet_pos")))


def test_fast_cursor_over_raccoon_does_not_scare_it(playful_desktop):
    """Раньше быстрый курсор сгонял енота прямо из-под клика."""
    desktop, cursor = playful_desktop
    center = desktop.pet.geometry().center()
    cursor.pos = QPoint(center.x() - 300, center.y())
    desktop._watch_cursor(now=10.0)
    cursor.pos = center
    desktop._watch_cursor(now=10.1)
    assert desktop.brain.at_home
    assert desktop.brain.mode is not Mode.WALK


def test_double_click_makes_raccoon_run_away(playful_desktop):
    desktop, cursor = playful_desktop
    cursor.pos = desktop.pet.geometry().center() + QPoint(-5, 0)
    desktop.pet.double_clicked.emit()
    assert desktop.brain.mode is Mode.WALK
    assert desktop.brain.facing == "right"
    assert not desktop.checklist.isVisible()


def test_single_click_opens_checklist_after_short_pause(qapp, playful_desktop):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    desktop, _ = playful_desktop
    pet = desktop.pet
    local = QPointF(pet.width() / 2, pet.height() / 2)
    glob = QPointF(pet.mapToGlobal(local.toPoint()))
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        event = QMouseEvent(
            kind,
            local,
            glob,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(pet, event)
    assert not desktop.checklist.isVisible()
    QTest.qWait(pet.CLICK_DELAY_MS + 150)
    assert desktop.checklist.isVisible()


def test_raccoon_climbs_right_edge_and_comes_back(playful_desktop):
    desktop, _ = playful_desktop
    brain = desktop.brain
    assert "climb" in brain.actions
    home = brain.home
    assert brain.climb()
    seen = set()
    for _ in range(3000):
        brain.tick(0.1)
        desktop._after_brain_change()
        seen.add((brain.mode, brain.climb_phase))
        if brain.mode is Mode.CLIMB:
            assert brain.x == brain.area.right
            assert desktop._shown_anim[0] in ("climb", "climb_hang")
            assert desktop.pet.belly_text is None
        if brain.at_home and (Mode.CLIMB, "down") in seen:
            break
    assert {(Mode.CLIMB, "up"), (Mode.CLIMB, "hang"), (Mode.CLIMB, "down")} <= seen
    assert brain.at_home
    assert brain.home == home


def test_climb_from_menu_starts_right_away(playful_desktop):
    desktop, _ = playful_desktop
    desktop.climb_now()
    assert desktop.brain.climb_phase in ("to_edge", "up")
    desktop.set_walks(False)
    desktop.brain.place(*desktop.brain.home)
    desktop.climb_now()
    assert desktop.bubble.text == "The edge is too far, or walks are off."


def test_ram_on_belly_is_orange(playful_desktop):
    from PySide6.QtGui import QColor

    from clodick.desktop.controller import RAM_COLOR

    desktop, _ = playful_desktop
    assert desktop.pet.belly_text == "42%"
    assert desktop.pet._belly_color == QColor(RAM_COLOR)


def test_checking_a_task_offers_a_note_and_saves_it(playful_desktop):
    desktop, _ = playful_desktop
    desktop.open_checklist()
    desktop.checklist.boxes["sport"].setChecked(True)
    editor = desktop.checklist.note_editors["sport"]
    assert editor.isVisible()
    editor.setText("5 km in 28 min")
    editor.returnPressed.emit()

    labels = desktop.checklist.note_labels["sport"]
    assert [label.text() for label in labels] == ["5 km in 28 min"]
    assert not desktop.checklist.note_editors["sport"].isVisible()
    assert desktop._tracker.status().items[0].notes[0].text == "5 km in 28 min"

    note_id = desktop._tracker.status().items[0].notes[0].id
    desktop.checklist.note_delete_buttons[note_id].click()
    assert desktop.checklist.note_labels["sport"] == []


def test_note_button_opens_editor_without_checking(playful_desktop):
    desktop, _ = playful_desktop
    desktop.open_checklist()
    desktop.checklist.note_buttons["study"].click()
    assert desktop.checklist.note_editors["study"].isVisible()
    assert not desktop._tracker.status().items[1].done


def test_switch_to_mouse_keeps_all_actions(playful_desktop):
    desktop, _ = playful_desktop
    assert "mouse" in desktop.characters
    desktop.set_character("mouse")
    assert desktop.character.name == "Mouse"
    assert set(desktop.brain.actions) == set(desktop._available_actions())
    assert len(desktop.brain.actions) >= 20
    desktop.brain.act("dance", 2.0)
    desktop._after_brain_change()
    assert desktop._shown_anim == ("dance", 1)


@pytest.mark.parametrize(
    "dx, dy, flip", [(0, 200, 1), (0, -200, 1), (-200, -200, -1), (200, 100, 1)]
)
def test_penguin_slides_sideways_in_every_direction(playful_desktop, dx, dy, flip):
    desktop, _ = playful_desktop
    desktop.set_character("penguin")
    assert "climb" not in desktop.brain.actions
    desktop.brain.side = 1
    desktop.brain._walk_to(desktop.brain.x + dx, desktop.brain.y + dy)
    desktop._after_brain_change()
    assert desktop._shown_anim == ("walk", flip)


def test_checklist_shows_deadlines_and_soon_section(make_desktop):
    desktop, tracker, _ = make_desktop()  # 26.09.2026, суббота
    desktop.open_checklist()
    assert desktop.checklist.section_label is None

    for text in ("maga: report by 29.09 15:00", "pay rent by 20.09", "buy milk"):
        desktop.checklist.new_task.setText(text)
        desktop.checklist.new_task.returnPressed.emit()

    status = tracker.status()
    assert [i.category.title for i in status.items][3:] == ["pay rent", "buy milk"]
    assert [i.category.title for i in status.upcoming] == ["report"]
    report, rent = status.upcoming[0].category.key, status.items[3].category.key
    labels = desktop.checklist.meta_labels
    # Тема окрашена в свой цвет: сравниваем текст без разметки.
    assert re.sub("<[^>]+>", "", labels[report].text()) == "maga · Tue 29 Sep · 15:00"
    assert labels[rent].text() == "overdue 6d"
    assert labels[rent].objectName() == "metalate"
    assert desktop.checklist.section_label.text() == "SOON"
    assert desktop.checklist._progress.text() == "0/5"

    desktop.checklist.boxes[report].setChecked(True)
    assert tracker.status().upcoming[0].done


def test_timed_task_reminds_once_when_its_time_comes(make_desktop):
    desktop, tracker, clock = make_desktop()
    tracker.add_from_text("call Anna today 09:30")
    desktop.check_reminders_now()
    assert not desktop.bubble.isVisible()

    clock.now = datetime(2026, 9, 26, 9, 30, 10)
    desktop.check_reminders_now()
    assert desktop.bubble.text == "It's time: call Anna."
    desktop.bubble.hide()
    clock.now = datetime(2026, 9, 26, 9, 31)
    desktop.check_reminders_now()
    assert not desktop.bubble.isVisible()


class FakeSync:
    """Вместо фоновой синхронизации: считает запросы и отдаёт «пришли изменения»."""

    status = "Sheet synced 09:00"

    def __init__(self):
        self.requests = 0
        self.incoming = False
        self.stopped = False

    def request(self):
        self.requests += 1

    def pop_changed(self):
        incoming, self.incoming = self.incoming, False
        return incoming

    def stop(self):
        self.stopped = True


def test_local_changes_ask_for_sync_and_sheet_changes_refresh_checklist(qapp, config, repo):
    sync = FakeSync()
    tracker = Tracker(config, repo)
    StateStore(repo.conn).set("onboarding_done", True)
    desktop = DesktopApp(
        qapp, config, tracker, StateStore(repo.conn), ram_reader=lambda: 42, sync=sync
    )
    desktop.start()
    try:
        desktop.open_checklist()
        desktop.checklist.boxes["sport"].setChecked(True)
        assert sync.requests == 1
        desktop.checklist.new_task.setText("buy milk")
        desktop.checklist.new_task.returnPressed.emit()
        assert sync.requests == 2

        # С телефона в таблицу дописали задачу, фоновая синхронизация положила её в кэш.
        tracker.add_task("From the phone")
        sync.incoming = True
        desktop._tick()
        titles = [box.text() for box in desktop.checklist.boxes.values()]
        assert "From the phone" in titles
        if desktop.tray is not None:
            desktop._update_tooltip()
            assert "Sheet synced 09:00" in desktop.tray.toolTip()
    finally:
        for window in (desktop.pet, desktop.bubble, desktop.checklist):
            window.close()
            window.deleteLater()
        qapp.processEvents()


# --- темы в чек-листе ---


def test_topic_tabs_filter_the_list_and_new_tasks_land_in_the_open_topic(make_desktop):
    desktop, tracker, _ = make_desktop()
    tracker.add_topic("Turkov")
    tracker.add_topic("Daily")
    tracker.add_from_text("fix login", topic="Turkov")
    tracker.add_from_text("buy milk")
    desktop.open_checklist()
    checklist = desktop.checklist
    assert list(checklist.topic_buttons) == ["", "Turkov", "Daily"]
    assert len(checklist.boxes) == 5  # All: всё

    checklist.topic_buttons["Turkov"].click()
    assert [b.text() for b in checklist.boxes.values()] == ["fix login"]
    assert checklist._progress.text() == "0/1"
    assert desktop._state.get("topic") == "Turkov"
    checklist.new_task.setText("deploy by fri")
    checklist.new_task.returnPressed.emit()
    # Срок в пятницу: задача в разделе SOON этой же темы.
    assert [b.text() for b in checklist.boxes.values()] == ["fix login", "deploy"]
    assert checklist.section_label is not None
    assert [i.category.project for i in tracker.status().upcoming] == ["Turkov"]

    checklist.topic_buttons["Daily"].click()
    assert not checklist.new_task_daily.isVisibleTo(checklist)  # и так каждый день
    assert set(checklist.boxes) == {"sport", "study", "language"}
    checklist.new_task.setText("stretch")
    checklist.new_task.returnPressed.emit()
    stretch = next(t for t in tracker._repo.tasks() if t.title == "stretch")
    assert stretch.daily and stretch.project == "Daily"

    desktop.checklist.hide()
    desktop.open_checklist()  # вкладка запоминается
    assert desktop.checklist.topic == "Daily"


def test_topics_are_made_renamed_and_removed_from_the_checklist(make_desktop):
    desktop, tracker, _ = make_desktop()
    desktop.open_checklist()
    checklist = desktop.checklist
    checklist.add_topic_button.click()
    assert checklist.topic_edit.isVisible()
    checklist.topic_edit.setText("Maga")
    checklist.topic_edit.returnPressed.emit()
    assert [t.name for t in tracker.topics()] == ["Maga"]
    assert checklist.topic == "Maga"  # новая тема сразу открыта

    menu = checklist.topic_menu("Maga")
    rename = next(a for a in menu.actions() if a.text().startswith("Rename"))
    rename.trigger()
    checklist.topic_edit.setText("Okkam")
    checklist.topic_edit.returnPressed.emit()
    assert [t.name for t in tracker.topics()] == ["Okkam"]
    assert checklist.topic == "Okkam"

    menu = checklist.topic_menu("Okkam")
    every_day = next(a for a in menu.actions() if a.text() == "Every day")
    every_day.trigger()
    assert tracker.topic("Okkam").daily

    menu = checklist.topic_menu("Okkam")
    next(a for a in menu.actions() if a.text().startswith("Delete")).trigger()
    assert tracker.topics() == []
    assert checklist.topic == ""


def test_task_can_move_to_another_topic(make_desktop):
    desktop, tracker, _ = make_desktop()
    tracker.add_topic("Turkov")
    tracker.add_topic("Maga")
    task = tracker.add_from_text("report", topic="Turkov")
    desktop.open_checklist()
    menu = desktop.checklist.task_menu(task.key)
    move = menu.actions()[0].menu()
    assert [a.text() for a in move.actions() if a.text()] == ["Turkov", "Maga", "No topic"]
    next(a for a in move.actions() if a.text() == "Maga").trigger()
    assert tracker._repo.get_task(task.id).project == "Maga"


def test_switching_topic_tabs_does_not_move_the_checklist(make_desktop):
    desktop, tracker, _ = make_desktop()
    tracker.add_topic("Turkov")
    tracker.add_topic("A very long topic name")
    tracker.add_from_text("fix login", topic="Turkov")
    desktop.open_checklist()
    checklist = desktop.checklist
    corner, width = checklist.pos(), checklist.width()
    checklist.topic_buttons["Turkov"].click()  # список короче
    assert checklist.pos() == corner
    assert checklist.width() >= width
    checklist.topic_buttons[""].click()
    assert checklist.pos() == corner


def test_checklist_width_does_not_depend_on_task_length(make_desktop):
    desktop, tracker, _ = make_desktop()
    short = tracker.add_from_text("milk")
    long = tracker.add_from_text("maga: " + "very long task title " * 8 + "by fri")
    desktop.open_checklist()
    checklist = desktop.checklist
    assert checklist.width() == checklist.WIDTH
    box = checklist.boxes[long.key]
    assert box.height() > 2 * checklist.boxes[short.key].height()  # перенёсся, не обрезался
    # Строка не вылезает вправо, срок под названием.
    bottom = box.mapTo(checklist, box.rect().bottomRight())
    assert bottom.x() < checklist.width()
    assert checklist.meta_labels[long.key].mapTo(checklist, QPoint(0, 0)).y() >= bottom.y()
    # Кликается и перенесённая часть названия.
    QTest.mouseClick(box, Qt.MouseButton.LeftButton, pos=QPoint(60, box.height() - 4))
    assert box.isChecked()


def test_long_list_scrolls_instead_of_growing_or_squeezing(make_desktop):
    desktop, tracker, _ = make_desktop()
    for number in range(12):
        tracker.add_from_text(f"task {number} " + "with a rather long title " * 4)
    desktop.open_checklist()
    checklist = desktop.checklist
    assert checklist.width() == checklist.WIDTH
    assert checklist._list.height() <= checklist._list.MAX_HEIGHT
    assert checklist._list.verticalScrollBar().maximum() > 0
    # Строки не сжаты: каждая высотой со свой текст.
    for box in checklist.boxes.values():
        assert box.height() >= box.heightForWidth(box.width())


def test_plan_in_the_checklist_and_said_once_a_morning(make_desktop):
    desktop, tracker, _ = make_desktop()
    tracker.add_topic("Maga")
    task = tracker.add_from_text("report", topic="Maga")
    other = tracker.add_from_text("milk")

    desktop.check_reminders_now()  # норм нет: плана нет, чек-лист как раньше
    desktop.open_checklist()
    checklist = desktop.checklist
    assert not checklist.plan_label.isVisible()
    assert "★" not in checklist.meta_labels[task.key].text()
    checklist.hide()

    tracker.update_topic("Maga", percent=30)
    desktop.bubble.hide()
    desktop.check_reminders_now()
    assert desktop.bubble.isVisible() and desktop.bubble.text.startswith("Plan 0/1. Left: report")
    desktop.bubble.hide()
    desktop.check_reminders_now()
    assert not desktop.bubble.isVisible()  # второй раз за день не повторяет

    desktop.open_checklist()
    assert checklist.plan_label.text() == "★ Plan 0/1"
    assert checklist.meta_labels[task.key].text().startswith("★")
    assert other.key not in checklist.meta_labels
    # Пункт плана выше остальных задач.
    rows = [checklist._boxes[task.key], checklist._boxes[other.key]]
    assert rows[0].parentWidget().y() < rows[1].parentWidget().y()

    checklist.boxes[task.key].click()
    assert checklist.plan_label.text() == "★ Plan 1/1"
    assert desktop.bubble.text == "Today's plan is done! Next: milk."


def test_task_details_show_as_a_tooltip(make_desktop):
    desktop, tracker, _ = make_desktop()
    task = tracker.add_from_text("call bank")
    tracker.set_details(task.key, "ask about the fee")
    desktop.open_checklist()
    assert desktop.checklist.boxes[task.key].toolTip() == "ask about the fee"


def test_one_task_now_card_tag_and_next(make_desktop):
    desktop, tracker, _ = make_desktop()
    report = tracker.add_from_text("report")
    milk = tracker.add_from_text("milk")
    desktop.open_checklist()
    checklist = desktop.checklist
    # Разовые задачи идут раньше привычек: первая из них и есть «сейчас».
    assert checklist.now_title.text() == "report" and checklist._now.isVisible()
    assert desktop.now_tag.text == "report" and desktop.now_tag.isVisible()
    assert checklist.boxes[report.key].property("now") is True
    assert not checklist.focus_line.isVisible() and checklist.now_focus.isVisible()

    checklist.now_skip.click()  # отложил: следующая
    assert checklist.now_title.text() == "milk" and desktop.now_tag.text == "milk"

    checklist.focus_buttons[report.key].click()  # ▶ у строки: это дело и таймер на него
    assert checklist.now_title.text() == "report"
    assert desktop.now_tag.text == "report · 25 min"
    assert checklist.focus_line.text() == "Focus · 25 min left"
    assert checklist.stop_button.isVisible() and not checklist.now_focus.isVisible()
    checklist.stop_button.click()

    desktop.bubble.hide()
    checklist.now_done.click()
    assert tracker.is_done(report.key)
    assert checklist.now_title.text() == "milk"
    assert desktop.bubble.text == "Next: milk."

    desktop.set_now_tag(False)
    assert not desktop.now_tag.isVisible()
    desktop.set_now_tag(True)
    assert desktop.now_tag.isVisible()
    # Табличка у места персонажа и на экране.
    assert desktop._screen_rect().contains(desktop.now_tag.geometry())
    assert not desktop.now_tag.geometry().intersects(desktop.pet.geometry())
    _ = milk


def test_focus_end_asks_about_a_task_but_closes_a_habit(make_desktop):
    desktop, tracker, clock = make_desktop()
    task = tracker.add_from_text("report")
    desktop.start_focus(task.key)
    clock.now += timedelta(minutes=26)
    desktop._check_pomodoro()
    assert tracker.is_done(task.key) is False  # задачу за 25 минут не закрываем сами
    assert desktop.bubble.text.startswith("25 min on report. Done? Tick it.")
    assert desktop.now_tag.text.startswith("Break")


def test_coming_back_to_the_computer_names_the_task(make_desktop):
    desktop, tracker, _ = make_desktop()
    tracker.add_from_text("report")
    desktop._sync_now()
    desktop.bubble.hide()
    desktop.idle["seconds"] = 6 * 60
    desktop._watch_away()
    assert not desktop.bubble.isVisible()
    desktop.idle["seconds"] = 2
    desktop._watch_away()
    assert desktop.bubble.text == "Back to: report"
    desktop.bubble.hide()
    desktop._watch_away()  # один раз за возвращение
    assert not desktop.bubble.isVisible()


def test_tell_claude_sends_the_text_and_shows_the_answer(make_desktop):
    from clodick import agent

    desktop, tracker, _ = make_desktop()
    desktop.inline_jobs = True
    calls = []

    def fake(text, workdir):
        calls.append((text, workdir.name))
        tracker.add_from_text("call Misha")
        return "Added 1 task."

    desktop._env.ask_agent = fake
    desktop.open_checklist()
    checklist = desktop.checklist
    checklist.ask_button.click()
    assert "Tell Claude" in checklist.new_task.placeholderText()
    assert not checklist.new_task_daily.isVisible()
    checklist.new_task.setText("Misha: call me about the portal")
    checklist._submit()
    assert calls == [("Misha: call me about the portal", "agent")]
    assert checklist.agent_label.text() == "Added 1 task." and checklist.agent_label.isVisible()
    assert any(b.text() == "call Misha" for b in checklist.boxes.values())
    assert len(tracker.open_tasks()) == 1  # сам текст задачей не стал

    def broken(text, workdir):
        raise agent.AgentError(agent.LOGIN_HINT)

    desktop._env.ask_agent = broken
    checklist.new_task.setText("again")
    checklist._submit()
    assert checklist.agent_label.text() == agent.LOGIN_HINT
    checklist.ask_button.click()  # обратно: обычное добавление задачи
    assert checklist.new_task.placeholderText().startswith("Task…")


def test_row_buttons_show_only_under_the_mouse(make_desktop):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QEnterEvent

    desktop, tracker, _ = make_desktop()
    task = tracker.add_from_text("report")
    desktop.open_checklist()
    checklist = desktop.checklist
    button = checklist.remove_buttons[task.key]
    row, box = checklist.boxes[task.key].parentWidget(), checklist.boxes[task.key]
    assert not button.isVisible()
    assert box.width() == row.width()  # название на всю ширину: под кнопки место не держим
    point = QPointF(5, 5)
    QApplication.sendEvent(row, QEnterEvent(point, point, point))
    assert button.isVisible()
    assert button.mapTo(row, QPoint(0, 0)).x() + button.width() <= row.width()
    QApplication.sendEvent(row, QEvent(QEvent.Type.Leave))
    assert not button.isVisible()
    button.click()  # спрятанная кнопка всё равно работает из кода
    assert tracker.open_tasks() == []


def test_checklist_keeps_the_order_of_the_plan(make_desktop):
    desktop, tracker, _ = make_desktop()
    desktop.open_checklist()
    checklist = desktop.checklist

    def top(key):
        return checklist.boxes[key].parentWidget().y()

    checklist.set_now(None)
    checklist.set_plan(["language", "sport"], "★ Plan 0/2")
    checklist.set_status(tracker.status(), None)
    assert top("language") < top("sport") < top("study")
    # Текущее дело выше плана: его видно первым.
    checklist.set_now("study", "Study")
    checklist.set_status(tracker.status(), None)
    assert top("study") < top("language") < top("sport")


def test_percent_are_set_from_the_topic_menu(make_desktop):
    desktop, tracker, _ = make_desktop()
    tracker.add_topic("Maga")
    desktop.open_checklist()
    checklist = desktop.checklist
    checklist.edit_percent("Maga")
    assert checklist.topic_edit.isVisible()
    checklist.topic_edit.setText("много")
    checklist._submit_topic()
    assert tracker.topic("Maga").percent == 0
    checklist.edit_percent("Maga")
    checklist.topic_edit.setText("30")
    checklist._submit_topic()
    assert tracker.topic("Maga").percent == 30
    assert not checklist.topic_edit.isVisible()
    labels = [a.text() for a in checklist.topic_menu("Maga").actions()]
    assert "Share of time: 30%…" in labels


def test_pet_notices_changes_made_by_claude(make_desktop):
    from clodick.mcp_server import Desk

    desktop, tracker, _ = make_desktop()
    desktop.check_external_changes()
    assert not desktop.bubble.isVisible()

    Desk(tracker, desktop._state).add_task("buy milk")  # как будто через MCP
    desktop.check_external_changes()
    assert desktop.bubble.text == "Claude added «buy milk»."
    desktop.bubble.hide()
    desktop.check_external_changes()  # та же правка второй раз не озвучивается
    assert not desktop.bubble.isVisible()

    desktop.open_checklist()
    Desk(tracker, desktop._state).add_task("call bank")
    desktop.check_external_changes()
    assert "call bank" in [b.text() for b in desktop.checklist.boxes.values()]


# --- разминка раз в час ---


def test_move_break_after_an_hour_at_the_desk(make_desktop):
    desktop, _, clock = make_desktop()  # 26.09.2026, 9:00
    desktop.set_move_breaks(True)
    clock.now = datetime(2026, 9, 26, 9, 59)
    desktop._check_move()
    assert not desktop.bubble.isVisible()
    clock.now = datetime(2026, 9, 26, 10, 0)
    desktop._check_move()
    assert desktop.bubble.isVisible()
    assert desktop.bubble.text in controller.MOVE_LINES
    desktop.bubble.hide()
    clock.now = datetime(2026, 9, 26, 10, 30)
    desktop._check_move()  # следующий раз — через час, а не сразу
    assert not desktop.bubble.isVisible()


def test_getting_up_restarts_the_hour(make_desktop):
    desktop, _, clock = make_desktop()
    desktop.set_move_breaks(True)
    clock.now = datetime(2026, 9, 26, 9, 40)
    desktop.idle["seconds"] = 6 * 60  # отошёл от компьютера
    desktop._check_move()
    desktop.idle["seconds"] = 0
    clock.now = datetime(2026, 9, 26, 10, 20)
    desktop._check_move()
    assert not desktop.bubble.isVisible()  # с 9:40 прошло 40 минут
    clock.now = datetime(2026, 9, 26, 10, 40)
    desktop._check_move()
    assert desktop.bubble.isVisible()


def test_no_move_break_during_focus_at_night_or_when_off(make_desktop):
    desktop, _, clock = make_desktop()
    desktop.set_move_breaks(True)
    desktop.start_focus()
    clock.now = datetime(2026, 9, 26, 10, 5)
    desktop._check_move()
    assert desktop.bubble.text != "" and desktop.bubble.text not in controller.MOVE_LINES
    desktop.stop_focus()
    desktop.bubble.hide()

    desktop.set_move_breaks(False)
    clock.now = datetime(2026, 9, 26, 12, 0)
    desktop._check_move()
    assert not desktop.bubble.isVisible()

    desktop.set_move_breaks(True)
    clock.now = datetime(2026, 9, 26, 23, 30)
    desktop._check_move()  # ночью не зовёт
    assert not desktop.bubble.isVisible()


def test_autostart_menu_writes_and_removes_the_run_entry(make_desktop, monkeypatch):
    from clodick.desktop import autostart

    store = {}
    monkeypatch.setattr(autostart, "supported", lambda: True)
    monkeypatch.setattr(autostart, "is_enabled", lambda: "cmd" in store)
    monkeypatch.setattr(
        autostart, "set_enabled", lambda on: store.update(cmd=1) if on else store.clear()
    )
    desktop, _, _ = make_desktop()
    assert not desktop._autostart_action.isChecked()
    desktop._autostart_action.trigger()
    assert store and desktop._autostart_action.isChecked()
    desktop._autostart_action.trigger()
    assert not store and not desktop._autostart_action.isChecked()


def test_autostart_command_points_at_the_gui_launcher():
    from clodick.desktop import autostart

    command = autostart.command()
    assert command.startswith('"') and ("clodick-gui.exe" in command or "gui_main" in command)


@pytest.mark.skipif(sys.platform != "win32", reason="ярлык Windows")
def test_autostart_is_a_shortcut_in_the_startup_folder(monkeypatch, tmp_path):
    from clodick.desktop import autostart

    monkeypatch.setenv("APPDATA", str(tmp_path))
    removed = []
    monkeypatch.setattr(autostart, "_remove_run_entry", lambda: removed.append(1))
    link = tmp_path / "Microsoft/Windows/Start Menu/Programs/Startup/cloDICK.lnk"
    assert not autostart.is_enabled()
    autostart.set_enabled(True)
    assert link.is_file() and autostart.is_enabled()
    autostart.set_enabled(False)
    assert not link.exists() and not autostart.is_enabled()
    assert len(removed) == 2  # старая запись в Run убирается в обоих случаях

    monkeypatch.setattr(autostart, "_has_run_entry", lambda: True)
    assert autostart.migrate() and link.is_file()
    monkeypatch.setattr(autostart, "_has_run_entry", lambda: False)
    assert not autostart.migrate()


def test_removing_a_task_shrinks_the_checklist_and_keeps_it_above_the_pet(make_desktop):
    desktop, tracker, _ = make_desktop()
    for text in ("maga: report", "buy milk", "call bank"):
        tracker.add_from_text(text)
    desktop.open_checklist()
    checklist = desktop.checklist
    heights = [checklist.height()]
    for _ in range(3):
        key = next(k for k in checklist.boxes if k.startswith("task:"))
        checklist.remove_buttons[key].click()
        heights.append(checklist.height())
        # Окно сразу стоит над персонажем своей новой высотой, а не прежней.
        assert checklist.geometry().bottom() + 7 == desktop.pet.geometry().top()
    assert heights == sorted(heights, reverse=True) and len(set(heights)) == 4


def test_dino_is_smooth_and_stands_on_the_same_floor(make_desktop):
    desktop, _, _ = make_desktop()
    assert "dino" in desktop.characters
    feet = desktop.pet.geometry().bottom()
    desktop.set_character("dino")
    assert desktop.character.id == "dino"
    # 28 клеток при масштабе окна: кадр гладкий, но размер считается как у пиксель-арта.
    assert desktop._pet_size() == QSize(28 * desktop._scale, 28 * desktop._scale)
    assert desktop.pet.geometry().bottom() == feet  # выше енота, а стоит на том же полу
    assert desktop.pet.belly_text is None  # пуза для цифр нет
    shadow = desktop._book.feet("sit", 0)
    assert shadow is not None and shadow[0] >= 0 and shadow[0] + shadow[1] <= 28
    for name in ("sit", "sleep", "wave", "walk", "look"):
        frame = desktop._book.character_frame(name, 0)
        assert frame.deviceIndependentSize().toSize() == desktop._pet_size()
