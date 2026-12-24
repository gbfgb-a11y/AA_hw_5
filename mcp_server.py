"""MCP Server інтернет-магазину. Запуск: python mcp_server.py"""
import contextlib
import json
import os
import sys
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from shop_data import FAQ, ORDERS

BASE = Path(__file__).resolve().parent
STATE_FILE = Path(os.getenv('ORDERS_STATE', BASE / 'orders_state.json'))
RERANK_MODEL = os.getenv('RERANK_MODEL', 'ms-marco-MultiBERT-L-12')  # мультимовний

mcp = FastMCP(name='shop_support_server', log_level='WARNING',
              instructions='Замовлення, повернення коштів та FAQ інтернет-магазину.')

OrderId = Annotated[int, Field(ge=1, description='ID замовлення, напр. 1001')]


class OrderChanges(BaseModel):
    """Поля для часткового оновлення замовлення (усі необовʼязкові)."""
    status: Literal['executed', 'pending', 'cancelled'] | None = Field(None, description='Новий статус')
    details: str | None = Field(None, description='Деталі замовлення')
    payed: bool | None = Field(None, description='Чи оплачено')


# ── Стан замовлень переживає перезапуск процесу ──
def load_orders() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding='utf-8'))
    return json.loads(json.dumps(ORDERS))


def save_orders(orders: dict) -> None:
    tmp = STATE_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(orders, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(STATE_FILE)


def reply(**data) -> str:
    return json.dumps(data, ensure_ascii=False)


def not_found(order_id: int) -> str:
    return reply(error=f'Замовлення {order_id} не знайдено')


# ── RAG (ДЗ2): ChromaDB + reranker, ліниве завантаження ──
@lru_cache(maxsize=1)
def rag():
    # stdout зайнятий протоколом MCP, тому весь вивід бібліотек іде в stderr
    with contextlib.redirect_stdout(sys.stderr):
        import chromadb
        from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction
        from flashrank import Ranker

        collection = chromadb.PersistentClient(path=str(BASE / 'chroma_db')).get_or_create_collection(
            name='FAQ_collection',
            embedding_function=SentenceTransformerEmbeddingFunction(
                model_name='paraphrase-multilingual-MiniLM-L12-v2'),
            metadata={'hnsw:space': 'cosine'},
        )
        collection.upsert(ids=[str(i) for i in range(len(FAQ))], documents=FAQ)
        ranker = Ranker(model_name=RERANK_MODEL, max_length=256,
                        cache_dir=str(BASE / 'flashrank_cache'))
    return collection, ranker


# ── Tools ──
@mcp.tool()
def check_order_status(order_id: OrderId) -> str:
    """Отримати всю інформацію про замовлення: статус, товар, оплату, деталі доставки.
    Тільки читання. Використовуй перед будь-якою зміною замовлення.
    """
    try:
        order = load_orders().get(str(order_id))
        return reply(order_id=order_id, **order) if order else not_found(order_id)
    except (OSError, ValueError) as e:
        return reply(error=f'Сховище замовлень недоступне: {e}')


@mcp.tool()
def search_faq(query: Annotated[str, Field(min_length=3, description='Запит своїми словами')]) -> str:
    """Пошук правил магазину та інструкцій у FAQ (доставка, оплата, повернення, акаунт, сайт).
    Повертає до 3 найрелевантніших записів. Тільки читання.
    """
    try:
        from flashrank import RerankRequest
        collection, ranker = rag()
        res = collection.query(query_texts=[query], n_results=8)
        passages = [{'id': i, 'text': d} for i, d in zip(res['ids'][0], res['documents'][0])]
        with contextlib.redirect_stdout(sys.stderr):
            ranked = ranker.rerank(RerankRequest(query=query, passages=passages))
        return reply(results=[p['text'] for p in ranked[:3]])
    except Exception as e:  # моделі можуть не завантажитись
        return reply(error=f'FAQ-пошук недоступний: {e}')


@mcp.tool()
def update_order(order_id: OrderId, changes: OrderChanges) -> str:
    """Змінити окремі поля замовлення (РИЗИКОВА ДІЯ, потрібне підтвердження людини).
    Передавай тільки ті поля, які треба змінити. Нових замовлень не створює.
    """
    orders = load_orders()
    order = orders.get(str(order_id))
    if not order:
        return not_found(order_id)
    data = changes.model_dump(exclude_none=True)
    if not data:
        return reply(error='Немає полів для оновлення')
    order.update(data)
    save_orders(orders)
    return reply(updated=order_id, changes=data)


@mcp.tool()
def cancel_order(order_id: OrderId) -> str:
    """Скасувати ще не виконане замовлення (РИЗИКОВА ДІЯ, потрібне підтвердження людини).
    Кошти не повертає: для цього є process_refund.
    """
    orders = load_orders()
    order = orders.get(str(order_id))
    if not order:
        return not_found(order_id)
    if order['status'] != 'pending':
        return reply(error=f"Скасувати можна лише pending, зараз: {order['status']}")
    order['status'] = 'cancelled'
    save_orders(orders)
    return reply(cancelled=order_id)


@mcp.tool()
def process_refund(order_id: OrderId,
                   reason: Annotated[str, Field(min_length=3, description='Причина повернення')]) -> str:
    """Повернути кошти за оплачене замовлення і скасувати його (РИЗИКОВА ДІЯ, потрібне
    підтвердження людини). Повторне повернення за те саме замовлення неможливе.
    """
    orders = load_orders()
    order = orders.get(str(order_id))
    if not order:
        return not_found(order_id)
    if order.get('refunded'):
        return reply(error='Кошти за це замовлення вже повернуті')
    if not order['payed']:
        return reply(error='Замовлення не оплачене, повертати нічого')
    order.update(status='cancelled', refunded=True)
    save_orders(orders)
    return reply(refunded=order_id, reason=reason,
                 timestamp=datetime.now(timezone.utc).isoformat())


# ── Resources ──
@mcp.resource('faq://general')
def faq_resource() -> str:
    """Повний FAQ магазину (read-only)."""
    return json.dumps(FAQ, ensure_ascii=False)


@mcp.resource('policy://refund')
def refund_policy() -> str:
    """Правила скасування та повернення коштів (read-only)."""
    return ('Правила: скасувати можна лише невідправлене замовлення (status=pending). '
            'Повернення коштів можливе лише за оплачене замовлення, один раз, '
            'на початковий спосіб оплати, зазвичай 3–10 робочих днів.')


# ── Prompt ──
@mcp.prompt()
def support_reply(customer_name: str, issue_summary: str, tone: str = 'professional') -> str:
    """Шаблон відповіді клієнту. tone: professional | empathetic | concise."""
    tones = {'professional': 'Сформулюй ввічливу, чітку відповідь',
             'empathetic': 'Сформулюй теплу відповідь з визнанням незручностей',
             'concise': 'Сформулюй коротку відповідь без зайвих фраз'}
    return (f'{tones.get(tone, tones["professional"])} клієнту {customer_name}. '
            f'Тема: {issue_summary}. Спирайся лише на наведені факти, '
            'вкажи, що виконано, а що ні, та наступний крок.')


if __name__ == '__main__':
    rag()
    print('RAG готовий, сервер: http://127.0.0.1:8000/mcp', file=sys.stderr)
    mcp.run(transport='streamable-http')
