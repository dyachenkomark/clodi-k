"""MCP-сервер клодика: Claude Code видит задачи и темы, заводит новые, записывает результаты.

Запуск (stdio): `python -m clodick.mcp_server`. Регистрация в Claude Code — docs/MCP.md.

Сервер работает с тем же кэшем, что и енот. Каждое изменение он отмечает в kv
(`external_change`): енот замечает это, обновляет чек-лист и отправляет правку в таблицу.
Задачу закрывает только по подтверждению человека: коммиты и файлы — не доказательство.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from clodick import paths
from clodick.config import load_config
from clodick.core import plan
from clodick.core.models import Category, Task
from clodick.core.tracker import Tracker
from clodick.logging_setup import setup_logging
from clodick.storage.db import connect
from clodick.storage.repository import CompletionRepository
from clodick.storage.state import EXTERNAL_CHANGE, StateStore

log = logging.getLogger(__name__)

SOURCE = "claude"

INSTRUCTIONS = """\
cloDICK is the user's personal task list: a desktop pet with a checklist, topics
(projects like Turkov, Maga, Personal, Daily), deadlines and notes. It is synced to
the user's Google Sheet.

Use it to know what the user is working on and to keep the list honest:
- Look at today() or list_tasks(topic) when the user talks about their plans or a project.
- Call plan() when the user asks what to do now or what is left. It holds today's three items,
  and how long each topic with a share of time has had no marks. "No marks" is not proof of no
  work: a job can run without any tick here.
- Add tasks the user asks for with add_task. Quick syntax works: "maga: report by fri 15:00".
- Task titles are very short: 2-6 words, what to do, like "Ответить Борису", "Отчёт по сплитам".
  No context, reasons, names of chats or conditions in the title: put those into note.
  The note stays with the task as its details and shows up in today() and list_tasks().
- Topics are created by the user only. Never create one; if no topic fits, add without topic.
- Also add a task on your own, without being asked, when the conversation brings up something
  with real weight the user could forget: a meeting or event to prepare for (the task is the
  preparation, due before that date), a deadline, a promise to someone, a decision waiting on
  a person. Use the user's language, the right topic and the date if it is known. Check
  list_tasks first to avoid duplicates, then say in one line what you recorded.
- Do NOT record small things: steps of the work in progress, what you are about to do yourself
  in this session, passing ideas, anything already finished.
- When your work touches an open task, tell the user and offer to record a note (a result,
  what changed, what is left) with add_note.
- Mark a task done with complete ONLY after the user has confirmed it is done.
  Commits, files or your own judgement are not proof. Ask first.
