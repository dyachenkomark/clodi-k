"""Мастер первого запуска, вход в Google и модель для анализа — без сети."""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from clodick import llm
from clodick.core.models import Category, CategoryStatus, DayStatus, Task
from clodick.core.tracker import Tracker
from clodick.desktop.controller import DesktopApp, SetupEnv
from clodick.desktop.onboarding import DONE, GUIDE, HELLO, MODEL, RECONNECT, SHEET
from clodick.storage.state import StateStore
from clodick.sync import google

# --- модель ---


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def answer(text):
    return FakeResponse(payload={"choices": [{"message": {"content": text}}]})


def test_llm_client_calls_openai_compatible_api():
    calls = []

    def post(url, json, headers, timeout):
        calls.append((url, json, headers))
        return answer("<think>hmm</think> OK")

    settings = llm.LLMSettings.from_dict(
        {"base_url": "http://box:8000/v1/chat/completions/", "model": " gemma "}
    )
    client = llm.LLMClient(settings, "secret", post=post)
    assert client.check() == "OK"
    url, body, headers = calls[0]
    assert url == "http://box:8000/v1/chat/completions"
    assert body["model"] == "gemma"
    assert headers["Authorization"] == "Bearer secret"
    assert "Authorization" not in _headers_without_key()


def _headers_without_key():
    seen = {}

    def post(url, json, headers, timeout):
        seen.update(headers)
        return answer("OK")

    llm.LLMClient(llm.LLMSettings("http://x/v1", "m"), post=post).check()
    return seen


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(401), "rejected"),
        (FakeResponse(404), "Not found"),
        (FakeResponse(500, text="boom"), "500"),
        (FakeResponse(200, payload={"oops": 1}), "OpenAI chat format"),
    ],
)
def test_llm_client_explains_errors(response, message):
    client = llm.LLMClient(llm.LLMSettings("http://x/v1", "m"), post=lambda *a, **k: response)
    with pytest.raises(llm.LLMError, match=message):
        client.check()


def test_llm_client_explains_network_errors():
    import requests

    def post(*args, **kwargs):
        raise requests.ConnectionError("refused")

    client = llm.LLMClient(llm.LLMSettings("http://x/v1", "m"), post=post, wake_seconds=0)
    with pytest.raises(llm.LLMAsleep, match=r"Cannot reach http://x/v1.*ConnectionError"):
        client.check()


