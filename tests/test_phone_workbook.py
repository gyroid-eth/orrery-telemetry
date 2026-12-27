"""The same worksheet on a phone after an agent saves a file."""
import base64
import json
import os
from pathlib import Path
import pytest
from mobile_reader_browser import phone
from test_phone_read_aloud import tap


def test_phone_keeps_workbook_cells_and_original_path():
    from dashboard.mobile_history import HistoryClient
    client = HistoryClient(1234)
    book = dict(ok=True, kind='workbook', sheets=[dict(name='Order',rows=[[['Tea','','']]])],
                label='table.xlsx', document_path='/fiction/table.xlsx', version='v', pending=False)
    assert client._project_file('SampleAgent', dict(book, private=True)) == book


@pytest.mark.skipif(not os.getenv('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'), reason='paired cockpit required')
def test_workbook(phone):
    client, js, wait, state = phone
    def show(n, pending=False):
        state['file_preview'] = dict(ok=True,kind='workbook',label='sales.xlsx',document_path='/fiction/sales.xlsx',
            version=str(n),pending=pending,sheets=[dict(name='Sales',rows=[
                [['Qty','','113355'],['Cost','','113355']],
                [[str(n),'',''],['' if pending else str(n*2),'A2*2','']]]),dict(name='Duty',rows=[[['A','','']]])])
        state['events'].append(dict(id='file'+str(len(state['events'])), kind='tool', role='assistant',
            text='show_files', shown=True, ts='', files=[dict(ref='a'*32, kind='file', label='sales.xlsx')]))
        js('OrreryMobileConversation.refresh()')
    show(36)
    wait("!!document.querySelector('.conversation-chip')",9)
    tap(client,js,'.conversation-chip')
    wait("!!document.querySelector('.workbook td')")
    assert js("getComputedStyle(document.querySelector('.workbook td')).backgroundColor") == 'rgb(17, 51, 85)'
    tap(client,js,'.workbook nav button:last-child')
    wait("document.querySelector('.workbook td').textContent==='A'")
    tap(client,js,'.workbook nav button')
    show(48,True)
    wait("document.querySelector('.workbook').textContent.includes('Calculating')",9)
    state['file_preview']['sheets'][0]['rows'][1][1][0]='96'
    state['file_preview']['pending']=False
    wait("document.querySelectorAll('.workbook [data-changed]').length===2&&document.querySelector('.workbook').textContent.includes('96')",6)
    state['file_preview']['sheets'][0]['rows'].insert(1,[['New','',''],['10','','']])
    state['file_preview']['version']='insert'
    state['events'].append(dict(state['events'][-1],id='insert'))
    js('OrreryMobileConversation.refresh()')
    wait("document.querySelectorAll('.workbook [data-changed]').length===2&&document.querySelector('.workbook [data-changed]').textContent==='New'",9)
    tap(client,js,'.workbook tbody tr:last-child td:last-child')
    wait("document.querySelector('.workbook aside').textContent.includes('=A2*2')")
    tap(client,js,'.workbook aside button')
    tap(client,js,'.workbook tbody tr:first-child td')
    wait("document.querySelector('.workbook aside').textContent.includes('A1:B3')")
    tap(client,js,'.conversation-preview-frame')
    wait("!!document.querySelector('.doc-comment-popover:not([hidden])')")
    tap(client,js,'.doc-comment-popover [aria-label="Reply with quote"]')
    wait("document.querySelector('.reader-reference-card')?.textContent.includes('Sales!A1:B3')")


