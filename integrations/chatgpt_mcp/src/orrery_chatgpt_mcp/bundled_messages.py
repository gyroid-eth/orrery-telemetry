"""Fixed operator-prepared daemon binding for the bundled Mail protocol."""
from pathlib import Path

from .message_requests import MessageRequests, digest, message_tools, positive
from .message_state import MessageState, read_private_json
from .model import LEGACY_MAIL_INSTANCE, ToolError


class BundledMessages(MessageRequests):
    tool_definitions = message_tools('bundled', LEGACY_MAIL_INSTANCE.pattern)
    def __init__(self, profile_path: Path, state_dir: Path, project_key: str | None):
        from agentstack_codex_app.daemon_runtime import DaemonRuntime, connection_at, profile_at

        self.path = profile_path
        self.profile = profile_at(profile_path)
        self.connection = connection_at(self.profile['connection'])
        scope = self.connection.get('scope_mode', 'project')
        if project_key is None:
            if scope != 'instance' or self.profile['project_key'] != self.connection.get('canonical_project_key'):
                raise ValueError('instance scope requires its canonical sender profile')
        elif scope != 'project' or self.profile['project_key'] != project_key:
            raise ValueError('project scope requires its configured sender profile')
        self.instance = self.connection['expected_server_instance_id']
        self.sender_id = self.profile['agent_id']
        self.policy = {'recipients': [
            {'target_agent_id': peer['id'], 'expected_target_name': peer['name'], 'kind': 'to'}
            for peer in self.profile['peers']
        ]}
        self.binding = digest({'profile': self.profile, 'connection': self.connection})
        self.check()
        self.state = MessageState(state_dir)
        self.runtime = DaemonRuntime.open(profile_path)
        if (not isinstance(self.runtime, DaemonRuntime) or self.runtime.profile != self.profile
                or self.runtime.connection != self.connection):
            self.runtime.close()
            raise ValueError('runtime authority changed')

    def check(self):
        try:
            if (read_private_json(self.path) != self.profile
                    or read_private_json(Path(self.profile['connection'])) != self.connection):
                raise ValueError('binding changed')
        except (OSError, ValueError):
            raise ToolError('message_configuration_changed', 'fixed sender profile or connection changed') from None

    def verify_target(self, recipient):
        peer = self.runtime.call('whois', {'agent_name': recipient['expected_target_name']})
        if peer['id'] != recipient['target_agent_id'] or peer['name'] != recipient['expected_target_name']:
            raise ValueError('unverified recipient')

    def send(self, record):
        envelope = record['envelope']
        recipient = envelope['recipients'][0]['expected_target_name']
        result = self.runtime.call('send_message', {
            'to': [recipient], 'subject': envelope['subject'], 'body_md': envelope['body_md'],
            'thread_id': record['request_id'], 'convert_images': False,
        })
        if (not isinstance(result, dict) or result.get('verified_sender') is not True
                or type(result.get('count')) is not int or result['count'] != 1):
            return None
        deliveries = result.get('deliveries')
        if not isinstance(deliveries, list) or len(deliveries) != 1 or not isinstance(deliveries[0], dict):
            return None
        delivery = deliveries[0]
        payload = delivery.get('payload')
        if (delivery.get('project') != self.profile['project_key'] or not isinstance(payload, dict)
                or payload.get('from') != self.profile['name'] or payload.get('to') != [recipient]
                or payload.get('cc') not in (None, []) or payload.get('bcc') not in (None, [])
                or payload.get('thread_id') != record['request_id'] or payload.get('subject') != envelope['subject']):
            return None
        if 'body_md' in payload:
            if payload['body_md'] != envelope['body_md']:
                return None
        elif payload.get('body_omitted') is not True:
            return None
        return self._receipt_projection({'message_id': payload.get('id')})

    def _receipt_projection(self, value):
        if isinstance(value, dict) and positive(value.get('message_id')):
            return {'message_id': value['message_id']}
        return None
