"""Finite authenticated-reader client for the opt-in cockpit input adapter.

No connection or process starts on import. No request text is kept on this
object, written to disk, or placed in a URL. The reader supplies owner/scope;
phone payloads cannot replace them. A failed commit is never retried here.
"""
from __future__ import annotations

import http.client
import os
from pathlib import Path

try:
    from . import http_operator
except ImportError:
    import http_operator
import json
import re
import secrets
import socket
import threading
import time
from urllib.parse import quote
from unicodedata import category

try:
    from .question_screen import valid_choice
except ImportError:
    from question_screen import valid_choice

try:
    from .agent_card import BROWSER_MODES
except ImportError:
    from agent_card import BROWSER_MODES

CONTRACT='orrery-mobile-pane-v1'
STEER_HEADER='X-ORRERY-Mobile-Steer'
INSTANCE_IDENTITY_HEADER='X-ORRERY-Mobile-Instance-Identity'
RECEIPT_HEADER='X-ORRERY-Mobile-Receipt'
RECEIPT_OPERATIONS=frozenset({'commit','cancel','status'})
STEER_OPERATIONS=frozenset({'capability','prepare','commit','status','cancel'})
INSTANCE_IDENTITY_OPERATIONS=frozenset({'capability','targets','preview','prepare','commit','cancel',
                                        'status','keys','interrupt','image','file','queue'})
