"""The person at this computer reads each waiting launch request in a terminal and starts it, or does not.

Only this command can start one. The adapter never loads this module, and a connected app only reaches the adapter.
"""
from __future__ import annotations

import json
import os
import sys
import termios

from .bundled_server import enabled_config
from .model import read_loopback_json, snapshot
from .server import ConfigurationError
from .spawn_requests import SpawnDashboard, SpawnRequests, refusal_code


def visible(text: str) -> str:
    """Spell out control characters and everything else that is not printable. Newline, tab and the full-width space stay."""
    return ''.join(c if c in '\n\t\u3000' or c.isprintable() else c.encode('unicode_escape').decode() for c in text)


def marked(task: str, columns: int) -> list[str]:
    """The rows on the screen, each with a mark. A long line would otherwise continue without it and pass for this command's own text."""
    rows = []
    for line in visible(task).split('\n'):
        row, used = '  | ', 4
        for c in line:
            width = 8 if c == '\t' else 1 if c.isascii() else 2  # The most that a terminal uses.
            if used + width > columns:
                rows.append(row)
                row, used = '  | ', 4
            row += c
            used += width
        rows.append(row)
    return rows


class Approval(SpawnRequests):
    """The recorded requests, plus the one POST that starts an agent."""

    def waiting(self) -> list[tuple[str, dict]]:
        with self.state.transaction() as db:
            rows = [(key, json.loads(record)) for key, record in db.execute('SELECT key, record FROM intents ORDER BY rowid')]
        return [(key, record) for key, record in rows
                if record.get('binding') == self.binding and self._status(self._bound(record, key)) == 'previewed']

    def body(self, record: dict) -> dict:
        """What the person reads and what `y` sends. The fixed fields come last, so a registration cannot change them."""
        return {**self._fields(record['envelope']), 'async': True, 'dry_run': False}

    def shown(self, record: dict) -> str:
        fields = self.body(record)
        rows = marked(fields.pop('task'), os.get_terminal_size().columns or 80)
        # The number stands next to the question: the top of a long task may have left the screen, and even its history.
        return '\n'.join([visible(f"\nLaunch request: {record['envelope']['launch']}"),
                          *(visible(f'  {name}: {json.dumps(value, ensure_ascii=False)}') for name, value in fields.items()),
                          '  task:', *rows, f'  rows in the task: {len(rows)}'])

    def send(self, record: dict) -> dict | None:
        print('Starting...', flush=True)
        try:
            answer = read_loopback_json(self.dashboard.host, self.dashboard.port, '/api/spawn', timeout=120, user_agent='orrery-mcp-approve',
                                        body=self.body(record))
        except KeyboardInterrupt:  # The Dashboard may already have it.
            print('The result is unknown. This request is not sent again; look for the agent in the Dashboard.')
            raise
        if answer.get('ok') is True:
            return self._receipt_projection({'agent': answer.get('child_name')})
        failure = answer.get('failure')
        if isinstance(failure, dict) and failure.get('cleanup_incomplete') is False:  # Otherwise an agent may be left behind.
            return self._receipt_projection({'reason': refusal_code(answer)})
        return None


def main() -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('orrery-mcp-approve: run this in a terminal on this computer', file=sys.stderr)
        return 2
    try:
        config, _, launches = enabled_config(dict(os.environ)) or (None, None, None)
        if launches is None:
            raise ConfigurationError('use the ORRERY_MCP_* settings of the adapter, with ORRERY_MCP_ENABLE_SPAWN=1')
        approval = Approval(launches, config.state_dir, SpawnDashboard(config.dashboard_url))
        waiting = approval.waiting()
        if not waiting:
            print('No launch request is waiting.')
        for key, record in waiting:
            print(approval.shown(record))
            termios.tcflush(sys.stdin, termios.TCIFLUSH)  # Keys pressed before this text appeared do not answer it.
            if input('Start this agent? [y/N] ').strip().lower() != 'y':
                print('Not started.')
                continue
            approval.check()
            snapshot(approval.dashboard, config.mode, project_key=config.project_key)
            result = approval.commit(key, record['preview_id'], record['content_digest'])
            print({'accepted': f"Started as {result.get('agent')}. The Dashboard shows when it is ready.",
                   'refused': f"Not started. The Dashboard refused it: {result.get('reason')}"}.get(
                result['status'], 'The result is unknown. This request is not sent again; look for the agent in the Dashboard.'))
        return 0
    except (EOFError, KeyboardInterrupt):
        print('\nStopped.')
        return 130
    except (OSError, ValueError, termios.error) as exc:
        print('orrery-mcp-approve: ' + visible(str(exc)), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
