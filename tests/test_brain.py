import math
import random

import pytest

from clodick.desktop.actions import ACTIONS
from clodick.desktop.brain import (
    CALM,
    DOWN,
    DOWN_RIGHT,
    LEFT,
    RIGHT,
    SIT_AT_HOME,
    UP,
    UP_LEFT,
    Area,
    Brain,
    Mode,
)

AREA = Area(0, 0, 1000, 800)


class ScriptedRng(random.Random):
    """random() отдаёт заранее заданные значения, остальное — обычный генератор."""

    def __init__(self, rolls):
        super().__init__(1)
        self._rolls = list(rolls)

    def random(self):
        return self._rolls.pop(0) if self._rolls else 0.99

    def uniform(self, a, b):
        return a + (b - a) * super().random()


def make_brain(rolls=(), walks=True, home=(500.0, 400.0), roam=300.0, area=AREA):
    return Brain(home, area, speed=40.0, walks=walks, roam=roam, rng=ScriptedRng(rolls))


def run(brain, seconds, step=0.1):
    for _ in range(int(seconds / step)):
        brain.tick(step)


def run_until(brain, predicate, max_seconds=600, step=0.1):
    for _ in range(int(max_seconds / step)):
        if predicate(brain):
            return
        brain.tick(step)
    raise AssertionError("не дождались")


def walking(brain):
    return brain.mode is Mode.WALK


def test_starts_sitting_at_home():
    brain = make_brain()
    assert brain.mode is Mode.SIT
    assert brain.at_home
    assert (brain.x, brain.y) == (500, 400)


def test_walk_out_within_roam_and_come_back():
    brain = make_brain(rolls=[0.1])
    run_until(brain, walking, SIT_AT_HOME[1] + 1)
    assert not brain.at_home
    target = brain._target
    assert math.dist(target, (500, 400)) <= 300 + 1e-6

    run(brain, 60)
    assert brain.at_home
    assert (brain.x, brain.y) == (500, 400)
    assert brain.mode in (Mode.SIT, Mode.SLEEP)
    assert brain.facing == DOWN


def test_walks_only_along_its_row_never_up_the_screen():
    xs, ys = set(), set()
    for seed in range(20):
        brain = Brain((500.0, 400.0), AREA, speed=40.0, roam=300.0, rng=random.Random(seed))
        brain.actions = {"zoomies": ACTIONS["zoomies"]}
        for _ in range(3000):
            brain.tick(0.1)
            xs.add(round(brain.x))
            ys.add(round(brain.y))
    assert ys == {400}
    assert len(xs) > 50 and min(xs) < 400 and max(xs) > 600


def test_approach_and_flee_stay_on_the_row():
    brain = make_brain()
    assert brain.approach(800.0, 100.0, stop=60.0)  # курсор выше и правее
    run_until(brain, lambda b: b.mode is Mode.SIT)
    assert (brain.x, brain.y) == (740.0, 400.0)
    assert not make_brain().approach(520.0, 50.0, stop=60.0)  # прямо над ним: не идёт

    fled = make_brain()
    assert fled.flee(532.0, 300.0, width=64.0)  # кликнули сверху: убегает вбок
    run_until(fled, lambda b: b.mode is Mode.SIT)
    assert fled.y == 400.0 and abs(fled.x - 500.0) == 64.0 * 4


@pytest.mark.parametrize(
    ("target", "facing"),
    [
        ((600, 400), RIGHT),
        ((400, 400), LEFT),
        ((500, 200), UP),
        ((510, 600), DOWN),
        ((600, 500), DOWN_RIGHT),  # 45°
        ((673, 500), DOWN_RIGHT),  # 30°
        ((558, 500), DOWN_RIGHT),  # 60°
        ((697, 453), RIGHT),  # 15°
        ((400, 300), UP_LEFT),
    ],
)
def test_facing_follows_main_direction(target, facing):
    brain = make_brain()
    brain._walk_to(*target)
    assert brain.facing == facing


def test_side_remembers_last_horizontal_direction():
    brain = make_brain()
    brain._walk_to(400, 400)
    brain._walk_to(400 - 1, 100)
    assert brain.facing == UP
    assert brain.side == -1


def test_no_walks_when_disabled():
    brain = make_brain(rolls=[0.1] * 10, walks=False)
    run(brain, 600, step=1.0)
    assert brain.at_home


def test_falls_asleep_and_wakes():
    brain = make_brain(rolls=[0.35])
    run_until(brain, lambda b: b.mode is Mode.SLEEP, SIT_AT_HOME[1] + 1)
    brain.wake()
    assert brain.mode is Mode.SIT


def test_wave_then_returns_home():
    brain = make_brain(rolls=[0.1])
    run_until(brain, walking, SIT_AT_HOME[1] + 1)
    run(brain, 1)
    brain.wave(2)
    pos = (brain.x, brain.y)
    run(brain, 1)
    assert brain.mode is Mode.WAVE
    assert (brain.x, brain.y) == pos
    run(brain, 60)
    assert brain.at_home


def test_smaller_area_pulls_home_inside():
    brain = make_brain(home=(900.0, 700.0))
    brain.set_area(Area(0, 0, 500, 500))
    assert brain.home == (500, 500)
    assert (brain.x, brain.y) == (500, 500)


def test_disabling_walks_sends_raccoon_home():
    brain = make_brain(rolls=[0.1])
    run_until(brain, walking, SIT_AT_HOME[1] + 1)
    brain.set_walks(False)
    run(brain, 60)
    assert brain.at_home


