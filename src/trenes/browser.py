import asyncio
import base64
import json
import sys
import threading
import time
from contextlib import suppress
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, cast

from trenes.core.errors import ApiChangedError, BlockedError, TrenesError, UpstreamError
from trenes.core.models import known

if TYPE_CHECKING:
    from zendriver import Browser as Driver
    from zendriver import Tab
    from zendriver.cdp.network import RequestId

WAIT_SECONDS = 25
SPACING = 2.0
START_SECONDS = 15
START_POLL = 0.1
TAB_SECONDS = 10


@cache
def browser_errors() -> tuple[type[BaseException], ...]:
    from websockets.exceptions import WebSocketException
    from zendriver.core.connection import ProtocolException

    return (OSError, RuntimeError, LookupError, TypeError, AttributeError, ValueError, ProtocolException,
            WebSocketException)


class Browser:
    def __init__(self, name: str, api: str, spacing: float = SPACING):
        self.name = name
        self.api = api
        self.spacing = spacing
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._driver: Driver | None = None
        self._last = 0.0
        self._guard = threading.Lock()
        self._opening = asyncio.Lock()
        self._fetches: set[asyncio.Task[object]] = set()

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc: object) -> None:
        if self._loop is None:
            return
        if self._driver:
            try:
                self._run(self._stop(self._driver))
            except browser_errors():
                pass
            self._driver = None
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join()
        self._loop.close()
        self._loop = None

    async def _stop(self, driver) -> None:
        await driver.stop()
        others = asyncio.all_tasks() - self._fetches - {asyncio.current_task()}
        await asyncio.wait_for(asyncio.gather(*others, return_exceptions=True), 5)

    def _run(self, job):
        with self._guard:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
                self._thread.start()
        return asyncio.run_coroutine_threadsafe(job, self._loop).result()

    async def _start(self):
        if self._driver is not None:
            return self._driver
        import zendriver

        try:
            self._driver = await zendriver.start(headless=True, browser_connection_timeout=START_POLL,
                                                 browser_connection_max_tries=round(START_SECONDS / START_POLL))
        except Exception as err:
            raise UpstreamError(f"Para buscar en {self.name} hace falta Google Chrome. "
                                f"Chrome no ha arrancado ({type(err).__name__}).") from None
        return self._driver

    async def _drop(self, driver: "Driver | None") -> None:
        if driver is None or self._driver is not driver:
            return
        self._driver = None
        try:
            await driver.stop()
        except browser_errors():
            pass

    async def _open_tab(self):
        async with self._opening:
            for last in (False, True):
                driver = await self._start()
                try:
                    return driver, await asyncio.wait_for(driver.get("about:blank", new_tab=True), TAB_SECONDS)
                except browser_errors():
                    await self._drop(driver)
                    if last:
                        raise

    def fetch(self, url: str) -> dict:
        wait = self.spacing - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            return self._run(self._fetch(url))
        finally:
            self._last = time.monotonic()

    async def _fetch(self, url: str) -> dict:
        from zendriver import cdp

        task = known(asyncio.current_task())
        self._fetches.add(task)
        task.add_done_callback(self._fetches.discard)
        driver, tab, posts, answers, refused = None, None, set(), [], []
        done = asyncio.Event()

        async def sent(event):
            if self.api in event.request.url and event.request.method == "POST":
                posts.add(event.request_id)

        async def received(event):
            if event.type_ == cdp.network.ResourceType.DOCUMENT and event.response.status in (403, 429, 503):
                refused.append(event.response.status)
                done.set()
            elif event.request_id in posts:
                if event.response.status in (401, 403, 429):
                    refused.append(event.response.status)
                    done.set()
                elif event.response.status == 200:
                    answers.append(event.request_id)

        async def finished(event):
            if event.request_id in answers:
                done.set()

        try:
            driver, tab = await self._open_tab()
            tab.add_handler(cdp.network.RequestWillBeSent, sent)
            tab.add_handler(cdp.network.ResponseReceived, received)
            tab.add_handler(cdp.network.LoadingFinished, finished)
            await tab.send(cdp.network.enable())
            agent = await tab.evaluate("navigator.userAgent")
            await tab.send(cdp.network.set_user_agent_override(agent.replace("HeadlessChrome", "Chrome"),
                                                               accept_language="es-ES,es"))
            await tab.send(cdp.page.navigate(url))
            try:
                await asyncio.wait_for(done.wait(), WAIT_SECONDS)
            except TimeoutError:
                pass
            if refused:
                raise BlockedError(f"{self.name} ha rechazado la consulta ({refused[0]}). "
                                   "Espera antes de volver a intentarlo.")
            if not done.is_set():
                raise UpstreamError(f"{self.name} no ha respondido a tiempo.")
            body, encoded = await tab.send(cdp.network.get_response_body(answers[0]))
            return json.loads(base64.b64decode(body) if encoded else body)
        except TrenesError:
            raise
        except ValueError:
            raise ApiChangedError(f"La respuesta de {self.name} tiene un formato inesperado.") from None
        except browser_errors() as err:
            raise UpstreamError(f"Ha fallado la página de {self.name} ({type(err).__name__}).") from None
        finally:
            if tab:
                try:
                    await tab.close()
                except browser_errors():
                    async with self._opening:
                        await self._drop(driver)


HUMAN_SECONDS = 180
CHECK_SECONDS = 3
POLL = 0.2
WINDOW_ARGS = ("--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
               "--disable-background-timer-throttling")
