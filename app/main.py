import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core import redis_state
from app.core.config import BASE_DIR, settings
from app.routers import admin, auth, cart, chat, checkout, orders, products, webhooks, wholesale
from app.services.retention import run_cleanup

STATIC_DIR = BASE_DIR / "static"
CLEANUP_EVERY_SECONDS = 6 * 3600


async def cleanup_loop() -> None:
    """Раз в несколько часов удаляет старые диалоги и просроченные сессии."""
    while True:
        try:
            # Синхронная работа с БД выносим в поток, чтобы не блокировать обработку запросов
            await asyncio.to_thread(run_cleanup)
        except Exception:  # очистка вспомогательная: сбой не должен ронять магазин
            logging.getLogger("uvicorn.error").exception("cleanup failed")
        await asyncio.sleep(CLEANUP_EVERY_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(cleanup_loop())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


app = FastAPI(
    lifespan=lifespan,
    title="Stripe practice shop",
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Webhook шлёт Stripe, а не браузер. Его защищает подпись, а проверка Origin здесь только мешала бы.
NO_ORIGIN_CHECK = {"/api/stripe/webhook"}

# Content-Security-Policy: браузер выполняет скрипты и грузит ресурсы только с нашего же домена.
# Даже если в страницу попадёт чужая разметка, внешний или встроенный скрипт не запустится.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
)


@app.middleware("http")
async def security_layer(request: Request, call_next):
    # Вторая линия защиты от CSRF (первая: SameSite=Strict у cookie): запрос, меняющий данные,
    # должен прийти с нашей же страницы. Браузер всегда указывает Origin в таких запросах.
    # Запросы без Origin (curl, тесты) cookie-сессию чужого браузера использовать не могут.
    if request.method in UNSAFE_METHODS and request.url.path not in NO_ORIGIN_CHECK:
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "Запрос с чужого сайта отклонён"}, status_code=403)

    response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"  # не угадывать тип файла
    response.headers["X-Frame-Options"] = "DENY"  # нельзя встроить страницу в iframe (clickjacking)
    response.headers["Referrer-Policy"] = "same-origin"
    if request.url.path not in ("/docs", "/openapi.json"):
        # Swagger грузит скрипты с CDN и использует встроенный код, под нашу политику он не подходит
        response.headers["Content-Security-Policy"] = CSP
    if settings.cookie_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"  # только HTTPS
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"  # ответы API (заказы) не кэшируются
    elif request.url.path.startswith("/static/") or request.url.path in ("/", "/success", "/cancel", "/admin"):
        # Без этого заголовка браузер по Last-Modified сам решает, сколько хранить файл, и после правки может
        # неделю показывать старый chat.js вместе с новым common.js. no-cache: каждый раз спросить сервер
        # (ETag), а если файл не менялся, получить короткий ответ 304 без тела.
        response.headers["Cache-Control"] = "no-cache"
    return response


app.include_router(auth.router)
app.include_router(products.router)
app.include_router(orders.router)
app.include_router(cart.router)
app.include_router(checkout.router)
app.include_router(webhooks.router)
app.include_router(chat.router)
app.include_router(admin.router)
app.include_router(wholesale.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/healthz", include_in_schema=False)
def healthz():
    # redis: off (не настроен) / ok / down (недоступен, работаем на памяти процесса). Статус 200 в любом случае:
    # магазин без Redis продолжает работать, и перезапускать из-за него контейнер не нужно.
    return {"status": "ok", "redis": redis_state.status()}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "pages" / "index.html")


@app.get("/success", include_in_schema=False)
def success():
    return FileResponse(STATIC_DIR / "pages" / "success.html")


@app.get("/cancel", include_in_schema=False)
def cancel():
    return FileResponse(STATIC_DIR / "pages" / "cancel.html")


@app.get("/admin", include_in_schema=False)
def admin_page():
    # Саму страницу отдаём всем: данные и действия защищены на сервере (require_admin), страница без прав пуста
    return FileResponse(STATIC_DIR / "pages" / "admin.html")