@pytest.mark.parametrize("home", [(0.0, 0.0), (1000.0, 800.0)])
def test_walk_stays_in_area(home):
    brain = Brain(home, AREA, speed=40.0, roam=2000.0, rng=random.Random(7))
    for _ in range(20000):
        brain.tick(0.1)
        assert 0 <= brain.x <= 1000
        assert 0 <= brain.y <= 800


def test_no_room_to_walk():
    brain = make_brain(rolls=[0.1] * 10, roam=50.0)
    run(brain, 600, step=1.0)
    assert brain.at_home


def test_place_makes_new_home_and_stops_walk():
    brain = make_brain()
    brain._outside = True
    brain._walk_to(100.0, 100.0)
    brain.place(300.0, 200.0)
    assert (brain.x, brain.y) == brain.home == (300.0, 200.0)
    assert brain.at_home
    assert brain.mode is Mode.SIT
    run(brain, 1)
    assert (brain.x, brain.y) == (300.0, 200.0)


def test_dodge_runs_fast_then_goes_home():
    brain = make_brain()
    assert brain.dodge(600.0, 400.0)
    assert brain.mode is Mode.WALK
    brain.tick(0.5)
    assert brain.x > 500 + 40 * 0.5 * 2  # быстрее обычного шага
    run(brain, 1)
    assert (brain.x, brain.y) == (600.0, 400.0)
    assert not brain.at_home
    run(brain, 30)
    assert brain.at_home


def test_dodge_is_clamped_to_screen():
    brain = make_brain(home=(990.0, 400.0))
    brain.dodge(2000.0, 400.0)
    run(brain, 5)
    assert brain.x == 1000.0
    assert not make_brain(home=(1000.0, 400.0)).dodge(2000.0, 400.0)


def test_sleepy_brain_sleeps_more():
    awake = make_brain(rolls=[0.55])
    awake._decide()
    assert awake.mode is Mode.SIT

    sleepy = make_brain(rolls=[0.55])
    sleepy.sleepy = True
    sleepy._decide()
    assert sleepy.mode is Mode.SLEEP


def test_actions_only_when_available():
    plain = make_brain(rolls=[0.7])
    plain._decide()
    assert plain.mode is Mode.SIT

    busy = make_brain(rolls=[0.7, 0.0])
    busy.actions = {"wash": ACTIONS["wash"]}
    busy._decide()
    assert (busy.mode, busy.action) == (Mode.ACT, "wash")
    assert busy.pop_started() == "wash"
    assert busy.pop_started() is None
    run(busy, 5)
    assert busy.mode is Mode.SIT
    assert busy.action is None


def test_calm_mood_picks_only_calm_actions():
    for seed in range(20):
        brain = Brain((500.0, 400.0), AREA, speed=40.0, rng=random.Random(seed))
        brain.actions = {"dance": ACTIONS["dance"], "read": ACTIONS["read"]}
        brain.mood = CALM
        assert brain._pick_action() == "read"


def test_spin_chases_tail_then_faces_viewer():
    brain = make_brain()
    brain.act("spin", 1.0)
    seen = set()
    for _ in range(8):
        brain.tick(0.12)
        seen.add(brain.facing)
    assert len(seen) >= 6
    run(brain, 2)
    assert brain.mode is Mode.SIT
    assert brain.facing == DOWN


def test_zoomies_run_a_route_and_come_home():
    brain = make_brain(rolls=[0.7, 0.0])
    brain.actions = {"zoomies": ACTIONS["zoomies"]}
    brain._decide()
    assert brain.mode is Mode.WALK
    assert brain._rush
    assert len(brain._route) == 3
    run(brain, 60)
    assert brain.at_home


def test_approach_stops_short_of_point():
    brain = make_brain()
    assert brain.approach(800.0, 400.0, stop=60.0)
    run_until(brain, lambda b: b.mode is Mode.SIT)
    assert brain.x == 740.0
    assert not brain.at_home
    assert not make_brain(walks=False).approach(800.0, 400.0, stop=60.0)


def test_act_does_not_interrupt_walk():
    brain = make_brain()
    brain._walk_to(100.0, 100.0)
    brain.act("eat", 3.0)
    assert brain.mode is Mode.WALK


def test_climb_up_the_right_edge_hang_and_climb_down():
    brain = make_brain(home=(900.0, 700.0))
    assert brain.climb()
    run_until(brain, lambda b: b.mode is Mode.CLIMB)
    assert brain.x == 1000
    run_until(brain, lambda b: b.climb_phase == "hang")
    top = brain.y
    assert top < 700
    run_until(brain, lambda b: b.climb_phase == "down")
    run_until(brain, lambda b: b.climb_phase is None)
    assert brain.y == 700
    run_until(brain, lambda b: b.at_home)
    assert (brain.x, brain.y) == (900.0, 700.0)


def test_no_climb_when_edge_is_too_far_or_walks_off():
    assert not make_brain(home=(0.0, 700.0), roam=100.0).climb()
    assert not make_brain(home=(900.0, 700.0), walks=False).climb()


def test_disabling_walks_brings_climber_down():
    brain = make_brain(home=(900.0, 700.0))
    brain.climb()
    run_until(brain, lambda b: b.climb_phase == "hang")
    brain.set_walks(False)
    assert brain.climb_phase == "down"
    run_until(brain, lambda b: b.at_home)


def test_flee_runs_away_from_point():
    brain = make_brain()
    # Центр енота — (520, 420). Точка справа от него: бежит влево.
    assert brain.flee(600.0, 420.0, width=40.0)
    assert brain.facing == "left"
    run_until(brain, lambda b: b.mode is Mode.SIT)
    import math as m

    assert m.dist((brain.x, brain.y), (500.0, 400.0)) > 100
