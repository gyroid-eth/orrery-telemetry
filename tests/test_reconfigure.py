"""Local restart contract with disposable operator credentials and no actual CLI."""
import contextlib
import http.client
import http.server
import json
import threading

import pytest

from dashboard import server, http_operator, reconfigure
from hooks import child_resume
from test_resume_tools_change import stopped, NAME, SID
from mobile_reader_browser import phone


def request():
    return dict(session="Example", runtime_mode="legacy", open=False, expected_start="1"*64,
                permission=dict(history_session_id="sid", reconfigure=dict(access="full")), check_only=True)


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "operator"
    http_operator.configure(home)
    monkeypatch.setattr(server,"RUNTIME_DIR",str(home/"runtime"))
    monkeypatch.setattr(reconfigure,"reviews",reconfigure.Reviews())
    with http.server.ThreadingHTTPServer(("127.0.0.1",0), server.Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, kwargs=dict(poll_interval=.01))
        thread.start()
        def post(body, authorized=True):
            headers = {"Content-Type":"application/json"}
            if authorized:
                headers["Authorization"]="Bearer "+http_operator.read_capability(home)
            conn = http.client.HTTPConnection(*httpd.server_address,timeout=5)
            try:
                conn.request("POST","/api/exit" if "operation" in body else "/api/jump",json.dumps(body),headers)
                reply=conn.getresponse()
                return reply.status,json.loads(reply.read())
            finally:
                conn.close()
        try:
            post.address = httpd.server_address
            yield post
        finally:
            httpd.shutdown()
            thread.join()


def test_operator_ready_and_version(endpoint, monkeypatch):
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_roster_scope", lambda: {})
    assert server._operator_ready() is True
    with contextlib.closing(http.client.HTTPConnection(*endpoint.address, timeout=5)) as conn:
        conn.request("GET", "/api/version")
        reply = conn.getresponse()
        assert reply.status == 200
        assert json.loads(reply.read())["reconfigure_v1"] is True


def test_resume_refusal_logged_at_jump_boundary(caplog):
    assert server.do_jump("invalid session")["ok"] is False
    assert "Resume refused agent=invalid session" in caplog.text


def test_no_bearer(endpoint):
    for body in (request(),dict(session="Example",operation="a"*32)):
        assert endpoint(body,False)[0] == 403


@pytest.mark.parametrize("pending",[False,True])
def test_single_launch(endpoint,monkeypatch,pending):
    launches=[]
    monkeypatch.setattr(server,"_child_resume_module",lambda:child_resume)
    monkeypatch.setattr(child_resume,"tools_change_lock",lambda *_:contextlib.nullcontext())
    monkeypatch.setattr(server,"_restart_snapshot",lambda name,sid,start: (("agent",start),{},{}))
    monkeypatch.setattr(server,"_restart_plan",lambda *_:dict(before={"access":"normal"},after={"access":"full"},
                                                              action="restart",expands=["access"]))
    def launch(*args,**kw):
        if not kw.get("check_only"):
            launches.append(kw["restart"])
            if pending:
                return dict(ok=False,resume_confirmation_pending=True)
        return dict(ok=True,action="resumed")
    monkeypatch.setattr(server,"_jump_with_tools",launch)
    monkeypatch.setattr(server,"_do_exit",lambda *a,**kw:dict(ok=True))
    monkeypatch.setattr(server,"_terminal_closed",lambda *_:True)
    monkeypatch.setattr(server,"tmux_state",lambda:{})
    monkeypatch.setattr(server,"_agent_program",lambda *_:"codex")
    body=request()
    status,plan=endpoint(body)
    assert status==200 and plan["expires_in"]==90
    body["check_only"]=False
    p=body["permission"]
    p["review"]=plan["review"]
    assert endpoint(body,False)[0]==403
    op=endpoint(body)[1]["operation"]
    assert endpoint(body)[0]==400
    stop=dict(session="Example",operation=op)
    proof=endpoint(stop)[1]["stop_proof"]
    assert endpoint(stop)[0]==400
    p.update(operation=op,stop_proof="wrong"*8)
    assert endpoint(body)[0]==400 and not launches
    p["stop_proof"]=proof
    if pending:
        status, result = endpoint(body)
        assert status == 400 and result["resume_confirmation_pending"] is True
    else:
        assert endpoint(body)==(200,dict(ok=True,action="resumed"))
    assert endpoint(body)[0]==400 and len(launches)==1 and launches[0]["access"]=="full"


