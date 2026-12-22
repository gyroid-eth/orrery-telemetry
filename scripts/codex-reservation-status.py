#!/usr/bin/env python3
"""Read-only diagnostic for the current ORRERY Codex plugin's hook trust."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re

from codex_plugin_trust import AppServer, TrustUnavailable, payload_digest, plugin_hooks


def reservation_status(hooks: list[dict] | None, matcher: str = '^apply_patch$',
                       script: str = 'run-reservation-guard.sh', *, core_home: Path) -> str:
    if hooks is None:
        return 'unknown'
    matches = [h for h in hooks
               if h.get('eventName') in ('preToolUse', 'PreToolUse', 'pre_tool_use')
               and h.get('matcher') == matcher
               and script in str(h.get('command', (h.get('handler') or {}).get('command', '')))]
    if not matches:
        return 'missing'
    if len(matches) != 1:
        return 'unknown'
    hook = matches[0]
    source = hook.get('sourcePath')
    if not isinstance(source, str) or not Path(source).is_absolute():
        return 'unknown'
    runner = Path(source).parent.parent / 'scripts' / script
    handler = hook.get('handler') or {'type': hook.get('handlerType'),
                                      'command': hook.get('command'), 'async': hook.get('async', False)}
    if (hook.get('source') != 'plugin' or hook.get('isManaged') is not False
            or handler.get('type') != 'command' or handler.get('async', False) is not False
            or handler.get('command') not in {f'"$PLUGIN_ROOT/scripts/{script}"',
                                               '"' + str(runner) + '"'}):
        return 'unknown'
    if hook.get('enabled') is not True:
        return 'disabled'
    if hook.get('trustStatus') != 'trusted':
        return 'needs_review'
    required = [
        'hooks/check-codex-file-reservation.py', 'hooks/check-file-reservation.sh',
        'bin/lib/protected_roots.py',
    ]
    if script == 'run-shell-reservation-guard.sh':
        required.append('hooks/codex_shell_targets.py')
    if not all((core_home / name).is_file() for name in required):
        return 'core_update_required'
    return 'trusted'


def lifecycle_report(hooks: list[dict] | None) -> str:
    states = [(h.get('eventName'), h.get('trustStatus'),
               Path(str(h.get('command', (h.get('handler') or {}).get('command', ''))).strip('"\'')).name)
              for h in hooks or [] if h.get('source') == 'plugin']
    review = [
        f'{event}:{script} ({state})' if re.fullmatch(r'[A-Za-z0-9._-]+', script) else f'{event} ({state})'
        for event, state, script in states
        if isinstance(event, str) and event.isidentifier() and state in ('modified', 'untrusted')
    ]
    if review:
        return f'warn: {len(review)} ORRERY Codex hooks need review in /hooks — ' + ', '.join(review)
    if hooks and len(states) == len(hooks) and all(state == 'trusted' for _, state, _ in states):
        return f'ok: All {len(hooks)} discovered ORRERY Codex hooks are trusted'
    return 'note: Codex lifecycle hook approval is unknown. Inspect the ORRERY hooks in /hooks.'


def stale_cache_report(hooks: list[dict] | None, expected_root: Path | None) -> str | None:
    if not hooks or expected_root is None or not expected_root.is_dir():
        return None
    roots = set()
    for hook in hooks:
        source = hook.get('sourcePath')
        if hook.get('source') == 'plugin' and isinstance(source, str) and Path(source).is_absolute():
            path = Path(source)
            if path.name == 'hooks.json' and path.parent.name == 'hooks':
                roots.add(path.parent.parent)
    try:
        expected_digest = payload_digest(expected_root)
    except (OSError, TrustUnavailable):
        return None
    for cached in sorted(roots):
        try:
            actual_digest = payload_digest(cached)
        except (OSError, TrustUnavailable):
            return f'warn: cached ORRERY Codex plugin is unreadable ({cached}). Refresh the plugin and review /hooks.'
        if actual_digest != expected_digest:
            return (f'warn: cached ORRERY Codex plugin is stale ({cached}; '
                    f'payload_digest differs from {expected_root}). Refresh the plugin and review /hooks.')
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex-binary', required=True)
    parser.add_argument('--codex-home', type=Path, required=True)
    parser.add_argument('--cwd', type=Path, required=True)
    parser.add_argument('--plugin-id')
    parser.add_argument('--core-home', type=Path, default=Path(
        os.environ.get('AGENTSTACK_HOME') or Path.home() / '.agentstack'))
    parser.add_argument('--expected-plugin-root', type=Path)
    parser.add_argument('--lifecycle-only', action='store_true')
    args = parser.parse_args()
    if args.plugin_id is None and not args.lifecycle_only:
        parser.error('--plugin-id is required for the reservation guard diagnostic')
    try:
        with AppServer(args.codex_binary, args.codex_home, args.cwd, timeout=5) as server:
            hooks = plugin_hooks(server, args.cwd, args.plugin_id)
    except (TrustUnavailable, OSError, ValueError, TypeError, AttributeError):
        hooks = None
    if args.lifecycle_only and hooks == []:
        return
    print(lifecycle_report(hooks))
    stale = stale_cache_report(hooks, args.expected_plugin_root)
    if stale:
        print(stale)
    if args.lifecycle_only:
        return
    for tool, state in (
        ('apply_patch', reservation_status(hooks, core_home=args.core_home)),
        ('managed shell', reservation_status(hooks, '^(Bash|exec_command|shell_command|shell)$',
                                             'run-shell-reservation-guard.sh', core_home=args.core_home)),
    ):
        if state == 'trusted':
            print(f'ok: Codex {tool} reservation guard is enabled and its current hook definition is trusted')
        elif state == 'core_update_required':
            print(f'warn: Codex {tool} reservation guard is inactive (core update required). '
                  'Refresh the core installation, then start a new Codex process.')
        else:
            print(f'warn: Codex {tool} reservation guard is {state}. Edits may be unguarded. '
                  'Refresh the core installation and plugin, review /hooks, then start a new Codex process.')


if __name__ == '__main__':
    main()
