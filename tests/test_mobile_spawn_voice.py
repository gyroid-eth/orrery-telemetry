"""Exercise the mobile form with a simulated secure voice service on loopback."""
import json

import pytest

import mobile_reader_browser as reader
from mobile_reader_browser import phone  # noqa: F401
from test_mobile_spawn_browser import open_local_editor


@pytest.fixture
def secure_voice(monkeypatch, tmp_path):
    assets = reader.static_assets

    def fixture(root):
        files = assets(root)
        script, mime = files['/reader_voice.js']
        fake = tmp_path / 'voice.js'
        fake.write_text('(function(location){\n' + script.read_text().replace(
                        'function create(reader){', 'function create(reader){window.fakeReader=reader;') +
                        '\n})({protocol:"https:",host:"fixture.invalid"});')
        files['/reader_voice.js'] = fake, mime
        return files

    monkeypatch.setattr(reader, 'static_assets', fixture)


def simulated_voice(js):
    js("""
      window.sockets=[];window.tracks=[];
      localStorage.setItem('orrery.mobile.voice-language','ja');
      window.AudioContext=class {
        audioWorklet={addModule:async()=>{}};state='running';
        async resume(){} async close(){} createMediaStreamSource(){return {connect(){},disconnect(){}}}
      };
      window.AudioWorkletNode=class {constructor(context){this.context=context}
        port={postMessage(){}};connect(){} disconnect(){}};
      navigator.mediaDevices.getUserMedia=async()=>{
        const track={stop(){this.stopped=true}};tracks.push(track);
        return {getTracks:()=>[track],getAudioTracks:()=>[track]};
      };
      window.WebSocket=class {
        static OPEN=1;readyState=1;
        constructor(url){this.url=url;sockets.push(this)}
        emit(data){this.onmessage?.({data:JSON.stringify(data)})}
        send(value){this.last=value} close(){this.closed=true}
      };""")