def test_expired_review(monkeypatch):
    store=reconfigure.Reviews()
    review=store.issue("binding",{})["review"]
    monkeypatch.setattr(reconfigure.time,"monotonic",lambda:store.entries[review]["expires"])
    with pytest.raises(ValueError):
        store.take(review,"review")


@pytest.mark.parametrize("program",["claude","codex","antigravity","dsh","hermes"])
def test_grant_and_downgrade(tmp_path,program):
    state=dict(agent_name="Example",program=program,agent_id=7,project_key="project",
               launch_origin="child",standalone=True,harness_backend="local",harness_state_dir="native")
    grant=dict(state,sid="s",generation="a"*32,access="full",phase="bound")
    state["restart_access"]=grant
    native=dict(state_dir="native",backend_id="local",resume_session_id="s",
                hermes_permission="danger-full-access",dsh_approval_mode="danger-full-access")
    assert child_resume.full_access_bound(tmp_path,state,"s",native=native)
    assert not child_resume.full_access_bound(tmp_path,state,"different",native=native)
    assert not child_resume.full_access_bound(tmp_path,dict(state,parent_agent="Parent"),"s",native=native)
    folder=tmp_path/"child-agents"
    folder.mkdir()
    proof=folder/("full-access-"+"b"*32+".sid")
    proof.write_bytes(b"s")
    proof.chmod(0o600)
    state["full_access"]=dict(grant,generation="b"*32)
    grant["access"]="normal"
    assert not child_resume.full_access_bound(tmp_path,state,"s",native=native)
    assert proof.read_bytes()==b"s"


def test_child_rejected_before_stop(monkeypatch):
    monkeypatch.setattr(server,"tmux_state",lambda:{})
    monkeypatch.setattr(server,"_expected_action_launch",lambda *a,**kw:True)
    monkeypatch.setattr(server,"_permission_resume_material",lambda *a,**kw:
        ("claude","claude",dict(standalone=True,parent_agent="Parent"),None,{},None))
    with pytest.raises(ValueError):
        server._restart_snapshot("Example","sid","stopped")


