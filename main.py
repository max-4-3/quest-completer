import re
import shlex
import asyncio
from uuid import uuid4
from pathlib import Path
from datetime import datetime
from argparse import ArgumentParser
from typing import Awaitable, Callable
from dataclasses import dataclass, field, fields

import aiohttp
from pydotmap import DotMap

from consts import DATE_FORMAT, HEADERS, LOG_FORMAT, LOG_PATH, SUPER_PROPERTIES
from helpers import base64_encode, dump_json, get_logger, save_data
from logic import (
    Filters,
    Registrar,
    complete_quest,
    enroll_quest,
    get_json,
    get_quest_name,
    get_quest_progress,
    get_quest_rewards,
    get_quest_type,
    get_quests,
    get_quest_rewards_expires,
    get_quest_approx_duration,
    time_parse,
)
from logic.quests import get_orbs_balance
from ui import (
    Console,
    TaskID,
    Text,
    get_quest_progress_columns,
    make_progress,
    make_quests_table,
    ROUNDED,
)
from ui.helpers import make_text
from ui.tweener import ProgressTweener

logger = get_logger(__name__, LOG_PATH / "completer.log", LOG_FORMAT, DATE_FORMAT)

@dataclass(frozen=True)
class Config:
    verbose: bool = field(default=False, metadata={
        "alias": ("-v", "--verbose"),
        "doc": "increase verbosity of quest completions progress"
    })
    save_data: bool = field(default=False, metadata={
        "alias": ("-s", "--save-data"),
        "doc": "saves the data into a json file (user_info, quests (newer first)) and exit"
    })
    save_path: Path = field(default=Path("./saved"), metadata={
        "alias": ("-o", "--output"),
        "doc": "path to store the output json"
    })
    show_table: bool = field(default=False, metadata={
        "alias": ("-t", "--show-table"),
        "doc": "shows the quests as a table for current user and exit"
    })
    check: bool = field(default=False, metadata={
        "alias": ("-c", "--check"),
        "doc": "do not complete any quest just check status and enroll"
    })
    supported: bool = field(default=False, metadata={
        "alias": ("--supported",),
        "doc": "shows supported quest type"
    })
    worthy: bool = field(default=True, metadata={
        "alias": ("--worthy",),
        "doc": "only focous on worthy quests, ignore not worthy quests"
    })
    post_quest_completion: str = field(default="", metadata={
        "alias": ("--post_quest", "--pqe"),
        "doc": "command to run after each completed quest; stdin contains JSON { user, quest }"
    })


async def change_heartbeat_id(session: aiohttp.ClientSession):
    while True:
        await asyncio.sleep(30 * 60)

        new_heartbeat_id = str(uuid4())
        SUPER_PROPERTIES["client_heartbeat_session"] = new_heartbeat_id
        session.headers.update(
            {"X-Super-Properties": base64_encode(dump_json(SUPER_PROPERTIES))}
        )
        logger.debug("Changed heartbeat session id")


async def update_headers(session: aiohttp.ClientSession):
    raw_html = await (await session.get("/")).text()
    build_number_match = re.search(r""""BUILD_NUMBER":\s*"(\d+)""", raw_html)
    if build_number_match:
        SUPER_PROPERTIES["client_build_number"] = int(build_number_match.group(1))
    HEADERS["X-Super-Properties"] = base64_encode(dump_json(SUPER_PROPERTIES))

    session.headers.update(HEADERS)


async def run_post_quest(command: str, data: dict | list, log, timeout: int = 60) -> None:
    if not command or not data: return

    payload = dump_json(data)
    proc: asyncio.subprocess.Process | None = None

    try:
        proc = await asyncio.create_subprocess_exec(
            *shlex.split(command),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(payload), timeout=timeout)
    except asyncio.TimeoutError:
        if proc is not None:
            proc.kill()
            await proc.wait()

        log("[bold red]post-quest script timed out[/]")
        return
    except (OSError, ValueError) as e:  # not found, not executable, bad quoting
        log(f"[bold red]post-quest script failed to start:[/] {e}")
        return

    if proc.returncode != 0:
        output = (out or b"").decode(errors="replace").strip()
        log(f"[bold red]post-quest script exited {proc.returncode}[/] {output}")