@pytest.mark.skipif(not os.getenv('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'), reason='paired cockpit required')
@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
def test_sheet_comments(phone):
    client, js, wait, state = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    def touch(selector):
        query = 'document.querySelector('+json.dumps(selector)+')'
        wait('!!'+query+'?.offsetWidth')
        point = js("""(async()=>{const el="""+query+""";el.scrollIntoView({block:'nearest'});
          await new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(()=>ok(true))));
          const r=el.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()""")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

    def comment(text):
        touch('.conversation-preview-frame')
        wait("document.activeElement?.classList.contains('doc-comment-input')")
        client.call('Input.insertText', text=text)
        touch('.doc-comment-popover .is-primary')
        wait("!!document.querySelector('.workbook td[data-pin]')")

    identity = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    state.update(live_identity=identity, files=True, images=True)
    state['file_preview'] = dict(ok=True, kind='workbook', version='v1', pending=False,
        label='Orders.xlsx', document_path='/fiction/Orders.xlsx', sheets=[
            dict(name='Orders', rows=[[['Item'],['Qty']],[['Tea'],['36']]]),
            dict(name='Sales!Final', rows=[[['Item'],['Qty'],['Total']],[['Tea'],['36'],['72','B2*2']]])])
    state['events'].append(dict(id='sheet', kind='tool', role='assistant', text='show_files', shown=True,
        ts='', files=[dict(ref='a'*32, kind='file', label='Orders.xlsx')]))
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
    wait("!!OrreryMobileTerminal.pinKey()")
    touch('.conversation-chip')
    touch('.workbook tbody tr:last-child td:last-child')
    comment('Increase quantity')
    touch('.conversation-preview-close')
    touch('.conversation-chip')
    wait("document.querySelector('.workbook td[data-pin]')?.textContent==='36'")
    touch('.workbook nav button:last-child')
    wait("!document.querySelector('.workbook td[data-pin]')")
    touch('.workbook tbody tr:last-child td:nth-child(3)')
    touch('.workbook aside button')
    touch('.workbook tbody tr:last-child td:last-child')
    wait("document.querySelector('.workbook aside').textContent.includes('B2:C2')")
    comment('Check the total')
    touch('.doc-comment-badge')
    wait("document.querySelectorAll('.doc-comment-card').length===2")
    assert js("[...document.querySelectorAll('.doc-comment-meta')].map(e=>e.textContent)") == ['Orders!B2','Sales!Final!B2:C2']
    assert 'Around:' not in js("OrreryDocumentQuote.formatPins(OrreryMobileDocComments.readDraft(OrreryMobileTerminal.pinKey())).body")
    touch('.doc-comment-sheet-head button')
    state['file_preview']['version']='v2'
    state['file_preview']['sheets'][1]['rows'].insert(1,[['Mint'],['9'],['18']])
    state['events'].append(dict(state['events'][-1], id='updated'))
    js('OrreryMobileConversation.refresh()')
    wait("!!document.querySelector('[data-id=updated]')")
    assert js("document.querySelector('.workbook td[data-pin]').textContent") == '36'
    touch('.doc-comment-badge')
    wait("document.querySelectorAll('.doc-comment-card').length===2")
    wait("[...document.querySelectorAll('.doc-comment-meta')].every(e=>e.textContent.includes('Previous version'))")
    if out := os.getenv('WORKBOOK_SCREENSHOT'):
        Path(out).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    touch('.doc-comment-card [aria-label="Jump to comment"]')
    wait("document.querySelector('.workbook nav button[aria-pressed=true]').textContent==='Orders'")
    assert js("document.querySelector('.workbook td[data-pin]').dataset.pin") == '1'
    touch('.conversation-preview-close')
    touch('.conversation-chip')
    wait("document.querySelector('.doc-comment-badge')?.textContent==='2'")
    touch('.workbook nav button:last-child')
    wait("document.querySelector('.workbook').textContent.includes('Mint')")
    assert not js("!!document.querySelector('.workbook td[data-pin]')")
    touch('.doc-comment-badge')
    wait("document.querySelectorAll('.doc-comment-card').length===2")
    assert js("[...document.querySelectorAll('.doc-comment-meta')].every(e=>e.textContent.includes('Previous version'))")
    touch('.doc-comment-sheet-actions .is-primary')
    touch('#terminal-review')
    wait("!!document.querySelector('.terminal-confirm')")
    wire = state['draft']
    assert wire.count('Around: "Address from a previous version. Locate the cells by the quoted contents."') == 2
    assert all(s in wire for s in ('/fiction/Orders.xlsx','Orders!B2','Increase quantity',
                                    'Sales!Final!B2:C2','36 · =B2*2 (72)','Check the total'))
    touch('.terminal-confirm')
    wait("!document.querySelector('.terminal-confirm')")
    assert sum(op=='commit' for op,_ in state['calls']) == 1