@pytest.mark.parametrize("success",[False,True])
def test_stopped_transaction(stopped,monkeypatch,success):
    runtime,record,kind,state=stopped
    path=runtime/"child-agents"/(NAME+".json")
    state["standalone"]=True
    if kind=="codex":
        state["codex_standalone"]=True
    else:
        child_resume._atomic_json(record,dict(json.loads(record.read_text()),standalone=True))
    child_resume._atomic_json(path,state)
    previous=record.read_bytes()
    monkeypatch.setattr(server,"tmux_state",lambda:{})
    monkeypatch.setattr(server,"_resume_registration",lambda *args:dict(agent_id=7,model="first"))
    monkeypatch.setattr(server,"_launch_model_choice",lambda *args:dict(model="next",effort="high"))
    monkeypatch.setattr(server,"_mcp_tool_parameters",lambda *_:{"existing_agent_id"})
    monkeypatch.setattr(server,"_codex_resume_child_home",lambda *a,**kw:None)
    monkeypatch.setattr(server,"HOOKS_DIR",str(server.Path(__file__).resolve().parents[1]/"hooks"))
    monkeypatch.setattr(server,"ABS_CLAUDE",server.sys.executable)
    monkeypatch.setattr(server,"_claude_resume_proxy_runner",lambda:server.sys.executable)
    monkeypatch.setattr(server.shutil,"which",lambda *_:"/bin/true")
    opts=dict(value="normal",can_change=True,options=["normal","full"])
    row=dict(name=NAME,model="first",history_session_id=SID,
             reconfigure_v1=dict(enabled=True,controls=dict(access=opts)))
    monkeypatch.setattr(server,"build_agents",lambda *a,**kw:[row])
    calls=[]
    def start(name,**kwargs):
        calls.append(kwargs)
        child_resume.begin_resume(runtime,name,agent_id=7,project_key=state["project_key"],program=kind,
                                  mcp_profile=state.get("codex_mcp_profile","inherit"))
        assert child_resume.full_access_bound(runtime,json.loads(path.read_text()),SID)
        if not success:
            child_resume.cancel_resume(runtime,name,agent_id=7,project_key=state["project_key"])
        return {"ok":success,"action":"resumed" if success else "failed"}
    monkeypatch.setattr(server,"do_resume",start)
    body=dict(request(),session=NAME,expected_start="stopped")
    p=body["permission"]
    p.update(history_session_id=SID,reconfigure=dict(access="full",model="next",effort="high"))
    plan=server._reconfigure("/api/jump",body,"actor")
    assert plan["ok"] and plan["expands"]==["access"]
    assert not calls and record.read_bytes()==previous
    p["review"]=plan["review"]
    body["check_only"]=False
    result=server._reconfigure("/api/jump",body,"actor")
    assert result["ok"]==success
    assert len(calls)==1 and calls[0]["launch_model"][1]=="next"
    assert child_resume.full_access_bound(runtime,json.loads(path.read_text()),SID)==success
    if not success:
        assert record.read_bytes()==previous


@pytest.mark.parametrize("phone",[{"session":True,"block_quota":True}],indirect=True)
def test_stopped_picker_preserves_hidden_choice(phone):
    from test_mobile_model_switch import MobileSpawn, _multi_provider_catalog
    _,js,wait,state=phone
    state["spawn_catalog"]=MobileSpawn(_multi_provider_catalog,None,None).catalog("fixture",configurable=True)
    wait("!!window.OrreryMobileModelPicker")
    js("""window.plans=[];
        OrreryMobileModelPicker.open({family:'claude',model:'claude-opus-5-5',effort:'high',harness:'claude',
          stopped:true,permissions:async()=>({enabled:true,controls:{
            access:{value:'normal',options:['normal','full'],can_change:true}},
            run:async v=>{plans.push(v);throw Error('preview only')}})})""")
    wait("!!document.querySelector('.restart-options>button') && !!document.querySelector('.spawn-model-overflow')")
    js("""window.useButton=document.querySelector('#spawn-switch-use');
        window.olderList=document.querySelector('.spawn-model-overflow');useButton.click()""")
    assert js("useButton.disabled && plans.length===0")
    js("olderList.open=true;olderList.querySelector('input').click()")
    js("""const level=document.querySelector('#spawn-effort');level.value='low';level.dispatchEvent(new Event('change'));
        document.querySelector('.spawn-model-overflow').open=false""")
    wait("useButton.disabled")
    js("""document.querySelector('.restart-options>button').click();
        const row=document.querySelector('.restart-options>div>button');
        row.click();row.nextSibling.lastChild.click();useButton.click()""")
    assert js("useButton.disabled && plans.length===0 && document.body.innerText.includes('Open More models')")
    js("document.querySelector('.spawn-model-overflow').open=true")
    wait("!useButton.disabled")
    js("useButton.click()")
    wait("plans.length===1")
    assert js("plans[0].reconfigure")==dict(model="claude-opus-4-6",effort="low",access="full")


