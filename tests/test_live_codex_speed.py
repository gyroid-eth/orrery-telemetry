"""Switching a running Codex between Fast and standard speed, from the panel and the phone."""
import itertools
import json
import os
import threading
import time
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

from _exit_terminal import ExitTerminal
from dashboard import server
from dashboard.mobile_projection import project_agent
from mobile_reader_browser import phone  # noqa: F401
from test_dashboard_agent_card import _framed_codex_pane
from test_dashboard_help_map import demo_page  # noqa: F401
from test_live_effort_harnesses import _live_server
from test_spawn_speed import cache, row

NAME = "CopperFixture"
USAGE = "Fast may use more of your usage limit."
CHANGED = "• Model changed to gpt-6.3-astra high fast for this session only"
UNAVAILABLE = "■ Speed 'fast' is unavailable for gpt-6.3-astra. Available: standard."
APPROVAL = ("• Working (12s • esc to interrupt)\n\nWould you like to run the following command?\n"
            "  $ printf fixture\n› 1. Yes, proceed (y)\n  2. No, and tell Codex what to do differently (esc)\n"
            "  Press enter to confirm or esc to cancel\n")


@pytest.mark.parametrize(("label", "speed"), [
    ("persistent fast · ~/workspace", "fast"), ("max · ~/fast", "standard"), ("· Context 80% left", None),
])
def test_the_card_offers_speed_with_a_compatible_cli_and_fresh_model_list(tmp_path, monkeypatch, label, speed):
    model = "gpt-6.3-astra"
    pane = _framed_codex_pane(f"  GPT-6.3-Astra {label}\n  ← for agents · ? for shortcuts")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(server, "_card_child_state", lambda *_: {})
    monkeypatch.setattr(server, "_card_codex_provenance", lambda *_: {})
    transcript = tmp_path / "fixture.jsonl"
    agent = {"name": NAME, "program": "codex-cli", "running": True, "surface": "tmux",
             "history_session_id": "fixture", "history_binding": "bound", "transcript_path": str(transcript)}
    writes = itertools.count(1)

    def card(version="0.179.0-alpha.5.1", **fields):
        transcript.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "fixture", "cwd": str(tmp_path), "cli_version": version}}) + "\n")
        # Two writes of one length can share a clock tick and look unchanged.
        os.utime(transcript, ns=(next(writes) * 2_000_000_000,) * 2)
        return server._agent_card_fields({**agent, **fields}, {}, server._parse_runtime(pane),
                                         {"agent_id": 1, "project_key": "/fixture"}, (model,))

    cache(tmp_path, row(model, default_service_tier="priority"), client_version="0.179.0")
    shown = card()
    assert shown.get("speed_live") is True and shown.get("speed") == speed
    assert not card("0.150.0").get("speed_live")
    assert not card(running=False).get("speed_live")
    assert not card(history_binding="unbound").get("speed_live")
    assert not card(program="claude-code").get("speed_live")
    cache(tmp_path, row(model), client_version="0.180.0")
    assert card("0.179.0").get("speed_live") is True
    assert card("0.175.0").get("speed_live") is True
    assert not card("0.174.9").get("speed_live")
    cache(tmp_path, row(model), client_version="0.175.0")
    assert card("0.180.0").get("speed_live") is True
    cache(tmp_path, row(model), client_version="0.174.9")
    assert not card().get("speed_live")
    cache(tmp_path, row(model))
    assert not card().get("speed_live")
    cache(tmp_path, row(model, service_tiers=[]), client_version="0.179.0")
    assert not card().get("speed_live")
    cache(tmp_path, row(model), age=301, client_version="0.179.0")
    assert not card().get("speed_live")


def test_the_phone_roster_carries_the_speed_of_a_running_agent():
    agent = {"name": NAME, "running": True, "state": "run", "act_state": "wait",
             "speed_live": True, "speed": "fast"}
    shown = project_agent(agent)
    assert shown["speed_live"] is True and shown["speed"] == "fast"
    assert "speed_live" not in project_agent({**agent, "running": False})
    assert "speed" not in project_agent({**agent, "speed": "turbo"})


