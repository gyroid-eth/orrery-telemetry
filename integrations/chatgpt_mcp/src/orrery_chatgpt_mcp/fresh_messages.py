"""Fresh-only delegated sends through a prepared, fixed protected Mail client."""
from __future__ import annotations

import asyncio
from pathlib import Path
import time

from .message_requests import (
    KEY,
    MAX_INTENTS,
    MAX_RECIPIENTS,
    NOTE,
    PREVIEW_SECONDS,
    MessageRequests,
    bounded_text,
    canonical,
    digest,
    message_tools,
    positive,
)
from .message_state import MessageState, read_private_json
from .model import AGENT_NAME, MAIL_INSTANCE, ToolError

INSTANCE = MAIL_INSTANCE
TOOL_DEFINITIONS = message_tools('fresh', INSTANCE.pattern)


class BoundMail:
    """No context, credential, module or endpoint is accepted from tools."""
    def __init__(self, context: Path):
        from agentstack_mail.fresh_client import FreshBoundClient
        self.client = FreshBoundClient(context)
        self.check()
        self.instance = self.client.context['mail_instance_id']
        self.sender_id = self.client.context['mail_agent_id']
        self.binding_digest = self.client.context_digest

    def check(self) -> None:
        context, _ = self.client._load()
        if context['server_mode'] != 'fresh':
            raise ValueError('fresh mode required')

    def call(self, tool: str, args: dict, request_id: str | None = None) -> dict:
        return asyncio.run(self.client.call(tool, args, request_id=request_id))


class FreshMessages(MessageRequests):
    tool_definitions = TOOL_DEFINITIONS

    def __init__(self, policy_path: Path, state_dir: Path):
        self.path = policy_path
        self.policy = read_private_json(policy_path)
        self._validate_policy(self.policy)
        self.policy_digest = digest(self.policy)
        self.mail = BoundMail(Path(self.policy['context_path']))
        if (self.mail.instance != self.policy['mail_instance_id']
                or self.mail.sender_id != self.policy['sender_agent_id']):
            raise ValueError('fresh sender and instance do not match the fixed policy')
        self.instance, self.sender_id = self.mail.instance, self.mail.sender_id
        self.binding = digest({'policy': self.policy_digest, 'context': self.mail.binding_digest})
        self.state = MessageState(state_dir)

    @staticmethod
    def _validate_policy(policy: dict) -> None:
        required = {'kind', 'context_path', 'mail_instance_id', 'sender_agent_id', 'recipients'}
        if (set(policy) != required or policy['kind'] != 'orrery-mcp-fresh-message-policy-v1'
                or not isinstance(policy['mail_instance_id'], str)
                or not INSTANCE.fullmatch(policy['mail_instance_id']) or not positive(policy['sender_agent_id'])
                or not isinstance(policy['context_path'], str)
                or not Path(policy['context_path']).is_absolute()
                or Path(policy['context_path']).resolve() != Path(policy['context_path'])):
            raise ValueError('invalid fixed fresh message policy')
        recipients = policy['recipients']
        if not isinstance(recipients, list) or not 1 <= len(recipients) <= MAX_RECIPIENTS:
            raise ValueError('an explicit allowlist of 1 to 16 recipients is required')
        seen = set()
        for recipient in recipients:
            if (not isinstance(recipient, dict)
                    or set(recipient) != {'target_agent_id', 'expected_target_name', 'kind'}
                    or not positive(recipient['target_agent_id'])
                    or not isinstance(recipient['expected_target_name'], str)
                    or not AGENT_NAME.fullmatch(recipient['expected_target_name'])
                    or recipient['kind'] != 'to' or recipient['target_agent_id'] in seen):
                raise ValueError('invalid or duplicate allowlisted recipient')
            seen.add(recipient['target_agent_id'])

    def check(self) -> None:
        try:
            if digest(read_private_json(self.path)) != self.policy_digest:
                raise ValueError('changed policy')
            self.mail.check()
        except Exception:
            raise ToolError('message_configuration_changed', 'fixed message authority is unavailable; no send attempted') from None

    def verify_target(self, recipient):
        target = self.mail.call('whois', {k: v for k, v in recipient.items() if k != 'kind'})
        if (not isinstance(target, dict) or target.get('mail_instance_id') != self.mail.instance
                or type(target.get('target_agent_id')) is not int
                or target['target_agent_id'] != recipient['target_agent_id']
                or target.get('name') != recipient['expected_target_name'] or target.get('state') != 'active'):
            raise ValueError('unverified target')

    def send(self, record):
        receipt = self.mail.call('send_message', record['envelope'], record['request_id'])
        return self._receipt(receipt, record)

    def _receipt_projection(self, value: object) -> dict | None:
        if (not isinstance(value, dict) or value.get('mail_instance_id') != self.mail.instance
                or not positive(value.get('sender_id')) or value['sender_id'] != self.mail.sender_id
                or not positive(value.get('message_id')) or value.get('delivery_status') != 'notification_pending'
                or not bounded_text(value.get('thread_id'), 512) or not bounded_text(value.get('created_ts'), 128)):
            return None
        return {key: value[key] for key in ('mail_instance_id', 'message_id', 'sender_id', 'thread_id',
                                           'created_ts', 'delivery_status')}

    def _receipt(self, value: object, record: dict) -> dict | None:
        projected = self._receipt_projection(value)
        if projected is None or value.get('decision_only') is not False:
            return None
        targets = record['envelope']['recipients']
        rows = value.get('recipients')
        if (not isinstance(rows, list) or len(rows) != len(targets)
                or any(not isinstance(row, dict) or not positive(row.get('agent_id'))
                       or row['agent_id'] != target['target_agent_id'] or row.get('kind') != target['kind']
                       for row, target in zip(rows, targets))):
            return None
        return projected
