"""Daemon side of the fresh Desktop bridge.

Kept apart from ``fresh_bridge`` so hook contexts can load the route/guard
helpers without importing the daemon or wake modules.
"""
from __future__ import annotations

import asyncio
import os
import queue
import threading

from agentstack_mail.fresh_child import prepare
from agentstack_mail.fresh_client import FreshBoundClient
from agentstack_mail.fresh_launch import identity, operation
from agentstack_mail.fresh_runtime import _read_private, _write_private
from agentstack_mail.storage_origin_contract import B1Error, canonical

from .daemon import (BridgeConfig, BridgeDaemon, _recv_payload, _state_for_event,
                     wake_execution_settings, wake_timing_settings)
from .fresh_bridge import LifecycleQueue, reference
from .hook_entry import append_spool, validate_event
from .identity_store import external_id_for


class FreshBridge(BridgeDaemon):
    def __init__(self,app):
        self.app=app
        runtime=app.directory
        self.config=BridgeConfig(runtime_dir=runtime,socket_path=runtime/'bridge.sock',
            spool_path=runtime/'hook-events.jsonl',retry_path=runtime/'retry.jsonl',snapshot_path=runtime/'snapshot.json',
            project_key='',agent_mail_endpoint=app.template.context['endpoint'],
            codex_sessions_root=app.sessions,**wake_execution_settings(os.environ),**wake_timing_settings(os.environ))
        self._events=queue.Queue();self._stop=threading.Event();self._worker=None
        from .fresh_app_delivery import AppDelivery
        self.delivery=AppDelivery(app,self.config)
        self._events=LifecycleQueue(self.delivery)

    def _handle_connection(self,connection):
        try:
            payload=_recv_payload(connection)
            if 'fresh_receipt' in payload:
                if set(payload)!={'fresh_receipt','session_id','agent_id'}:raise ValueError
                reference(payload['session_id'],payload['agent_id'])
                self._events.put(payload);response={'ok':True}
            else:
                event=validate_event(payload)
                # Hook events and receipts share the serial worker's ordering.
                self._events.put(event)
                notice=self.delivery.take(event)
                response=dict(ok=True,external_id=external_id_for(event['session_id'],event['agent_id']))
                if notice is not None:response['fresh_notification']=notice
        except (B1Error,OSError,ValueError,KeyError,TypeError):response={'ok':False}
        try:connection.sendall(canonical(response).encode()+b'\n')
        except OSError:pass

    def process_event(self,event,*,sequence=None,**unused):
        event=validate_event(event);sid,sub=event['session_id'],event['agent_id']
        transcript=self.app.transcript(sid);path=self.app.path(sid,sub)
        if path.exists():
            if event['hook_event_name']=='SubagentStop' and path.with_suffix('.stopped.json').exists():
                return external_id_for(sid,sub)
            client=self.app.resolve(sid,sub)
        else:
            if event['hook_event_name'] not in {'SessionStart','SubagentStart'}:
                raise B1Error('FRESH_APP_START_REQUIRED')
            parent=self.app.template if sub is None else self.app.resolve(sid)
            slot='app-'+reference(sid,sub)[:32]
            result=asyncio.run(prepare(parent,slot,'App'+reference(sid,sub)[:24],'codex',
                event.get('model') or 'unknown','Codex Desktop lifecycle'))
            client=FreshBoundClient(result['context_path'])
            row=dict(kind='orrery-fresh-app-route-v1',session_id=sid,agent_id=sub,
                client_context=str(client.path),context_digest=client.context_digest,
                transcript_path=str(transcript),parent_context=str(parent.path),**identity(client))
            try:_write_private(path,row)
            except FileExistsError:
                if _read_private(path)!=row:raise B1Error('FRESH_APP_ROUTE_MISMATCH') from None
            client=self.app.resolve(sid,sub)
        with self.delivery.admission, operation(self.app.directory):
            # Older work must not publish a waiting projection over a newer
            # accepted start, even while that start is still in this queue.
            if sequence is not None and self.delivery.accepted.get(str(path),0)!=sequence:
                return None
            # SessionStart begins a live turn; only an observed Stop permits wake.
            state=dict(session_id=sid,agent_id=sub,state=('working' if event['hook_event_name'] in
                {'SessionStart','SubagentStart'} else _state_for_event(event)),event=event['hook_event_name'],cwd=event['cwd'])
            temporary=path.with_suffix('.state-next.json')
            # Worker is serial; replace only the non-authoritative lifecycle projection.
            try:temporary.unlink()
            except FileNotFoundError:pass
            _write_private(temporary,state);os.replace(temporary,path.with_suffix('.state.json'))
            if event['hook_event_name']=='SubagentStop':
                try:_write_private(path.with_suffix('.stopped.json'),dict(stopped=True))
                except FileExistsError:pass
        return external_id_for(sid,sub)

    def _process_event_batch(self, event):
        """Process FIFO entries individually; leave the unclaimed tail queued."""
        processed = 0
        while event is not None:
            sequence = None
            if isinstance(event, tuple):event, sequence = event
            try:
                if 'fresh_receipt' in event:self.delivery.receipt(event)
                elif self.process_event(event,sequence=sequence) is not None:
                    self.delivery.processed(event,sequence)
            except (B1Error,OSError,ValueError,KeyError,TypeError):
                if 'fresh_receipt' not in event:append_spool(event,self.config.spool_path)
            processed += 1
            # An acquired entry is processed even if stop arrived after get().
            # Never prefetch a batch: receipts in the remaining tail stay FIFO.
            if processed >= 64 or self._stop.is_set():break
            try:event = self._events.get_nowait()
            except queue.Empty:break
        return processed

    def _worker_loop(self):
        # Reuse the existing sanitized event spool/queue. No delivery DB or watcher.
        for path in sorted(self.config.spool_path.parent.glob('.hook-events.jsonl.drain-*')):
            self._queue_event_file(path)
        try:
            while not self._stop.is_set():
                try:event=self._events.get(timeout=self.config.wake_poll_seconds)
                except queue.Empty:
                    self.queue_spool(self.config.spool_path);event=None
                self._process_event_batch(event)
                if self._stop.is_set():break
                try:self.delivery.tick()
                except (B1Error,OSError,ValueError,KeyError,TypeError):pass
        finally:self.delivery.close()
