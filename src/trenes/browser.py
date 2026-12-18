import asyncio
import base64
import json
import time

from .errors import ApiChangedError, BlockedError, TrenesError, UpstreamError

WAIT_SECONDS = 25
SPACING = 2.0
START_TRIES = 3


class Browser:
    def __init__(self, name: str, api: str):
        self.name = name
        self.api = api
        self._loop = None
        self._driver = None
        self._last = 0.0

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc: object) -> None:
        if self._loop is None:
            return
        if self._driver:
            try:
                self._loop.run_until_complete(self._stop(self._driver))
            except Exception:
                pass
            self._driver = None
        self._loop.close()
        self._loop = None

    async def _stop(self, driver) -> None:
        process = driver._process
        driver.stop()
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        await asyncio.wait_for(asyncio.gather(*others, return_exceptions=True), 5)
        if process:
            await asyncio.wait_for(process.wait(), 5)

    def _run(self, job):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(job)

    async def _start(self):
        if self._driver is not None:
            return self._driver
        import nodriver
        from nodriver.core import util

        for _ in range(START_TRIES):
            try:
                self._driver = await nodriver.start(headless=True)
                return self._driver
            except Exception:
                for orphan in list(util.get_registered_instances()):
                    if orphan._process:
                        try:
                            await self._stop(orphan)
                        except Exception:
                            pass
                    util.get_registered_instances().discard(orphan)
        raise UpstreamError(f"Para buscar en {self.name} hace falta Google Chrome. Chrome no ha arrancado.")

    def fetch(self, url: str) -> dict:
        wait = SPACING - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            return self._run(self._fetch(url))
        finally:
            self._last = time.monotonic()

    async def _fetch(self, url: str) -> dict:
        from nodriver import cdp

        driver = await self._start()
        tab, posts, answers, refused = None, set(), [], []
        done = asyncio.Event()

        def sent(event):
            if self.api in event.request.url and event.request.method == "POST":
                posts.add(event.request_id)

        def received(event):
            if event.type_ == cdp.network.ResourceType.DOCUMENT and event.response.status in (403, 429, 503):
                refused.append(event.response.status)
                done.set()
            elif event.request_id in posts:
                if event.response.status in (401, 403, 429):
                    refused.append(event.response.status)
                    done.set()
                elif event.response.status == 200:
                    answers.append(event.request_id)

        def finished(event):
            if event.request_id in answers:
                done.set()

        try:
            tab = await driver.get("about:blank", new_tab=True)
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
        except Exception as err:
            raise UpstreamError(f"Ha fallado la página de {self.name} ({type(err).__name__}).") from None
        finally:
            if tab:
                try:
                    await tab.close()
                except Exception:
                    self._driver = None
                    try:
                        await self._stop(driver)
                    except Exception:
                        pass
