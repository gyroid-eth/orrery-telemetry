"""Opt-in model controller. A fixed administrator-provided argv, JSON on stdin/stdout."""
import json
import hashlib
import os
import secrets
import subprocess
import threading
import time

if __package__:
    from . import managed_catalog
else:
    import managed_catalog

READ_INTERVAL = 5

_lock = threading.Lock()
_cache = None
_next = 0.
_fallback = None
_default_fallback = None
_extra = None
_dispatch = None


def enabled():
    return bool(os.environ.get("ORRERY_MODEL_COMMAND"))


def invoke(request, timeout=3.3):
    if not enabled():
        if _fallback is None:
            raise ValueError()
        return _fallback(request)
    argv = json.loads(os.environ["ORRERY_MODEL_COMMAND"])
    if not isinstance(argv, list) or not argv or not all(isinstance(v, str) for v in argv) or not os.path.isabs(argv[0]):
        raise ValueError()
    output = subprocess.run(argv, input=json.dumps(request).encode(), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=timeout, check=True).stdout
    if len(output) > 2_000_000:
        raise ValueError()
    return json.loads(output)


def _retain_names(entries, previous):
    """Keep only catalog identities across a failed read, never readings or actions."""
    def key(row):
        return row['provider'], row['url_index']
    prior = {key(s): s for s in previous or []}
    if entries is None and prior:
        entries = [dict(provider=p, url_index=i, label=s.get('label'), unavailable=True)
                   for (p, i), s in prior.items()]
    if not isinstance(entries, list):
        raise ValueError()
    for entry in entries:
        if entry.get('unavailable'):
            old = prior.get(key(entry), {})
            entry['models'] = [{k: m[k] for k in ('id','url_index','base_url','aliases') if k in m}
                               for m in old.get('models', [])]
    return entries


def _validate(entries):
    """Validate the entire reply before it can seed the next read."""
    if not isinstance(entries, list):
        raise ValueError()
    native = managed_catalog.thin_launcher().native_server_models
    for entry in entries:
        native.model_id(entry['provider'])
        index = entry['url_index']
        if type(index) is not int or index < 0 or type(entry.get('unavailable', False)) is not bool:
            raise ValueError()
        models = entry.get('models', []) if entry.get('unavailable') else entry['models']
        if not isinstance(models, list):
            raise ValueError()
        gpus = entry.get('gpus', [])
        if not isinstance(gpus, list) or not all(isinstance(g, dict) for g in gpus):
            raise ValueError()
        for row in models:
            native.model_id(row['id'])
            target = row.get('url_index', index)
            if type(target) is not int or target < 0 or not isinstance(row.get('slots', []), list):
                raise ValueError()
            if 'base_url' in row:
                native.api_base(row['base_url'])
            aliases = row.get('aliases', [])
            if not isinstance(aliases, list):
                raise ValueError()
            for alias in aliases:
                native.model_id(alias)


def read():
    global _cache, _next
    with _lock:
        if time.monotonic() >= _next:
            previous, _cache = _cache, None
            try:
                external = []
                ext_keys = set()
                if enabled():
                    prev_ext = [e for e in (previous or []) if e.get("_external")]
                    try:
                        entries = invoke({"operation": "status"})
                        _validate(entries)
                        external = _retain_names(entries, prev_ext)
                        for entry in external:
                            entry["_external"] = True
                            ext_keys.add((entry["provider"], entry["url_index"]))
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
                        external = _retain_names(None, prev_ext)
                        for entry in external:
                            entry["_external"] = True
                            ext_keys.add((entry["provider"], entry["url_index"]))
                use_extra = _extra is not None and (enabled() or _fallback is _default_fallback)
                if use_extra:
                    prev_extra = [e for e in (previous or []) if not e.get("_external")]
                    try:
                        extra_entries = _extra({"operation": "status"}, exclude=ext_keys)
                        _validate(extra_entries)
                        extra_entries = _retain_names(extra_entries, prev_extra)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
                        extra_entries = _retain_names(None, prev_extra)
                    _cache = [*external, *extra_entries]
                elif enabled():
                    _cache = external
                else:
                    entries = invoke({"operation": "status"})
                    _validate(entries)
                    _cache = _retain_names(entries, previous)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
                _cache = _retain_names(None, previous)
            finally:
                _next = time.monotonic() + READ_INTERVAL
        if not isinstance(_cache, list):
            raise ValueError()
        return _cache