MAX_JSON_BYTES=16384
MAX_IMAGE_BYTES=10*1024*1024
MAX_IMAGE_JSON=4*((MAX_IMAGE_BYTES+2)//3)+MAX_JSON_BYTES
MAX_FILE_BYTES=50*1024*1024
MAX_FILE_JSON=4*((MAX_FILE_BYTES+2)//3)+MAX_JSON_BYTES
FILE_FORMAT=re.compile(r'(?:[a-z0-9]{1,32})?\Z')
ATTACHMENT_JSON_LIMITS={'image':MAX_IMAGE_JSON,'file':MAX_FILE_JSON}
MAX_PREVIEW_LINES=200
MAX_PREVIEW_BYTES=16384
MAX_PREVIEW_OFFSET=1000000
MAX_PREVIEW_JSON_BYTES=65536
LEGACY_PREVIEW_SECONDS=60
HEX=re.compile(r'[a-f0-9]{64}\Z')
SNAPSHOT=re.compile(r'[a-f0-9]{32}\Z')
MAIL_INSTANCE_ID=re.compile(r'(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z')
EPOCH=re.compile(r'[a-f0-9]{32}\Z')
NAME=re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,95}\Z')
EFFORT=re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
QUESTION_TOKEN=re.compile(r'[A-Za-z0-9_-]{32}\Z')
OPERATIONS={'targets':{'epoch','name'},'preview':{'epoch','choice'},'prepare':{'epoch','choice','revision','text'},
            'commit':{'epoch','intent','confirmation'},'cancel':{'epoch','intent'},'status':{'epoch','intent'},
            'image':{'epoch','choice','revision','image'},'file':{'epoch','choice','revision','file'},
            'keys':{'epoch','choice','revision','key'},'interrupt':{'epoch','choice','revision'},
            'queue':{'epoch','action'},
            'session':{'epoch','action'}}
KEYS={'up','down','left','right','enter','esc','tab','backspace','ctrl-c',
      'pageup','pagedown','wheelup','wheeldown'}
KEY_ERRORS=frozenset({'input_key_invalid','input_key_rate_limited','input_command_mismatch','input_busy','input_disabled',
    'input_choice_unavailable','input_target_changed','input_epoch_changed'})
RECEIPT_ERROR=re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
STOP_NOW=('working','waiting')  # What the person's screen said when they pressed Exit again.
SESSION_ACTIONS={'view':{'name'},'exit':{'ticket'},'resume':{'ticket'},'reconfigure':{'ticket','value'},
                 'computer_use':{'ticket','value'},'browser_mode':{'ticket','value'},
                 'permissions':{'ticket','value'},'effort':{'ticket','value'},'switch':{'ticket','value'},
                 'speed':{'ticket','value'}}

def valid_key(value):
    return isinstance(value,str) and (value in KEYS or
        len(value)==1 and category(value) not in {'Cc','Cf','Cs','Zl','Zp'})

def plain_steer_text(value):
    return (isinstance(value,str) and bool(value) and value==value.strip()
            and value[0] not in '/!$>'
            and not any(category(char) in {'Cc','Cf','Cs','Zl','Zp'} for char in value)
            and len(value.encode('utf-8'))<=4096)


def composed_steer_text(value):
    return (isinstance(value,str) and bool(value.strip()) and value.lstrip()[0] not in '/!$>'
            and not any(c!='\n' and category(c) in {'Cc','Cf','Cs','Zl','Zp'} for c in value)
            and len(value.encode('utf-8'))<=4096)


_EGO_FIELDS = {'browser_auth', 'browser_profile'}


def _valid_browser_choice(mode, options):
    if mode not in BROWSER_MODES:
        return False
    if not _EGO_FIELDS.intersection(options):
        return True
    profile = options.get('browser_profile')
    return (mode == 'ego'
            and ('browser_auth' not in options or options['browser_auth'] in ('public', 'login'))
            and ('browser_profile' not in options or isinstance(profile, str)
                 and re.fullmatch(r"""[^,"'\\\x00-\x1f]{1,64}""", profile) is not None))


def request_fields(operation,payload,*,steer=False,instance_identity=False):
    if instance_identity and operation not in INSTANCE_IDENTITY_OPERATIONS:return False
    fields=set() if operation=='capability' else OPERATIONS.get(operation)
    if fields is None or not isinstance(payload,dict):return False
    fields=set(fields)
    validate=composed_steer_text if steer==2 else plain_steer_text
    if operation=='queue':
        action=payload.get('action')
        if not _matches(EPOCH,payload.get('epoch')):return False
        if action!='capability':
            if (action not in ('queue','queue-status','promote') or not validate(payload.get('text'))
                    or not _matches(HEX,payload.get('choice')) or not _matches(HEX,payload.get('revision'))):return False
            fields|={'choice','revision','text'}
            if action!='queue' and steer==2:
                if not _matches(EPOCH,payload.get('queueId')):return False
                fields.add('queueId')
    if operation=='preview':
        fields|={key for key in ('lines','bytes','offset','snapshot') if key in payload}
        if 'cols' in payload or 'rows' in payload:fields|={'cols','rows'}
    if operation=='session':
        action=payload.get('action')
        if not isinstance(action,str) or action not in SESSION_ACTIONS or not _matches(EPOCH,payload.get('epoch')):
            return False
        fields|=SESSION_ACTIONS[action]
        if action=='view':
            if not _matches(NAME,payload.get('name')):return False
            if 'resume' in payload:
                if payload['resume'] is not True:return False
                fields.add('resume')
            if 'mail_instance_id' in payload or 'mail_agent_id' in payload:
                fields|={'mail_instance_id','mail_agent_id'}
                if (not _matches(MAIL_INSTANCE_ID,payload.get('mail_instance_id')) or type(payload.get('mail_agent_id')) is not int
                        or payload['mail_agent_id']<=0):return False
        elif not _matches(EPOCH,payload.get('ticket')):return False
        if action=='exit' and 'after_turn' in payload:
            if payload['after_turn'] is not True or payload.get('stop_now','working') not in STOP_NOW:return False
            fields|={'after_turn','stop_now'}&set(payload)
        if action in ('switch','reconfigure') and not isinstance(payload.get('value'),dict):return False
        if action=='computer_use' and payload.get('value') not in ('off','view','control'):return False
        if action=='browser_mode':
            if not _valid_browser_choice(payload.get('value'), payload):return False
            fields |= _EGO_FIELDS.intersection(payload)
        if action=='effort':
            value=payload.get('value')
            if value is not None and (not isinstance(value,str) or not _matches(EFFORT,value)):return False
        if action=='speed' and payload.get('value') not in ('fast','standard'):return False
        if action=='permissions':
            value=payload.get('value')
            if (not isinstance(value,dict) or set(value)-_EGO_FIELDS!={'computer_use','browser_mode'}
                    or value['computer_use'] not in ('off','view','control')
                    or not _valid_browser_choice(value['browser_mode'], value)):return False
    if operation=='targets' and ('mail_instance_id' in payload or 'mail_agent_id' in payload):
        if not instance_identity:return False
        fields|={'mail_instance_id','mail_agent_id'}
        if (not _matches(MAIL_INSTANCE_ID,payload.get('mail_instance_id')) or type(payload.get('mail_agent_id')) is not int
                or payload['mail_agent_id']<=0):return False
    if operation in ATTACHMENT_JSON_LIMITS and 'label' in payload:
        if payload.get(operation) is None or not isinstance(payload['label'],str) or not 1<=len(payload['label'])<=256:
            return False
        fields.add('label')
    if operation=='keys' and not valid_key(payload.get('key')):return False
    if operation=='prepare' and 'question' in payload:
        question=payload['question']
        if (not isinstance(question,dict) or set(question)!={'token','choice'}
                or not _matches(QUESTION_TOKEN,question['token']) or not valid_choice(question['choice'])):return False
        fields.add('question')
    if operation=='prepare' and 'mode' in payload:
        if not steer or payload['mode']!='steer' or 'question' in payload or not validate(payload.get('text')):
            return False
        fields.add('mode')
    if set(payload)!=fields:return False
    if operation=='preview':
        for key,low,high in (('lines',1,MAX_PREVIEW_LINES),('bytes',4,MAX_PREVIEW_BYTES),
                             ('offset',0,MAX_PREVIEW_OFFSET)):
            if key in payload and (type(payload[key]) is not int or not low<=payload[key]<=high):
                return False
        if 'snapshot' in payload and ('offset' not in payload or not _matches(SNAPSHOT,payload['snapshot'])):
            return False
        # The viewer's terminal size; not combined with a history page.
        if 'cols' in payload and ('offset' in payload
                or type(payload['cols']) is not int or not 20<=payload['cols']<=500
                or type(payload['rows']) is not int or not 5<=payload['rows']<=200):
            return False
    if operation=='file' and payload['file'] is not None:
        file=payload['file']
        return (isinstance(file,dict) and set(file)=={'format','data'}
                and _matches(FILE_FORMAT,file['format'])
                and isinstance(file['data'],str) and 0<len(file['data'])<=4*((MAX_FILE_BYTES+2)//3))
    return True


def _checked_question(value):
    required={'token','kind','harness','mode','body','choices','draft_empty'}
    if (not isinstance(value,dict) or not required <= set(value) <= required|{'multiple'}
            or value['kind']!='question' or value['harness'] not in ('hermes','codex','dsh','agy','claude') or value['mode'] not in ('choice','other')
            or not _matches(QUESTION_TOKEN,value['token']) or type(value['draft_empty']) is not bool or type(value.get('multiple',False)) is not bool
            or not isinstance(value['body'],str) or not 1<=len(value['body'])<=1000
            or not isinstance(value['choices'],list) or len(value['choices'])>9):
        raise InputUnavailable('input_response_invalid')
    for index,option in enumerate(value['choices'],1):
        if (not isinstance(option,dict) or not {'id','label'} <= set(option) <= {'id','label','other','input','description','checked'}
                or type(option['id']) is not int or option['id']!=index
                or not isinstance(option['label'],str) or not 1<=len(option['label'])<=400
                or 'description' in option and (not isinstance(option['description'],str) or len(option['description'])>1000)
                or value.get('multiple',False)!=('checked' in option)
                or 'checked' in option and type(option['checked']) is not bool
                or 'input' in option and (option['input'] is not True or 'other' in option)
                or 'other' in option and (option['other'] is not True or index!=len(value['choices']))):
            raise InputUnavailable('input_response_invalid')



def _checked_approval(value):
    if (not isinstance(value, dict) or value.get('state') not in ('ready','terminal')
            or not isinstance(value.get('body'),str) or len(value['body'])>8192
            or not isinstance(value.get('reason'),str) or len(value['reason'])>4096
            or not (value.get('title') is None or isinstance(value['title'],str) and len(value['title'])<=100)):
        raise InputUnavailable('input_response_invalid')
    if value['state']=='terminal':
        if set(value)!={'state','title','body','reason','message'} or not isinstance(value['message'],str) or len(value['message'])>512:
            raise InputUnavailable('input_response_invalid')
        return
    if (set(value)!={'state','title','body','reason','token','choices','selected','default'}
            or not _matches(QUESTION_TOKEN,value['token'])
            or not isinstance(value['choices'],list) or not 2<=len(value['choices'])<=9
            or type(value['selected']) is not int or type(value['default']) is not int):
        raise InputUnavailable('input_response_invalid')
    for index,option in enumerate(value['choices'],1):
        if (not isinstance(option,dict) or set(option) not in ({'id','label'},{'id','label','tell'},{'id','label','other'})
                or type(option['id']) is not int or option['id']!=index
                or not isinstance(option['label'],str) or not 1<=len(option['label'])<=400
                or 'tell' in option and option['tell'] is not True
                or 'other' in option and option['other'] is not True):
            raise InputUnavailable('input_response_invalid')
    if not 1<=value['selected']<=len(value['choices']) or not 1<=value['default']<=len(value['choices']):
        raise InputUnavailable('input_response_invalid')

def attachment_error(operation,reason):
    return (operation in ATTACHMENT_JSON_LIMITS and isinstance(reason,str)
            and re.fullmatch(operation+r'_[a-z_]+',reason) is not None)

def key_error(operation,reason):
    return operation=='keys' and isinstance(reason,str) and reason in KEY_ERRORS


class InputUnavailable(ValueError):
    def __init__(self,reason,*,status=None,code=None):
        super().__init__(reason)
        self.status=status
        self.code=code


def decode_json(data,*,max_bytes=MAX_JSON_BYTES):
    if not isinstance(data,bytes) or len(data)>max_bytes: raise InputUnavailable('input_json_invalid')
    def pairs(items):
        result={}
        for key,value in items:
            if key in result: raise InputUnavailable('input_json_invalid')
            result[key]=value
        return result
    def constant(value): raise InputUnavailable('input_json_invalid')
    try: value=json.loads(data.decode('utf-8'),object_pairs_hook=pairs,parse_constant=constant)
    except (ValueError,UnicodeError,RecursionError): raise InputUnavailable('input_json_invalid') from None
    if not isinstance(value,dict): raise InputUnavailable('input_json_invalid')
    return value


def _matches(pattern,value):
    return isinstance(value,str) and pattern.fullmatch(value) is not None


def _public_target(value,*,proof=True,instance_identity=False):
    expected={'name','pane_label','choice'}|({'revision'} if proof else set())|({'mail_instance_id','mail_agent_id'} if instance_identity else set())
    if (not isinstance(value,dict) or set(value)!=expected or not _matches(NAME,value['name'])
            or not isinstance(value['pane_label'],str) or not 1<=len(value['pane_label'])<=96
            or any(ord(c)<32 or ord(c)==127 for c in value['pane_label'])
            or not _matches(HEX,value['choice']) or proof and not _matches(HEX,value['revision'])):
        raise InputUnavailable('input_response_invalid')
    if instance_identity and (not _matches(MAIL_INSTANCE_ID,value['mail_instance_id']) or type(value['mail_agent_id']) is not int or value['mail_agent_id']<=0):
        raise InputUnavailable('input_response_invalid')
    return dict(value)


def _session_response(value, action):
    base = {'contract', 'epoch', 'ok'}
    if value.get('ok') is False:
        if action == 'reconfigure' and 'resume_confirmation_pending' in value:
            if value['resume_confirmation_pending'] is not True:
                raise InputUnavailable('input_response_invalid')
            base = base | {'resume_confirmation_pending'}
        if (base | {'error'} <= set(value) <= base | {'error', 'stopped', 'count_only', 'seen', 'stop_now', 'interrupted'}
                and all(value[key] in STOP_NOW for key in ('stop_now', 'interrupted') if key in value) and value.get('count_only', True) is True
                and all(isinstance(value.get(key, ''), str) for key in ('error', 'seen')) and type(value.get('stopped', False)) is bool):
            return value
    elif value.get('ok') is True:
        if action == 'reconfigure':
            if set(value) == base | {'action'} and value['action'] == 'resumed':
                return value
            if (set(value) == base | {'before','after','action','review','expires_in','expands'}
                    and value['action'] in ('restart','resume') and value['expires_in'] == 90
                    and isinstance(value['expands'],list) and isinstance(value['review'],str)
                    and re.fullmatch('[A-Za-z0-9_-]{16,256}',value['review'])
                    and all(isinstance(value[k],dict) for k in ('before','after'))):
                return value
        view_fields = base | {'ticket', 'controls', 'can_exit', 'managed_launch'}
        if action == 'view' and isinstance(value.get('reconfigure_v1'),dict):
            view_fields.add('reconfigure_v1')
        resume_fields = {'can_resume', 'resume_reason'}
        if (action == 'view' and view_fields <= set(value) <= view_fields | resume_fields | {'permission_batch', 'exit_after_turn'}
                and value.get('exit_after_turn', 'booked') in ('available', 'booked', *STOP_NOW)
                and ('permission_batch' not in value or value['permission_batch'] is True)
                and (not resume_fields.intersection(value) or resume_fields <= set(value)
                     and type(value['can_resume']) is bool and isinstance(value['resume_reason'], str))):
            controls = value['controls']
            if (type(value['can_exit']) is bool and type(value['managed_launch']) is bool
                    and (value['ticket'] is None or _matches(EPOCH, value['ticket']))
                    and isinstance(controls, dict) and set(controls) == {'computer_use', 'browser_use'}):
                for key, modes in (('computer_use', ('off', 'view', 'control')),
                                   ('browser_use', BROWSER_MODES)):
                    item = controls[key]
                    if (not isinstance(item, dict)
                            or set(item) != {'value', 'action', 'reason', 'observation', 'options', 'unavailable'}
                            or item['value'] not in (*modes, None, *(('on',) if key == 'browser_use' else ()))
                            or item['action'] not in ('restart', 'resume', None)
                            or any(not isinstance(item[field], str)
                                   for field in ('reason', 'observation'))
                            or not isinstance(item['options'], list)
                            or any(mode not in modes for mode in item['options'])
                            or not isinstance(item['unavailable'], dict)
                            or any(mode not in modes or not isinstance(reason, str)
                                   for mode, reason in item['unavailable'].items())):
                        break
                else:
                    return value
        if (action == 'exit' and base | {'result', 'stopped'} <= set(value) <= base | {'result', 'stopped', 'stop_now', 'interrupted'}
                and all(value[key] in STOP_NOW for key in ('stop_now', 'interrupted') if key in value)
                and (value['result'], value['stopped']) in (('exited', True), ('booked', False))):
            return value
        if (action == 'effort' and set(value) == base | {'result', 'value', 'pending'}
                and value['result'] == 'effort' and type(value.get('pending')) is bool
                and (value.get('value') is None or _matches(EFFORT, value.get('value')))):
            return value
        if (action == 'speed' and set(value) == base | {'result', 'value', 'pending'}
                and value['result'] == 'speed' and type(value.get('pending')) is bool
                and value.get('value') in ('fast', 'standard')):
            return value
        if (action == 'switch' and set(value) == base | {'result', 'kept', 'total', 'changes', 'whole', 'seen'}
                and value['result'] in ('checked', 'restarted') and type(value['kept']) is int and isinstance(value['seen'], str)
                and (value['total'] is None or type(value['total']) is int) and isinstance(value['changes'], list) and type(value['whole']) is bool):
            return value
        if (action in {'computer_use', 'browser_mode', 'permissions', 'resume'} and set(value) == base | {'result', 'warning'}
                and value['result'] in (('resumed',) if action == 'resume' else ('restarted', 'resumed'))
                and isinstance(value['warning'], str)):
            return value
    raise InputUnavailable('input_response_invalid')


_LEGACY_TARGET=object()
_IDENTITY_CAPACITY=256


class InputClient:
    def __init__(self,port,owner,*,managed_send=False):
        if type(port) is not int or not 1<=port<=65535: raise ValueError('input_port')
        self.port=port; self.owner=owner; self.reader_epoch=secrets.token_hex(16)
        self._lock=threading.Lock()
        self._seq=0
        self._cap_seq=0
        self._epoch_seq=0
        self._reserved_intents=0
        self.epoch=None
        self.instance_identity=False
        self.identity_epoch_active=False
        self.managed_send=managed_send
        self.legacy_preview={}
        self.identity_targets={}
        self.identity_intents={}
        self.clock=time.monotonic

    @staticmethod
    def _reclaim_expired(store,now):
        for key in [k for k,entry in store.items() if entry['inflight']==0 and now>=entry['expires']]:
            del store[key]

    def _checked_target(self,value,*,expect_binding=None):
        expect_ref=expect_binding if isinstance(expect_binding,dict) else None
        target=_public_target(value,instance_identity=expect_ref is not None)
        if expect_ref is not None and any(target[k]!=expect_ref[k] for k in ('mail_instance_id','mail_agent_id')):
            raise InputUnavailable('input_response_invalid')
        return target

    def _send_request(self,operation,payload,*,steer,preview_header,instance_identity=False,ink_ticket=None):
        request=dict(payload,contract=CONTRACT,owner=self.owner,reader_epoch=self.reader_epoch)
        name=request.pop('label',None)
        try:
            data=json.dumps(request,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')
            label=quote(name,safe='') if name is not None else None
        except (ValueError,UnicodeError): raise InputUnavailable('input_request_invalid') from None
        if len(data)>ATTACHMENT_JSON_LIMITS.get(operation,MAX_JSON_BYTES): raise InputUnavailable('input_request_invalid')
        options={'attachment_label':label} if label else {}
        if steer:options['steer']=steer
        if instance_identity:options['instance_identity']=True
        if ink_ticket:options['ink_ticket']=ink_ticket
        if preview_header:return self._post(operation,data,**options)
        return self._post(operation,data,preview_header=False,**options)

    def call(self,operation,payload=None,*,steer=False,instance_identity=None,ink_ticket=None):
        payload={} if payload is None else payload
        if ink_ticket is not None and (not isinstance(ink_ticket,str) or not re.fullmatch('[0-9a-f]{48}',ink_ticket)
                or not (operation=='commit' or operation=='queue' and isinstance(payload,dict) and payload.get('action')=='queue')):
            raise InputUnavailable('input_request_invalid')
        choice_entry=None
        intent_entry=None
        reserved_slot=False
        start_epoch_seq=0
        with self._lock:
            if operation=='capability':
                self._seq+=1
                cap_seq=self._seq
            else:
                cap_seq=None
            start_epoch_seq=self._epoch_seq
            current_epoch=self.epoch
            instance_identity_flag=self.instance_identity
            identity_active=instance_identity_flag or self.identity_epoch_active
            # Session controls carry no identity header; the cockpit checks their agent itself.
            allow_identity=instance_identity_flag and operation in INSTANCE_IDENTITY_OPERATIONS
            if ((steer and operation not in STEER_OPERATIONS and not (operation=='queue' and steer==2))
                    or (instance_identity and operation not in INSTANCE_IDENTITY_OPERATIONS)
                    or not request_fields(operation,payload,steer=steer,instance_identity=allow_identity)):
                raise InputUnavailable('input_request_invalid')
            if operation!='capability' and current_epoch is not None and payload['epoch']!=current_epoch:
                raise InputUnavailable('input_epoch_changed')
            if operation in {'preview','prepare','image','file','keys','interrupt','queue'} and 'choice' in payload:
                choice_entry=self.identity_targets.get(payload['choice'])
                if identity_active and choice_entry is None:
                    raise InputUnavailable('input_choice_unavailable')
            elif operation in {'commit','cancel','status'}:
                intent_entry=self.identity_intents.get(payload['intent'])
                if identity_active and intent_entry is None:
                    raise InputUnavailable('input_intent_unavailable')
            if operation=='prepare' and identity_active and current_epoch is not None:
                if len(self.identity_intents)+self._reserved_intents>=_IDENTITY_CAPACITY:
                    self._reclaim_expired(self.identity_intents,self.clock())
                if len(self.identity_intents)+self._reserved_intents>=_IDENTITY_CAPACITY:
                    raise InputUnavailable('input_capacity')
                self._reserved_intents+=1
                reserved_slot=True
            if choice_entry is not None:
                choice_entry['inflight']+=1
            if intent_entry is not None:
                intent_entry['inflight']+=1
            legacy_at=self.legacy_preview.get(payload.get('choice')) if operation=='preview' else None
            legacy=(operation=='preview' and legacy_at is not None
                    and self.clock()-legacy_at<LEGACY_PREVIEW_SECONDS)
            if operation=='preview' and legacy_at is not None and not legacy:
                del self.legacy_preview[payload['choice']]
        try:
            bound_binding=(choice_entry['binding'] if choice_entry is not None
                           else (intent_entry['binding'] if intent_entry is not None else None))
            send_identity=(operation!='capability'
                           and ((instance_identity_flag
                                 and (bool(instance_identity) or (operation=='targets' and 'mail_instance_id' in payload)))
                                or isinstance(bound_binding,dict)))
            if legacy:
                payload={'epoch':payload['epoch'],'choice':payload['choice']}
                if not request_fields(operation,payload,steer=steer,instance_identity=allow_identity):
                    raise InputUnavailable('input_request_invalid')
            try:
                value=self._send_request(operation,payload,steer=steer,preview_header=not legacy,instance_identity=send_identity,ink_ticket=ink_ticket)
            except InputUnavailable as error:
                if (operation!='preview' or legacy or error.status!=403
                        or error.code!='input_request_denied'):raise
                # Only a bridge that rejects the expanded header has clearly told us
                # it predates this shape. A busy or transient failure is retried.
                legacy_payload={'epoch':payload['epoch'],'choice':payload['choice']}
                if not request_fields(operation,legacy_payload,steer=steer,instance_identity=allow_identity):
                    raise InputUnavailable('input_request_invalid')
                value=self._send_request(operation,legacy_payload,steer=steer,preview_header=False,instance_identity=send_identity)
                payload=legacy_payload
                with self._lock:
                    if self._epoch_seq==start_epoch_seq and (self.epoch is None or payload['epoch']==self.epoch):
                        self.legacy_preview[payload['choice']]=self.clock()
                legacy=True
            if value.get('contract')!=CONTRACT or not _matches(EPOCH,value.get('epoch')):
                raise InputUnavailable('input_capability_incompatible')
            if operation=='capability':
                required={'contract','api','epoch','enabled','supported','ack'}
                optional={'session_controls','session_resume','session_speed','viewport','instance_identity'}|({'steer'} if steer else set())
                if (not required<=set(value)<=required|optional or type(value['api']) is not int
                        or (value['api'],value['supported'])!=(31,'legacy-managed-pane')
                        or type(value['enabled']) is not bool or value['ack']!='tmux-command-accepted'
                        or 'session_controls' in value and value['session_controls'] is not True
                        or 'session_resume' in value and (value['session_resume'] is not True or value.get('session_controls') is not True)
                        or 'session_speed' in value and (value['session_speed'] is not True or value.get('session_controls') is not True)
                        or 'steer' in value and value['steer'] is not True
                        or 'viewport' in value and value['viewport'] is not True
                        or 'instance_identity' in value and value['instance_identity'] is not True):
                    raise InputUnavailable('input_capability_incompatible')
                with self._lock:
                    if cap_seq<self._cap_seq:
                        if self.epoch is not None and value['epoch']!=self.epoch:
                            raise InputUnavailable('input_epoch_changed')
                        return value
                    self._cap_seq=cap_seq
                    new_epoch=value['epoch']
                    new_instance_identity=value.get('instance_identity') is True
                    if new_epoch!=self.epoch:
                        self.epoch=new_epoch
                        self.instance_identity=new_instance_identity
                        self.identity_epoch_active=new_instance_identity
                        self.identity_targets={}
                        self.identity_intents={}
                        self.legacy_preview={}
                        self._reserved_intents=0
                        self._epoch_seq=cap_seq
                    else:
                        self.instance_identity=new_instance_identity
                        if new_instance_identity:
                            self.identity_epoch_active=True
                return value
            if value['epoch']!=payload['epoch']: raise InputUnavailable('input_epoch_changed')
            if operation=='queue':
                if payload['action']=='capability':
                    valid=set(value)=={'contract','epoch','native_queue'} and value['native_queue'] is True
                else:
                    valid=set(value)=={'contract','epoch','state'} and value['state'] in ('accepted','refused','drafted','unknown')
                    if steer==2 and value.get('state')=='accepted' and (payload['action']!='queue' or 'queueId' in value):
                        valid=(set(value)=={'contract','epoch','state','queueId'}
                               and _matches(EPOCH,value.get('queueId'))
                               and (payload['action']=='queue' or payload.get('queueId')==value['queueId']))
                    if payload['action']=='queue' and value.get('state')=='refused' and 'error' in value:
                        valid=(set(value)=={'contract','epoch','state','error'}
                               and _matches(RECEIPT_ERROR,value['error']))
                if not valid:raise InputUnavailable('input_response_invalid')
                return value
            if operation=='session':
                return _session_response(value,payload['action'])
            if operation=='targets':
                if (set(value)!={'contract','epoch','targets','truncated'} or not isinstance(value['targets'],list)
                        or len(value['targets'])>128 or type(value['truncated']) is not bool):raise InputUnavailable('input_response_invalid')
                strict='mail_instance_id' in payload
                targets=[_public_target(v,proof=False,instance_identity=strict) for v in value['targets']]
                if len({t['choice'] for t in targets})!=len(targets) or any(t['name']!=payload['name'] for t in targets):raise InputUnavailable('input_response_invalid')
                if strict and any(any(t[k]!=payload[k] for k in ('mail_instance_id','mail_agent_id')) for t in targets):
                    raise InputUnavailable('input_response_invalid')
                with self._lock:
                    if self._epoch_seq!=start_epoch_seq or (self.epoch is not None and value['epoch']!=self.epoch):
                        raise InputUnavailable('input_epoch_changed')
                    if self.epoch is not None and identity_active:
                        now=self.clock()
                        pending={}
                        refresh=[]
                        for t in targets:
                            binding={'mail_instance_id':t['mail_instance_id'],'mail_agent_id':t['mail_agent_id']} if strict else _LEGACY_TARGET
                            existing=self.identity_targets.get(t['choice'])
                            if existing is not None:
                                if existing['binding']!=binding:
                                    raise InputUnavailable('input_response_invalid')
                                refresh.append(existing)
                            else:
                                pending[t['choice']]={'binding':binding,'expires':now+30,'inflight':0}
                        if pending and len(self.identity_targets)+len(pending)>_IDENTITY_CAPACITY:
                            self._reclaim_expired(self.identity_targets,now)
                        if len(self.identity_targets)+len(pending)>_IDENTITY_CAPACITY:
                            raise InputUnavailable('input_capacity')
                        for entry in refresh:
                            entry['expires']=max(entry['expires'],now+30)
                        self.identity_targets.update(pending)
                value['targets']=targets;return value
            if operation=='preview':
                expected={'contract','epoch','target','text','truncated','controls_removed','observed_at','max_lines','max_bytes'}
                paging='offset' in payload
                if paging:expected|={'snapshot','offset','at_top','clipped'}
                if 'history' in value:expected.add('history')
                if 'cols' in payload:
                    expected.add('alternate')
                    if type(value.get('alternate')) is not bool:raise InputUnavailable('input_response_invalid')
                if 'question' in value:
                    _checked_question(value['question'])
                    expected.add('question')
                if 'approval' in value:
                    _checked_approval(value['approval'])
                    expected.add('approval')
                if set(value)!=expected:raise InputUnavailable('input_response_invalid')
                value['target']=self._checked_target(value['target'],expect_binding=bound_binding)
                lines,size=value['max_lines'],value['max_bytes']
                if (type(lines) is not int or not 1<=lines<=MAX_PREVIEW_LINES
                        or type(size) is not int or not 1<=size<=MAX_PREVIEW_BYTES):raise InputUnavailable('input_response_invalid')
                if paging and (not _matches(SNAPSHOT,value['snapshot'])
                               or type(value['offset']) is not int or not 0<=value['offset']<=MAX_PREVIEW_OFFSET
                               or type(value['at_top']) is not bool or type(value['clipped']) is not bool):
                    raise InputUnavailable('input_response_invalid')
                if 'history' in value and type(value['history']) is not bool:
                    raise InputUnavailable('input_response_invalid')
                if (value['target']['choice']!=payload['choice'] or not isinstance(value['text'],str)
                        or len(value['text'].encode('utf-8'))>size or len(value['text'].splitlines())>lines
                        or type(value['truncated']) is not bool or type(value['controls_removed']) is not bool
                        or type(value['observed_at']) is not int or value['observed_at']<=0
                        ):raise InputUnavailable('input_response_invalid')
                if not legacy or choice_entry is not None:
                    with self._lock:
                        if self._epoch_seq==start_epoch_seq and (self.epoch is None or value['epoch']==self.epoch):
                            if not legacy:
                                self.legacy_preview.pop(payload['choice'],None)
                            if choice_entry is not None:
                                choice_entry['expires']=max(choice_entry['expires'],self.clock()+30)
                return value
            if operation in ATTACHMENT_JSON_LIMITS:
                upload=payload[operation] is not None
                if set(value)!={'contract','epoch','target','enabled'}|({'path'} if upload else set()):
                    raise InputUnavailable('input_response_invalid')
                value['target']=self._checked_target(value['target'],expect_binding=bound_binding)
                if (type(value['enabled']) is not bool or value['target']['choice']!=payload['choice']
                        or value['target']['revision']!=payload['revision']):raise InputUnavailable('input_response_invalid')
                if upload:
                    path=value['path']
                    format=payload[operation]['format'] if operation=='file' else None
                    suffix=(r'\.(?:png|jpg)' if operation=='image' else r'\.'+re.escape(format) if format else '')
                    directory='images' if operation=='image' else 'files'
                    if (value['enabled'] is not True or not isinstance(path,str) or not path.startswith('/') or len(path.encode('utf-8'))>4096
                            or any(ord(c)<32 or ord(c)==127 for c in path)
                            or not re.search(r'/\.orrery-input-'+directory+r'/[a-f0-9]{32}'+suffix+r'\Z',path)):
                        raise InputUnavailable('input_response_invalid')
                return value
            if operation=='keys':
                if set(value)!={'contract','epoch','target','state','key'}:raise InputUnavailable('input_response_invalid')
                value['target']=self._checked_target(value['target'],expect_binding=bound_binding)
                if (value['state'] not in {'accepted','refused','unknown'} or value['key']!=payload['key']
                        or value['target']['choice']!=payload['choice']
                        or value['target']['revision']!=payload['revision']):
                    raise InputUnavailable('input_response_invalid')
                return value
            if operation=='interrupt':
                if set(value)!={'contract','epoch','target','state'}:raise InputUnavailable('input_response_invalid')
                value['target']=self._checked_target(value['target'],expect_binding=bound_binding)
                if (not isinstance(value['state'],str) or value['state'] not in {'accepted','refused','unknown'}
                        or value['target']['choice']!=payload['choice']
                        or value['target']['revision']!=payload['revision']):
                    raise InputUnavailable('input_response_invalid')
                return value
            expected={'contract','epoch','target','state','intent'}
            if operation=='prepare':
                expected|={'confirmation','expires_in','text'}
                if value.get('mode')!=payload.get('mode'):raise InputUnavailable('input_response_invalid')
            if 'mode' in value and steer and value['mode']=='steer':expected.add('mode')
            if (operation!='prepare' and value.get('state') in ('refused','drafted','unknown')
                    and _matches(RECEIPT_ERROR,value.get('error'))):
                expected.add('error')
            if set(value)!=expected:raise InputUnavailable('input_response_invalid')
            value['target']=self._checked_target(value['target'],expect_binding=bound_binding)
            if (not _matches(HEX,value['intent']) or value['state'] not in ('prepared','pending','accepted','refused','drafted','unknown','cancelled','expired')
                    or operation!='prepare' and value['intent']!=payload['intent']):raise InputUnavailable('input_response_invalid')
            if operation=='prepare':
                if (value['text']!=payload['text'] or value['target']['choice']!=payload['choice']
                        or value['target']['revision']!=payload['revision'] or not _matches(HEX,value['confirmation'])
                        or type(value['expires_in']) is not int or value['expires_in']!=30 or value['state']!='prepared'):
                    raise InputUnavailable('input_response_invalid')
                with self._lock:
                    if self._epoch_seq!=start_epoch_seq or (self.epoch is not None and value['epoch']!=self.epoch):
                        raise InputUnavailable('input_epoch_changed')
                    if reserved_slot and self.epoch is not None:
                        now=self.clock()
                        intent_binding=bound_binding if bound_binding is not None else _LEGACY_TARGET
                        existing=self.identity_intents.get(value['intent'])
                        if existing is not None:
                            if existing['binding']!=intent_binding:
                                raise InputUnavailable('input_response_invalid')
                        else:
                            self.identity_intents[value['intent']]={
                                'binding':intent_binding,'expires':now+630,'inflight':0,'terminal':False,
                            }
                        self._reserved_intents-=1
                        reserved_slot=False
            elif intent_entry is not None:
                with self._lock:
                    if self._epoch_seq==start_epoch_seq and (self.epoch is None or value['epoch']==self.epoch):
                        state=value['state']
                        if state in {'accepted','refused','drafted','unknown','cancelled','expired'}:
                            now=self.clock()
                            if state=='expired':
                                intent_entry['expires']=min(intent_entry['expires'],now+600)
                                intent_entry['terminal']=True
                            elif not intent_entry['terminal']:
                                intent_entry['expires']=now+600
                                intent_entry['terminal']=True
            return value
        finally:
            if choice_entry is not None or intent_entry is not None or reserved_slot:
                with self._lock:
                    if choice_entry is not None:
                        choice_entry['inflight']-=1
                    if intent_entry is not None:
                        intent_entry['inflight']-=1
                    if reserved_slot and self._epoch_seq==start_epoch_seq:
                        self._reserved_intents-=1

    def _post(self,operation,data,*,attachment_label=None,steer=False,preview_header=True,instance_identity=False,ink_ticket=None):
        # Every operation has one fixed path. This is not the cockpit proxy or
        # terminal WebSocket. No redirects, environment proxy or auto-retry.
        timeout=235 if operation=='session' else 25 if operation in ATTACHMENT_JSON_LIMITS else 7
        body_limit=MAX_PREVIEW_JSON_BYTES if operation=='preview' else MAX_JSON_BYTES
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=timeout)
        timer=None; deadline=time.monotonic()+timeout
        try:
            connection.connect(); sock=connection.sock
            def expire():
                try: sock.shutdown(socket.SHUT_RDWR)
                except OSError: pass
            timer=threading.Timer(max(.001,deadline-time.monotonic()),expire); timer.daemon=True; timer.start()
            headers={'X-ORRERY-Mobile-Preview':f'{MAX_PREVIEW_LINES}/{MAX_PREVIEW_BYTES}'} if operation=='preview' and preview_header else {}
            if steer:headers[STEER_HEADER]='2' if steer==2 else '1'
            if ink_ticket:headers['X-ORRERY-Ink-Ticket']=ink_ticket
            if instance_identity and operation in INSTANCE_IDENTITY_OPERATIONS:headers[INSTANCE_IDENTITY_HEADER]='1'
            if operation in RECEIPT_OPERATIONS:headers[RECEIPT_HEADER]='1'
            # Old adapters reject the commit receipt header on queue, but ignore new headers.
            if operation=='queue':headers['X-ORRERY-Mobile-Queue-Reason']='1'
            if operation=='capability':
                headers.update({'X-ORRERY-Mobile-Session-Controls':'1','X-ORRERY-Mobile-Session-Resume':'1',
                                'X-ORRERY-Mobile-Session-Speed':'1',
                                'X-ORRERY-Mobile-Viewport':'1',INSTANCE_IDENTITY_HEADER:'1'})
            if operation=='session':headers.update({'X-ORRERY-Mobile-Permission-Batch':'1','X-ORRERY-Mobile-Exit-After-Turn':'1'})
            if operation=='session':
                action = json.loads(data).get('action')
                if self.managed_send:
                    headers['X-ORRERY-Mobile-Managed-Send']='1'
                    if action in ('view','reconfigure'):
                        headers['X-ORRERY-Mobile-Reconfigure']='1'
                if action=='reconfigure':
                    if not self.managed_send:
                        raise InputUnavailable('input_request_denied')
                    home = Path(os.environ.get('AGENTSTACK_HOME') or Path.home()/'.agentstack')
                    try:
                        headers['Authorization']='Bearer '+http_operator.read_capability(home)
                    except http_operator.AdmissionError:
                        raise InputUnavailable('input_request_denied') from None
            if attachment_label:headers['X-ORRERY-Attachment-Label']=attachment_label
            connection.request('POST','/_mobile/terminal/'+operation,body=data,headers={
                'Host':f'127.0.0.1:{self.port}','Origin':f'http://127.0.0.1:{self.port}',
                'X-ORRERY-Mobile-Contract':CONTRACT,'Content-Type':'application/json','Connection':'close',**headers})
            response=connection.getresponse(); lengths=response.headers.get_all('Content-Length',[])
            if (response.status not in ({200,403} if operation in ATTACHMENT_JSON_LIMITS or operation in {'preview','keys'} else {200}) or response.getheader('Content-Type','').split(';')[0]!='application/json'
                    or response.headers.get_all('Transfer-Encoding',[]) or response.headers.get_all('Content-Encoding',[])
                    or response.getheader('Cache-Control')!='no-store' or len(lengths)!=1
                    or re.fullmatch(r'[0-9]{1,5}',lengths[0]) is None or not 0<int(lengths[0])<=body_limit):
                raise InputUnavailable('input_unavailable')
            body=response.read(body_limit+1)
            if len(body)!=int(lengths[0]) or time.monotonic()>=deadline:
                raise InputUnavailable('input_unavailable')
            value=decode_json(body,max_bytes=body_limit)
            if response.status!=200:
                reason=value.get('error')
                error=InputUnavailable(reason if attachment_error(operation,reason) or key_error(operation,reason) else 'input_unavailable')
                error.status=response.status
                error.code=reason if isinstance(reason,str) else None
                raise error
            return value
        except InputUnavailable:
            raise
        except (OSError,http.client.HTTPException,ValueError):
            raise InputUnavailable('input_unavailable') from None
        finally:
            if timer is not None: timer.cancel()
            connection.close()
