from pydantic import BaseModel, ConfigDict, Field


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    sku: str | None = None
    description: str
    price_cents: int
    category: str = "Прочее"
    currency: str = ""
    featured: bool = False
    icon: str = "gift"
    hue: int = 160
    specs: list[list[str]] = []


class ProductPage(BaseModel):
    """Одна страница каталога."""

    items: list[ProductOut]
    total: int  # сколько товаров подходит под фильтр всего
    page: int
    pages: int  # сколько всего страниц (не меньше 1)


class CategoryOut(BaseModel):
    name: str
    count: int
    slug: str = ""
    tagline: str = ""
    description: str = ""
    icon: str = "gift"


class CategoryCreate(BaseModel):
    """Новая категория от администратора. slug строится из названия на сервере."""

    name: str = Field(min_length=1, max_length=50)
    tagline: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)
    # Имя значка из static/js/art.js. Неизвестное имя фронтенд рисует как «gift», поэтому жёсткий список здесь не нужен
    icon: str = Field(default="gift", pattern=r"^[a-z]{1,30}$")


class ProductCreate(BaseModel):
    """Новый товар от администратора. Цена в центах; название уникально."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    price_cents: int = Field(ge=1, le=10_000_000)
    category: str = Field(min_length=1, max_length=50)
    icon: str = Field(default="gift", pattern=r"^[a-z]{1,30}$")
    hue: int = Field(default=160, ge=0, le=360)
    featured: bool = False


class AdminProductOut(ProductOut):
    """Товар для админки: видны и скрытые."""

    is_active: bool = True


class AdminProductPage(BaseModel):
    items: list[AdminProductOut]
    total: int
    page: int
    pages: int


class ProductUpdate(BaseModel):
    """Правка товара: меняется только то, что прислано (остальное остаётся как было)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int | None = Field(default=None, ge=1, le=10_000_000)
    category: str | None = Field(default=None, min_length=1, max_length=50)
    icon: str | None = Field(default=None, pattern=r"^[a-z]{1,30}$")
    hue: int | None = Field(default=None, ge=0, le=360)
    featured: bool | None = None
    is_active: bool | None = None
