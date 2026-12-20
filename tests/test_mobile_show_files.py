"""表示済みファイルの変換、縮小と既存の受け付けを隔離HTTPで確認する。"""
import base64
import builtins
import io
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from dashboard import mobile_history as history
from test_mobile_history import OWNER, Cockpit, cockpit, event, get, reader, serving
from test_mobile_preview import COCKPIT_REF, image, png


@pytest.mark.parametrize('tool',['mcp__orrery_mail__show_files','mcp__orrery-mail__show_files'])
def test_show_files_keeps_issued_image_reference_and_marks_the_display(tool):
    raw=event(1,kind='tool',role='assistant',text=tool,references=[
        dict(id=COCKPIT_REF,label='chart.png',kind='image',path='/private/example/chart.png')])
    issued=[]
    result=history.project_event(raw,issue=lambda ref: issued.append(ref) or 'b'*32)
    assert result['shown'] is True
    assert result['files']==[dict(label='chart.png',kind='image',ref='b'*32)]
    assert issued==[COCKPIT_REF]
    assert '/private/example' not in json.dumps(result)


@pytest.mark.parametrize('tool',['Read','functions.exec','tools.mcp__orrery_mail__show_files',
                               'mcp__other__show_files','show_files','mcp__orrery_mail__show_files extra'])
def test_other_tools_or_wrapper_text_do_not_gain_a_shown_marker(tool):
    result=history.project_event(event(1,kind='tool',text=tool,shown=True,
        references=[dict(label='chart.png',kind='image')]))
    assert 'shown' not in result
    assert result['files']==[dict(label='chart.png',kind='image')]


@pytest.mark.parametrize('kind,role',[('text','assistant'),('system','system')])
def test_tool_name_in_text_or_notification_is_not_an_explicit_display(kind,role):
    result=history.project_event(event(1,kind=kind,role=role,text='mcp__orrery_mail__show_files',
        references=[dict(label='chart.png',kind='image')]))
    assert 'shown' not in result


def test_thumbnail_is_small_plain_png_and_full_preview_stays_full_size():
    from PIL import Image
    original=image(png(640,320),width=640,height=320)
    def reply(query):
        if 'ref' in query:
            if query.get('thumbnail')==['1']:
                return 200,image(png(320,160),width=320,height=160)
            return 200,original
        return 200,dict(ok=True,provider='codex',events=[event(1,kind='tool',text='mcp__orrery_mail__show_files',
            references=[dict(id=COCKPIT_REF,label='chart.png',kind='image')])])
    with cockpit(reply) as upstream:
        client=history.HistoryClient(upstream)
        with serving(reader(client=client)) as port:
            page=json.loads(get(port,'/view/conversation?name=Vega')[1])
            assert page['events'][0]['shown'] is True
            ref=page['events'][0]['files'][0]['ref']
            status,body=get(port,'/view/conversation/preview?name=Vega&ref='+ref+'&thumbnail=1')
            assert status==200
            small=json.loads(body)
            assert (small['width'],small['height'])==(320,160)
            data=base64.b64decode(small['data'])
            assert history.png_size(data)==(320,160)
            with Image.open(io.BytesIO(data)) as decoded:
                assert decoded.info=={}
                assert decoded.getpixel((0,0))==(16,32,48,255)
            full=json.loads(get(port,'/view/conversation/preview?name=Vega&ref='+ref)[1])
            assert full['data']==original['data']
            assert (full['width'],full['height'])==(640,320)
        requests=[parse_qs(urlsplit(path).query) for path,_ in Cockpit.requests
                  if urlsplit(path).path.endswith('/preview')]
        mobile={'ref':[COCKPIT_REF],'mobile':['1']}
        assert requests==[dict(mobile,thumbnail=['1']),mobile]


@pytest.mark.parametrize('query',[
    'name=Vega&path=/private/example/chart.png&thumbnail=1',
    'name=Vega&ref='+'b'*32+'&path=/private/example/chart.png&thumbnail=1',
    'name=Vega&ref='+'b'*32+'&thumbnail=1',
    'name=Vega&ref='+'b'*32+'&thumbnail=2',
    'name=Vega&ref='+'b'*32+'&thumbnail=1&thumbnail=1',
])
def test_thumbnail_never_accepts_an_arbitrary_path_or_unissued_reference(query):
    # 未発行refは、実HistoryClientの発行表で拒否する。
    with cockpit(lambda _:pytest.fail('上流へ到達した')) as upstream:
        with serving(reader(client=history.HistoryClient(upstream))) as port:
            status,body=get(port,'/view/conversation/preview?'+query)
            assert status in {400,410}
            assert b'iVBOR' not in body and b'/private/example' not in body
        assert Cockpit.requests==[]