PAGE_HEADERS = ("user-agent", "referer", "accept-language", "content-length", "cookie", "host", "origin")
HUMAN_CHECK = ("just a moment", "un momento")
POST = """(async () => {
  const answer = await fetch(%s, {method: 'POST', credentials: 'include', headers: %s, body: %s});
  return JSON.stringify({status: answer.status, text: await answer.text()});
})()"""


class Session(Browser):
    def __init__(self, name: str, api: str, profile: Path):
        super().__init__(name, api, spacing=0)
        self.profile = profile
        self._tab: Tab | None = None
        self._template: dict | None = None
        self._asking = asyncio.Lock()
        self._posts: dict = {}
        self._answer: RequestId | None = None
        self._refused: list[int] = []
        self._done = asyncio.Event()

    @property
    def tab(self) -> "Tab":
        if self._tab is None:
            raise AttributeError("No hay pestaña abierta.")
        return self._tab

    async def _start(self):
        if self._driver is not None:
            return self._driver
        import zendriver
        from zendriver import cdp

        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self._driver = await zendriver.start(headless=False, user_data_dir=str(self.profile), lang="es-ES",
                                                 browser_args=list(WINDOW_ARGS), browser_connection_timeout=START_POLL,
                                                 browser_connection_max_tries=round(START_SECONDS / START_POLL))
            self._tab = await self._driver.get("about:blank")
            await self.tab.send(cdp.emulation.set_focus_emulation_enabled(True))
            self._tab.add_handler(cdp.network.RequestWillBeSent, self._sent)
            self._tab.add_handler(cdp.network.ResponseReceived, self._received)
            self._tab.add_handler(cdp.network.LoadingFinished, self._finished)
            await self.tab.send(cdp.network.enable())
        except Exception as err:
            raise UpstreamError(f"Para buscar en {self.name} hace falta Google Chrome. "
                                f"Chrome no ha arrancado ({type(err).__name__}). "
                                f"Si hay otra ventana de Chrome de {self.name} abierta, ciérrala.") from None
        return self._driver

    async def _sent(self, event) -> None:
        if self.api in event.request.url and event.request.method == "POST":
            self._posts[event.request_id] = event.request

    async def _received(self, event) -> None:
        if event.request_id in self._posts:
            if event.response.status == 200:
                self._answer = event.request_id
            else:
                self._refused.append(event.response.status)
                self._done.set()

    async def _finished(self, event) -> None:
        if event.request_id == self._answer:
            self._done.set()

    def fetch(self, url: str, changes: dict | None = None) -> dict:
        return self._run(self._ask(url, changes or {}))

    async def _ask(self, url: str, changes: dict) -> dict:
        async with self._asking:
            try:
                if self._template is not None:
                    status, text = await self._post(changes)
                    if status == 200:
                        return json.loads(text)
                    if status in (403, 429):
                        raise BlockedError(f"{self.name} ha rechazado la consulta ({status}). "
                                           "Espera antes de volver a intentarlo.")
                    self._template = None
                return await self._load(url)
            except TrenesError:
                raise
            except ValueError:
                raise ApiChangedError(f"La respuesta de {self.name} tiene un formato inesperado.") from None
            except browser_errors() as err:
                raise UpstreamError(f"Ha fallado la página de {self.name} ({type(err).__name__}).") from None

    async def _post(self, changes: dict) -> tuple[int, str]:
        template = self._template or {}
        body = json.dumps({**template["body"], **changes})
        script = POST % (json.dumps(template["url"]), json.dumps(template["headers"]), json.dumps(body))
        answer = json.loads(cast(str, await asyncio.wait_for(self.tab.evaluate(script, await_promise=True), WAIT_SECONDS)))
        return answer["status"], answer["text"]

    async def _load(self, url: str) -> dict:
        from zendriver import cdp

        await self._start()
        self._posts, self._answer, self._refused = {}, None, []
        self._done.clear()
        await self.tab.send(cdp.page.navigate(url))
        started, limit, warned = time.monotonic(), WAIT_SECONDS, False
        while not self._done.is_set() and time.monotonic() - started < limit:
            await asyncio.sleep(POLL)
            if not warned and time.monotonic() - started > CHECK_SECONDS and await self._checking():
                warned, limit = True, HUMAN_SECONDS
                print(f"{self.name} pide comprobar que eres una persona. Marca la casilla en la ventana de Chrome.",
                      file=sys.stderr, flush=True)
                with suppress(*browser_errors()):
                    await self.tab.bring_to_front()
        if self._refused:
            raise BlockedError(f"{self.name} ha rechazado la consulta ({self._refused[0]}). "
                               "Espera antes de volver a intentarlo.")
        if not self._done.is_set():
            raise UpstreamError(f"{self.name} no ha respondido a tiempo.")
        request = self._posts[self._answer]
        body, encoded = await self.tab.send(cdp.network.get_response_body(known(self._answer)))
        answer = json.loads(base64.b64decode(body) if encoded else body)
        self._template = {"url": request.url, "body": json.loads(request.post_data or "{}"),
                          "headers": {k: v for k, v in dict(request.headers).items()
                                      if k.lower() not in PAGE_HEADERS and not k.lower().startswith("sec-")}}
        await self._hide()
        return answer

    async def _checking(self) -> bool:
        with suppress(*browser_errors()):
            title = await self.tab.evaluate("document.title")
            return any(words in str(title).lower() for words in HUMAN_CHECK)
        return False

    async def _hide(self) -> None:
        from zendriver import cdp

        with suppress(*browser_errors()):
            window, _ = await self.tab.send(cdp.browser.get_window_for_target(self.tab.target_id))
            await self.tab.send(cdp.browser.set_window_bounds(
                window, cdp.browser.Bounds(window_state=cdp.browser.WindowState.MINIMIZED)))