class CodexPane(ExitTerminal):
    """A Codex composer, working unless told otherwise. Enter prints Codex's reply."""

    def __init__(self, monkeypatch, *, working=True, framed=True, draft="", history="", reply=CHANGED,
                 program="codex-cli", screen=None):
        super().__init__(monkeypatch, server, NAME, screen=screen)
        self.working, self.framed, self.history, self.reply = working, framed, history, reply
        self.input = draft
        card = {"name": NAME, "program": program, "running": True, "speed_live": True,
                "effort_live": True, "efforts": ["high", "max"]}
        monkeypatch.setattr(server, "lookup_agent", lambda _: {"name": NAME, "program": program, "running": True})
        monkeypatch.setattr(server, "_live_settings_card", lambda _: card)
        monkeypatch.setattr(server, "_expected_action_launch",
                            lambda session, expected, program: expected == "a" * 64)
        monkeypatch.setattr(server, "tmux_state",
                            lambda: {NAME: {"session_id": "$4", "created": 17, "server_pid": 19}})

    def render(self):
        if self.screen is not None:
            return self.screen
        rule = "─" * 80 + "\n" if self.framed else ""
        above = self.history + ("• Working (12s • esc to interrupt)\n" if self.working else "") + "\n" + rule
        footer = "  tab to queue message\n" if self.input and self.working else "  ? for shortcuts\n"
        if self.framed:
            footer = rule + "  GPT-6.3-Astra high · ~/workspace\n" + footer
        return f"{above}› {self.input}\n{footer}", len(above.splitlines()), 2 + len(self.input)

    def command(self, args, **kwargs):
        result = super().command(args, **kwargs)
        if args[0] == "send-keys" and args[-1] == "C-m":
            self.history += self.reply + "\n"
        return result


def speed(value="fast", expected="a" * 64):
    return server.apply_speed_change(NAME, value, expected)


def sent(text):
    return [("paste", text), ("send-keys", "-t", "%41", "C-m")]


@pytest.mark.parametrize("working", [True, False], ids=["working", "idle"])
@pytest.mark.parametrize("framed", [True, False], ids=["framed", "unframed"])
def test_speed_is_sent_with_enter_even_during_a_turn(monkeypatch, working, framed):
    pane = CodexPane(monkeypatch, working=working, framed=framed)
    result = speed()
    assert result["ok"] and result["pending"] and result["action"] == "speed", result
    # Enter runs /model at once; Tab would queue it as the next message.
    assert pane.mutations == sent("/model --speed=fast")


def test_effort_is_still_refused_during_a_turn(monkeypatch):
    pane = CodexPane(monkeypatch)
    result = server.apply_effort_change(NAME, "max", "a" * 64)
    assert not result["ok"] and result["error"] == "The agent is busy. Wait for its input prompt and try again."
    assert not pane.mutations


def test_one_switch_turns_off_sending_during_a_turn(monkeypatch):
    monkeypatch.setattr(server, "_SPEED_WHILE_WORKING", False)
    pane = CodexPane(monkeypatch)
    result = speed()
    assert not result["ok"] and result["error"] == "You can switch speed after the current turn ends."
    assert not pane.mutations


@pytest.mark.parametrize(("options", "error"), [
    ({"draft": "half a thought"}, "The agent has an unsent draft. Clear it and try again."),
    ({"screen": (APPROVAL, 6, 1)}, "The agent is waiting for an answer. Finish that first."),
    ({"program": "claude-code"}, "Speed is unavailable for this Codex session"),
], ids=["draft", "approval", "claude"])
def test_speed_is_not_typed_and_the_reason_is_shown(monkeypatch, options, error):
    pane = CodexPane(monkeypatch, **options)
    result = speed()
    assert not result["ok"] and result["error"] == error, result
    assert not pane.mutations


def test_speed_is_not_typed_into_another_launch(monkeypatch):
    pane = CodexPane(monkeypatch)
    assert speed(expected="b" * 64)["error"] == "The agent changed. Refresh to continue"
    assert not pane.mutations


