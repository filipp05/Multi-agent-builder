"""Read labelled measurements and comparable quote rows with page/line evidence."""
from base64 import b64decode
from binascii import Error as Base64Error
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import re

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from starlette.concurrency import run_in_threadpool

from app.brief.brief import normalize

router = APIRouter(prefix='/api/evidence')
MAX_PDF_BYTES = 750_000
MAX_PAGES = 10
MAX_TEXT = 48_000
SPACES = '\u0020\u00a0\u202f'
NUMBER = rf'(?:\d{{1,3}}(?:[{SPACES}]\d{{3}})+|\d+)(?:[,.]\d{{1,2}})?'
DIMENSIONS = {
    'room.length_m': r'длина|length',
    'room.width_m': r'ширина|width',
    'room.height_m': r'высота(?: потолка)?|height',
    'room.openings_m2': r'(?:площадь )?про[её]мы?|(?:площадь )?про[её]мов|openings',
}
SCOPE = {
    'preparation': ('подготовка', 'укрытие', 'грунтовка', 'preparation', 'primer'),
    'painting': ('покраска', 'окраска', 'painting'),
    'paint': ('краска', 'paint'),
    'installation': ('укладка', 'монтаж ламината', 'installation'),
    'laminate': ('ламинат', 'laminate'),
    'delivery': ('доставка', 'delivery'),
}


class Document(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(min_length=1, max_length=120)
    text: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    pdf_base64: str | None = Field(default=None, min_length=1, max_length=MAX_PDF_BYTES * 4 // 3 + 4)

    @model_validator(mode='after')
    def one_file(self):
        if (self.text is None) == (self.pdf_base64 is None):
            raise ValueError('Передайте текст или PDF.')
        return self


class Quotes(BaseModel):
    model_config = ConfigDict(extra='forbid')
    documents: list[Document] = Field(min_length=2, max_length=3)


def sources(document):
    if document.text is not None:
        raw = document.text.encode()
        pages = [document.text]
    else:
        try:
            raw = b64decode(document.pdf_base64, validate=True)
        except (Base64Error, ValueError) as error:
            raise ValueError('Файл PDF не удалось прочитать.') from error
        if len(raw) > MAX_PDF_BYTES or not raw.startswith(b'%PDF-'):
            raise ValueError('Нужен PDF до 750 КБ.')
        try:
            reader = PdfReader(BytesIO(raw))
            if reader.is_encrypted or len(reader.pages) > MAX_PAGES:
                raise ValueError('Нужен открытый PDF до 10 страниц.')
            pages = [page.extract_text() or '' for page in reader.pages]
        except (PyPdfError, RecursionError, OverflowError) as error:
            raise ValueError('Файл PDF не удалось прочитать.') from error
        if not any(page.strip() for page in pages):
            raise ValueError('В PDF нет читаемого текста. Вставьте подписанные значения вручную.')
    if sum(map(len, pages)) > MAX_TEXT:
        raise ValueError('Документ превышает допустимый объём текста.')
    evidence = [{'page': index, 'line': line, 'text': text.strip()}
                for index, page in enumerate(pages, 1)
                for line, text in enumerate(page.splitlines(), 1) if text.strip()]
    return {'title': document.title, 'sha256': sha256(raw).hexdigest()}, evidence


def numeric(value):
    return Decimal(value.translate(str.maketrans('', '', SPACES)).replace(',', '.'))


def measurements(document):
    source, lines = sources(document)
    fields, issues = {}, {}
    for key, name in DIMENSIONS.items():
        area = key.endswith('_m2')
        units = r'м\s*[²2]|m\s*[²2]' if area else r'см|мм|м|cm|mm|m'
        pattern = re.compile(rf'(?<!\w)(?:{name})\s*[:=–—-]?\s*(?P<number>{NUMBER})\s*(?P<unit>{units})(?!\w|²)', re.I)
        candidates = {}
        for line in lines:
            for match in pattern.finditer(line['text']):
                unit = match['unit'].casefold()
                divisor = 100 if unit in {'см', 'cm'} else 1000 if unit in {'мм', 'mm'} else 1
                val = numeric(match['number']) / divisor
                if val > 0 or area:
                    candidates.setdefault(normalize(key, format(val, 'f')), []).append(line)
        if len(candidates) == 1:
            val, locations = next(iter(candidates.items()))
            fields[key] = {'value': val, 'evidence': locations}
        else:
            issues[key] = {'status': 'conflicting' if candidates else 'missing', 'candidates': candidates}
    return {'document': source, 'fields': fields, 'issues': issues}


def quote_scope(label):
    label = label.casefold()
    # Complex labels need confirmation before attributing one price to a category.
    if re.search(r'[+;/]|\s(?:и|and)\s', label):
        return None
    return next((kind for kind, terms in SCOPE.items() if any(
        re.search(rf'\b{re.escape(term)}\b', label) for term in terms)), None)


def quote(document):
    source, lines = sources(document)
    items = {scope: [] for scope in SCOPE}
    unmapped = []
    stated_total = None
    money = re.compile(rf'(?<![\w,.])(?P<number>{NUMBER})\s*(?:₽|руб\.?|RUB)(?!\w)', re.I)
    for line in lines:
        text = line['text']
        amounts = list(money.finditer(text))
        if text.casefold().startswith(('итого', 'всего', 'total')):
            if len(amounts) == 1:
                stated_total = {'amount_minor': int(numeric(amounts[0]['number']) * 100), 'evidence': line}
            continue
        if not amounts:
            continue
        category = quote_scope(text[:amounts[0].start()])
        if category and len(amounts) == 1:
            items[category].append({'amount_minor': int(numeric(amounts[0]['number']) * 100), 'evidence': line})
        else:
            unmapped.append(line)
    return {'document': source, 'categories': items, 'unmapped': unmapped, 'stated_total': stated_total}


def compare_quotes(documents):
    return {'documents': [quote(document) for document in documents], 'categories': list(SCOPE)}


@router.post('/measurements')
async def inspect_measurements(body: Document):
    return await run_in_threadpool(measurements, body)


@router.post('/quotes')
async def inspect_quotes(body: Quotes):
    return await run_in_threadpool(compare_quotes, body.documents)
