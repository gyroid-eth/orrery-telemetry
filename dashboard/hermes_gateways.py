"""Hermes gateways that run outside tmux, shown as resident agents.

The settings file maps a registered Mail name to that gateway's Hermes home:

    {"BlueLake": "/path/to/hermes-home"}

The value may also be an object whose "home" is that path. Its other keys tell
bin/agentstack-persistent-deliver how to wake the gateway for new Mail.

Hermes rewrites `gateway_state.json` there every 60 seconds, busy or idle. One
thread reads it; the roster only looks up the last answer, so a slow or hung
disk never holds a request. Nothing in the Hermes home is written.
"""
import json
import os
import time
from datetime import datetime

POLL_SECONDS = 30
STALE_SECONDS = 180  # three missed Hermes ticks
RESIDENT = {"parentless": True, "lifecycle": "persistent", "interaction": "headless"}


class Gateways:
    def __init__(self, settings, clock=time.time):
        self.settings, self.clock, self._seen = settings, clock, {}

    def scan(self):
        try:
            with open(self.settings, encoding="utf-8") as stream:
                homes = json.load(stream)
            homes = {name: value.get("home") if isinstance(value, dict) else value for name, value in homes.items()}
            homes = {name: home for name, home in homes.items() if isinstance(home, str)}
        except FileNotFoundError:
            homes = {}
        except (OSError, ValueError, AttributeError):
            return  # Half-written settings keep the last answer.
        seen = self._seen = {name: self._seen.get(name) for name in homes}
        for name, home in homes.items():
            try:
                with open(os.path.join(home, "gateway_state.json"), "rb") as stream:
                    state = json.loads(stream.read(65537))
                written = datetime.fromisoformat(state["updated_at"].replace("Z", "+00:00")).timestamp()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            seen[name] = (self.clock(), written, state)

    def run(self):
        while True:
            self.scan()
            time.sleep(POLL_SECONDS)

    def row(self, name, program):
        """Live fields for a configured gateway, or None for every other agent."""
        if program != "hermes" or name not in self._seen:
            return None
        row = dict(category="agent", state="unknown", running=None, act_state=None, terminal=False)
        read_at, written, state = self._seen[name] or (0, 0, {})
        now = self.clock()
        if now - read_at > STALE_SECONDS:
            return row
        # A killed gateway leaves "running" behind, so its age decides too.
        if now - written > STALE_SECONDS or state.get("gateway_state") in (None, "stopped", "startup_failed"):
            return dict(row, state="gone", running=False)
        active = state.get("active_agents")
        row.update(state="run", running=True, act_state="work" if isinstance(active, int) and active > 0 else "wait")
        platforms = state.get("platforms")
        down = [f"{key}: {value.get('state')}" for key, value in
                (platforms.items() if isinstance(platforms, dict) else ())
                if isinstance(value, dict) and value.get("state") not in ("connected", "disabled")]
        if down:
            row.update(act_state="stalled", stall_reason=", ".join(down)[:120])
        return row