@pytest.mark.parametrize("phone",[{"session":True,"block_quota":True}],indirect=True)
@pytest.mark.parametrize("pending",[False,True])
def test_mobile_review_does_not_send(phone,pending):
    from test_mobile_model_switch import MobileSpawn, HOOK, _multi_provider_catalog
    _,js,wait,state=phone
    state["spawn_catalog"]=MobileSpawn(_multi_provider_catalog,None,None).catalog("fixture",configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(v=>{window.contract=v.contract})")
    js(HOOK)
    js("""{const orig=window.fetch;window.calls=[];
      window.fetch=(url,options)=>{
        if(String(url)!=='/view/terminal/session')return orig(url,options);
        const body=JSON.parse(options.body);calls.push(body.action);
        const controls=Object.fromEntries(Object.entries({access:['normal','full'],
          browser_mode:['off','temporary'],computer_use:['off','view']})
          .map(([k,options])=>[k,{options,value:options[0],can_change:true}]));
        const result=body.action==='view'?{ticket:'a'.repeat(32),reconfigure_v1:{enabled:true,controls}}:
          {action:'restart',before:{access:'normal'},after:{access:'full'},expands:['access'],review:'b'.repeat(32)};
        const outcome=body.value?.check_only===false ? {ok:false,error:'Unknown',resume_confirmation_pending:true} : result;
        return Promise.resolve(new Response(JSON.stringify({ok:true,epoch:body.epoch,contract,...outcome})));
      }};0""")
    js("type('Unsent');document.querySelector('.reader-summary').click();document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.restart-options>button')&&!!document.querySelector('.spawn-provider-tab')")
    js("""document.querySelector('.restart-options>button').click();
        const row=document.querySelector('.restart-options>div>button');
        row.click();row.nextSibling.lastChild.click();document.querySelector('#spawn-switch-use').click()""")
    wait("!!document.querySelector('.restart-review[open]')")
    assert js("document.activeElement.textContent")=="Cancel"
    js("document.querySelector('.restart-review button:last-child').click()" if pending else "document.activeElement.click()")
    wait("!document.querySelector('.restart-review')")
    if pending:
        wait("document.body.innerText.includes('Restart not confirmed')")
    assert js("calls")==["view","reconfigure"] + (["reconfigure"] if pending else [])
    assert js("field().value")=="Unsent" and js("S.length")==0


@pytest.mark.parametrize("program",["antigravity","dsh","hermes"])
@pytest.mark.parametrize("commit",[True,False])
def test_launch_journal(tmp_path,program,commit):
    from test_native_child_resume import child
    name="FirstAgent"
    runtime,state,document,_=child(tmp_path,name,"hermes" if program=="hermes" else "dsh")
    path=runtime/"child-agents"/(name+".json")
    state["standalone"]=True
    state["program"]=state["provider"]=program
    source=server.Path(state["harness_state_dir"])/"input.json"
    if program=="antigravity":
        state["gemini_launch"]=dict(model="first",standalone=True)
    else:
        state["harness"]=document["program"]=program
        child_resume._atomic_json(source,document)
    child_resume._atomic_json(path,state)
    record=child_resume.tools_record_path(runtime,name)
    generation=child_resume.begin_tools_change(runtime,name,state,record,{"version":1},None,
        restart=dict(sid="session-one",access="full",choice=dict(model="second",effort="high")))
    with child_resume.owned_tools_change(generation):
        child_resume.begin_resume(runtime,name,agent_id=state["agent_id"],project_key=state["project_key"],program=program)
        active=json.loads(path.read_text())
        native=None if program=="antigravity" else child_resume.native_resume_input(runtime,active)
        assert child_resume.full_access_bound(runtime,active,"session-one",native=native)
        if not commit:
            child_resume.cancel_resume(runtime,name,agent_id=state["agent_id"],project_key=state["project_key"])
            with pytest.raises(child_resume.ResumeStateError):
                child_resume.begin_resume(runtime,name,agent_id=state["agent_id"],project_key=state["project_key"],program=program)
    child_resume.finish_tools_change(runtime,name,generation,commit=commit)
    final=json.loads(path.read_text())
    assert ("restart_access" in final)==commit
    if program=="antigravity":
        assert final["gemini_launch"]["model"]==("second" if commit else "first")
    elif commit:
        assert json.loads(source.read_text())["model"]=="second"
    else:
        assert json.loads(source.read_text())==document


def test_legacy_and_peer_are_disabled():
    for row in (dict(peer=True),dict(parent_state="child"),dict(permission_managed_launch=True),{}):
        assert not reconfigure.controls(row,{},True)["enabled"]
    dsh_child = dict(harness_kind="dsh", approval_mode="workspace-write", parent_state="child",
                     history_binding="bound", history_session_id="sid", running=False, permission_resume_supported=True)
    result = reconfigure.controls(dsh_child, {"browser_use": {"value": None, "mode": None, "can_change": False}}, True)
    assert result["reason"] == "Requires a managed standalone conversation"
    assert all(ctrl["change_reason"] == result["reason"] for ctrl in result["controls"].values())
    dsh_stopped = dict(dsh_child, parent_state="top")
    stopped_res = reconfigure.controls(dsh_stopped, {"browser_use": {"value": None, "mode": None, "can_change": True}}, True)
    assert stopped_res["enabled"] is True
    assert stopped_res["controls"]["access"]["change_reason"] == "Change access while running"
    assert stopped_res["controls"]["browser_mode"]["change_reason"] == "Current setting unavailable"


@pytest.mark.parametrize("stopped", [False, True])
@pytest.mark.parametrize("phone", [{"session": True, "block_quota": True}], indirect=True)
def test_mobile_disabled_reconfigure_reason_is_scoped(phone, stopped):
    from test_mobile_model_switch import MobileSpawn, _multi_provider_catalog
    _, js, wait, state = phone
    state["spawn_catalog"] = MobileSpawn(_multi_provider_catalog, None, None).catalog("fixture", configurable=True)
    wait("!!window.OrreryMobileModelPicker")
    js(f"""window.chosen=[];
        OrreryMobileModelPicker.open({{family:'claude',model:'claude-opus-5-5',effort:'high',harness:'claude',
          stopped:{'true' if stopped else 'false'},
          permissions:async()=>({{enabled:false,reason:'Requires a managed standalone conversation'}}),
          choose:v=>chosen.push(v)}})""")
    wait("!!document.querySelector('.restart-options') && !!document.querySelector('#spawn-model-list input:checked')")
    expected = ("Resume with new settings: " if stopped else "Permissions here: ") + "Requires a managed standalone conversation"
    assert js("document.querySelector('.restart-options').textContent") == expected
    if stopped:
        assert js("document.querySelector('#spawn-switch-use').disabled") is True
    else:
        assert js("document.querySelector('#spawn-switch-use').disabled") is False
        js("document.querySelector('#spawn-switch-use').click()")
        assert js("chosen.length") == 1


def test_mobile_relay_contract():
    from dashboard import mobile_input
    body=dict(epoch="a"*32,ticket="b"*32,action="reconfigure",
              value=dict(check_only=True,reconfigure={"access":"normal"}))
    assert mobile_input.request_fields("session",body)
    assert not mobile_input.request_fields("session",dict(body,confirmed=True))
    reply=dict(contract=mobile_input.CONTRACT,epoch=body["epoch"],ok=True,action="resumed")
    assert mobile_input._session_response(reply,"reconfigure")==reply
    failure=dict(contract=mobile_input.CONTRACT,epoch=body["epoch"],ok=False,error="Unknown",
                 stopped=True,resume_confirmation_pending=True)
    assert mobile_input._session_response(failure,"reconfigure")==failure
    for action, flag in [("switch",True),("reconfigure",1),("reconfigure",False)]:
        with pytest.raises(mobile_input.InputUnavailable):
            mobile_input._session_response(dict(failure,resume_confirmation_pending=flag),action)
    with pytest.raises(mobile_input.InputUnavailable):
        mobile_input._session_response(dict(reply,extra="no"),"reconfigure")