def number(n):
    return n if type(n) in (int, float) and 0 <= n <= 10**10 else None


def label(value, fallback):
    return value if isinstance(value, str) and value.isprintable() and 0 < len(value) <= 80 else fallback


def inventory(servers, native, users, *, unknown=False, check=False):
    result, raw_entries, key_maps = [], [], []
    for entry in read():
        provider = entry['provider']
        index = entry['url_index']
        keys = {i: native.url_key(url) for (p, i), url in servers.items() if p == provider}
        models = []
        for row in entry['models']:
            identity = row['id']
            phase = row.get('phase')
            target = row.get('url_index', index)
            if 'base_url' in row:
                base = native.api_base(row['base_url'])
                matches = [i for i in keys if native.api_base(servers[provider,i]) == base]
                target = matches[0] if len(matches) == 1 else None
            key = keys.get(target)
            matched = list(users.get((key, None), [])) if key else []
            aliases = {identity, *row.get('aliases', [])}
            for (route, name), agents in users.items():
                if name in aliases and (key is None or route in (None, key)):
                    matched.extend(user for user in agents if user not in matched)
            item = dict(id=identity, url_index=target, phase=phase if phase in ('ready','loading','idle') else 'unknown',
                        elapsed=number(row.get('elapsed')),
                        slots=[n for n in row.get('slots', []) if type(n) is int and 0 <= n < 128],
                        users=matched)
            if (name := label(row.get('name'), '')):
                item['name'] = name
            if (est := number(row.get('estimate'))) is not None and est > 0:
                item['estimate'] = est
            models.append(item)
        gpus = [dict(label=label(g.get('label'), ''), **{k:number(g.get(k)) for k in ('used','total','util')})
                for g in entry.get('gpus', [])]
        server_row = dict(provider=provider, url_index=index, models=models, gpus=gpus,
                          label=label(entry.get('label'),provider), inflight=number(entry.get('inflight')),
                          users_unknown=not keys or any(m['url_index'] not in keys for m in models))
        if (gpu_lbl := label(entry.get('gpu_label'), '')):
            server_row['gpu_label'] = gpu_lbl
        result.append(server_row)
        if entry.get('unavailable'):
            result[-1].update(unavailable=True, inflight=None)
        raw_entries.append(entry)
        key_maps.append(keys)
    all_ready = [u for s in result for m in s['models'] if m['phase'] == 'ready' for u in m['users']]
    if writable():
        global_unknown = unknown or bool(users.get((None, None)))
        for entry, server, keys in zip(raw_entries, result, key_maps):
            if not entry.get('unavailable'):
                _reviews(entry, server, keys, global_unknown, check, users=users, all_ready=all_ready)
    return result


_jobs_lock = threading.Lock()
_job = {}
_recent = []


def receipts():
    """Small, anonymous completion records for the existing roster feeds."""
    with _jobs_lock:
        return [item for expiry, item in _recent if expiry > time.monotonic()]



def writable():
    return enabled() or _fallback is not None or _extra is not None