def test_codex_answering_unavailable_is_not_reported_as_switched(monkeypatch):
    pane = CodexPane(monkeypatch, reply=UNAVAILABLE)
    result = speed()
    assert not result["ok"] and result["error_code"] == "speed_unavailable", result
    assert result["error"] == "Codex did not switch: speed 'fast' is unavailable for this model"
    assert pane.mutations == sent("/model --speed=fast")


def test_an_earlier_unavailable_answer_does_not_hide_a_later_switch(monkeypatch):
    CodexPane(monkeypatch, history=UNAVAILABLE + "\n")
    assert speed()["ok"]


def test_jump_sends_session_only_speed_to_a_live_codex(monkeypatch):
    typed = _live_server(monkeypatch, program="codex-cli", model="gpt-6.3-astra")
    card = {"name": "Worker", "program": "codex-cli", "running": True, "harness_kind": "codex",
            "speed_live": True, "effort_live": True, "efforts": ["max", "persistent"]}
    monkeypatch.setattr(server, "build_agents", lambda *, only: [card])
    monkeypatch.setattr(server, "do_jump", lambda *a, **kw: {"ok": False, "error": "unexpected resume"})
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()

        def post(**options):
            data = {"session": "Worker", "expected_start": "a" * 64, **options}
            connection = HTTPConnection(*http.server_address, timeout=5)
            try:
                connection.request("POST", "/api/jump", json.dumps(data), {"Content-Type": "application/json"})
                return json.loads(connection.getresponse().read())
            finally:
                connection.close()

        try:
            for value in ("fast", "standard"):
                result = post(speed=value)
                assert result["ok"] and result["pending"] and result["action"] == "speed", result
                assert typed.pop()[2:] == ("%41", "/model --speed=" + value)
            assert not post(speed="fast", expected_start="b" * 64)["ok"]
            assert not post(speed="fast", effort="max")["ok"]
            assert not post(speed="fast", runtime_mode="global")["ok"]
            assert not post(speed="fast\n/exit")["ok"]
            card["speed_live"] = False
            assert not post(speed="fast")["ok"]
            card.update(program="claude", harness_kind="claude", speed_live=True)
            assert not post(speed="standard")["ok"]
            assert not typed
        finally:
            http.shutdown()
            worker.join()


PANEL = """window.agent={name:'CopperFixture',running:true,program:'codex-cli',harness_kind:'codex',
    efforts:['medium','high'],effort:'high',effort_live:true,speed_live:true,speed:'standard',
    session_action_revision:'b'.repeat(64)};
  window.posted=[];window.answer={ok:true,action:'speed',pending:true};
  const original=window.fetch;
  window.fetch=async(url,options)=>{
    if(url==='/api/agents?name=CopperFixture')return Response.json({name:agent.name,agents:[agent]});
    if(url!=='/api/jump')return original(url,options);
    posted.push(JSON.parse(options.body));return Response.json(answer);
  };
  window.fast=()=>document.querySelector('#tm-summary .live-fast');
  window.said=()=>document.getElementById('toast').textContent;
  window.until=async check=>{for(let i=0;i<150&&!check();i++)await new Promise(done=>setTimeout(done,20));
    if(!check())throw Error('not reached: '+check+' / '+said());};
  window.press=async()=>{document.getElementById('toast').textContent='';fast().click();
    await until(()=>said()&&fast()&&fast().getAttribute('aria-disabled')!=='true');return said();};"""


def test_the_panel_shows_fast_for_a_running_codex_and_switches_it(demo_page):
    _, evaluate, _, open_page = demo_page
    open_page()
    evaluate(PANEL)
    # Through the panel's own opening: the graph node alone has no speed.
    shown = evaluate("""(async()=>{
      gmap.set(agent.name,{name:agent.name,running:true,program:agent.program});
      openPanelInner(agent.name);
      await until(()=>fast());
      return [fast().textContent.trim(),fast().getAttribute('aria-pressed'),fast().title,
              fast().previousElementSibling.id];
    })()""")
    assert shown == ["Fast", "false", USAGE, "tm-effort"]
    said = evaluate("press()")
    assert "fast requested. Applies from the next reply." in said
    assert evaluate("posted.map(b=>[b.speed,b.expected_start])") == [["fast", "b" * 64]]


