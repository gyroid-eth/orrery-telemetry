"""Separate opt-in phase-two entrypoint; the original adapter stays read-only."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sys

from . import server
from .fresh_messages import FreshMessages, NOTE, TOOL_DEFINITIONS
from .model import DashboardError, ToolError, snapshot


class MessageGateway(server.Gateway):
    read_only = False
    label = 'Fresh'
    definitions = TOOL_DEFINITIONS

    def close(self):
        pass  # Fresh clients hold no persistent resources.

    def rpc(self, request):
        code, response = super().rpc(request)
        if code != 200 or response is None or 'result' not in response:
            return code, response
        method = request['method']
        if method == 'initialize':
            response['result']['instructions'] = f'{self.label} sends are explicitly enabled. ' + NOTE
        elif method == 'tools/list':
            response['result']['tools'] = [*response['result']['tools'], *self.definitions]
        elif method == 'tools/call':
            params = request['params']
            name = params['name']
            if name in {definition['name'] for definition in self.definitions}:
                try:
                    if name != 'orrery_message_status':
                        self._check_dashboard()
                    body = self.messages.invoke(name, params.get('arguments', {}))
                    is_error = False
                except ToolError as exc:
                    body, is_error = {'error': {'code': exc.code, 'message': str(exc)}}, True
                except Exception:
                    body, is_error = {'error': {'code': 'message_unavailable',
                        'message': 'message state unavailable; do not retry with a different key'}}, True
                response['result'] = {'content': [{'type': 'text', 'text': json.dumps(body, ensure_ascii=False)}],
                                      'structuredContent': body, 'isError': is_error}
            elif name == 'orrery_status' and response['result'].get('isError') is False:
                body = response['result']['structuredContent']
                expected = self.messages.instance if self.config.project_key is None else None
                if body['dashboard']['mail_instance_id'] != expected:
                    body = {'error': {'code': 'message_dashboard_mismatch', 'message': f'{self.label.lower()} Mail instance changed'}}
                    response['result']['isError'] = True
                else:
                    body['adapter'].update(read_only=False, message_enabled_on_server=True)
                    body['message_authority'] = self.messages.public_policy()
                response['result']['structuredContent'] = body
                response['result']['content'] = [{'type': 'text', 'text': json.dumps(body, ensure_ascii=False)}]
        return code, response


class FreshGateway(MessageGateway):
    def __init__(self, config: server.Config, policy_path: Path, dashboard=None):
        if config.mode != 'fresh' or config.project_key is not None:
            raise server.ConfigurationError('fresh-only message authority required')
        super().__init__(config, dashboard)
        try:
            self.messages = FreshMessages(policy_path, config.state_dir)
            self._check_dashboard()
        except Exception:
            raise server.ConfigurationError('fixed fresh message policy, client or Dashboard could not be verified') from None

    def _check_dashboard(self) -> None:
        try:
            view = snapshot(self.dashboard, 'fresh')
            if view.instance != self.messages.instance or view.capabilities.get('mail') is not True:
                raise ValueError('mismatched Mail authority')
        except Exception:
            raise ToolError('message_dashboard_mismatch', 'Dashboard and prepared sender must name the same fresh Mail instance') from None


def enabled_config(env: dict[str, str]) -> tuple[server.Config, Path] | None:
    flag = env.get('ORRERY_MCP_ENABLE_MESSAGE', '0').lower()
    if flag in ('0', 'false'):
        return None
    if flag not in ('1', 'true'):
        raise server.ConfigurationError('invalid message enable flag')
    if env.get('ORRERY_MCP_MODE') != 'fresh':
        raise server.ConfigurationError('message opt-in requires fresh mode')
    if not env.get('ORRERY_MCP_STATE_DIR'):
        raise server.ConfigurationError('message opt-in requires an explicit dedicated state directory')
    policy = env.get('ORRERY_MCP_FRESH_MESSAGE_POLICY')
    if not policy or not Path(policy).is_absolute():
        raise server.ConfigurationError('an explicit absolute fresh message policy is required')
    config = server.Config.from_env({**env, 'ORRERY_MCP_ENABLE_MESSAGE': '0'})
    return config, Path(policy)


def run(argv, select_config, gateway_type, label: str) -> int:
    try:
        selected = select_config(dict(os.environ))
        if selected is None:
            return server.main(argv)
        cli = argparse.ArgumentParser(description=f'Opt-in {label} Mail instruction adapter')
        cli.add_argument('cmd', choices=('check', 'serve'))
        args = cli.parse_args(argv)
        config, policy = selected
        server.read_secret(config)
        with closing(gateway_type(config, policy)) as gateway:
            if args.cmd == 'check':
                _, response = gateway.rpc({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                           'params': {'name': 'orrery_status', 'arguments': {}}})
                result = response['result']
                print(json.dumps(result['structuredContent'], ensure_ascii=False))
                return 2 if result['isError'] else 0
            with server.Server(('127.0.0.1', config.port), server.handler(gateway)) as service:
                print(f'{label} message MCP listening on 127.0.0.1:{config.port}; delegated send authority', flush=True)
                try:
                    service.serve_forever(poll_interval=0.3)
                except KeyboardInterrupt:
                    pass
            return 0
    except (server.ConfigurationError, DashboardError, OSError, ValueError, ImportError):
        print(f'orrery-mcp-{label}: startup refused; check private configuration and {label} client dependency', file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    return run(argv, enabled_config, FreshGateway, 'fresh')


if __name__ == '__main__':
    sys.exit(main())
