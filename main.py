from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles


WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_FILE = WEB_DIR / "index.html"
STATIC_DIR = WEB_DIR / "static"

app = FastAPI(title="Boiler Control")

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> Response:
    if INDEX_FILE.is_file():
        return FileResponse(INDEX_FILE, media_type="text/html")

    return PlainTextResponse("Boiler Control запущен. Документация API доступна по /docs.")


@app.get("/api/status")
def get_status() -> dict[str, str | float | None]:
    return {
        "connection": "not_configured",
        "flow_temperature_c": None,
        "target_temperature_c": None,
    }
