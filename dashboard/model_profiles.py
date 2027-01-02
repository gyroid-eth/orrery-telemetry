"""User-defined local model profiles (`model-profiles.json`).

Commands run as fixed absolute argv lists from the owner's config without a shell.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess

FILENAME = "model-profiles.json"
MAX_CONFIG_BYTES = 262_144
MAX_OUTPUT_BYTES = 1_048_576
STATUS_TIMEOUT = 3.0
CHECK_TIMEOUT = 2.0
LOAD_TIMEOUT = 300.0
UNLOAD_TIMEOUT = 60.0
_READY = ("ready", "loaded", "running", "active")
_LOADING = ("loading", "starting")
_IDLE = ("idle", "unloaded", "stopped")


def _text(value, limit=80):
    return value if isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() else None


def _num(value):
    return value if type(value) in (int, float) and 0 < value <= 10**6 else None


def _argv(value):
    if (isinstance(value, list) and value and all(isinstance(v, str) and v for v in value)
            and os.path.isabs(value[0])):
        return list(value)
    return None


def _slots(value):
    if isinstance(value, list) and all(type(n) is int and 0 <= n < 128 for n in value):
        return sorted(set(value))
    return []


def _gpu_label(gpus):
    slots = _slots(gpus)
    if not slots:
        return None
    return f"GPU {slots[0]}" if len(slots) == 1 else "GPU " + " + ".join(str(n) for n in slots)


def _str_set(value, default):
    if value is None:
        return set(default)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return set(value)
    return None


def _config_hash(model):
    body = [model["load"], model["unload"], model["check"], model["stopped_codes"], model["members"], model["drops"]]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def has_profiles(runtime_dir):
    return bool(runtime_dir and (Path(runtime_dir) / FILENAME).is_file())


def load_config(runtime_dir, native):
    """Return validated provider profile dicts from `model-profiles.json`."""
    path = Path(runtime_dir) / FILENAME if runtime_dir else None
    if not path or not path.is_file():
        return []
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_CONFIG_BYTES:
            return []
        doc = json.loads(raw)
    except (OSError, ValueError):
        return []
    items = doc if isinstance(doc, list) else [doc] if isinstance(doc, dict) else []
    profiles = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            provider = native.model_id(item.get("provider"))
        except ValueError:
            continue
        index = item.get("url_index", 0)
        if type(index) is not int or index < 0 or not isinstance(item.get("models"), list):
            continue
        status = item.get("status")
        status_spec = None
        if status is not None:
            if not isinstance(status, dict) or not (cmd := _argv(status.get("command"))):
                continue
            ready = _str_set(status.get("ready_values"), _READY)
            loading = _str_set(status.get("loading_values"), _LOADING)
            idle = _str_set(status.get("idle_values"), _IDLE)
            if ready is None or loading is None or idle is None:
                continue
            status_spec = {
                "command": cmd,
                "items": status.get("items") if isinstance(status.get("items"), str) else "models",
                "id_key": status.get("id_key") if isinstance(status.get("id_key"), str) else "id",
                "state_key": status.get("state_key") if isinstance(status.get("state_key"), str) else "state",
                "ready": ready, "loading": loading, "idle": idle,
            }
        raw_models, counts = [], {}
        for row in item["models"]:
            if not isinstance(row, dict):
                continue
            try:
                mid = native.model_id(row.get("id"))
            except ValueError:
                continue
            counts[mid] = counts.get(mid, 0) + 1
            raw_models.append((mid, row))
        models = []
        for mid, row in raw_models:
            members = [m for m in row.get("members", []) if isinstance(m, str) and m] if isinstance(row.get("members"), list) else []
            stopped = [c for c in row.get("stopped_codes", []) if type(c) is int] if isinstance(row.get("stopped_codes"), list) else []
            est = row.get("estimate_seconds") if "estimate_seconds" in row else row.get("estimate")
            prev = row.get("previous_seconds") if "previous_seconds" in row else row.get("previous")
            drops = row.get("drops") if isinstance(row.get("drops"), list) and all(isinstance(d, str) for d in row.get("drops")) else None
            model = {
                "id": mid, "name": _text(row.get("name")),
                "load": _argv(row.get("load")), "unload": _argv(row.get("unload")),
                "check": _argv(row.get("check")), "stopped_codes": stopped,
                "members": members, "slots": _slots(row.get("gpus")),
                "estimate_seconds": _num(est), "previous_seconds": _num(prev),
                "before_load": _text(row.get("before_load"), 160), "on_stop": _text(row.get("on_stop"), 160),
                "drops": drops, "duplicate": counts[mid] > 1,
            }
            model["hash"] = _config_hash(model)
            models.append(model)
        profiles.append({
            "provider": provider, "url_index": index,
            "label": _text(item.get("label")), "gpu_label": _gpu_label(item.get("gpus")),
            "exclusive": item.get("exclusive") is True, "status": status_spec, "models": models,
        })
    return profiles


def _read_status(spec):
    try:
        proc = subprocess.run(spec["command"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=STATUS_TIMEOUT, shell=False, check=False)
        if proc.returncode != 0 or len(proc.stdout) > MAX_OUTPUT_BYTES:
            return None
        doc = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    rows = doc.get(spec["items"]) if isinstance(doc, dict) else doc if isinstance(doc, list) else None
    if not isinstance(rows, list):
        return None
    states = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        mid, val = row.get(spec["id_key"]), row.get(spec["state_key"])
        if not isinstance(mid, str) or not isinstance(val, str):
            continue
        low = val.lower()
        state = ("ready" if val in spec["ready"] or low in spec["ready"]
                 else "loading" if val in spec["loading"] or low in spec["loading"]
                 else "idle" if val in spec["idle"] or low in spec["idle"] else "unknown")
        # Conflicting entries for the same ID must become unknown, never last-write-wins.
        states[mid] = state if mid not in states or states[mid] == state else "unknown"
    return states


def _check_one(argv, stopped_codes):
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=CHECK_TIMEOUT, shell=False, check=False)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return "ready" if proc.returncode == 0 else "idle" if proc.returncode in stopped_codes else "unknown"


def _row_phase(model, status_states):
    if model["members"] and status_states is not None:
        parts = [status_states.get(m, "unknown") for m in model["members"]]
        if all(p == "ready" for p in parts):
            return "ready"
        if any(p == "loading" for p in parts):
            return "loading"
        return "idle" if all(p == "idle" for p in parts) else "unknown"
    if status_states is not None:
        return status_states.get(model["id"], "unknown")
    return _check_one(model["check"], model["stopped_codes"]) if model["check"] else "unknown"


def _build_spec(op, model, all_rows, exclusive):
    meta = {k: model[k] for k in ("estimate_seconds", "previous_seconds") if model[k] is not None}
    extra = {"_route": "profile", "_config_hash": model["hash"]}
    if op == "unload":
        return dict(drops=[model["id"]], inflight_unknown=True, **meta, **extra)
    note = {"note": model["before_load"]} if model["before_load"] else {}
    if exclusive:
        if any(r["phase"] not in ("ready", "idle") for r in all_rows):
            return None
        drops = [r["id"] for r in all_rows if r["phase"] == "ready" and r["id"] != model["id"]]
        return dict(drops=drops, inflight_unknown=True, **meta, **note, **extra)
    impact = {"drops": list(model["drops"])} if model["drops"] is not None else {"drops_unknown": True}
    return dict(inflight_unknown=True, **impact, **meta, **note, **extra)


def _attach_ops(row, model, all_rows, exclusive):
    if model["duplicate"]:
        row["conflict"] = "Duplicate definition."
        return
    phase = row["phase"]
    for op in ("load", "unload"):
        if model[op] is None or (op == "load" and phase != "idle") or (op == "unload" and phase != "ready"):
            continue
        if isinstance(row.get(op), dict):
            row["conflict"] = "Duplicate action definition."
            row.pop(op, None)
            continue
        spec = _build_spec(op, model, all_rows, exclusive)
        if spec is None:
            row["conflict"] = "Model state unknown or changing."
        else:
            row[op] = spec


def _revision(models):
    digest = [(m["id"], m["phase"], m.get("slots", []), m.get("conflict", ""),
               m.get("_config_hash", "")) for m in models]
    return hashlib.sha256(json.dumps(digest, sort_keys=True).encode()).hexdigest()[:16]


def read_and_merge(direct_entries, runtime_dir, native, *, exclude=()):
    """Combine direct HTTP entries with `model-profiles.json`, skipping keys owned by external command."""
    merged = list(direct_entries)
    by_key = {(e["provider"], e["url_index"]): e for e in direct_entries}
    # Stamp every direct action before profile matching so coexistence with
    # ORRERY_MODEL_COMMAND never misroutes a direct Load/Unload to the external command.
    for base in direct_entries:
        direct_rev = base.get("revision")
        for r in base.get("models", []):
            for op in ("load", "unload"):
                if isinstance(r.get(op), dict):
                    r[op].setdefault("_route", "direct")
                    if direct_rev:
                        r[op].setdefault("_direct_revision", direct_rev)
    profiles = [p for p in load_config(runtime_dir, native) if (p["provider"], p["url_index"]) not in exclude]
    key_counts = {}
    for prof in profiles:
        k = (prof["provider"], prof["url_index"])
        key_counts[k] = key_counts.get(k, 0) + 1
    for prof in profiles:
        key = (prof["provider"], prof["url_index"])
        if key_counts[key] > 1:
            continue
        base = by_key.get(key)
        status_states = _read_status(prof["status"]) if prof["status"] else None
        unavailable = prof["status"] is not None and status_states is None
        if base is None:
            rows = []
            for m in prof["models"]:
                row = {
                    "id": m["id"],
                    "phase": "unknown" if unavailable else _row_phase(m, status_states),
                    "slots": m["slots"], "aliases": m["members"], "_config_hash": m["hash"],
                    **({"name": m["name"]} if m["name"] else {}),
                    **({"on_stop": m["on_stop"]} if m["on_stop"] else {}),
                    **({"estimate": m["estimate_seconds"]} if m["estimate_seconds"] is not None else {}),
                }
                rows.append((row, m))
            row_dicts = [r for r, _ in rows]
            if not unavailable:
                for r, m in rows:
                    _attach_ops(r, m, row_dicts, prof["exclusive"])
            merged.append({
                "provider": key[0], "url_index": key[1],
                "label": prof["label"] or key[0],
                **({"gpu_label": prof["gpu_label"]} if prof["gpu_label"] else {}),
                "kind": "profile", "unavailable": unavailable,
                "busy": any(r["phase"] == "loading" for r in row_dicts),
                "revision": _revision(row_dicts), "models": row_dicts, "gpus": [],
            })
            continue
        if prof.get("gpu_label"):
            base["gpu_label"] = prof["gpu_label"]
        by_id = {m["id"]: m for m in base["models"]}
        for m in prof["models"]:
            dm = by_id.get(m["id"])
            if dm is None:
                continue
            if m["name"]:
                dm["name"] = m["name"]
            if m["on_stop"]:
                dm["on_stop"] = m["on_stop"]
            if m["slots"] and not dm.get("slots"):
                dm["slots"] = m["slots"]
            if m["estimate_seconds"] is not None:
                dm["estimate"] = m["estimate_seconds"]
            if m["load"] is not None or m["unload"] is not None:
                dm["_config_hash"] = m["hash"]
                _attach_ops(dm, m, base["models"], False)
        base["revision"] = _revision(base["models"])
    return merged


def execute(command, runtime_dir, native):
    """Run only the configured fixed argv for a profile action (shell=False)."""
    op = command.get("operation")
    if op not in ("load", "unload"):
        return {"ok": False, "reason": "changed"}
    target = (command.get("provider"), command.get("url_index"), command.get("model"))
    matches = [m for p in load_config(runtime_dir, native)
               if (p["provider"], p["url_index"]) == target[:2]
               for m in p["models"] if m["id"] == target[2]]
    if len(matches) != 1 or matches[0]["duplicate"] or not matches[0][op]:
        return {"ok": False, "reason": "changed"}
    model = matches[0]
    expected_hash = command.get("_config_hash")
    if not expected_hash or model["hash"] != expected_hash:
        return {"ok": False, "reason": "changed"}
    timeout = LOAD_TIMEOUT if op == "load" else UNLOAD_TIMEOUT
    try:
        proc = subprocess.run(model[op], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout, shell=False, check=False)
    except subprocess.TimeoutExpired:
        raise TimeoutError("model_load_timeout") from None
    except OSError:
        return {"ok": False, "reason": "server_unavailable"}
    return {"ok": True} if proc.returncode == 0 else {"ok": False, "reason": "load_failed"}
