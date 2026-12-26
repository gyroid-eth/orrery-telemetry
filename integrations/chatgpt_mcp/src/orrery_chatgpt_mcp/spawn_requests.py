"""Check a launch that the operator registered and record the request. Only spawn_approve.py can start it."""
from __future__ import annotations

import json
from pathlib import Path
import re

from .message_requests import KEY, MessageRequests, bounded_text, digest
from .message_state import MessageState, read_private_json
from .model import AGENT_NAME, Dashboard, DashboardError, ToolError, _schema, read_loopback_json

LAUNCH = re.compile(r'[a-z0-9][a-z0-9_-]{0,31}')
MAX_TASK = 4000  # The Dashboard passes a parentless agent no more than this.
# C1 controls, line and direction controls, and tags: whoever approves the task could not see them.
UNSEEN = re.compile(r'[\x80-\x9f\u2028-\u202e\u2066-\u2069\U000e0000-\U000e007f]')
MAX_WAITING = 20  # So that the person who approves them reads a short list.
CODE = re.compile(r'[a-z_]{1,40}')
NOTE = ('No tool here can approve or start an agent. The person at the computer reads a recorded request in a terminal there '
        'and starts it or not. An accepted request names the agent; orrery_get_agent shows whether it is running. '
        'An unknown result stays unknown and the request is never sent again.')


class SpawnDashboard(Dashboard):
    """The read-only client plus one POST that is always a dry run: it registers and starts nothing."""

    def dry_run(self, fields: dict) -> dict:
        return read_loopback_json(self.host, self.port, '/api/spawn', timeout=30, user_agent='orrery-mcp-spawn',
                                  body={**fields, 'dry_run': True})


def refusal_code(answer: dict) -> str | None:
    """The fixed code of a refusal. The Dashboard's own error text can name the folder, so it is never passed on."""
    failure = answer.get('failure')
    code = failure.get('code') if isinstance(failure, dict) else None
    return code if isinstance(code, str) and CODE.fullmatch(code) else None


def read_launches(path: Path) -> dict:
    """The operator's registration: a short name -> the /api/spawn fields fixed for it."""
    data = read_private_json(path)
    launches = data.get('launches')
    if (set(data) != {'kind', 'launches'} or data['kind'] != 'orrery-mcp-spawn-v1'
            or not isinstance(launches, dict) or not launches
            or not all(LAUNCH.fullmatch(name) and isinstance(fields, dict)
                       and all(isinstance(fields.get(key), str) and fields[key] for key in ('dir', 'provider', 'model'))
                       for name, fields in launches.items())):
        raise ValueError('invalid launch registration')
    return launches


def spawn_tools(launches: list[dict]) -> list[dict]:
    key = {'type': 'string', 'pattern': '^' + KEY.pattern + '$'}
    launch = {'type': 'string', 'enum': [row['launch'] for row in launches],
              'description': '; '.join(f"{row['launch']}: {row['provider']} {row['model']}" for row in launches)}
    return [
        {'name': 'orrery_spawn_preview', 'title': 'Check a registered ORRERY launch',
         'description': 'Give a registered name and a task. The operator fixed the folder, model, tools and permissions. ' + NOTE,
         'inputSchema': _schema({'idempotency_key': key, 'launch': launch, 'task': {'type': 'string', 'maxLength': MAX_TASK}},
                                ['idempotency_key', 'launch', 'task']),
         'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False},
         'securitySchemes': [{'type': 'noauth'}]},
        {'name': 'orrery_spawn_status', 'title': 'Read a recorded ORRERY launch request',
         'description': 'Read whether a recorded request is waiting (previewed), expired, accepted, refused or unknown. ' + NOTE,
         'inputSchema': _schema({'idempotency_key': key}, ['idempotency_key']),
         'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False},
         'securitySchemes': [{'type': 'noauth'}]},
    ]


