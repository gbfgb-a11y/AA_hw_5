"""Unit tests MCP-сервера. Запуск: python test_mcp_server.py (без мережі та LLM)."""
import asyncio
import json
import os
import sys
import tempfile
import types

os.environ['ORDERS_STATE'] = os.path.join(tempfile.mkdtemp(), 'orders.json')  # до імпорту сервера

import mcp_server  # noqa: E402
from mcp_server import mcp  # noqa: E402


async def call(name: str, args: dict) -> dict:
    result = await mcp.call_tool(name, args)
    blocks = result[0] if isinstance(result, tuple) else result
    return json.loads(blocks[0].text)


def passed(text):
    print(f'PASS — {text}')


async def main():
    names = {t.name for t in await mcp.list_tools()}
    assert names == {'check_order_status', 'search_faq', 'update_order', 'cancel_order', 'process_refund'}
    passed('list_tools: 5 tools')

    data = await call('check_order_status', {'order_id': 1001})
    assert data['order_id'] == 1001 and data['payed'] is True
    passed('check_order_status(1001)')

    assert 'error' in await call('check_order_status', {'order_id': 9999})
    passed('неіснуюче замовлення → error')

    try:
        await mcp.call_tool('check_order_status', {'order_id': -1})
        raise AssertionError('валідація мала спрацювати')
    except Exception as e:
        assert not isinstance(e, AssertionError)
    passed('order_id=-1 відхилено валідацією')

    await call('update_order', {'order_id': 1002, 'changes': {'details': 'тест'}})
    data = await call('check_order_status', {'order_id': 1002})
    assert data['details'] == 'тест' and data['status'] == 'pending' and data['payed'] is False
    passed('update_order змінює лише передане поле')

    assert (await call('cancel_order', {'order_id': 1008}))['cancelled'] == 1008
    assert 'error' in await call('cancel_order', {'order_id': 1001})
    passed('cancel_order: лише pending')

    args = {'order_id': 1001, 'reason': 'брак'}
    assert (await call('process_refund', args))['refunded'] == 1001
    assert 'error' in await call('process_refund', args)
    passed('process_refund: повторне повернення заблоковане')

    assert 'error' in await call('process_refund', {'order_id': 1002, 'reason': 'брак'})
    passed('process_refund: неоплачене замовлення')

    # search_faq з підставними RAG-компонентами (справжні моделі тут не перевіряються)
    class Collection:
        def query(self, **_):
            return {'ids': [['0']], 'documents': [['документ']]}

    ranker = types.SimpleNamespace(rerank=lambda req: req.passages)
    sys.modules.setdefault('flashrank', types.SimpleNamespace(
        RerankRequest=lambda **kw: types.SimpleNamespace(**kw)))
    mcp_server.rag = lambda: (Collection(), ranker)
    assert (await call('search_faq', {'query': 'доставка'}))['results'] == ['документ']
    passed('search_faq (mock RAG)')

    uris = {str(r.uri) for r in await mcp.list_resources()}
    assert uris == {'faq://general', 'policy://refund'}
    passed('list_resources')

    assert 'support_reply' in [x.name for x in await mcp.list_prompts()]
    prompt = await mcp.get_prompt('support_reply', {'customer_name': 'Олег', 'issue_summary': 'оплата'})
    assert 'Олег' in prompt.messages[0].content.text
    passed('list_prompts / get_prompt')

    print('\nAll MCP unit tests passed!')


if __name__ == '__main__':
    asyncio.run(main())
