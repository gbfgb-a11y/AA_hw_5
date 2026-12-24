"""Human-in-the-loop для ризикових MCP-tools: approve / reject / edit.

python hitl.py — self-test логіки рішень. Сценарії на живому графі запускає notebook.
"""
import uuid
from pathlib import Path

from langgraph.types import Command

APPROVE = {'approved': True}
REJECT = {'approved': False, 'reason': 'немає підстав'}
EDIT = {'approved': True, 'args': {'reason': 'Брак підтверджено оператором'}}


def apply_decision(args: dict, decision) -> tuple[bool, dict, str]:
    """(виконувати?, фінальні аргументи, позначка). Усе незрозуміле = відмова."""
    if not isinstance(decision, dict) or decision.get('approved') is not True:
        reason = decision.get('reason', 'не вказана') if isinstance(decision, dict) else 'не вказана'
        return False, args, f'відхилено: {reason}'
    edits = decision.get('args') or {}
    # Оператор може уточнити параметри дії, але не підмінити замовлення чи додати поля
    if 'order_id' in edits and edits['order_id'] != args.get('order_id'):
        return False, args, 'відхилено: order_id змінювати не можна'
    if set(edits) - set(args):
        return False, args, 'відхилено: невідомі параметри'
    new_args = {**args, **edits}
    return True, new_args, 'параметри змінено людиною' if new_args != args else 'підтверджено людиною'


SCENARIOS = [('approve', 1001, APPROVE), ('reject', 1004, REJECT), ('edit', 1007, EDIT)]


async def run_scenarios(app, initial_state, state_file: Path):
    """Три сценарії на process_refund. Скидає mock-замовлення перед запуском."""
    Path(state_file).unlink(missing_ok=True)
    report = {}
    for name, order_id, decision in SCENARIOS:
        config = {'configurable': {'thread_id': f'hitl-{name}-{uuid.uuid4().hex[:6]}'}}
        print(f'\n=== {name.upper()}: замовлення {order_id} ===')
        result = await app.ainvoke(
            initial_state(f'Поверніть кошти за замовлення {order_id}, товар несправний.'), config)
        seen = False
        while result.get('__interrupt__'):
            action = result['__interrupt__'][0].value
            print('interrupt():', action)
            is_refund = action['action'] == 'process_refund'
            seen = seen or is_refund
            answer = decision if is_refund else REJECT  # інші дії в сценарії не дозволяємо
            print('рішення:', answer)
            result = await app.ainvoke(Command(resume=answer), config)
        for line in result['results']:
            print('результат:', line)
        print('відповідь:', result['messages'][-1].content)
        if not seen:
            print('УВАГА: агент не запропонував process_refund, сценарій не відпрацював')
        report[name] = {'interrupted': seen, 'results': result['results']}
    return report


def self_test():
    args = {'order_id': 1007, 'reason': 'брак'}
    assert apply_decision(args, APPROVE)[:2] == (True, args)
    assert apply_decision(args, REJECT)[0] is False
    ok, edited, _ = apply_decision(args, EDIT)
    assert ok and edited['reason'] == EDIT['args']['reason'] and edited['order_id'] == 1007
    assert apply_decision(args, {'approved': True, 'args': {'order_id': 1001}})[0] is False
    assert apply_decision(args, {'approved': 'yes'})[0] is False
    print('PASS — approve / reject / edit')


if __name__ == '__main__':
    self_test()
