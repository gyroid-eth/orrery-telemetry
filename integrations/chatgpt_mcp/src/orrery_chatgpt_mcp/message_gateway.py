"""Shared opt-in Mail instruction gateway; the original adapter stays read-only."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import sys

from . import server
from .message_requests import NOTE
from .model import DashboardError, ToolError


class MessageGateway(server.Gateway):
    read_only = False
    label = ''
    definitions: tuple[dict, ...] = ()

    def close(self):
        pass  # Subclasses override when holding persistent resources.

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
