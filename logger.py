import time
import hashlib
from datetime import datetime, timezone
from langchain_core.messages import BaseMessage
import json
from pydantic import BaseModel

def to_serializable(obj):
    """Перетворює об'єкти LangChain/Pydantic на JSON-сумісні структури."""
    if isinstance(obj, BaseMessage):
        return {
            "type": obj.type,                         # human / ai / tool
            "content": obj.content,
            "name": getattr(obj, "name", None),
            "tool_calls": getattr(obj, "tool_calls", None),
            "tool_call_id": getattr(obj, "tool_call_id", None),
        }
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    return str(obj)


def to_plain(value):
    """Гарантує, що значення складається лише з str/int/float/list/dict/None."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=to_serializable))

class TrajectoryLogger:
    """Логування траєкторії виконання агента."""

    def __init__(self):
        self.steps = []
        self.start_time = time.monotonic()

    def log_step(
        self,
        step: int,
        node: str,
        input: str,
        output: str,
        tool_calls: list = None,
        agent_name: str = 'unknown'
    ) -> dict:

          self.steps.append({
              'step': step,
              'agent_name': agent_name,
              'node': node,
              'input': to_plain(input) or [],
              'output': to_plain(output) or [],
              'tool_calls': to_plain(tool_calls) or [],
              'timestamp': datetime.now(tz=timezone.utc).isoformat(),
              'elapsed_ms': int(
                  (time.monotonic() - self.start_time) * 1000
              ),
          })
          return self.steps[-1]

    def make_signature(self, tool_calls: list) -> str | None:
        if not tool_calls:
            return None

        payload = json.dumps(
            tool_calls,
            sort_keys=True,
            ensure_ascii=False,
            default=str
        )

        return hashlib.sha256(payload.encode()).hexdigest()

    def detect_loop(self, window: int = 6, threshold: int = 3) -> bool:
        recent = self.steps[-window:]

        signatures = [
            self.make_signature(step['tool_calls'])
            for step in recent
            if step['tool_calls']
        ]

        if not signatures:
            return False

        last_signature = signatures[-1]

        return signatures.count(last_signature) >= threshold

    def reset(self):
        self.steps = []
        self.start_time = time.monotonic()

    def save(self, filepath: str):
        logs = {
            'total_steps': len(self.steps),
            'total_time_ms': int(
                (time.monotonic() - self.start_time) * 1000
            ),
            'trajectory': self.steps,
        }

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(logs, f, ensure_ascii=False, indent=2)

        print(
            f'Trajectory saved: {filepath} ({len(self.steps)} steps)'
        )