def _reviews(raw, server, keys, unknown, check, *, users=None, all_ready=()):
    """A controller must declare the complete eviction set and guard its revision."""
    models = server['models']
    by_id = {m['id']: m for m in models}
    raw_by_id = {r['id']: r for r in raw['models']}
    revision = raw.get('revision')
    server_keys = {keys[m['url_index']] for m in models if m['url_index'] in keys}
    unmatched = []
    for (route, _), agents in (users or {}).items():
        if route in server_keys:
            unmatched.extend(u for u in agents if u not in all_ready and u not in unmatched)
    for model, row in zip(models, raw['models']):
        op = {'ready':'unload', 'idle':'load'}.get(model['phase'])
        conflict = label(row.get('conflict'), '')
        spec = row.get(op) if op else None
        if conflict and op:
            model['review'] = dict(operation=op, drops=None, blocked=conflict)
            continue
        if not op or not isinstance(spec, dict):
            if op == 'load' and raw.get('kind') == 'llama-swap' and not enabled():
                model['no_action_reason'] = 'manual_load_unsupported'
            continue
        drops_unknown = spec.get('drops_unknown') is True
        inflight_unknown = spec.get('inflight_unknown') is True
        if drops_unknown:
            drops = None
            protected = [m['id'] for m in models if m['phase'] == 'ready']
        else:
            drops = spec.get('drops')
            if (not isinstance(drops, list) or not all(isinstance(d, str) and d in by_id for d in drops)
                    or len(set(drops)) != len(drops) or len(by_id) != len(models)
                    or (model['id'] in drops) != (op == 'unload')):
                drops = None
            protected = drops
        relevant = [u for d in (protected or ()) for u in by_id[d]['users']]
        check_unmatched = drops_unknown or bool(drops)
        if check_unmatched:
            relevant.extend(u for u in unmatched if u not in relevant)
        partial = drops_unknown or inflight_unknown
        reason = ''
        if not drops_unknown and drops is None:
            reason = 'Impact unknown.'
        elif unknown or (server['users_unknown'] and server['inflight'] != 0):
            reason = 'Agent activity unknown.'
        elif type(model['url_index']) is not int or model['url_index'] < 0:
            reason = 'Destination unknown.'
        elif (not isinstance(revision, str) or not revision or raw.get('busy') is not False
              or ('inflight' in raw and server['inflight'] != 0)):
            reason = 'Server busy or activity unknown.'
        elif ((any(m['phase'] == 'loading' for m in models) if partial else any(m['phase'] not in ('idle','ready') for m in models))
              or any(by_id[d]['phase'] != 'ready' for d in protected)):
            reason = 'Model state unknown or changing.'
        elif any(user['state'] != 'waiting' for user in relevant):
            reason = 'Agent working or activity unknown.'
        review = dict(operation=op, drops=drops, blocked=reason,
                      previous=number(spec.get('previous_seconds')), restore=spec.get('restore') == 'reload')
        if (est := number(spec.get('estimate_seconds'))) is not None and est > 0:
            review['estimate'] = est
        if (note := spec.get('note')) and isinstance(note, str) and note.isprintable() and len(note) <= 160:
            review['note'] = note
        stop_notes = []
        for d in (drops or ()):
            raw_drop = raw_by_id.get(d, {})
            text = raw_drop.get('on_stop')
            if isinstance(text, str) and text.isprintable() and 0 < len(text) <= 160:
                stop_notes.append({'id': d, 'name': by_id[d].get('name') or d, 'text': text})
        if stop_notes:
            review['stop_notes'] = stop_notes
        if inflight_unknown:
            review['inflight_unknown'] = True
        if drops_unknown:
            review['drops_unknown'] = True
            review['waiting'] = sorted({u['name'] for u in relevant if u['state'] == 'waiting'})
        if not reason:
            command = dict(operation=op, provider=server['provider'], url_index=model['url_index'],
                           model=model['id'], revision=revision, drops=drops)
            evidence = [command, [[keys.get(by_id[d]['url_index']), by_id[d]['slots'],
                                   sorted(by_id[d]['users'], key=lambda u: u['name'])] for d in protected]]
            if check_unmatched and unmatched:
                evidence.append(sorted(unmatched, key=lambda u: (u['name'], u['state'])))
            review['token'] = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
            if check:
                internal = dict(command)
                if spec.get('_route'):
                    internal['_route'] = spec['_route']
                if spec.get('_direct_revision'):
                    internal['revision'] = spec['_direct_revision']
                if spec.get('_config_hash'):
                    internal['_config_hash'] = spec['_config_hash']
                review['_command'] = internal
        model['review'] = review


def _differences(command, before, inventory):
    hosts = [s for s in inventory if (s['provider'], s['url_index']) ==
             (before['provider'], before['url_index'])]
    if len(hosts) != 1:
        return [{'reason':'Server unavailable'}]
    after = hosts[0]['models']
    observed = {m['id']:m for m in after}
    if len(observed) != len(after):
        return [{'reason':'Ambiguous model IDs'}]
    differences = []
    for old in before['models']:
        name = old['id']
        row = observed.pop(name, None)
        target = name == command['model'] and command['operation'] == 'load'
        if not target and old['phase'] == 'unknown' and row is not None and row['phase'] == 'unknown':
            continue
        if command['drops'] is None and not target:
            if row is not None and row['phase'] not in ('ready', 'idle'):
                differences.append(dict(model=name, reason='State unknown'))
            continue
        expected = 'ready' if target else 'idle' if name in command['drops'] else old['phase']
        if row is None and old['phase'] == 'idle' and not target:
            continue
        if not row or row['phase'] not in ('ready','idle'):
            reason = 'State unknown'
        elif row['url_index'] != old['url_index']:
            reason = 'Connection changed'
        elif row['phase'] != expected:
            reason = 'Not loaded' if expected == 'ready' else 'Still loaded'
        elif expected == 'ready' and not target and row['slots'] != old['slots']:
            reason = 'GPU placement changed'
        else:
            continue
        differences.append(dict(model=name, reason=reason))
    differences.extend(dict(model=name, reason='Unexpected model state')
                       for name, row in observed.items() if row['phase'] != 'idle')
    return differences