class SpawnRequests(MessageRequests):
    """The preview, ledger and status of a Mail send, used for a launch. There is no sender and no commit tool."""
    kind = 'spawn'
    announcement = 'launch requests are explicitly enabled. ' + NOTE
    authority = 'launch requests only; orrery_chatgpt_mcp.spawn_approve starts them'
    preview_seconds = 600
    instance = sender_id = None

    def __init__(self, path: Path, state_dir: Path, dashboard: SpawnDashboard):
        self.path, self.dashboard = path, dashboard
        self.launches = read_launches(path)
        self.binding = digest(self.launches)
        self.tool_definitions = spawn_tools([self._shown(name) for name in sorted(self.launches)])
        self.state = MessageState(state_dir, self.kind)

    def _shown(self, launch: str) -> dict:
        """All that a connected app learns about a registered launch. The folder stays on this computer."""
        return {'launch': launch, 'provider': self.launches[launch]['provider'], 'model': self.launches[launch]['model']}

    def public_policy(self) -> dict:
        return {'launches': [self._shown(name) for name in sorted(self.launches)], 'approval_mode': 'terminal_on_this_computer'}

    def check(self) -> None:
        try:
            if read_launches(self.path) == self.launches:
                return
        except (OSError, ValueError):
            pass
        raise ToolError('spawn_configuration_changed', 'the registered launches changed; the operator must restart the adapter')

    def _envelope(self, args: dict) -> dict:
        launch, task = args['launch'], args['task']
        if not isinstance(launch, str) or launch not in self.launches:
            raise ToolError('launch_not_registered', 'choose one of the registered launches')
        if not bounded_text(task, 4 * MAX_TASK, multiline=True) or len(task) > MAX_TASK or UNSEEN.search(task):
            raise ToolError('invalid_arguments', 'task is empty, unsafe or too long')
        return {'launch': launch, 'task': task}

    def _check_saved(self, envelope: dict) -> None:
        if self._envelope(envelope) != envelope:
            raise ValueError

    def _make_room(self, db, now: float) -> None:
        """Remove what expired unapproved, and let only a few wait. A request that was approved always stays."""
        db.execute('PRAGMA secure_delete=ON')  # Otherwise the removed task stays readable in the file.
        waiting = 0
        for key, text in db.execute('SELECT key, record FROM intents').fetchall():
            record = json.loads(text)
            if record['state'] != 'previewed':
                continue
            if now >= record['expires_at']:  # Not by _status: it also says expired while the clock is set back.
                db.execute('DELETE FROM intents WHERE key=?', (key,))
            elif record['binding'] == self.binding:
                waiting += 1
        if waiting >= MAX_WAITING:
            raise ToolError('spawn_queue_full', f'{MAX_WAITING} requests already wait for the person at the computer; nothing was recorded')
        super()._make_room(db, now)

    def _fields(self, envelope: dict) -> dict:
        # The fixed fields come last, so not even a registration can loosen them.
        return {**self.launches[envelope['launch']], 'task': envelope['task'], 'standalone': True, 'require_spawn_root': True}

    def _verify(self, envelope: dict) -> None:
        try:
            answer = self.dashboard.dry_run(self._fields(envelope))
        except DashboardError:
            raise ToolError('spawn_check_failed', 'the Dashboard did not complete the check; nothing was recorded') from None
        if answer.get('ok') is not True or answer.get('dry_run') is not True:
            reason = refusal_code(answer) or 'no reason given'
            raise ToolError('spawn_refused', f'the Dashboard would not start this launch: {reason}; nothing was recorded')

    @staticmethod
    def _receipt_projection(value: object) -> dict | None:
        """The conclusive answer to an approved launch: the agent's name, or the code for why it was refused."""
        if not isinstance(value, dict) or len(value) != 1:
            return None
        [(name, text)] = value.items()
        form = {'agent': AGENT_NAME, 'reason': CODE}.get(name)
        return {name: text} if form and isinstance(text, str) and form.fullmatch(text) else None

    @staticmethod
    def _status(record: dict) -> str:
        status = MessageRequests._status(record)
        return 'refused' if status == 'accepted' and 'reason' in record['receipt'] else status

    def _public(self, record: dict, *, preview: bool = False) -> dict:
        envelope = record['envelope']
        return {'status': self._status(record), **self._shown(envelope['launch']), **(record['receipt'] or {}), 'expires_at': record['expires_at'],
                **({'task': envelope['task']} if preview else {}), 'note': NOTE}
