FROM python:3.12-slim

# Не писать .pyc и сразу выводить логи (иначе docker logs отстаёт)
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /srv

# Сначала зависимости: слой кэшируется, пока requirements.txt не изменился
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY static ./static
# Миграции (сервис migrate): alembic.ini, сами миграции и снимок схемы, с которого они начинаются
COPY alembic.ini ./
COPY alembic ./alembic
COPY db/schema.sql ./db/schema.sql

# Не root: при взломе приложения у процесса нет прав на систему контейнера
RUN useradd --system --uid 10001 --no-create-home appuser
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
