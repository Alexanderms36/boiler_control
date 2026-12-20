"""Boiler Control. Run a single Uvicorn worker for each physical device."""
import asyncio
from contextlib import asynccontextmanager, suppress
from typing import Literal
import secrets

from fastapi import FastAPI, Request, HTTPException, Header
from fastapi.responses import FileResponse, JSONResponse, Response, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel, ConfigDict, Field
from swagger_ui_bundle import swagger_ui_path

from config import ROOT, Settings, lan_ip
from rules.controller import Controller
from rules.devices import DeviceError, create_device
from rules.report import make_report


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: int = Field(ge=20, le=80, description="Задание температуры подачи, °C")
    epoch: int = Field(description="Метка сеанса из последнего GET /api/status")
    version: int = Field(description="Версия состояния до подтверждения")


class DemoSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


def create_app(settings=None, factory=create_device):
    cfg = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        device = factory(cfg)
        ctrl = app.state.controller = Controller(cfg, device)
        poll = asyncio.create_task(ctrl.poll()) if device else None
        try:
            yield
        finally:
            if poll:
                poll.cancel()
                with suppress(asyncio.CancelledError):
                    await poll
                await device.close()
            ctrl.store.db.close()

    app = FastAPI(title="Boiler Control", version="2.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None,
                  description="GET /api/status?panel=true возвращает данные панели. Изменения разрешены только на серверном ПК.")
    # Bundled offline Swagger UI 4 expects a 3.0 schema. Models use no 3.1-only features.
    app.openapi_version = "3.0.3"
    web = ROOT / "web"
    app.mount("/static", StaticFiles(directory=web / "static"), name="static")
    app.mount("/swagger", StaticFiles(directory=swagger_ui_path), name="swagger")

    @app.middleware("http")
    async def scope_guard(request: Request, call_next):
        host = request.url.hostname
        ip = request.client.host if request.client else ""
        local = ip in ("127.0.0.1", "::1") and host in ("127.0.0.1", "localhost", "::1")
        try:
            allowed_lan = bool(cfg.lan and host == cfg.lan and lan_ip(ip))
        except ValueError:
            allowed_lan = False
        if not (local or allowed_lan) or request.headers.get("sec-fetch-site") in ("cross-site","same-site"):
            return JSONResponse({"error":"Доступ закрыт."}, status_code=403)
        if any(k in request.headers for k in ("x-forwarded-for","forwarded","x-forwarded-host")):
            return JSONResponse({"error":"Работа через прокси отключена."}, status_code=403)
        request.state.local = local
        if request.method not in ("GET","HEAD"):
            origin = request.headers.get("origin")
            if (not local or origin != str(request.base_url).rstrip("/") or
                    request.headers.get("content-type","").split(";")[0] != "application/json"):
                return JSONResponse({"error":"Команды принимаются только с локальной панели."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        script = "'self' 'unsafe-inline'" if request.url.path == "/docs" else "'self'"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src {script}; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        return response

    def controller():
        return app.state.controller

    @app.exception_handler(DeviceError)
    async def on_device_error(request, exc):
        return JSONResponse({"error":str(exc), "code":exc.code}, status_code=502 if exc.code=="unknown" else 409)

    def verify(token):
        if not secrets.compare_digest(token.encode(), controller().token.encode()):
            raise HTTPException(403, "Обновите страницу для получения текущей сессии.")

    @app.get("/", include_in_schema=False)
    async def home():
        return FileResponse(web / "index.html")

    @app.get("/docs", include_in_schema=False)
    async def docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title="Boiler Control · API",
            swagger_js_url="/swagger/swagger-ui-bundle.js", swagger_css_url="/swagger/swagger-ui.css",
            swagger_favicon_url="/static/mark.svg", swagger_ui_parameters={"validatorUrl":None})

    @app.get("/api/status", summary="Состояние связи, уставка и температура подачи")
    async def status(request: Request, panel: bool=False):
        """При отсутствии связи текущие показания пусты. panel добавляет отдельно последнее
        известное значение, график, события и на локальном ПК токен для команд."""
        return controller().snapshot(request.state.local, panel)

    @app.post("/api/setpoint", summary="Изменить температуру подачи и сверить ответ контроллера")
    async def setpoint(command: Command, x_kontur: str = Header()):
        verify(x_kontur)
        await controller().command(command)
        return controller().snapshot(panel=True)

    @app.post("/api/demo", summary="Приостановить или возобновить ответы симулятора")
    async def simulate(cmd: DemoSwitch, x_kontur: str = Header()):
        verify(x_kontur)
        await controller().simulate(cmd.paused)
        return controller().snapshot(panel=True)

    @app.get("/api/export/{kind}.csv", summary="Экспорт показаний, событий или перечня параметров")
    async def export(kind: Literal["parameters", "readings", "events"]):
        c = controller()
        return Response(c.store.export(kind), media_type="text/csv",
            headers={"Content-Disposition":f'attachment; filename="boiler-{c.cfg.adapter}-{kind}.csv"'})

    @app.get("/report", response_class=HTMLResponse, summary="Протокол текущего сеанса для печати")
    async def report():
        return make_report(controller())

    return app


app = create_app()
