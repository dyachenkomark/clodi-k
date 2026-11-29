"""Модель для анализа через OpenAI-совместимый API: vLLM, Ollama, LM Studio и облака.

Адрес и имя модели лежат в состоянии интерфейса, ключ — в защищённом хранилище системы
(Диспетчер учётных данных Windows, Связка ключей macOS). Модели доверяем только текст:
сводки и советы по готовым данным. Даты и числа считает код.
"""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass
from datetime import date

import requests

from clodick.core.models import DayStatus, Task

log = logging.getLogger(__name__)

KEYRING_SERVICE = "cloDICK"
KEYRING_USER = "llm-api-key"
# Соединиться — быстро; а ответ модель после пробуждения может готовить долго.
TIMEOUT = (15, 180)
# Свой сервер может спать. Пока просыпается, он не принимает соединение или прокси
# отвечает 502/503/504. Столько ждём, повторяя попытку раз в RETRY_SECONDS.
WAKE_SECONDS = 300
RETRY_SECONDS = 5
WAKING_CODES = (502, 503, 504)


class LLMError(Exception):
    """Модель недоступна или ответила не так. Текст понятен человеку."""


class LLMAsleep(LLMError):
    """Сервер не ответил и за время ожидания не проснулся. Ключ и адрес при этом не проверены."""


class ModelGone(LLMError):
    """Сервер не знает такой модели: её сменили или выгрузили."""


@dataclass(frozen=True)
class LLMSettings:
    base_url: str
    # Пусто — «какая модель сейчас на сервере»: спросить у него и следовать за сменой.
    model: str = ""

    def to_dict(self) -> dict:
        return {"base_url": self.base_url, "model": self.model}

    @classmethod
    def from_dict(cls, data: dict | None) -> LLMSettings | None:
        if not data or not data.get("base_url"):
            return None
        return cls(normalize_url(data["base_url"]), (data.get("model") or "").strip())


def normalize_url(url: str) -> str:
    """Адрес API без хвоста /chat/completions и без слэша в конце."""
    url = url.strip().rstrip("/")
    for tail in ("/chat/completions", "/completions"):
        url = url.removesuffix(tail)
    return url


def load_key() -> str:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, KEYRING_USER) or ""
    except Exception:  # нет хранилища ключей в системе
        log.warning("хранилище ключей недоступно, ключ модели не прочитан")
        return ""


def save_key(key: str) -> None:
    import keyring

    if key:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, key)
    else:
        with contextlib.suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)


class LLMClient:
    def __init__(
        self,
        settings: LLMSettings,
        api_key: str = "",
        post=requests.post,
        get=requests.get,
        *,
        wake_seconds: float = WAKE_SECONDS,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self.settings = settings
        self._key = api_key
        self._post = post
        self._get = get
        self._wake_seconds = wake_seconds
        self._sleep = sleep
        self._clock = clock
        # Модель, которую сервер отдаёт сейчас, если в настройках она не закреплена.
        self._resolved: str | None = None

    @property
    def auto(self) -> bool:
        return not self.settings.model

    def model_name(self, refresh: bool = False, on_wait=None) -> str:
        """Имя модели для запроса: закреплённое или то, что сейчас стоит на сервере."""
        if self.settings.model:
            return self.settings.model
        if refresh or self._resolved is None:
            models = self.list_models(on_wait)
            if not models:
                raise LLMError("The server has no models loaded.")
            self._resolved = pick_model(models)
        return self._resolved

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        return headers

    def _send(self, send, url: str, on_wait=None, **kwargs):
        """Запрос с терпением: спящий сервер будим повторами, пока не выйдет wake_seconds.

        on_wait(секунды) зовётся перед каждой новой попыткой — показать человеку, что ждём.
        """
        start = self._clock()
        while True:
            try:
                response = send(url, headers=self._headers(), timeout=TIMEOUT, **kwargs)
            except requests.RequestException as exc:
                problem = type(exc).__name__
            else:
                if response.status_code not in WAKING_CODES:
                    return response
                problem = f"HTTP {response.status_code}"
            waited = self._clock() - start
            if waited >= self._wake_seconds:
                minutes = f" in {self._wake_seconds / 60:g} min" if self._wake_seconds else ""
                raise LLMAsleep(
                    f"Cannot reach {self.settings.base_url}: it didn't wake up{minutes} "
                    f"({problem}). Try again later."
                )
            log.info("сервер модели не отвечает (%s), ждём %.0f с", problem, waited)
            if on_wait is not None:
                on_wait(int(waited))
            self._sleep(RETRY_SECONDS)

    def list_models(self, on_wait=None) -> list[str]:
        """Какие модели есть на сервере: GET /models, так умеют vLLM, Ollama и LM Studio."""
        response = self._send(self._get, f"{self.settings.base_url}/models", on_wait)
        if response.status_code in (401, 403):
            raise LLMError("The API key was rejected.")
        if response.status_code >= 400:
            raise LLMError(
                "The server did not list its models. Check the address "
                "(usually it ends with /v1) or type the model name yourself."
            )
        try:
            return [item["id"] for item in response.json()["data"] if item.get("id")]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError("The server answered, but not with a list of models.") from exc

    def chat(self, system: str, user: str, max_tokens: int = 300, on_wait=None) -> str:
        try:
            return self._chat(self.model_name(on_wait=on_wait), system, user, max_tokens, on_wait)
        except ModelGone:
            if not self.auto:
                raise LLMError(
                    f"The server has no model {self.settings.model}. "
                    "Clear the model field in Setup, and I'll follow the server."
                ) from None
            # На сервере сменили модель: перечитать список и повторить один раз.
            model = self.model_name(refresh=True, on_wait=on_wait)
            return self._chat(model, system, user, max_tokens, on_wait)

    def _chat(self, model: str, system: str, user: str, max_tokens: int, on_wait=None) -> str:
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": 0.4,
        }
        url = f"{self.settings.base_url}/chat/completions"
        response = self._send(self._post, url, on_wait, json=body)
        if response.status_code in (401, 403):
            raise LLMError("The API key was rejected.")
        if response.status_code in (400, 404) and "model" in response.text.casefold():
            raise ModelGone(model)  # vLLM: «The model `x` does not exist.»
        if response.status_code == 404:
            raise LLMError("Not found. Check the address: usually it ends with /v1.")
        if response.status_code >= 400:
            raise LLMError(f"The API answered {response.status_code}: {response.text[:200]}")
        try:
            text = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("The answer is not in the OpenAI chat format.") from exc
        return strip_thinking(text or "").strip()

    def check(self, on_wait=None) -> str:
        """Проверка подключения: короткий ответ модели."""
        return self.chat(
            "You are a connection test.", "Reply with the single word: OK", 10, on_wait
        )