@pytest.mark.parametrize('phone', [{'block_quota': True}], indirect=True)
@pytest.mark.parametrize('action', ['mic', 'save', 'unheard', 'timeout', 'close', 'busy', 'asking', 'rejected'])
def test_last_comment_words(secure_voice, phone, action):
    _, js, wait, state = phone
    state['files'] = True
    recipient = dict(name='SampleAgent', pane_label='Window 0 · pane 0', choice='a'*64,
                     revision='b'*64, mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    state['targets'] = [recipient]
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent'," + json.dumps(recipient) + ")")
    wait("document.querySelector('#terminal-image-add')?.disabled===false")
    simulated_voice(js)
    if action == 'busy':
        js("document.querySelector('.voice-mic [title=Dictation]').click()")
        wait("sockets.length===1")
        js("sockets[0].emit({ready:true})")
    js("""(async()=>{
      if(!window.OrreryMobileDocComments)await import('/conversation_doc_comments.js');
      const host=document.createElement('dialog');document.body.append(host);host.showModal();
      window.notesTest=OrreryMobileDocComments.createSession({agent:'SampleAgent',path:'/a.md',host,
        terminal:OrreryMobileTerminal});
      notesTest.openForArea({heading:'Sample',text:'quote',rect:{top:100,bottom:110}});
      window.pop=host.querySelector('.doc-comment-popover');
      pop.querySelector('[title="Dictation"]').click();
    })()""")
    if action == 'busy':
        assert js("pop.innerText.includes('End dictation') && !tracks[0].stopped")
        js("sockets[0].emit({generation:0,text:'draft'})")
        assert js("!pop.querySelector('textarea').value && document.querySelector('#terminal-text').value==='draft'")
        return
    wait("sockets.length===1")
    js("sockets[0].emit({ready:true});sockets[0].emit({generation:0,text:'draft'})")
    if action == 'timeout':
        js("""{const timer=window.setTimeout;
          window.setTimeout=(fn,ms,...rest)=>ms===6000?(window.endWait=fn,0):timer(fn,ms,...rest)}""")
    js("pop.querySelector('.doc-comment-ico').click()" if action=='mic'
       else "pop.querySelector('.doc-comment-act.is-primary').click()")
    assert js("tracks[0].stopped && sockets[0].last==='finish' && !sockets[0].closed")
    if action != 'mic':
        assert js("!!pop.querySelector('.doc-comment-act[aria-busy=true]') && !pop.hidden")
    if action in ('timeout','unheard','asking','rejected'):
        if action=='timeout':
            js("endWait()")
        else:
            if action=='asking':
                js("fakeReader.asking=()=>true")
            if action=='rejected':
                js("fakeReader.draft=()=>false")
            js("sockets[0].emit({generation:0,unheard:true})" if action=='unheard' else
               "sockets[0].emit({generation:0,text:'final'})")
            js("sockets[0].emit({generation:0,finished:true})")
        assert js("sockets[0].closed && !pop.hidden && pop.innerText.includes('Check the last words')")
        assert js("pop.querySelector('textarea').value==='draft' && !pop.querySelector('[aria-busy=true]')")
        return
    if action=='close':
        js("pop.querySelector('.doc-comment-close-x').click()")
    js("sockets[0].emit({generation:0,text:'final'});sockets[0].emit({generation:0,finished:true})")
    assert js("sockets[0].closed")
    assert js("pop.hidden") == (action!='mic')
    assert js("pop.querySelector('textarea').value") == ('draft' if action=='close' else 'draft final')
    assert js("!document.querySelector('#terminal-text').value && !pop.querySelector('.doc-comment-status').textContent")


@pytest.mark.parametrize('phone', [{'block_quota': True}], indirect=True)
def test_task_voice(secure_voice, phone):
    _, js, wait, state = phone
    state['peer_snapshot'] = dict(configured=True, machines=[
        dict(slug='local', isLocal=True), dict(slug='remote', isLocal=False)])
    open_local_editor(phone)
    state['peer_relay'] = {'remote': {'catalog': state['spawn_catalog']}}
    simulated_voice(js)
    js("""window.taskField=document.getElementById('spawn-task');
      window.micButton=document.getElementById('spawn-mic');
      taskField.value='ab';taskField.setSelectionRange(1,2);
      window.checkBusy=readerVoiceBusy;window.readerVoiceBusy=()=>true;micButton.click()""")
    js("window.warning=document.querySelector('#spawn-voice-warning')")
    assert js("!sockets.length&&!warning.hidden&&warning.textContent.includes('call')")
    js("window.readerVoiceBusy=checkBusy;micButton.click()")
    wait("sockets.length===1")
    assert js("sockets[0].url.endsWith('language=ja')")
    js("sockets[0].emit({ready:true});sockets[0].emit({generation:0,text:'X'})")
    assert js("[taskField.value,taskField.selectionStart]") == ['aXb',2]
    js("taskField.value='x'.repeat(3999);sockets[0].emit({generation:0,text:'YZ'})")
    js("taskField.dispatchEvent(new Event('input'))")
    assert js("taskField.value.length===4000&&taskField.value.endsWith('Y')&&!warning.hidden&&warning.textContent.includes('limit')")
    js("taskField.value='manual';document.querySelector('#spawn-close').click();sockets[0].emit({generation:0,text:'late'})")
    wait("tracks[0].stopped&&sockets[0].closed")
    assert js("taskField.value==='manual'&&!readerVoiceBusy()")
    js("document.querySelector('#mobile-new-agent').click()")
    wait("!document.querySelector('#spawn-editor').hidden")
    js("taskField.value='manual';taskField.dispatchEvent(new Event('input'));micButton.click()")
    wait("sockets.length===2")
    js("sockets[1].emit({ready:true});document.querySelector('#spawn-review-button').click()")
    assert js("tracks[1].stopped&&sockets[1].last==='finish'&&micButton.ariaBusy==='true'")
    js("sockets[1].emit({generation:0,text:'Z'});sockets[1].emit({generation:0,finished:true})")
    assert js("sockets[1].closed&&!micButton.ariaBusy&&taskField.value==='manualZ'&&document.querySelector('#spawn-review').hidden")
    assert js("document.querySelector('#spawn-voice-warning').hidden")
    js("micButton.click()")
    wait("sockets.length===3")
    js("sockets[2].emit({ready:true});micButton.click();sockets[2].onclose()")
    assert js("tracks[2].stopped&&!readerVoiceBusy()&&!micButton.ariaBusy&&!warning.hidden&&warning.textContent.includes('interrupted')")
    for missing in ('unheard', 'too_long', 'hidden', 'machine'):
        count = js("sockets.length")
        js("micButton.click()")
        wait(f"sockets.length==={count+1}")
        assert js("warning.hidden")
        js("sockets.at(-1).emit({ready:true});micButton.click()")
        if missing == 'machine':
            js("document.querySelector('#spawn-machines [data-machine-slug=remote]').click()")
            wait("!document.querySelector('#spawn-editor').hidden")
        elif missing == 'hidden':
            js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
                  document.dispatchEvent(new Event('visibilitychange'));delete document.hidden""")
        else:
            js(f"sockets.at(-1).emit({{generation:0,{missing}:true}});sockets.at(-1).emit({{generation:0,finished:true}})")
        assert js("warning.offsetHeight>0&&tracks.at(-1).stopped&&!micButton.ariaBusy")
    js("taskField.dispatchEvent(new InputEvent('beforeinput'))")
    assert js("warning.hidden")
    js("micButton.click()")
    wait("readerVoiceBusy()&&sockets.at(-1).onmessage!=null")
    js("sockets.at(-1).emit({install:'1 MB',optional:true})")
    assert js("!readerVoiceBusy()&&tracks.at(-1).stopped&&sockets.at(-1).closed&&micButton.ariaPressed==='false'")
    assert js("!warning.hidden&&warning.textContent.includes('Kanaria')")
    js("micButton.click()")
    wait("readerVoiceBusy()&&sockets.at(-1).onmessage!=null")
    js("sockets.at(-1).emit({ready:true});micButton.click();sockets.at(-1).emit({generation:0,finished:true})")
    assert js("warning.hidden&&!readerVoiceBusy()")
    assert not any(op in ('spawn','prepare','commit') for op, _ in state['calls'])