Refer to items by their key (task:ab12cd34, sport) or by a unique part of the title.
"""


class Desk:
    """Действия над задачами для MCP. Ответы — короткий текст для модели."""

    def __init__(self, tracker: Tracker, state: StateStore) -> None:
        self._tracker = tracker
        self._state = state

    # --- чтение ---

    def today(self) -> str:
        status = self._tracker.status()
        lines = [f"Today {status.day:%a %d %b %Y}: {status.done_count}/{status.total} done."]
        lines += [self._line(i.category, status.day, i.done, i.notes) for i in status.items]
        if status.upcoming:
            lines.append("Soon:")
            lines += [self._line(i.category, status.day, i.done, i.notes) for i in status.upcoming]
        return "\n".join(lines)

    def list_tasks(self, topic: str = "") -> str:
        found = self._tracker.topic(topic) if topic else None
        if topic and found is None:
            return f"No topic «{topic}». Topics: {self._topic_names()}."
        today = self._tracker.today()
        tasks = [t for t in self._tracker._repo.tasks() if not t.done]
        if found is not None:
            tasks = [t for t in tasks if t.project.casefold() == found.name.casefold()]
        tasks.sort(key=lambda t: (t.daily, t.due is None, t.due or date.max))
        if not tasks:
            return f"No open tasks{f' in {found.name}' if found else ''}."
        return "\n".join(self._task_line(t, today) for t in tasks)

    def list_topics(self) -> str:
        topics = self._tracker.topics()
        if not topics:
            return "No topics yet."
        lines = []
        for topic in topics:
            line = f"- {topic.name}" + (" (every day)" if topic.daily else "")
            if topic.percent:
                line += f", {topic.percent}% of time"
            if topic.aliases:
                line += ", short names: " + ", ".join(topic.aliases)
            lines.append(line)
        return "\n".join(lines)

    def plan(self) -> str:
        items = plan.todays_plan(self._tracker, self._state)
        if not items:
            return "No plan for today: no deadlines, and no topic with a share of time is behind."
        lines = ["Today's plan:"]
        for item in items:
            where = f"{item.direction}, " if item.direction else ""
            key = f"{item.key} " if item.key else ""
            mark = "x" if item.done else " "
            lines.append(f"[{mark}] {key}«{item.title}» — {where}{item.why}")
        found = plan.directions(self._tracker)
        if found:
            lines.append("Shares of time:")
            lines += [f"- {d.name}: {d.percent}%, no marks for {d.idle_days}d" for d in found]
        return "\n".join(lines)

    # --- изменения ---

    def set_percent(self, topic: str, percent: int) -> str:
        found = self._tracker.topic(topic)
        if found is None:
            return f"No topic «{topic}». Topics: {self._topic_names()}."
        if not 0 <= percent <= 100:
            return "Not saved: percent must be between 0 and 100."
        self._tracker.update_topic(found.name, percent=percent)
        self._changed(f"{found.name}: {percent}% of time")
        return f"{found.name}: {percent}% of time."

    def add_task(self, text: str, topic: str = "", daily: bool = False, note: str = "") -> str:
        if topic and self._tracker.topic(topic) is None:
            return f"No topic «{topic}». Topics: {self._topic_names()}. Or add it without topic."
        try:
            task = self._tracker.add_from_text(text, daily, topic)
        except ValueError as exc:
            return f"Not added: {exc}."
        if note.strip():
            task = self._tracker.set_details(task.key, note)
        self._changed(f"Claude added «{task.title}»")
        return f"Added: {self._task_line(task, self._tracker.today())}"

    def add_note(self, item: str, text: str) -> str:
        key, error = self._resolve(item)
        if error:
            return error
        try:
            self._tracker.add_note(key, text, source=SOURCE)
        except ValueError as exc:
            return f"Not saved: {exc}."
        title = self._tracker.title_of(key)
        self._changed(f"Claude noted a result for «{title}»")
        return f"Note saved for «{title}» ({key})."

    def complete(self, item: str, note: str = "") -> str:
        key, error = self._resolve(item)
        if error:
            return error
        title = self._tracker.title_of(key)
        if not self._tracker.mark_done(key, source=SOURCE):
            return f"«{title}» is already done."
        if note.strip():
            self._tracker.add_note(key, note, source=SOURCE)
        self._changed(f"«{title}» is done")
        return f"Marked done: «{title}» ({key})."

    def reopen(self, item: str) -> str:
        key, error = self._resolve(item, include_done=True)
        if error:
            return error
        title = self._tracker.title_of(key)
        if not self._tracker.unmark(key):
            return f"«{title}» was not marked done."
        self._changed(f"«{title}» is open again")
        return f"Reopened: «{title}» ({key})."

    def move_task(self, item: str, topic: str) -> str:
        key, error = self._resolve(item)
        if error:
            return error
        found = self._tracker.topic(topic) if topic else None
        if topic and found is None:
            return f"No topic «{topic}». Topics: {self._topic_names()}."
        try:
            task = self._tracker.move_task(key, found.name if found else "")
        except KeyError:
            return f"«{item}» is a habit from the settings, it has no topic to change."
        self._changed(f"«{task.title}» moved to {task.project or 'no topic'}")
        return f"Moved «{task.title}» to {task.project or 'no topic'}."

    # --- внутреннее ---

    def _resolve(self, ref: str, include_done: bool = False) -> tuple[str, str]:
        """Ключ пункта по ключу или по части названия. Второе — текст ошибки."""
        ref = ref.strip()
        status = self._tracker.status()
        items = [i.category for i in (*status.items, *status.upcoming)]
        tasks = self._tracker._repo.tasks()
        candidates: dict[str, str] = {c.key: c.title for c in items}
        for task in tasks:
            if include_done or not task.done:
                candidates.setdefault(task.key, task.title)
        if ref in candidates:
            return ref, ""
        wanted = ref.casefold()
        exact = [k for k, title in candidates.items() if title.casefold() == wanted]
        found = exact or [k for k, title in candidates.items() if wanted in title.casefold()]
        if len(found) == 1:
            return found[0], ""
        if not found:
            return "", f"Nothing matches «{ref}». Call today() or list_tasks() to see the keys."
        options = "; ".join(f"{k} «{candidates[k]}»" for k in found[:8])
        return "", f"Several items match «{ref}»: {options}. Use the key."

    def _changed(self, text: str) -> None:
        log.info("MCP: %s", text)
        stamp = datetime.now().isoformat(timespec="seconds")
        self._state.set(EXTERNAL_CHANGE, {"at": stamp, "text": text})

    def _topic_names(self) -> str:
        return ", ".join(t.name for t in self._tracker.topics()) or "none yet"

    @staticmethod
    def _describe(item: Category | Task, today: date) -> str:
        parts = [item.project] if item.project else []
        if item.due is not None:
            delta = (item.due - today).days
            if delta < 0:
                parts.append(f"OVERDUE {-delta}d (was due {item.due:%a %d %b})")
            elif delta == 0:
                parts.append("due today")
            else:
                parts.append(f"due {item.due:%a %d %b}")
        if item.time:
            parts.append(f"at {item.time}")
        if item.daily:
            parts.append("every day")
        return ", ".join(parts)

    def _line(self, category: Category, today: date, done: bool, notes=()) -> str:
        info = self._describe(category, today)
        line = f"[{'x' if done else ' '}] {category.key} «{category.title}»"
        line += f" — {info}" if info else ""
        if category.details:
            line += f"\n      details: {category.details}"
        for note in notes:
            line += f"\n      note: {note.text}"
        return line

    def _task_line(self, task: Task, today: date) -> str:
        info = self._describe(task, today)
        line = f"{task.key} «{task.title}»" + (f" — {info}" if info else "")
        return line + (f"\n      details: {task.note}" if task.note else "")


def build_server(desk: Desk):
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("cloDICK", instructions=INSTRUCTIONS)

    @server.tool()
    def today() -> str:
        """Today's checklist: habits, daily tasks, overdue and today's tasks, and the next
        7 days. Each line has the item key, title, topic, deadline, done mark and notes."""
        return desk.today()

    @server.tool()
    def plan() -> str:
        """Today's plan: up to three items chosen from deadlines and topics behind their
        share of time, what is done and what is left. The same plan the pet shows."""
        return desk.plan()

    @server.tool()
    def set_percent(topic: str, percent: int) -> str:
        """Set the percent of the user's time for a topic, 0 removes it. The plan uses these."""
        return desk.set_percent(topic, percent)

    @server.tool()
    def list_tasks(topic: str = "") -> str:
        """All open tasks, any deadline, sorted by deadline. topic filters by a topic
        name like Maga; empty means every topic."""
        return desk.list_tasks(topic)

    @server.tool()
    def list_topics() -> str:
        """Topics (projects) the user groups tasks by, with their short names."""
        return desk.list_topics()

    @server.tool()
    def add_task(text: str, topic: str = "", daily: bool = False, note: str = "") -> str:
        """Add a task. text is a very short title (2-6 words) and may carry a topic,
        deadline and time: "maga: report by fri 15:00", "call bank tomorrow".
        topic is used when the text names none. daily=True repeats it every day.
        note holds the details that stay with the task: who, why, links, conditions."""
        return desk.add_task(text, topic, daily, note)

    @server.tool()
    def add_note(item: str, text: str) -> str:
        """Record a result or comment on an item: what was done, numbers, what is left.
        item is a key (task:ab12cd34) or a unique part of the title."""
        return desk.add_note(item, text)

    @server.tool()
    def complete(item: str, note: str = "") -> str:
        """Mark an item done, optionally with a result note. Call it ONLY after the user
        has confirmed the task is done; never on your own judgement."""
        return desk.complete(item, note)

    @server.tool()
    def reopen(item: str) -> str:
        """Undo a done mark: the item is open again."""
        return desk.reopen(item)

    @server.tool()
    def move_task(item: str, topic: str) -> str:
        """Move a task to another topic. Empty topic removes it from its topic."""
        return desk.move_task(item, topic)

    return server


def main() -> None:
    # Свой файл лога: енот пишет в clodick.log, два процесса не делят один файл.
    setup_logging(paths.log_dir(), filename="mcp.log")
    config = load_config(paths.config_path())
    conn = connect(paths.db_path())
    try:
        desk = Desk(Tracker(config, CompletionRepository(conn)), StateStore(conn))
        log.info("MCP-сервер запущен")
        build_server(desk).run("stdio")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