def pick_model(models: list[str]) -> str:
    """Какую модель взять, если человек не выбрал: первую, что годится для чата.

    Модели для эмбеддингов, переранжирования и распознавания речи отвечать текстом
    не умеют, их пропускаем.
    """
    skip = ("embed", "rerank", "whisper", "tts", "clip", "bge", "e5-")
    usable = [m for m in models if not any(word in m.casefold() for word in skip)]
    return (usable or models)[0]


def strip_thinking(text: str) -> str:
    """Некоторые модели сначала думают вслух в <think>…</think>: это не для пузыря."""
    while "<think>" in text and "</think>" in text:
        start, end = text.index("<think>"), text.index("</think>") + len("</think>")
        text = text[:start] + text[end:]
    return text


PLAN_SYSTEM = (
    "You are a small friendly desktop pet and personal assistant. "
    "Never introduce yourself and never say your name. "
    "Reply in the language the task titles are written in. "
    "Give a short plan for today: 2-4 sentences, no lists, no markdown. "
    "If the facts hold a section 'Plan for today', retell only that plan in its order, "
    "skip what is done and say what is left; if a topic has no marks for days, say that "
    "'no marks' does not prove no work was done. "
    "Otherwise mention overdue items first, then today's deadlines, then one thing from the "
    "next days if it needs a start. Be warm and concrete. Never invent tasks or dates."
)


def day_context(
    status: DayStatus, open_tasks: list[Task], now_text: str, plan: list[str] | None = None
) -> str:
    """Факты для модели: всё посчитано кодом, модель только пересказывает."""
    lines = [f"Now: {now_text}."]
    if plan:
        lines += ["Plan for today, already chosen:", *plan]
    lines.append("Today's checklist:")
    for item in status.items:
        mark = "done" if item.done else "not done"
        lines.append(f"- {item.category.title} ({_describe(item.category, status.day)}): {mark}")
        for note in item.notes:
            lines.append(f"  note: {note.text}")
    later = [t for t in open_tasks if t.due and t.due > status.day]
    if later:
        lines.append("Coming up:")
        for task in later[:8]:
            lines.append(f"- {task.title} ({_describe(task, status.day)})")
    return "\n".join(lines)


def _describe(item, today: date) -> str:
    parts = [item.project] if getattr(item, "project", "") else []
    due = getattr(item, "due", None)
    if due is not None:
        delta = (due - today).days
        if delta < 0:
            parts.append(f"overdue by {-delta} days")
        elif delta == 0:
            parts.append("due today")
        else:
            parts.append(f"due {due:%A %d %B}, in {delta} days")
    if getattr(item, "time", ""):
        parts.append(f"at {item.time}")
    if getattr(item, "daily", False) and due is None:
        parts.append("daily habit")
    return ", ".join(parts) or "no deadline"


def plan_day(
    client: LLMClient,
    status: DayStatus,
    open_tasks: list[Task],
    now_text: str,
    on_wait=None,
    plan: list[str] | None = None,
) -> str:
    return client.chat(PLAN_SYSTEM, day_context(status, open_tasks, now_text, plan), 220, on_wait)
