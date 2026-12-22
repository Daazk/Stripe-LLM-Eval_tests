from pathlib import Path

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]

# Pydantic читает .env только в поля Settings, а в os.environ его НЕ кладёт.
# Библиотеки anthropic и langsmith берут ключи именно из os.environ (LANGSMITH_TRACING,
# LANGSMITH_API_KEY, ...), поэтому загружаем .env явно и ДО их импорта.
# Уже заданные переменные (например, из Docker) не перезаписываются.
load_dotenv(BASE_DIR / ".env")


class Settings(BaseSettings):
    """Настройки читаются из .env. Секреты не пишем в код и не коммитим."""

    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    database_url: str
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    base_url: str = "http://localhost:8000"
    currency: str = "usd"

    # --- Odoo CRM --- (пустой odoo_url выключает интеграцию)
    odoo_url: str = ""
    odoo_db: str = "odoo"
    odoo_login: str = "admin"
    odoo_admin_password: str = ""

    # --- Авторизация ---
    session_cookie: str = "session"
    session_ttl_hours: int = 24 * 7
    # Swagger (/docs) удобен при разработке, на боевом сервере его лучше выключить
    enable_docs: bool = True

    # --- LLM ---
    anthropic_api_key: str = ""
    # Для чата по каталогу хватает haiku (проверено evals): он заметно быстрее и дешевле opus
    llm_model: str = "claude-haiku-5-5"
    # Глубина размышлений модели: low | medium | high | xhigh | max. Для короткого текста хватает low
    llm_effort: str = "low"
    llm_max_tokens: int = 4000
    # Сколько черновиков в час может запросить один администратор (защита от лишних трат)
    llm_requests_per_hour: int = 20

    # --- Чат-ассистент ---
    chat_requests_per_hour: int = 60  # сообщений в час на пользователя
    chat_max_messages: int = 60  # записей в одном диалоге (с учётом вызовов инструментов)
    chat_retention_days: int = 30  # диалоги без новых сообщений дольше этого срока удаляются
    chat_max_steps: int = 6  # сколько раз за один ответ модель может вызвать инструменты
    # Выключатель: CHAT_ENABLED=false отвечает на сообщения чата 503, остальной магазин работает
    # Адрес Redis (redis://:пароль@хост:6379/0). Пусто = Redis не используется, состояние хранится в памяти процесса
    redis_url: str = ""
    chat_enabled: bool = True
    # Потолок времени одного хода. Таймаут вызова модели (60 с) и повторы SDK без него могли бы
    # растянуть ход на минуты, а пользователь всё это время занимает поток и соединение
    chat_turn_timeout_seconds: int = 90
    # Дневные бюджеты в «условных токенах» (см. app/services/budget.py): на пользователя и на весь магазин
    chat_user_daily_units: int = 300_000
    chat_global_daily_units: int = 5_000_000
    # Регистраций с одного IP в час (защита от массового создания аккаунтов ради обхода лимитов)
    register_per_ip_per_hour: int = 10

    @property
    def cookie_secure(self) -> bool:
        # Флаг Secure: cookie уходит только по HTTPS. На http://localhost его включать нельзя,
        # браузер не примет cookie. Включается автоматически, когда BASE_URL начинается с https.
        return self.base_url.startswith("https://")


settings = Settings()