def test_the_panel_keeps_keyboard_focus_while_it_sends(demo_page):
    client, evaluate, _, open_page = demo_page
    open_page()
    evaluate(PANEL)
    evaluate("""(async()=>{window.held=[];{const sent=window.fetch;window.fetch=(url,options)=>url!=='/api/jump'
        ?sent(url,options):new Promise(done=>held.push(()=>done(sent(url,options))));}
      gmap.set(agent.name,{name:agent.name,running:true,program:agent.program});
      openPanelInner(agent.name);
      await until(()=>fast());})()""")
    presses = (("fast()", "Enter", 13, "\r"), ("document.querySelector('#tm-effort input')", "ArrowLeft", 37, ""))
    for count, (target, key, key_code, text) in enumerate(presses, 1):
        evaluate(f"{target}.focus();0")
        for event in ("keyDown", "keyUp"):
            client.call("Input.dispatchKeyEvent", type=event, key=key, code=key, windowsVirtualKeyCode=key_code,
                        **({"text": text} if text and event == "keyDown" else {}))
        evaluate(f"until(()=>held.length==={count})")
        evaluate("new Promise(done=>setTimeout(done,300))")  # a disabled control loses focus on the next frame
        assert evaluate(f"document.activeElement==={target}")
        evaluate("held.at(-1)()")
        evaluate("until(()=>fast()&&fast().getAttribute('aria-disabled')!=='true')")


def test_the_panel_reads_an_unknown_speed_again_before_switching(demo_page):
    _, evaluate, _, open_page = demo_page
    open_page()
    evaluate(PANEL)
    unknown = evaluate("""(async()=>{
      panelName=agent.name;agent.speed=null;await loadPanelCodex(agent.name,{});
      return [fast().textContent.trim(),fast().getAttribute('aria-pressed')];
    })()""")
    assert unknown == ["Fast ?", "mixed"]
    said = evaluate("press()")
    assert "could not be read, so nothing was sent" in said
    assert evaluate("posted.length") == 0
    evaluate("(async()=>{agent.speed=null;await loadPanelCodex(agent.name,{});agent.speed='fast';})()")
    evaluate("press()")
    assert evaluate("posted.map(b=>b.speed)") == ["standard"]


def test_the_panel_shows_why_codex_did_not_switch(demo_page):
    _, evaluate, _, open_page = demo_page
    open_page()
    evaluate(PANEL)
    evaluate("""(async()=>{panelName=agent.name;
      window.answer={ok:false,error_code:'speed_unavailable',
        error:"Codex did not switch: speed 'fast' is unavailable for this model"};
      await loadPanelCodex(agent.name,{});})()""")
    said = evaluate("press()")
    assert "Codex did not switch" in said and "requested" not in said


def test_the_panel_has_no_fast_for_others(demo_page):
    _, evaluate, _, open_page = demo_page
    open_page()
    evaluate(PANEL)
    assert evaluate("""(()=>{panelName=agent.name;
      return [{harness_kind:'claude'},{speed_live:false},{session_action_revision:null}].map(change=>{
        renderPanelSummary(agent.name,{...agent,...change},{});return !!fast();});
    })()""") == [False, False, False]


speed_phone = pytest.mark.parametrize(
    "phone", [{"session": True, "session_speed": True, "block_quota": True}], indirect=True)

