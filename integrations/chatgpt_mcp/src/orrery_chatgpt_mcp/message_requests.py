"""Shared preview, durable claim and local receipt handling for fixed Mail authorities."""
from __future__ import annotations

from hashlib import sha256
import hmac
import json
import math
import re
import time
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from .model import MAIL_INSTANCE, ToolError, _schema

KEY = re.compile(r'[A-Za-z0-9_.:-]{1,128}')
PREVIEW_SECONDS = 300
MAX_INTENTS = 10000
MAX_RECIPIENTS = 16
NOTE = ('Mail acceptance is not proof of notification delivery or agent execution. '
        'Status only reads saved local evidence; unknown results stay unknown and are never resent automatically. '
        'Chat confirmation is not server-verified human approval; the operator delegates send authority.')


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value: object) -> str:
    return sha256(canonical(value).encode('utf-8')).hexdigest()


def positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def bounded_text(value: object, size: int, *, multiline: bool = False) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        if len(value.encode('utf-8')) > size:
            return False
    except UnicodeError:
        return False
    return not any((ord(c) < 32 and (not multiline or c not in '\n\t')) or ord(c) == 127 for c in value)


def message_tools(label: str, instance_pattern: str) -> list[dict]:
    preview_fields = {
        'idempotency_key': {'type': 'string', 'pattern': '^' + KEY.pattern + '$'},
        'mail_instance_id': {'type': 'string', 'pattern': '^' + instance_pattern + '$'},
        'target_agent_id': {'type': 'integer', 'minimum': 1},
        'expected_target_name': {'type': 'string'},
        'subject': {'type': 'string', 'maxLength': 200},
        'body_md': {'type': 'string', 'maxLength': 65536},
    }
    definitions = [
        {'name': 'orrery_message_preview', 'title': f'Preview a {label} Mail instruction',
         'description': 'Persist the exact body and one allowed recipient without sending. ' + NOTE,
         'inputSchema': _schema(preview_fields, list(preview_fields)),
         'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
        {'name': 'orrery_message_commit', 'title': f'Send the previewed {label} Mail instruction',
         'description': 'One durable send claim; requires the exact preview ID and digest. ' + NOTE,
         'inputSchema': _schema({'idempotency_key': preview_fields['idempotency_key'],
                                 'preview_id': {'type': 'string'}, 'content_digest': {'type': 'string'}},
                                ['idempotency_key', 'preview_id', 'content_digest']),
         'annotations': {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': True, 'openWorldHint': False}},
        {'name': 'orrery_message_status', 'title': f'Read saved {label} Mail send evidence',
         'description': 'Read only the saved local receipt; never contact Mail, send, replay or change the ledger. ' + NOTE,
         'inputSchema': _schema({'idempotency_key': preview_fields['idempotency_key']}, ['idempotency_key']),
         'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    ]
    for definition in definitions:
        definition['securitySchemes'] = [{'type': 'noauth'}]
    return definitions


_BASE_TOOL_DEFINITIONS = message_tools('message', MAIL_INSTANCE.pattern)


class MessageRequests:
    """Preview, claim and expose local send evidence for a fixed Mail authority."""
    tool_definitions = _BASE_TOOL_DEFINITIONS
    kind = 'message'
    announcement = 'sends are explicitly enabled. ' + NOTE
    authority = 'delegated send authority'
    preview_seconds = PREVIEW_SECONDS

    def public_policy(self) -> dict:
        return {'mail_instance_id': self.instance, 'sender_agent_id': self.sender_id,
                'recipients': json.loads(canonical(self.policy['recipients'])),
                'approval_mode': 'operator_delegated', 'unknown_recovery': 'operator_review_no_automatic_resend'}

    def _envelope(self, args: dict) -> dict:
        if (args['mail_instance_id'] != self.instance or not positive(args['target_agent_id'])
                or not isinstance(args['expected_target_name'], str)):
            raise ToolError('recipient_not_allowed', 'recipient does not match the fixed authority')
        recipient = {'target_agent_id': args['target_agent_id'],
                     'expected_target_name': args['expected_target_name'], 'kind': 'to'}
        if recipient not in self.policy['recipients']:
            raise ToolError('recipient_not_allowed', 'recipient does not match the fixed authority')
        if (not bounded_text(args['subject'], 200)
                or not bounded_text(args['body_md'], 65536, multiline=True)):
            raise ToolError('invalid_arguments', 'subject or body is empty, unsafe or too large')
        return {'recipients': [recipient], 'subject': args['subject'], 'body_md': args['body_md']}

    def invoke(self, name: str, args: object) -> dict:
        definition = next((d for d in self.tool_definitions if d['name'] == name), None)
        if definition is None:
            raise ToolError('unknown_tool', f'unknown {self.kind} tool')
        if not isinstance(args, dict) or set(args) != set(definition['inputSchema']['required']):
            raise ToolError('invalid_arguments', 'supply exactly the documented fields')
        key = args.get('idempotency_key')
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ToolError('invalid_arguments', 'invalid idempotency key')
        key_hash = digest(key)
        if name.endswith('_status'):
            return self._public(self._record(key_hash))
        self.check()
        if name.endswith('_preview'):
            return self.preview(key_hash, self._envelope(args))
        if (not isinstance(args['preview_id'], str) or not isinstance(args['content_digest'], str)
                or len(args['preview_id']) != 36 or not re.fullmatch(r'[a-f0-9]{64}', args['content_digest'])):
            raise ToolError('invalid_arguments', 'invalid preview proof')
        return self.commit(key_hash, args['preview_id'], args['content_digest'])

    def _request_id(self, key_hash: str) -> str:
        return str(uuid5(NAMESPACE_URL, 'urn:orrery:mcp:message:' + canonical(
            [self.instance, self.sender_id, key_hash])))

    def _check_saved(self, envelope: dict) -> None:
        """Refuse a saved envelope that would not be accepted as a new one."""
        if (not isinstance(envelope, dict) or set(envelope) != {'recipients', 'subject', 'body_md'}
                or not isinstance(envelope['recipients'], list) or len(envelope['recipients']) != 1):
            raise ValueError
        recipient = envelope['recipients'][0]
        if (not isinstance(recipient, dict)
                or set(recipient) != {'target_agent_id', 'expected_target_name', 'kind'}
                or recipient['kind'] != 'to'):
            raise ValueError
        self._envelope(dict(mail_instance_id=self.instance,
            target_agent_id=recipient['target_agent_id'], expected_target_name=recipient['expected_target_name'],
            subject=envelope['subject'], body_md=envelope['body_md']))

    def _verify(self, envelope: dict) -> None:
        """Ask outside this process whether a new request could be carried out now."""
        try:
            self.verify_target(envelope['recipients'][0])
        except Exception:
            raise ToolError('recipient_unavailable', 'Mail could not verify the active recipient; nothing sent') from None

    def _bound(self, record: dict, key_hash: str) -> dict:
        if (not isinstance(record, dict) or set(record) != {'binding', 'preview_id', 'request_id',
                'content_digest', 'envelope', 'created_at', 'expires_at', 'state', 'receipt'}):
            raise ToolError(f'{self.kind}_state_invalid', f'saved {self.kind} evidence is inconsistent; preserve state and do not retry')
        if record.get('binding') != self.binding:
            raise ToolError(f'{self.kind}_binding_changed', 'request belongs to a different fixed authority')
        try:
            envelope = record['envelope']
            self._check_saved(envelope)
            expected_digest = digest({'instance': self.instance, 'sender': self.sender_id,
                                      'message': envelope})
            if (record['content_digest'] != expected_digest or record['request_id'] != self._request_id(key_hash)
                    or str(UUID(record['preview_id'])) != record['preview_id']
                    or record['state'] not in ('previewed', 'sending', 'unknown', 'accepted')
                    or any(type(record[key]) not in (int, float) or not math.isfinite(record[key])
                           for key in ('created_at', 'expires_at'))
                    or record['expires_at'] != record['created_at'] + self.preview_seconds):
                raise ValueError
            if record['state'] == 'accepted':
                verified = self._receipt_projection(record['receipt'])
                if verified is None or verified != record['receipt']:
                    raise ValueError
            elif record['receipt'] is not None:
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, ToolError):
            raise ToolError(f'{self.kind}_state_invalid', f'saved {self.kind} evidence is inconsistent; preserve state and do not retry') from None
        return record

    def _record(self, key_hash: str) -> dict:
        return self._bound(self.state.read(key_hash), key_hash)

    def preview(self, key_hash: str, envelope: dict) -> dict:
        content_digest = digest({'instance': self.instance, 'sender': self.sender_id, 'message': envelope})
        with self.state.transaction() as db:
            old = self.state.get(db, key_hash)
            if old is not None:
                self._bound(old, key_hash)
                if old['content_digest'] != content_digest:
                    raise ToolError('idempotency_conflict', 'this key already belongs to different content')
                return self._public(old, preview=True)
        self._verify(envelope)
        now = time.time()
        record = {'binding': self.binding, 'preview_id': str(uuid4()),
                  'request_id': self._request_id(key_hash),
                  'content_digest': content_digest, 'envelope': envelope,
                  'created_at': now, 'expires_at': now + self.preview_seconds, 'state': 'previewed', 'receipt': None}
        with self.state.transaction() as db:
            old = self.state.get(db, key_hash)
            if old is not None:
                self._bound(old, key_hash)
                if old['content_digest'] != content_digest:
                    raise ToolError('idempotency_conflict', 'this key already belongs to different content')
                record = old
            else:
                self._make_room(db, now)
                self.state.put(db, key_hash, record)
        return self._public(record, preview=True)

    def _make_room(self, db, now: float) -> None:
        if db.execute('SELECT count(*) FROM intents').fetchone()[0] >= MAX_INTENTS:
            raise ToolError(f'{self.kind}_ledger_full', 'local ledger is full; do not delete unresolved send evidence')

    def commit(self, key_hash: str, preview_id: str, content_digest: str) -> dict:
        with self.state.transaction() as db:
            record = self.state.get(db, key_hash)
            if record is None:
                raise ToolError('not_found', 'preview not found')
            self._bound(record, key_hash)
            if (not hmac.compare_digest(record['preview_id'], preview_id)
                    or not hmac.compare_digest(record['content_digest'], content_digest)):
                raise ToolError('preview_mismatch', 'commit must match the exact preview')
            if record['state'] != 'previewed':
                return self._public(record)
            if not record['created_at'] <= time.time() < record['expires_at']:
                raise ToolError('preview_expired', 'preview expired or clock moved backwards; nothing sent')
            record['state'] = 'sending'
            self.state.put(db, key_hash, record)
        # The claim is durable before transport. A crash keeps it unknown.
        try:
            self.check()
            projected = self.send(record)
        except Exception:
            projected = None
        record['receipt'] = projected
        record['state'] = 'accepted' if projected is not None else 'unknown'
        with self.state.transaction() as db:
            current = self._bound(self.state.get(db, key_hash), key_hash)
            if current['state'] == 'accepted':
                record = current  # Preserve any already persisted acceptance.
            else:
                self.state.put(db, key_hash, record)
        return self._public(record)

    @staticmethod
    def _status(record: dict) -> str:
        if record['state'] == 'previewed' and not record['created_at'] <= time.time() < record['expires_at']:
            return 'expired'
        return 'unknown' if record['state'] == 'sending' else record['state']

    def _public(self, record: dict, *, preview: bool = False) -> dict:
        result = {'status': self._status(record), 'preview_id': record['preview_id'], 'content_digest': record['content_digest'],
                  'request_id': record['request_id'], 'mail_instance_id': self.instance,
                  'sender_agent_id': self.sender_id, 'expires_at': record['expires_at'],
                  'recipients': json.loads(canonical(record['envelope']['recipients'])),
                  'receipt': record['receipt'], 'execution_status': 'unobserved',
                  'automatic_resend': False, 'note': NOTE}
        if preview:
            result['message'] = json.loads(canonical(record['envelope']))
        return result