def wait_for(seconds: float) -> Callable[[], Awaitable[object]]:
    async def _wait() -> None:
        await asyncio.sleep(seconds)
    return _wait


@dataclass
class State:
    me: DotMap
    quests: list[DotMap]
    balance: float | int

    config: Config
    console: Console
    session: aiohttp.ClientSession

    enroll_blocked: str | None = None
    access_blocked: str | None = None

    @staticmethod
    async def create(session: aiohttp.ClientSession, config: Config, console: Console):
        me = DotMap(await get_json(await session.get("users/@me")))
        balance = await get_orbs_balance(session)
        _, enroll_blocked, access_blocked = await get_quests(session)

        me["balance"] = balance

        return State(me=me, quests=list(_), balance=balance, config=config, session=session, console=console, enroll_blocked=enroll_blocked, access_blocked=access_blocked)

    @staticmethod
    def early_exit_config(config: Config) -> bool:
        if not config.supported:
            return False

        supported = set(map(lambda item: item[0], Registrar.all()))
        if not supported:
            print("No quests are supported!")
            return True

        print("Supported QuestType:")
        for sup in supported:
            print("   ", sup)

        return True

    @staticmethod
    def early_exit_state(state: "State") -> bool:
        if state.config.save_data:
            state.config.save_path.mkdir(exist_ok=True, parents=True)
            saved_as = save_data(
                {
                    "user": state.me,
                    "quests": sorted(
                        state.quests,
                        key=lambda quest: time_parse(quest.config.get("starts_at")),
                        reverse=True,
                    ),
                },
                state.config.save_path / f"{state.me.id}-{datetime.now().strftime('%d-%m-%Y_%M,%H,%S')}-quest-info.json",
            )
            try:
                print("Saved quest info in:", saved_as.relative_to(Path(".").expanduser().resolve()))
            except ValueError:
                print("Saved quest info in:", saved_as)

            return True

        if state.config.show_table:
            table = make_quests_table(
                sorted(
                    state.quests,
                    key=lambda x: (Filters.NotExpired(x), -get_quest_progress(x)[1]),
                ),
                title=f"{state.me.global_name or state.me.username}'s Quests",
                highlight=True,
                box=ROUNDED,
                show_lines=True,
            )

            state.console.print(table)
            return True

        return False

    async def refresh(self, me: bool, quests: bool) -> None:
        if me:
            self.me = DotMap(await get_json(await self.session.get("users/@me")))
            self.balance = await get_orbs_balance(self.session)
            self.me["balance"] = self.balance

        if quests:
            _, eb, ab = await get_quests(self.session)
            self.quests = list(_)
            self.enroll_blocked, self.access_blocked = eb, ab

    def __enter__(self) -> "State":
        # preperations
        return self

    def __exit__(self, *_) -> None:
        # post, nothing for now
        return

