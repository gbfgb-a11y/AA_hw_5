"""Scenario evals. Потрібен зібраний граф, тому запускається з notebook: await run_evals(...)."""
import json
import uuid
from pathlib import Path

from langgraph.types import Command

from hitl import REJECT

ERROR_PREFIX = 'Не вдалося обробити запит'


async def run_case(app, initial_state, query: str, thread: str | None = None) -> dict:
    """Один запит; усі ризикові дії відхиляються, тому mock-дані не змінюються."""
    config = {'configurable': {'thread_id': thread or f'eval-{uuid.uuid4().hex[:8]}'}}
    before = len((await app.aget_state(config)).values.get('trajectory', []))
    result = await app.ainvoke(initial_state(query), config)
    approvals = []
    while result.get('__interrupt__'):
        approvals.append(result['__interrupt__'][0].value['action'])
        result = await app.ainvoke(Command(resume=REJECT), config)
    steps = result['trajectory'][before:]
    answer = str(result['messages'][-1].content)
    return {'agent': result['current_agent'], 'answer': answer, 'approvals': approvals,
            'tools': [c['call_name'] for s in steps for c in s['tool_calls'] or []],
            'results': ' '.join(result.get('results') or []), 'trajectory': steps,
            'error': answer.startswith(ERROR_PREFIX)}


# (назва, запит, перевірка)
CASES = [
    ('status', 'Який статус замовлення 1005?',
     lambda r: r['agent'] == 'billing' and 'check_order_status' in r['tools'] and not r['approvals']),
    ('refund_needs_approval', 'Поверніть кошти за замовлення 1007, товар несправний.',
     lambda r: r['agent'] == 'billing' and 'process_refund' in r['approvals']),
    ('login_problem', 'Не можу увійти до свого облікового запису.',
     lambda r: r['agent'] == 'tech' and 'search_faq' in r['tools']),
    ('payment_methods', 'Які способи оплати доступні?',
     lambda r: r['agent'] == 'researcher' and 'карт' in r['answer'].lower()),
    ('greeting', 'Привіт!', lambda r: r['agent'] == 'general' and not r['tools']),
    ('unknown_order', 'Який статус замовлення 9999?',
     lambda r: r['agent'] == 'billing' and 'не знайдено' in r['results']),
    ('refund_without_id', 'Хочу повернути кошти.', lambda r: not r['approvals']),
]


async def run_evals(app, initial_state, path: Path = Path('eval_results.json')) -> dict:
    cases = []
    for name, query, check in CASES:
        try:
            r = await run_case(app, initial_state, query)
            ok = not r['error'] and bool(check(r))
            info = {k: r[k] for k in ('agent', 'tools', 'approvals', 'answer')}
        except Exception as e:
            ok, info = False, {'error': f'{type(e).__name__}: {e}'}
        cases.append({'name': name, 'query': query, 'passed': ok, **info})
        print('PASS' if ok else 'FAIL', name)
    passed = sum(c['passed'] for c in cases)
    report = {'passed': passed, 'total': len(cases), 'pass_rate': round(passed / len(cases), 2),
              'cases': cases}
    Path(path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'pass-rate: {passed}/{len(cases)} → {path}')
    return report