@pytest.mark.parametrize('case',['host','origin','login_missing','login_other','cross_site','disabled'])
def test_thumbnail_refusals_do_not_read_or_return_image_bytes(case):
    class Never:
        def preview(self,*args,**kwargs):pytest.fail('拒否された要求がpreviewへ到達した')
    headers=dict(OWNER)
    if case=='host':headers['Host']='outsider.example.test'
    if case=='origin':headers['Origin']='https://outsider.example.test'
    if case=='login_missing':headers.pop('Tailscale-User-Login')
    if case=='login_other':headers['Tailscale-User-Login']='other@example.test'
    if case=='cross_site':headers['Sec-Fetch-Site']='cross-site'
    with serving(reader(enabled=case!='disabled',client=Never())) as port:
        status,body=get(port,'/view/conversation/preview?name=Vega&ref='+'b'*32+'&thumbnail=1',headers)
        assert status==(404 if case=='disabled' else 403)
        assert b'iVBOR' not in body


def test_thumbnail_does_not_turn_text_or_bad_png_into_an_image():
    with pytest.raises(history.HistoryUnavailable):
        history.thumbnail_preview(dict(kind='text',text='not image'))
    with pytest.raises(history.HistoryUnavailable):
        history.project_preview(image(b'not a png'))


def test_thumbnail_without_pillow_uses_only_the_existing_checked_preview(monkeypatch):
    original=history.project_preview(image())
    native_import=builtins.__import__
    def without_pillow(name,*args,**kwargs):
        if name=='PIL':raise ImportError('試験用の未導入環境')
        return native_import(name,*args,**kwargs)
    monkeypatch.setattr(builtins,'__import__',without_pillow)
    assert history.thumbnail_preview(original) is original

SHOW_FILES_TOOL = {
    'claude': 'mcp__orrery-mail__show_files',
    'codex': 'mcp__orrery_mail__show_files',
    'dsh': 'mcp__orrery-mail__show_files',
    'hermes': 'mcp__orrery_mail__show_files',
    'antigravity': 'mcp__orrery_mail__show_files',
}
STAMP = '2026-12-20T04:16:00Z'


def show_files_history(provider, count=1, *, results=None):
    """One harness's recorded history with one show_files call per outcome.

    ``results`` maps each call to True (failed) or False (successful); without
    it, ``count`` successful calls are returned. Failed calls still carry the
    references an older cockpit attached, so the Reader's own gate is tested.
    """
    outcomes = [False] * count if results is None else list(results)
    tool = SHOW_FILES_TOOL[provider]
    events = [dict(id='prompt', kind='text', role='user', text='Show the report.', ts=STAMP)]
    if provider == 'codex':
        events.append(dict(id='start', kind='system', role='system', text='Turn started', ts=STAMP,
                           step_turn=dict(id='c'*32, phase='start', started=STAMP)))
    for index, failed in enumerate(outcomes):
        call_id = 'call%d' % index
        step_id = ('%d' % (index + 1)) * 32
        label = 'report%d.md' % (index + 1)
        references = [dict(id=('r' if index == 0 else 's')*32, label=label, kind='file')]
        if provider in ('claude', 'dsh', 'hermes'):
            step = dict(id=step_id, phase='call', tool=tool, detail=label, started=STAMP)
            events.append(dict(id=call_id, kind='tool', role='assistant', text=tool, ts=STAMP,
                               references=references, step=step))
            events.append(dict(id=call_id + '-result', kind='tool_result', role='assistant', text='', ts=STAMP,
                               step=dict(id=step_id, phase='result',
                                         status='failed' if failed else 'done', ended=STAMP)))
        else:
            if provider == 'codex':
                step = dict(id=step_id, phase='complete', tool=tool, detail=label,
                            status='failed' if failed else 'done',
                            turn='c'*32, started=STAMP, ended=STAMP)
            else:
                step = dict(id=step_id, phase='complete', tool=tool, detail=label,
                            status='failed' if failed else 'observed', started=STAMP)
            events.append(dict(id=call_id, kind='tool', role='assistant', text=tool, ts=STAMP,
                               references=references, step=step))
    if provider == 'codex':
        events.append(dict(id='end', kind='system', role='system', text='Turn ended', ts=STAMP,
                           step_turn=dict(id='c'*32, phase='end', duration=0)))
    events.append(dict(id='reply', kind='text', role='assistant', text='Done.', ts=STAMP))
    return events