class Clock:
    """Часы для тестов: время идёт только когда клиент «спит» между попытками."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_sleeping_server_is_woken_up_by_retries():
    import requests

    clock, waits = Clock(), []
    replies = [requests.ConnectTimeout("asleep"), FakeResponse(503), answer("OK")]

    def post(*args, **kwargs):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = llm.LLMClient(
        llm.LLMSettings("http://x/v1", "m"), post=post, sleep=clock.sleep, clock=clock
    )
    assert client.check(on_wait=waits.append) == "OK"
    assert waits == [0, llm.RETRY_SECONDS]  # человеку показывали, сколько уже ждём


def test_server_that_never_wakes_up_gives_up_after_the_limit():
    import requests

    clock, tries = Clock(), []

    def get(*args, **kwargs):
        tries.append(clock.now)
        raise requests.ConnectTimeout("asleep")

    client = llm.LLMClient(
        llm.LLMSettings("http://x/v1"), get=get, wake_seconds=60, sleep=clock.sleep, clock=clock
    )
    with pytest.raises(llm.LLMAsleep, match="didn't wake up in 1 min"):
        client.list_models()
    assert tries[-1] == 60
    assert len(tries) == 60 // llm.RETRY_SECONDS + 1


def test_rejected_key_is_not_retried():
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        return FakeResponse(401)

    client = llm.LLMClient(llm.LLMSettings("http://x/v1", "m"), post=post)
    with pytest.raises(llm.LLMError, match="rejected"):
        client.check()
    assert len(calls) == 1


def test_day_context_holds_the_facts_for_the_model():
    today = date(2026, 9, 30)
    late = Category("task:1", "fix login", project="Turkov", due=date(2026, 9, 28), custom=True)
    status = DayStatus(
        today,
        (
            CategoryStatus(Category("sport", "Sport"), True),
            CategoryStatus(late, False),
        ),
    )
    soon = Task("2", "report", project="Maga", due=date(2026, 10, 2), time="15:00")
    text = llm.day_context(status, [soon], "Wednesday 30 September 2026, 09:00")
    assert "- Sport (daily habit): done" in text
    assert "- fix login (Turkov, overdue by 2 days): not done" in text
    assert "- report (Maga, due Friday 02 October, in 2 days, at 15:00)" in text


# --- Google ---


def test_sheet_link_round_trip_and_validation():
    link = google.SheetLink("oauth", "abc", "C:/t.json", "https://x")
    assert google.SheetLink.from_dict(link.to_dict()) == link
    odd = {"mode": "ftp", "spreadsheet_id": "a", "key_file": "b"}
    assert google.SheetLink.from_dict(odd) is None
    assert google.SheetLink.from_dict(None) is None


def test_oauth_client_file_prefers_data_dir(tmp_path):
    assert google.oauth_client_file(tmp_path) in (None, *_packaged())
    own = tmp_path / google.OAUTH_CLIENT_NAME
    own.write_text("{}", encoding="utf-8")
    assert google.oauth_client_file(tmp_path) == own


def _packaged():
    packaged = Path(google.__file__).resolve().parents[1] / "assets" / google.OAUTH_CLIENT_NAME
    return (packaged,) if packaged.is_file() else ()


class FakeCreds:
    def to_json(self):
        return json.dumps({"token": "t", "refresh_token": "r"})


class FakeGspread:
    class exceptions:
        APIError = RuntimeError

    SpreadsheetNotFound = LookupError
    NoValidUrlKeyFound = ValueError

    def authorize(self, creds):
        return ("gc", creds)


def test_sign_in_saves_token_and_asks_only_for_own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(google, "_gspread", FakeGspread)
    client_file = tmp_path / "client.json"
    client_file.write_text('{"installed": {"client_id": "id"}}', encoding="utf-8")
    seen = {}

    def flow(config, scopes):
        seen.update(config=config, scopes=scopes)
        return FakeCreds()

    token = tmp_path / "data" / "google-token.json"
    gc = google.sign_in(client_file, token, flow=flow)
    assert gc[0] == "gc"
    assert seen["scopes"] == ["https://www.googleapis.com/auth/drive.file"]
    assert seen["config"]["installed"]["client_id"] == "id"
    assert json.loads(token.read_text(encoding="utf-8"))["refresh_token"] == "r"


def test_find_or_create_sheet(monkeypatch):
    monkeypatch.setattr(google, "_gspread", FakeGspread)

    class Book:
        def __init__(self, sheet_id):
            self.id, self.url = sheet_id, f"https://docs.google.com/spreadsheets/d/{sheet_id}"

    class GC:
        def __init__(self):
            self.created = []

        def openall(self, title):
            return [Book("old")] if self.created else []

        def create(self, title):
            self.created.append(title)
            return Book("new")

    gc = GC()
    assert google.find_or_create_sheet(gc) == ("new", "https://docs.google.com/spreadsheets/d/new")
    assert google.find_or_create_sheet(gc)[0] == "old"  # второй раз находит свою
    assert gc.created == ["cloDICK"]


# --- мастер в приложении ---


class FakeSync:
    status = "Sheet synced 09:00"
    needs_sign_in = False

    def __init__(self, link):
        self.link = link
        self.started = self.stopped = False
        self.requests = 0

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def request(self):
        self.requests += 1

    def pop_changed(self):
        return False


class FakeLLM:
    """Клиент модели без сети. На «сервере» сейчас SERVER_MODELS."""

    fail = False
    asleep = False  # сервер спит и не просыпается
    SERVER_MODELS = ("gemma-3-12b-it",)

    def __init__(self, settings, key=""):
        self.settings, self.key = settings, key

    @property
    def auto(self):
        return not self.settings.model

    def list_models(self, on_wait=None):
        return list(FakeLLM.SERVER_MODELS)

    def model_name(self):
        return self.settings.model or llm.pick_model(self.list_models())

    def _call(self, on_wait):
        if FakeLLM.asleep:
            on_wait(5)
            raise llm.LLMAsleep("Cannot reach the box: it didn't wake up")
        if FakeLLM.fail:
            raise llm.LLMError("Cannot reach the box")

    def check(self, on_wait=None):
        self._call(on_wait)
        return "OK"

    def chat(self, system, user, max_tokens=300, on_wait=None):
        self._call(on_wait)
        return "Start with the overdue login fix, then the report."


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def setup_world(qapp, config, repo, tmp_path):
    FakeLLM.fail = False
    FakeLLM.asleep = False
    keys = {}
    signed = {}

    def sign_in(client_file, token, scopes=None):
        signed["token"] = token
        signed["scopes"] = scopes
        return "gc"

    env = SetupEnv(
        data_dir=tmp_path,
        oauth_client=tmp_path / "client.json",
        sign_in=sign_in,
        reconnect=lambda link, client: signed.setdefault("reconnected", []).append(link),
        find_or_create=lambda gc: ("sheet123", "https://docs.google.com/spreadsheets/d/sheet123"),
        authorize=lambda link: ("svc", link.key_file),
        open_link=lambda gc, link: ("svc456", link),
        llm_client=FakeLLM,
        load_key=lambda: keys.get("llm", ""),
        save_key=lambda key: keys.__setitem__("llm", key),
    )
    syncs = []

    def factory(link):
        syncs.append(FakeSync(link))
        return syncs[-1]

    state = StateStore(repo.conn)
    state.set("move_breaks", False)
    clock = lambda: datetime(2026, 9, 30, 9, 0)  # noqa: E731
    desktop = DesktopApp(
        qapp, config, Tracker(config, repo, clock=clock), state, ram_reader=lambda: 42,
        clock=clock, sync_factory=factory, setup_env=env,
    )  # fmt: skip
    desktop.inline_jobs = True
    desktop.start()
    yield desktop, env, syncs, keys, signed
    for window in (desktop.pet, desktop.bubble, desktop.checklist, desktop.setup):
        if window is not None:
            window.close()
            window.deleteLater()
    qapp.processEvents()


def test_whole_first_run_with_google_sign_in_and_a_model(setup_world):
    desktop, env, syncs, keys, signed = setup_world
    assert not desktop._state.get("onboarding_done", False)
    desktop.open_setup()
    dialog = desktop.setup
    assert dialog.isVisible()
    assert dialog.pages.currentIndex() == HELLO
    assert {"raccoon", "mouse", "penguin"} <= set(dialog.pick_buttons)

    dialog.pick_buttons["penguin"].click()
    assert desktop.character.id == "penguin"

    dialog.hello_next.click()
    assert dialog.pages.currentIndex() == SHEET
    assert dialog.google_button.isVisible()
    dialog.google_button.click()
    assert signed["token"] == env.data_dir / "google-token.json"
    assert desktop._state.get("sheet_link")["spreadsheet_id"] == "sheet123"
    assert syncs[0].started and syncs[0].requests == 1
    assert desktop.sync is syncs[0]
    assert desktop._sync_action.isEnabled()
    assert "Connected" in dialog.sheet_status.text()
    assert dialog.sheet_next.isVisible()

    dialog.sheet_next.click()
    assert dialog.pages.currentIndex() == MODEL
    dialog.llm_url.setText("http://box:8000/v1/")
    dialog.llm_key.setText("secret")  # модель не указываем: пусть следует за сервером
    dialog.llm_check.click()
    assert "gemma-3-12b-it answered: OK" in dialog.llm_status.text()
    assert "I'll follow" in dialog.llm_status.text()
    assert dialog.llm_model.count() == 1  # список моделей с сервера
    assert dialog.llm_model.currentText() == ""  # но не закреплена
    assert desktop._state.get("llm") is None  # проверка ещё не сохраняет

    dialog.llm_save.click()
    assert desktop._state.get("llm") == {"base_url": "http://box:8000/v1", "model": ""}
    assert keys["llm"] == "secret"
    assert dialog.pages.currentIndex() == DONE

    dialog.finish_button.click()
    assert desktop._state.get("onboarding_done") is True
    assert not dialog.isVisible()
    assert desktop.bubble.isVisible()


def test_service_account_path_and_errors(setup_world):
    desktop, env, syncs, _, _ = setup_world
    desktop.open_setup()
    dialog = desktop.setup
    dialog.show_page(SHEET)
    dialog.service_toggle.click()
    dialog.service_button.click()
    assert "Choose the file" in dialog.sheet_status.text()

    def broken(gc, link):
        raise google.SheetsError("No access. Share the sheet with the service account.")

    env.open_link = broken
    key = env.data_dir / "bot.json"
    key.write_text(json.dumps({"type": "service_account", "client_email": "bot@x"}), "utf-8")
    dialog.key_path.setText(str(key))
    dialog.sheet_link.setText("https://docs.google.com/spreadsheets/d/svc456/edit")
    dialog.service_button.click()
    assert "No access" in dialog.sheet_status.text()
    assert dialog.service_button.isEnabled()
    assert syncs == []

    env.open_link = lambda gc, link: ("svc456", link)
    dialog.service_button.click()
    link = desktop._state.get("sheet_link")
    assert (link["mode"], link["spreadsheet_id"], link["key_file"]) == (
        "service",
        "svc456",
        str(key),
    )


def test_google_button_hidden_without_oauth_client(setup_world):
    desktop, env, _, _, _ = setup_world
    env.oauth_client = None
    desktop.open_setup()
    desktop.setup.show_page(SHEET)
    assert not desktop.setup.google_button.isVisibleTo(desktop.setup)
    assert desktop.setup.no_google.isVisibleTo(desktop.setup)


def test_model_errors_are_shown_and_nothing_is_saved(setup_world):
    desktop, _, _, keys, _ = setup_world
    FakeLLM.fail = True
    desktop.open_setup()
    dialog = desktop.setup
    dialog.show_page(MODEL)
    dialog.llm_save.click()
    assert "Fill in the address" in dialog.llm_status.text()
    dialog.llm_url.setText("http://box/v1")
    dialog.llm_model.setEditText("gemma")
    dialog.llm_save.click()
    assert "Cannot reach the box" in dialog.llm_status.text()
    assert desktop._state.get("llm") is None
    assert keys == {}


def test_sleeping_server_check_shows_waiting_and_save_still_keeps_it(setup_world):
    desktop, _, _, keys, _ = setup_world
    FakeLLM.asleep = True
    shown = []
    desktop.open_setup()
    dialog = desktop.setup
    real = dialog.set_llm_status
    dialog.set_llm_status = lambda text, ok=None: (shown.append(text), real(text, ok))
    dialog.show_page(MODEL)
    dialog.llm_url.setText("https://box/v1")
    dialog.llm_key.setText("secret")

    dialog.llm_check.click()
    assert any("waking it up… 5 s" in text for text in shown)
    assert "didn't wake up" in shown[-1]
    assert desktop._state.get("llm") is None

    dialog.llm_save.click()  # спит — не значит «неверно»: сохраняем
    assert "still asleep" in shown[-1]
    assert desktop._state.get("llm") == {"base_url": "https://box/v1", "model": ""}
    assert keys["llm"] == "secret"
    assert desktop._llm is not None

    desktop.plan_my_day()  # модель недоступна: короткая строка из кода
    assert desktop.bubble.text == "Now: Sport. 2 more today."


def test_plan_my_day_says_it_waits_for_a_sleeping_model(setup_world):
    desktop, _, _, _, _ = setup_world
    desktop._state.set("llm", {"base_url": "http://box/v1", "model": ""})
    desktop._llm = FakeLLM(llm.LLMSettings("http://box/v1"))
    said = []
    desktop.say = lambda text, *args, **kwargs: said.append(text)
    FakeLLM.asleep = True
    desktop.plan_my_day()
    assert said[:2] == ["Let me think…", "The model is waking up, give me a minute…"]


def test_plan_my_day_uses_the_model_and_falls_back(setup_world):
    desktop, _, _, _, _ = setup_world
    desktop.plan_my_day()  # без модели: одна строка из кода
    assert desktop.bubble.text == "Now: Sport. 2 more today."

    desktop._llm = FakeLLM(llm.LLMSettings("http://box/v1", "gemma"))
    desktop.plan_my_day()  # из меню: короткая фраза модели
    assert desktop.bubble.text == "Start with the overdue login fix, then the report."

    calls = []
    desktop._llm.chat = lambda *a, **k: calls.append(1) or "x"
    desktop.bubble.hide()
    desktop._greet()  # сам клодик модель не зовёт: строка из кода, без списка дел
    assert desktop.bubble.text == "Now: Sport. 2 more today." and not calls

    desktop._llm.chat = lambda *a, **k: "Очень длинный пересказ всего дня. " * 10
    desktop.plan_my_day()  # модель разговорилась: вместо простыни строка из кода
    assert desktop.bubble.text == "Now: Sport. 2 more today."


def test_saved_settings_come_back_after_restart(setup_world, qapp, config, repo):
    desktop, env, _, keys, _ = setup_world
    desktop._state.set("llm", {"base_url": "http://box/v1", "model": "gemma"})
    keys["llm"] = "secret"
    again = DesktopApp(
        qapp, config, Tracker(config, repo), desktop._state, ram_reader=lambda: 1, setup_env=env
    )
    assert again._llm.settings.model == "gemma"
    assert again._llm.key == "secret"
    again.open_setup()
    assert again.setup.llm_model.currentText() == "gemma"
    for window in (again.pet, again.bubble, again.checklist, again.setup):
        window.close()


# --- помощник входа через Google ---

DESKTOP_CLIENT = {"installed": {"client_id": "id.apps.googleusercontent.com", "client_secret": "s"}}


def test_oauth_client_file_is_checked_in_plain_words(tmp_path):
    good = tmp_path / "client_secret_1.json"
    good.write_text(json.dumps(DESKTOP_CLIENT), encoding="utf-8")
    assert google.check_oauth_client(good)["installed"]["client_id"]

    cases = {
        "web.json": ({"web": {"client_id": "x"}}, "for a website"),
        "svc.json": ({"type": "service_account", "client_email": "a@b"}, "service account key"),
        "other.json": ({"hello": 1}, "not an OAuth client"),
    }
    for name, (data, message) in cases.items():
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(google.SheetsError, match=message):
            google.check_oauth_client(path)
    junk = tmp_path / "junk.json"
    junk.write_text("not json", encoding="utf-8")
    with pytest.raises(google.SheetsError, match="Download it again"):
        google.check_oauth_client(junk)


def test_newest_download_is_found(tmp_path):
    import os
    import time

    assert google.find_downloaded_client(tmp_path) is None
    assert google.find_downloaded_client(tmp_path / "missing") is None
    old, new = tmp_path / "client_secret_old.json", tmp_path / "client_secret_new.json"
    for path in (old, new):
        path.write_text("{}", encoding="utf-8")
    past = time.time() - 3600
    os.utime(old, (past, past))
    (tmp_path / "notes.json").write_text("{}", encoding="utf-8")
    assert google.find_downloaded_client(tmp_path) == new


def test_guide_walks_a_beginner_to_the_sign_in_button(setup_world, tmp_path):
    desktop, env, _, _, _ = setup_world
    env.oauth_client = None
    opened = []
    env.open_url = opened.append
    env.downloads = tmp_path / "Downloads"
    env.downloads.mkdir()
    desktop.open_setup()
    dialog = desktop.setup
    dialog.show_page(SHEET)
    assert not dialog.google_button.isVisibleTo(dialog)
    assert dialog.guide_button.isVisibleTo(dialog)

    dialog.guide_button.click()
    assert dialog.pages.currentIndex() == GUIDE
    for button in dialog.guide_open:
        button.click()
    assert len(opened) == 7
    assert all(url.startswith("https://console.") for url in opened)

    dialog.copy_scope.click()
    assert QApplication.clipboard().text() == "https://www.googleapis.com/auth/drive.file"

    dialog.find_client.click()
    assert "couldn't find it" in dialog.guide_status.text()

    wrong = env.downloads / "client_secret_web.json"
    wrong.write_text(json.dumps({"web": {"client_id": "x"}}), encoding="utf-8")
    dialog.find_client.click()
    assert "for a website" in dialog.guide_status.text()

    right = env.downloads / "client_secret_desktop.json"
    right.write_text(json.dumps(DESKTOP_CLIENT), encoding="utf-8")
    import os
    import time

    later = time.time() + 5
    os.utime(right, (later, later))
    dialog.find_client.click()
    installed = env.data_dir / "google-oauth-client.json"
    assert json.loads(installed.read_text(encoding="utf-8")) == DESKTOP_CLIENT
    assert env.oauth_client == installed
    assert dialog.pages.currentIndex() == SHEET
    assert dialog.google_button.isVisibleTo(dialog)
    assert "Sign in with Google" in dialog.sheet_status.text()


def test_tall_page_stays_on_screen_and_window_can_be_dragged(setup_world):
    from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QMouseEvent

    desktop, _, _, _, _ = setup_world
    desktop.open_setup()
    dialog = desktop.setup
    screen = QRect(0, 0, 1200, 700)
    # Персонаж у самого низа экрана, как на панели задач.
    dialog.open_near(QRect(1000, 620, 84, 78), screen)
    dialog.show_page(GUIDE)
    assert screen.contains(dialog.geometry()), dialog.geometry()
    assert dialog.find_client.isVisibleTo(dialog)

    def mouse(kind, point):
        glob = QPointF(point)
        local = QPointF(dialog.mapFromGlobal(point))
        event = QMouseEvent(
            kind, local, glob, Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )  # fmt: skip
        QApplication.sendEvent(dialog, event)

    start = dialog.pos() + QPoint(40, 5)
    mouse(QEvent.Type.MouseButtonPress, start)
    mouse(QEvent.Type.MouseMove, start + QPoint(-300, 0))
    mouse(QEvent.Type.MouseButtonRelease, start + QPoint(-300, 0))
    moved = dialog.pos()
    dialog.show_page(SHEET)  # после переноса окно остаётся, где его поставили
    assert dialog.pos().x() == moved.x()
    assert screen.contains(dialog.geometry())


def test_close_button_hides_setup_and_it_does_not_come_back_by_itself(setup_world):
    desktop, _, _, _, _ = setup_world
    desktop.open_setup()
    desktop.setup.close_button.click()
    assert not desktop.setup.isVisible()
    assert desktop._state.get("onboarding_done") is True


def test_own_file_field_understands_every_google_file(setup_world):
    desktop, env, _, _, signed = setup_world
    env.oauth_client = None
    desktop.open_setup()
    dialog = desktop.setup
    dialog.show_page(SHEET)
    dialog.sheet_link.setText("https://docs.google.com/spreadsheets/d/mine/edit")

    def choose(name, data):
        path = env.data_dir / name
        path.write_text(json.dumps(data), encoding="utf-8")
        dialog.key_path.setText(str(path))
        dialog.service_button.click()
        return dialog.sheet_status.text()

    assert "for a website" in choose("web.json", {"web": {"client_id": "x"}})
    assert "not a Google key" in choose("junk.json", {"hello": 1})
    assert desktop._state.get("sheet_link") is None

    # Свой клиент из Google Cloud и ссылка: вход с правами на таблицы, та самая таблица.
    choose("client_secret_x.json", DESKTOP_CLIENT)
    assert env.oauth_client == env.data_dir / "google-oauth-client.json"
    assert signed["scopes"] == google.SHEETS_SCOPES
    link = desktop._state.get("sheet_link")
    token = env.data_dir / "google-token.json"
    assert (link["mode"], link["spreadsheet_id"], link["key_file"]) == (
        "oauth",
        "svc456",
        str(token),
    )
    assert "Connected" in dialog.sheet_status.text()

    # Готовый токен с правами на таблицы: подключить существующую таблицу по ссылке.
    token = {"client_id": "c", "client_secret": "s", "refresh_token": "r",
             "scopes": ["https://www.googleapis.com/auth/spreadsheets"]}  # fmt: skip
    choose("google_token.json", token)
    link = desktop._state.get("sheet_link")
    imported = env.data_dir / "google-token-imported.json"
    assert (link["mode"], link["key_file"]) == ("oauth", str(imported))
    assert json.loads(imported.read_text(encoding="utf-8"))["refresh_token"] == "r"


def test_key_kinds(tmp_path):
    cases = {
        google.SERVICE_ACCOUNT: {"type": "service_account", "client_email": "a@b"},
        google.OAUTH_CLIENT: DESKTOP_CLIENT,
        google.WEB_CLIENT: {"web": {"client_id": "x"}},
        google.TOKEN: {"client_id": "c", "refresh_token": "r"},
        google.UNKNOWN: [1, 2],
    }
    for kind, data in cases.items():
        path = tmp_path / f"{kind}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        assert google.key_kind(path) == kind
    assert google.key_kind(tmp_path / "missing.json") == google.UNKNOWN


# --- модель следует за сервером ---


class FakeServer:
    """vLLM в памяти: отдаёт список моделей и отвечает, только если модель та, что загружена."""

    def __init__(self, model):
        self.model = model
        self.lists = 0

    def get(self, url, headers, timeout):
        self.lists += 1
        return FakeResponse(payload={"data": [{"id": "bge-embed"}, {"id": self.model}]})

    def post(self, url, json, headers, timeout):
        if json["model"] != self.model:
            return FakeResponse(404, text=f"The model `{json['model']}` does not exist.")
        return answer(f"hi from {self.model}")


def test_auto_model_follows_the_server_when_it_changes():
    server = FakeServer("gemma-3-12b-it")
    client = llm.LLMClient(llm.LLMSettings("http://box/v1"), post=server.post, get=server.get)
    assert client.auto
    assert client.chat("s", "u") == "hi from gemma-3-12b-it"
    assert client.chat("s", "u") == "hi from gemma-3-12b-it"
    assert server.lists == 1  # список спрашиваем один раз, а не перед каждым вопросом

    server.model = "qwen3-14b"  # на сервере сменили модель
    assert client.chat("s", "u") == "hi from qwen3-14b"
    assert server.lists == 2


def test_pinned_model_explains_when_it_is_gone():
    server = FakeServer("qwen3-14b")
    settings = llm.LLMSettings("http://box/v1", "gemma-3-12b-it")
    client = llm.LLMClient(settings, post=server.post, get=server.get)
    with pytest.raises(llm.LLMError, match="Clear the model field"):
        client.chat("s", "u")


def test_pick_model_skips_embedding_models():
    assert llm.pick_model(["bge-m3", "text-embed-3", "gemma-3-12b-it"]) == "gemma-3-12b-it"
    assert llm.pick_model(["only-embed"]) == "only-embed"


def test_old_settings_without_model_still_load():
    assert llm.LLMSettings.from_dict({"base_url": "http://box/v1/"}).model == ""
    assert llm.LLMSettings.from_dict({"model": "x"}) is None


# --- Google отозвал вход ---


class TokenCreds:
    def __init__(self, text):
        self.text = text

    def to_json(self):
        return self.text


def test_reconnect_repeats_the_old_sign_in(tmp_path):
    token = tmp_path / "token.json"
    token.write_text(json.dumps({
        "client_id": "id-1", "client_secret": "sec", "refresh_token": "dead",
        "scopes": ["https://www.googleapis.com/auth/spreadsheets"], "account": "me@x.com",
    }), encoding="utf-8")  # fmt: skip
    seen = {}

    def flow(config, scopes):
        seen.update(config=config, scopes=scopes)
        return TokenCreds('{"refresh_token": "fresh"}')

    google.reconnect(google.SheetLink("oauth", "s1", str(token)), None, flow)
    assert seen["config"]["installed"]["client_id"] == "id-1"
    assert seen["scopes"] == ["https://www.googleapis.com/auth/spreadsheets"]  # права те же
    assert json.loads(token.read_text(encoding="utf-8")) == {"refresh_token": "fresh"}


def test_reconnect_without_old_token_uses_the_app_client(tmp_path):
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "app"}}), encoding="utf-8")
    seen = {}

    def flow(config, scopes):
        seen.update(config=config, scopes=scopes)
        return TokenCreds("{}")

    link = google.SheetLink("oauth", "s1", str(tmp_path / "gone.json"))
    google.reconnect(link, client, flow)
    assert seen["config"]["installed"]["client_id"] == "app"
    assert seen["scopes"] == google.OAUTH_SCOPES
    with pytest.raises(google.SheetsError, match="sign in again"):
        google.reconnect(link, None, flow)
    with pytest.raises(google.SheetsError, match="new key"):
        google.reconnect(google.SheetLink("service", "s1", "key.json"), client, flow)


def test_expired_access_is_told_apart_from_network_trouble():
    from google.auth.exceptions import RefreshError

    assert google.access_expired(RefreshError("invalid_grant: Token has been expired"))
    assert google.access_expired(google.AccessExpired("gone"))
    flaky = RefreshError("server busy", retryable=True)
    assert not google.access_expired(flaky)
    assert not google.access_expired(ConnectionError("offline"))


def test_expired_access_opens_reconnect_once_and_reconnect_brings_sync_back(setup_world):
    desktop, _, syncs, _, signed = setup_world
    link = google.SheetLink("oauth", "sheet123", "token.json")
    desktop.connect_sheet(link)
    assert desktop._reconnect_action.isEnabled()
    old = syncs[-1]

    old.needs_sign_in = True
    desktop._check_access()
    dialog = desktop.setup
    assert dialog.isVisible() and dialog.pages.currentIndex() == RECONNECT
    dialog.hide()
    desktop._check_access()  # уже предлагали: не открываться каждую минуту
    assert not dialog.isVisible()

    dialog.show()
    dialog.reconnect_button.click()
    assert signed["reconnected"] == [link]
    assert old.stopped and syncs[-1] is not old and syncs[-1].started
    assert not dialog.isVisible()
    assert desktop.bubble.text.startswith("Access is back")

    syncs[-1].needs_sign_in = True  # доступ пропал снова — снова предложить
    desktop._check_access()
    assert dialog.isVisible()


def test_service_key_link_cannot_reconnect_and_goes_to_the_key_field(setup_world):
    desktop, _, _, _, _ = setup_world
    desktop.connect_sheet(google.SheetLink("service", "s1", "key.json"))
    assert not desktop._reconnect_action.isEnabled()
    desktop.open_reconnect()
    assert desktop.setup.pages.currentIndex() == SHEET
    assert "new one" in desktop.setup.sheet_status.text()