async def run(state: State):
    def log(*msgs: Text | str, important: bool = True):
        to_console, to_log = [], []

        for msg in msgs:
            if isinstance(msg, Text):
                to_log.append(msg.plain)
            else:
                to_log.append(msg)
                msg = Text.from_markup(msg)

            msg.truncate(progress.console.width, overflow="ellipsis")
            to_console.append(msg)

        logger.debug(to_log)
        if not (state.config.verbose or important):
            return

        state.console.print(*to_console, sep="\n")

    async def quest_complete_error(quest: DotMap, err: Exception) -> bool:
        if isinstance(err, aiohttp.ClientResponseError):
            log(f"Error on quest '{get_quest_name(quest)}': {err}")
            return True

        return False

    async def group_quest_exec(
        func: Callable[[DotMap], Awaitable[object]],
        quests: list[DotMap],
        *text_parts,
        delay: int = 0,
        on_done: Callable[[], Awaitable[object]] | None = None,
        should_raise: Callable[[DotMap, Exception], Awaitable[bool]] | None = None,
    ) -> int:
        if not (quests and func): return 0

        log(make_text(*text_parts))
        count = 0
        for quest in quests:
            try:
                if await func(quest) is not None: count += 1
                if delay > 0: await asyncio.sleep(delay)
            except Exception as e:
                if not (should_raise and await should_raise(quest, e)): raise e

        if on_done: await on_done()
        return count

    with make_progress(console=state.console) as progress:
        _background: set[asyncio.Task] = set()
        def fire_and_forget(coro) -> None:
            task = asyncio.create_task(coro)
            _background.add(task)
            task.add_done_callback(_background.discard)

        async def drain_background(timeout: float = 70) -> None:
            if _background:
                await asyncio.wait(_background, timeout=timeout)

        try:
            async with ProgressTweener(progress) as tweener:
                # current logged in user
                log(make_text(
                    f"Logged in as: [bold cyan]{state.me.global_name or state.me.username}[/]",
                    state.config.verbose and f"<{state.me.id}@{state.me.phone or state.me.email}>",
                    state.balance > 0 and f"[orbs: [cyan]{state.balance}[/]]",
                ))

                def updater(name: str, done: int, total: int, task_id: TaskID):
                    cap = max((state.console.width or 24) // 3 - 10, 0)

                    if len(name) > cap + 3:
                        description = name[:cap] + "..."
                    else:
                        description = name

                    tweener.push(task_id, description, done, total)

                async def wrapper_quest_complete(quest: DotMap):
                    task_id = progress.add_task(description="Initilizing...", total=None)

                    # Resets the spinner of global progress bar
                    progress.columns = get_quest_progress_columns()

                    try:
                        completed = await complete_quest(
                            quest,
                            state.session,
                            procCallback=lambda name, done, total: updater(
                                name, done, total, task_id
                            ),
                            log=lambda msg: log(
                                Text(
                                    msg,
                                    style="Quest completed" in msg
                                    and "green bold"
                                    or "white italic",
                                    justify="left",
                                    overflow="ellipsis",
                                    no_wrap=True,
                                ),
                                important=("Quest completed" in msg)
                                or ("Unknown Quest" in msg),
                            ),
                        )

                        if completed and state.config.post_quest_completion:
                            data = {
                                "user": state.me,
                                "quest": quest,
                            }
                            fire_and_forget(run_post_quest(state.config.post_quest_completion, data, log))
                    finally:
                        tweener.finish(task_id)

                enrolled = False
                retries, max_retries = 0, 2

                while True:
                    await state.refresh(False, enrolled)
                    if enrolled: enrolled = False

                    # split quests by their types
                    enrollabe_quests = list(filter(Filters.Enrollable, state.quests))
                    unclaimed_quests = list(filter(Filters.Claimable, state.quests))
                    uncompleted_quests = list(filter(Filters.Completeable, state.quests))

                    if unclaimed_quests:
                        # * [id] QuestName: [Reward1,Reward2,...] (until: <DATE>[@<TIME>])
                        async def _unclaimed_wrapper(quest: DotMap) -> None:
                            log(make_text(
                                "[bold yellow]*[/]",
                                f"[{quest.id}]",
                                f"[bold yellow]{get_quest_name(quest)}[/]:",
                                list(get_quest_rewards(quest)),
                                f"(until: {get_quest_rewards_expires(quest, False)})"
                            ))

                        await group_quest_exec(
                            _unclaimed_wrapper, unclaimed_quests,
                            f"[bold yellow]{len(unclaimed_quests)} Unclaimed quests[/]:"
                        )

                    if enrollabe_quests:
                        if state.enroll_blocked:
                            log(f"blocked for enrollement until: {datetime.fromisoformat(state.enroll_blocked)}")
                        else:
                            async def _enroll_wrapper(quest: DotMap) -> object:
                                if await enroll_quest(quest, state.session):
                                    log(
                                        make_text(
                                            f"[bold green]+[/] [{get_quest_type(quest).name}] Enrolled in:",
                                            f"[bold green]{get_quest_name(quest)}[/]",
                                            list(get_quest_rewards(quest))
                                        )
                                    )
                                    return True
                                else:
                                    log(
                                        make_text(
                                            f"[bold red]-[/] [{get_quest_type(quest).name}] Unable to enroll in:",
                                            f"[bold red]{get_quest_name(quest)}",
                                        )
                                    )
                                    return None

                            _s = await group_quest_exec(
                                _enroll_wrapper,
                                list(filter(lambda quest: Registrar.available(get_quest_type(quest)), enrollabe_quests)),
                                f"[bold green]{len(enrollabe_quests)} Un-enrolled quests[/]:",
                                delay=2, on_done=wait_for(5)
                            )

                            if _s == 0:
                                retries += 1
                                if retries > max_retries:
                                    break

                            enrolled = _s > 0
                            continue

                    if state.config.check:
                        return

                    def worthy(quest: DotMap):
                        return Filters.Worthy(quest)

                    def supported(quest: DotMap):
                        return Registrar.available(get_quest_type(quest))

                    supported_uncompleted_quests = list(filter(supported, uncompleted_quests))
                    worthy_uncompleted_quests = sorted(filter(worthy, supported_uncompleted_quests), key=get_quest_type, reverse=True)

                    less_worthy_uncompleted_quests = []
                    if not state.config.worthy:
                        less_worthy_uncompleted_quests = sorted(filter(lambda q: not worthy(q), supported_uncompleted_quests), key=get_quest_type, reverse=True)

                    if not (worthy_uncompleted_quests or less_worthy_uncompleted_quests):
                        log("You have nothing to do.")
                        log("Bye bye 👋🏻👋🏻")
                        return

                    for _n, _qs in [
                        ("worthy", worthy_uncompleted_quests),
                        ("less worthy", less_worthy_uncompleted_quests),
                    ]:
                        approx = round(sum(map(get_quest_approx_duration, _qs)) / 60, 2)

                        await group_quest_exec(wrapper_quest_complete, _qs,
                            f"Processing {len(_qs)} [bold cyan]{_n}[/] quests",
                            f"(approx: [bold cyan]{approx}[/] min) ...",
                            delay=4, on_done=tweener.join, should_raise=quest_complete_error
                        )

                    break # everything was fine
        except (KeyboardInterrupt, asyncio.CancelledError):
            return
        except Exception:
            state.console.print_exception()
        finally:
            await drain_background()


async def main(config: Config):
    if State.early_exit_config(config): return

    async with aiohttp.ClientSession(base_url="https://discord.com/api/v10/", raise_for_status=True) as session:
        await update_headers(session)
        heartbeat = asyncio.create_task(change_heartbeat_id(session))
        # with console, enters buffer mode, hiding prints until with exits
        console = Console()

        try:
            with await State.create(session, config, console) as state:
                if state.access_blocked is not None:
                    raise RuntimeError(
                        f"You are blocked for completing any quests until: {datetime.fromisoformat(state.access_blocked).astimezone()}"
                    )

                return None if State.early_exit_state(state) else await run(state)
        finally:
            heartbeat.cancel()


if __name__ == "__main__":
    def parse_config(ap: ArgumentParser) -> Config:
        return Config(**ap.parse_args().__dict__)

    def create_parser() -> ArgumentParser:
        parser = ArgumentParser(
            description="completes discord quests",
            epilog="default behaviour is to start completing quests given an TOKEN (via env)"
        )

        for f in fields(Config):
            kwargs = {"help": f.metadata["doc"], "default": f.default, "dest": f.name}

            if f.type is bool:
                kwargs["action"] = "store_true"
            else:
                kwargs["action"] = "store"
                kwargs["type"] = f.type  # Path, str, int all work as converters

            parser.add_argument(*f.metadata["alias"], **kwargs)

        return parser

    asyncio.run(main(parse_config(create_parser())))
