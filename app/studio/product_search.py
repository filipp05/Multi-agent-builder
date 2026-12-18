"""Offline search. Return only cards from the dated Studio catalog."""

import re
from unicodedata import normalize
from urllib.parse import parse_qsl, urlsplit

from app.studio.catalog import product_list

_NOTE = (
    "Снимок каталога. Цена указана в копейках за единицу продажи. "
    "Проверьте актуальную цену и наличие у продавца."
)
_HOST_ALIASES = {
    "www.divan.ru": "shop.divan.ru",
    "divan.ru": "shop.divan.ru",
    "www.alpinefloor.su": "alpinefloor.su",
    "oboykin.ru": "www.oboykin.ru",
}
_ALIASES = {
    "sofa": "диван диваны дивана",
    "laminate": "ламинат ламината",
    "paint": "краска краски краску",
    "wallpaper": "обои обоев",
    "beige": "беж бежевый бежевые бежевое бежевая бежевого",
    "white": "белый белые белое белая белую белой",
    "green": "зеленый зеленые зеленое зеленая зеленых",
    "букле": "boucle",
    "винил": "виниловые",
    "флизелин": "флизелине флизелиновые",
    "finncolor": "финнколор",
    "stenova": "стенова",
    "victoria": "виктория",
}
_WORD = {word: key for key, words in _ALIASES.items() for word in words.split()}


def _card_key(url: str) -> tuple[str, str] | None:
    # Only match complete card paths. A SKU in a redirect, variant or slug is insufficient.
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        params = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=32)
    except ValueError:
        return None
    if parts.scheme not in {"https", "http"} or not parts.netloc.isascii():
        return None
    if parts.fragment and not re.fullmatch(r"[a-zA-Z][a-zA-Z_-]*", parts.fragment):
        return None
    if any(
        not key.lower().startswith("utm_") and key.lower() not in {"gclid", "yclid", "fbclid"}
        for key, _ in params
    ):
        return None
    host = parts.netloc.lower()  # Keep ports and userinfo so they cannot match.
    return _HOST_ALIASES.get(host, host), parts.path.removesuffix("/")


def _terms(text: str) -> set[str]:
    text = normalize("NFKC", text).casefold().replace("ё", "е")
    text = re.sub(r"(?<=\d)\s*[хx×]\s*(?=\d)", " ", text)
    # Mixed Cyrillic/Latin codes and optional separators in Р 1002, А1015, 2154-61.
    text = re.sub(
        r"\b([раpa])[\s‐‑–-]*(?=\d{4}\b)",
        lambda m: {"р": "p", "а": "a"}.get(m[1], m[1]),
        text,
    )
    text = re.sub(r"\b(\d{4})[\s‐‑–-]+(\d{2})\b", r"\1\2", text)
    return {
        _WORD.get(word, word)
        for word in re.findall(r"[^\W_]+", text)
        if word not in {"артикул", "арт", "sku", "no", "на"}
    }


def _matches(product: dict, terms: set[str]) -> bool:
    fields = ("category", "name", "sku", "shop", "id", "description", "unit")
    return terms <= _terms(" ".join(product[field] for field in fields))


def search_products(
    *,
    query: str = "",
    category: str = "",
    max_price_minor: int | None = None,
    url: str = "",
) -> dict:
    """Intersect keywords, exact card, category and per-unit price in kopecks."""
    if not all(isinstance(value, str) for value in (query, category, url)):
        raise ValueError("Передайте запрос, категорию и ссылку строками.")
    if max_price_minor is not None and (type(max_price_minor) is not int or max_price_minor < 0):
        raise ValueError("Укажите целое неотрицательное число копеек за единицу.")
    query, category, url = query.strip(), category.strip(), url.strip()
    if not url and ("://" in query or re.match(r"[\w.-]+\.[a-zA-Z]+/", query)):
        url, query = query, ""
    products = product_list()
    if url:
        key = _card_key(url)
        products = [p for p in products if key and _card_key(p["url"]) == key]
        if len(products) != 1:
            return {
                "products": [],
                "note": "Ссылку не удалось однозначно сопоставить с карточкой в снимке. Сайт не открывался.",
                "question": "Пришлёте фото товара или его название и артикул?",
            }

    dimensions = re.search(r"(?<![\d.,])\d+(?:\s*[xх×]\s*\d+){1,2}(?![\d.,])", query, re.I)
    if dimensions:
        wanted = [int(x) for x in re.findall(r"\d+", dimensions[0])]
        products = [
            p
            for p in products
            if p.get("category") != "sofa" or p["dimensions_cm"][: len(wanted)] == wanted
        ]
    terms = _terms(query)
    # A number on its own or marked as an article must not match e.g. sofa width.
    if (len(terms) == 1 and next(iter(terms)).isdecimal()) or re.search(
        r"\b(?:артикул|арт|sku)\b|№", query, re.IGNORECASE
    ):
        products = [p for p in products if _terms(p["sku"]) <= terms]
    category = _WORD.get(category.casefold(), category.casefold())
    results = [
        p
        for p in products
        if (not category or p["category"] == category)
        and (max_price_minor is None or p["price_minor"] <= max_price_minor)
        and (not query or (terms and _matches(p, terms)))
    ]
    response = {"products": results, "note": _NOTE}
    if not results:
        response["question"] = (
            "Карточка найдена, но не проходит фильтры. Уточните запрос или бюджет за единицу?"
            if url
            else "Совпадений нет. Уточните название, артикул или бюджет за единицу?"
        )
    elif len(results) > 1 and (query or category or max_price_minor is not None):
        response["question"] = "Есть несколько вариантов. Какую позицию выбрать?"
    return response