# The session controls of the phone server are answered in the page.
SESSION = """window.posted=[];window.answer=null;
  {const fetched=window.fetch;window.fetch=async(url,options)=>{
    const body=String(url)==='/view/terminal/session'&&JSON.parse(options.body);
    if(!body)return fetched(url,options);
    const reply=value=>new Response(JSON.stringify({contract,epoch:body.epoch,...value}));
    if(body.action==='view')return reply({ok:true,ticket:'a'.repeat(32)});
    posted.push([body.action,body.value]);
    return reply(answer||{ok:true,result:body.action,value:body.value,pending:true});};}
  fetch('/view/terminal').then(r=>r.json()).then(v=>{window.contract=v.contract});
  window.fast=()=>document.querySelector('.reader-detail[data-open] .reader-speed');
  window.fastIs=()=>fast()&&[fast().textContent.trim(),fast().getAttribute('aria-pressed')];0"""


def codex_roster(js, wait, state, **fields):
    agent = state["snapshot"]["agents"][0]
    agent.update({"model": "gpt-6.3-astra", "harness": "codex", "efforts": ["medium", "high"], "effort": "high",
                  "effort_count": 2, "effort_index": 1, "effort_live": True, "speed_live": True,
                  "speed": "standard", **fields})
    read_again(js, state)
    wait("OrreryMobileProfile.agent('SampleAgent')?.effort==='high'", 8)


def read_again(js, state):
    state["snapshot"]["sources"]["agents"]["observed_at"] = time.time()
    js("document.dispatchEvent(new Event('visibilitychange'))")


@speed_phone
def test_the_phone_switches_speed_beside_the_effort(phone):
    _, js, wait, state = phone
    js(SESSION)
    wait("!!window.contract")
    codex_roster(js, wait, state)
    js("document.querySelector('.reader-summary').click()")
    wait("!!fast()", 8)
    assert js("[fastIs(),fast().title,!!fast().closest('.reader-effort')]") == [["Fast", "false"], USAGE, True]
    js("fast().click()")
    wait("document.querySelector('.reader-toast').textContent==='Fast requested. Applies from the next reply.'", 8)
    assert js("posted") == [["speed", "fast"]]
    assert js("!!fast()"), "pressing Fast closed the agent details"


@speed_phone
def test_the_phone_reads_an_unknown_speed_again_before_switching(phone):
    _, js, wait, state = phone
    js(SESSION)
    wait("!!window.contract")
    codex_roster(js, wait, state, speed=None)
    js("document.querySelector('.reader-summary').click()")
    wait("fastIs()?.[0]==='Fast ?'", 8)
    assert js("fast().getAttribute('aria-pressed')") == "mixed"
    # The roster knows it now; the page has not read that yet.
    state["snapshot"]["agents"][0]["speed"] = "fast"
    state["snapshot"]["sources"]["agents"]["observed_at"] = time.time()
    js("fast().click()")
    wait("posted.length===1", 12)
    assert js("posted") == [["speed", "standard"]]


@speed_phone
def test_the_phone_sends_nothing_while_the_speed_stays_unknown(phone):
    _, js, wait, state = phone
    js(SESSION)
    wait("!!window.contract")
    codex_roster(js, wait, state, speed=None)
    js("document.querySelector('.reader-summary').click()")
    wait("fastIs()?.[0]==='Fast ?'", 8)
    state["snapshot"]["sources"]["agents"]["observed_at"] = time.time()
    js("fast().click()")
    wait("document.body.innerText.includes('The current speed could not be read, so nothing was sent.')", 12)
    assert js("posted") == []
    assert js("!!fast()"), "pressing Fast ? closed the agent details"


@pytest.mark.parametrize("phone,fields", [
    ({"session": True, "session_speed": True, "block_quota": True}, {"harness": "claude"}),
    ({"session": True, "session_speed": True, "block_quota": True}, {"speed_live": False}),
    ({"session": True, "block_quota": True}, {}),
], indirect=["phone"], ids=["claude", "speed-not-offered", "cockpit-without-speed"])
def test_the_phone_has_no_fast_for_others(phone, fields):
    _, js, wait, state = phone
    js(SESSION)
    wait("!!window.contract")
    codex_roster(js, wait, state, **fields)
    js("document.querySelector('.reader-summary').click()")
    wait("!!document.querySelector('.reader-detail[data-open] .reader-scrubber')", 8)
    assert js("!fast()")