def job_status(display=()):
    with _jobs_lock:
        if not _job or time.monotonic() >= _job.get('expires', float('inf')):
            return None
        elapsed = int(time.monotonic()-_job['start'])
        # Project only the confirmed target onto the display, never onto verification reads.
        if _job['phase'] == 'load':
            for host in display:
                if (host['provider'], host['url_index']) == _job['server']:
                    for row in host['models']:
                        if row['id'] == _job['model']:
                            row.update(phase='loading', elapsed=elapsed)
                            row.pop('no_action_reason', None)
                            row.pop('review', None)
        return dict(phase=_job['phase'], message=_job['message'], ticket=_job.get('ticket'),
                    model=_job.get('model'), server=_job.get('server'),
                    differences=_job.get('differences', []), elapsed=elapsed)


def submit(token, snapshot):
    if (not writable() or not isinstance(token, str) or len(token) != 64
            or not all(c in '0123456789abcdef' for c in token)):
        return 403, {'message':'Model control unavailable.'}
    with _jobs_lock:
        if _job.get('phase') in ('checking','load','unload','verifying'):
            return 409, {'message':'Already submitted. Check the current state.'}
        _job.clear()
        ticket = secrets.token_hex(16)
        _job.update(ticket=ticket, start=time.monotonic(), phase='checking', message='Checking activity')
    threading.Thread(target=_apply, args=(token, snapshot), daemon=True).start()
    return 202, {'message':'Checking activity', 'ticket':ticket}


def _apply(token, snapshot):
    def update(phase, message, **details):
        with _jobs_lock:
            _job.update(phase=phase, message=message, **details)
            if phase in ('done','error'):
                _job['expires'] = time.monotonic() + 180
                if 'ticket' in _job:
                    _recent.append((_job['expires'], dict(ticket=_job['ticket'], phase=phase, message=message)))
                    del _recent[:-16]

    def fresh():
        # One admission read and one completion read, without polling the engine.
        with _lock:
            delay = max(0, _next - time.monotonic())
        time.sleep(delay)
        return snapshot(check=True).get('inventory', [])

    try:
        plans = [(s, m['review']['_command']) for s in fresh() for m in s['models']
                 if m.get('review', {}).get('token') == token]
        if len(plans) != 1 or not writable():
            return update('error', 'Activity or impact changed. Review again.')
        before, command = plans[0]
        op = command['operation']
        route = command.pop('_route', None)
        update(op, 'Loading' if op == 'load' else 'Unloading', model=command['model'],
               server=(before['provider'], before['url_index']))
        if _dispatch is not None and (route == 'profile' or (route == 'direct' and _fallback is _default_fallback)):
            answer = _dispatch(command, route)
        else:
            answer = invoke(command, timeout=360)
        if not isinstance(answer, dict) or answer.get('ok') is not True:
            reason = answer.get('reason') if isinstance(answer, dict) else None
            return update('error', {
                'busy': 'Server is processing a request.',
                'capacity': 'Not enough memory to load the model.',
                'changed': 'Server configuration changed. Review again.',
                'load_failed': 'Model failed to load. Check server logs.',
                'server_unavailable': 'Cannot reach the model server. Result unknown.',
                'model_not_found': 'Model not found on the server.',
            }.get(reason, 'Controller refused the change. Check server activity.'))
        update('verifying', 'Checking result')
        differences = _differences(command, before, fresh())
        if not differences:
            update('done', 'Loaded · verified' if op == 'load' else 'Unloaded · verified')
        else:
            update('error', 'Result unconfirmed.', differences=differences)
    except (subprocess.TimeoutExpired, TimeoutError):
        update('error', 'Timed out. Server may still be busy.')
    except Exception:
        update('error', 'Controller unavailable. Result unknown.')