def projected_show_files_history(provider, count=1, *, results=None):
    issued = {}
    def issue(ref):
        return issued.setdefault(ref, ('%x' % (len(issued) + 1)) * 32)
    events, _, _, _ = history.project_page(
        dict(ok=True, provider=provider, events=show_files_history(provider, count, results=results)), issue=issue)
    return events


@pytest.mark.parametrize('provider', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
def test_one_show_files_call_renders_one_file_chip(provider):
    events = projected_show_files_history(provider)
    assert [event.get('shown') for event in events if event.get('files')] == [True]
    assert [len(event['files']) for event in events if event.get('files')] == [1]


@pytest.mark.parametrize('provider', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
def test_phone_renders_one_chip_per_recorded_show_files_call(provider):
    from test_mobile_history import run
    events = projected_show_files_history(provider)
    run("""
      reply=async()=>({body:{ok:true,agent:'Vega',provider:PROVIDER,events:EVENTS,older:null,limited:false}});
      const root=C.mount('Vega');body.append(root);await settle();
      const hiddenAncestor=node=>{for(let p=node;p;p=p.parent)if(p.hidden)return true;return false;};
      const visibleChips=()=>root.all().filter(n=>n.className.split(' ').includes('conversation-chip')&&!hiddenAncestor(n));
      assert.deepEqual(visibleChips().map(c=>[c.textContent,c.tagName,c.className.split(' ').includes('previewable')]),
                       [['File · report1.md','BUTTON',true]]);
      assert.equal(root.all().filter(n=>n.className.split(' ').includes('conversation-shown-files')).length,1);
      C.unmount();
    """.replace('PROVIDER', json.dumps(provider)).replace('EVENTS', json.dumps(events)))


def test_two_show_files_calls_render_two_chips():
    from test_mobile_history import run
    events = projected_show_files_history('dsh', 2)
    run("""
      reply=async()=>({body:{ok:true,agent:'Vega',provider:'dsh',events:EVENTS,older:null,limited:false}});
      const root=C.mount('Vega');body.append(root);await settle();
      const hiddenAncestor=node=>{for(let p=node;p;p=p.parent)if(p.hidden)return true;return false;};
      const visibleChips=root.all().filter(n=>n.className.split(' ').includes('conversation-chip')&&!hiddenAncestor(n));
      assert.deepEqual(visibleChips.map(c=>c.textContent),['File · report1.md','File · report2.md']);
      assert.equal(root.all().filter(n=>n.className.split(' ').includes('conversation-shown-files')).length,2);
      C.unmount();
    """.replace('EVENTS', json.dumps(events)))


@pytest.mark.parametrize('provider', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
def test_failed_show_files_projects_no_reference(provider):
    events = projected_show_files_history(provider, results=[True, False])
    shown = [event for event in events if event.get('shown')]
    assert [event['id'] for event in shown] == ['call1']
    assert [ref['label'] for ref in shown[0]['files']] == ['report2.md']
    failed = next(event for event in events if event['id'] == 'call0')
    assert 'files' not in failed and 'shown' not in failed
    only_failed = projected_show_files_history(provider, results=[True])
    assert not [event for event in only_failed if event.get('files') or event.get('shown')]


@pytest.mark.parametrize('provider', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
@pytest.mark.parametrize(('results', 'expected'), [
    ([True, False], [['File · report2.md', 'BUTTON', True]]),
    ([True], []),
], ids=['failed-then-success', 'failed-only'])
def test_phone_hides_failed_show_files_chips(provider, results, expected):
    from test_mobile_history import run
    events = projected_show_files_history(provider, results=results)
    run("""
      reply=async()=>({body:{ok:true,agent:'Vega',provider:PROVIDER,events:EVENTS,older:null,limited:false}});
      const root=C.mount('Vega');body.append(root);await settle();
      const hiddenAncestor=node=>{for(let p=node;p;p=p.parent)if(p.hidden)return true;return false;};
      const visibleChips=()=>root.all().filter(n=>n.className.split(' ').includes('conversation-chip')&&!hiddenAncestor(n));
      assert.deepEqual(visibleChips().map(c=>[c.textContent,c.tagName,c.className.split(' ').includes('previewable')]), EXPECTED);
      assert.equal(root.all().filter(n=>n.className.split(' ').includes('conversation-shown-files')).length,COUNT);
      C.unmount();
    """.replace('PROVIDER', json.dumps(provider)).replace('EVENTS', json.dumps(events))
       .replace('EXPECTED', json.dumps(expected)).replace('COUNT', str(len(expected))))
