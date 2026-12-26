"""The same worksheet on a phone after an agent saves a file."""
import os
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
    wait("document.querySelector('.reader-reference-card')?.textContent.includes('Sales!A1:B3')")
