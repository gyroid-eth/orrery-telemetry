"""An ordinary reply skips the screen, never the prepare/commit protocol."""
import json

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_mobile_reference_reply import PASSAGE, draft, setup, stage


HARNESSES = ["claude", "codex", "antigravity", "dsh", "hermes"]


def test_unknown_then_refused_restores_the_reference_before_manual_resend(phone):
    client, js, wait, state = setup(phone)
    stage(client, js, wait)
    draft(js, "Keep this caption.")
    state.update(commit_state="unknown", receipt_state="refused")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.unknown')")
    original = state["draft"]
    assert PASSAGE in original and original.endswith("Keep this caption.")
    assert js("""(()=>{const field=document.querySelector('#terminal-text[readonly]:enabled');
                      field.focus();field.select();
                      return field.value.slice(field.selectionStart,field.selectionEnd)})()""") == "Keep this caption."
    assert js("document.querySelector('#terminal-review').disabled")
    js("document.querySelector('.reader-receipt button').click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert js("document.querySelector('.reader-reference-quote').textContent") == PASSAGE
    assert js("document.querySelector('#terminal-text:enabled').value") == "Keep this caption."
    assert [op for op, _ in state['calls'] if op in ('commit', 'status')] == ['commit', 'status']
    state["commit_state"] = "accepted"
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state["draft"] == original
    assert sum(op == "commit" for op, _ in state["calls"]) == 2


def remote_reader(js, wait, state):
    identity = dict(mail_instance_id='c'*32, mail_agent_id=42)
    peer = dict(identity, name='SampleAgent', isLocal=False, machine_slug='beta',
                shareable=True, presence_observed=True, act_state='idle')
    state.update(reader_peer='beta', live_identity=identity,
                 peer_snapshot=dict(agents=[peer], machines=[], configured=True, version=1, messages=[]))
    js("""window.remoteAgent=""" + json.dumps(peer) + """;
        OrreryMobileProfile.target=()=>({agent:remoteAgent,isRemote:true,baseName:'SampleAgent',
          machine:{slug:'beta',name:'Studio'},relayPrefix:'/view/peer-relay/beta'});
        OrreryMobileProfile.agent=()=>remoteAgent;
        window.actions=[];
        const real=fetch;window.fetch=(url,...args)=>{if(/\\/(prepare|commit)$/.test(url))actions.push(url);return real(url,...args)};
        OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent@beta',remoteAgent)""")
    wait("!!document.querySelector('#terminal-text:enabled') && !!document.querySelector('.reader-machine-badge')")


def test_ordinary_reply_uses_the_displayed_remote_computer(phone):
    _, js, wait, state = phone
    remote_reader(js, wait, state)
    assert js("document.querySelector('.reader-machine-badge').textContent.includes('Studio')")
    draft(js, "Use this view.")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("actions") == ["/view/peer-relay/beta/view/terminal/" + step for step in ("prepare", "commit")]
    assert state["draft"] == "Use this view."


@pytest.mark.parametrize("harness", HARNESSES)
def test_refused_reply_keeps_draft_and_a_new_question_sends_once(phone, harness):
    _, js, wait, state = phone
    state["snapshot"]["agents"][0].update(harness=harness, act_state="idle")
    state.update(commit_state="refused", commit_error="editor-not-empty")
    js("OrreryMobileAgents.refresh()")
    wait("!!document.querySelector('#terminal-text:enabled')")
    draft(js, "Keep the labels.")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert js("document.querySelector('#terminal-text').value") == "Keep the labels."
    state["question"] = dict(token="a"*32, kind="question", harness=harness, mode="choice",
                             body="Which label?", choices=[dict(id=1, label="North"),
                                                           dict(id=2, label="South")], draft_empty=True)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('.reader-question-choice')")
    js("document.querySelector('.reader-question-choice').click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert state["draft"] == "North"
    assert [op for op, _ in state["calls"] if op in ("prepare", "commit")] == ["prepare", "commit"] * 2


@pytest.mark.parametrize("harness", HARNESSES)
def test_reply_has_one_commit_and_does_not_retry_after_loss(phone, harness):
    _, js, wait, state = phone
    state["snapshot"]["agents"][0].update(harness=harness, act_state="idle")
    js("OrreryMobileAgents.refresh()")
    wait("!!document.querySelector('#terminal-text:enabled')")
    draft(js, "Keep the labels.")
    js("const send=document.querySelector('#terminal-review');send.click();send.click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state["draft"] == "Keep the labels."
    state["commit_state"] = "unknown"
    draft(js, "Move the caption.")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.unknown')")
    assert js("document.querySelector('.reader-receipt button').textContent") == "Check receipt"
    assert js("document.querySelector('#terminal-text[readonly]:enabled').value") == "Move the caption."
    assert [op for op, _ in state["calls"] if op in ("prepare", "commit")] == ["prepare", "commit"] * 2


@pytest.mark.parametrize("voice", [True, False])
def test_second_tap_at_send_position_cannot_interrupt_an_accepted_turn(phone, voice):
    client, js, wait, state = phone
    if not voice:
        # A missing voice bundle leaves no Call button between Send and Stop.
        client.call("Network.setBlockedURLs", urls=["*/reader_voice.js*"])
        js("OrreryMobileTerminal.close();window.oldPage=true")
        client.call("Page.reload")
        wait("!window.oldPage && !!window.OrreryMobileTerminal && document.readyState==='complete'")
        assert js("!window.OrreryReaderVoice")
        js("OrreryMobileTerminal.open('SampleAgent')")
    state["snapshot"]["agents"][0].update(harness="claude", act_state="work")
    js("OrreryMobileAgents.refresh()")
    wait("!!document.querySelector('#terminal-stop:not([hidden]):enabled')")
    draft(js, "Keep the labels.")
    x, y = js("""(()=>{const b=document.querySelector('#terminal-review').getBoundingClientRect();
                      return [b.left+b.width/2,b.top+b.height/2]})()""")

    def tap():
        for event in ("mousePressed", "mouseReleased"):
            client.call("Input.dispatchMouseEvent", type=event, x=x, y=y, button="left", clickCount=1)

    tap()
    wait("!!document.querySelector('.reader-receipt.accepted')")
    hit = f"document.elementFromPoint({x},{y}).closest('#terminal-stop')"
    assert js(f"!!{hit}")
    tap()
    held = js(f"!!{hit}?.disabled")
    wait("!!document.querySelector('#terminal-stop:not([hidden]):enabled')")
    assert [op for op, _ in state["calls"] if op in ("commit", "interrupt")] == ["commit"]
    assert held
    tap()
    wait("document.querySelector('.terminal-message')?.textContent==='Interrupted'")
    assert sum(op == "interrupt" for op, _ in state["calls"]) == 1


@pytest.mark.parametrize("value", ["/help", " !check", "note\n> command", "$status", "note\u0085/help"])
def test_commands_send_once(phone, value):
    _, js, wait, state = phone
    wait("!!document.querySelector('#terminal-text:enabled')")
    draft(js, value)
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state["draft"] == value.replace("\u0085", "\n")
    assert sum(op == "commit" for op, _ in state["calls"]) == 1


@pytest.mark.parametrize("key", ["text", "epoch", "revision", "choice", "pane_label"])
def test_mismatched_prepare_never_commits(phone, key):
    _, js, wait, state = phone
    wait("!!document.querySelector('#terminal-text:enabled')")
    js("""const real=fetch;window.fetch=async(...a)=>{
        const r=await real(...a);
        if(!String(a[0]).endsWith('/prepare'))return r;
        const data=await r.json(),key=%r;
        (key==='revision'||key==='choice'||key==='pane_label'?data.target:data)[key]='changed';
        return new Response(JSON.stringify(data));
    }""" % key)
    draft(js, "Keep this draft")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('#terminal-text:enabled') && !document.querySelector('#terminal-review').disabled")
    assert js("document.querySelector('#terminal-text').value") == "Keep this draft"
    assert [op for op, _ in state["calls"] if op in ("prepare", "commit")] == ["prepare"]
