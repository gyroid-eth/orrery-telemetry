"""Real phone page: viewport-sized terminal tails and snapshot history."""
from mobile_reader_browser import phone  # noqa: F401


def _reopen_with_history(js, state, *, total=300, history=True):
    state['preview_history'] = [f'row {index}' for index in range(total)]
    state['preview_lines'] = 200
    state['preview_bytes'] = 16384
    state['preview_tail_history'] = history
    js("OrreryMobileTerminal.close()")
    js("OrreryMobileTerminal.open('SampleAgent')")
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")


def test_terminal_preview_fills_the_sheet_and_pages_without_moving(phone):
    _, js, wait, state = phone
    _reopen_with_history(js, state)
    wait("document.querySelector('.terminal-older:not([hidden])')!==null", 10)
    geometry = js("""(()=>{const p=document.querySelector('#terminal-output'),
      box=document.querySelector('.terminal-preview'),older=document.querySelector('.terminal-older');
      return {preview:box.getBoundingClientRect().height,output:p.clientHeight,
              older:older.getBoundingClientRect().height,hidden:older.hidden,
              lines:p.textContent.split(String.fromCharCode(10)).length,
              take:p._preview.max_lines,history:p._preview.history};})()""")
    assert geometry['preview'] >= 300
    assert geometry['output'] >= 250
    assert geometry['older'] >= 32 and geometry['hidden'] is False
    assert geometry['lines'] == geometry['take']
    assert geometry['history'] is True

    js("document.querySelector('.terminal-older').click()")
    wait("document.querySelector('.terminal-latest:not([hidden])')!==null", 10)
    take = js("document.querySelector('#terminal-output')._preview.max_lines")
    js("""(()=>{const p=document.querySelector('#terminal-output');p.scrollTop=200;
      const line=parseFloat(getComputedStyle(p).lineHeight),height=p.scrollHeight,rows=p.textContent.split(String.fromCharCode(10)).length;
      p.__before={top:p.scrollTop,height,rows,line};return true;})()""")
    js("document.querySelector('.terminal-older').click()")
    wait("document.querySelector('#terminal-output').textContent.split(String.fromCharCode(10)).length>document.querySelector('#terminal-output').__before.rows", 10)
    pages = [payload for operation, payload in state['calls']
             if operation == 'preview' and 'offset' in payload]
    result = js("""(()=>{const p=document.querySelector('#terminal-output'),before=p.__before,
      added=p.textContent.split(String.fromCharCode(10)).length-before.rows;
      return {top:p.scrollTop,expected:before.top+(p.scrollHeight-before.height),added,
              starts:p.textContent.startsWith('row '),stillEnds:p.textContent.endsWith('row 299')};})()""")
    assert result['added'] == pages[-1]['lines']
    assert abs(result['top'] - result['expected']) <= 2
    assert result['starts'] is True and result['stillEnds'] is True
    assert pages[0]['offset'] == 0
    assert pages[-1]['offset'] == take and isinstance(pages[-1].get('snapshot'), str)

    js("document.querySelector('.terminal-latest').click()")
    wait("document.querySelector('.terminal-latest').hidden===true")
    tail = js("document.querySelector('#terminal-output').textContent")
    assert tail.endswith('row 299')


def test_clipped_history_shows_the_older_output_notice(phone):
    _, js, wait, state = phone
    state['preview_clipped'] = True
    _reopen_with_history(js, state)
    wait("document.querySelector('.terminal-older:not([hidden])')!==null", 10)
    js("document.querySelector('.terminal-older').click()")
    wait("document.querySelector('.terminal-clipped:not([hidden])')!==null", 10)
    assert js("document.querySelector('.terminal-clipped').textContent") == 'Older output omitted'


def test_terminal_paging_tests_are_not_shown_for_a_pane_without_history(phone):
    _, js, wait, state = phone
    _reopen_with_history(js, state, total=24, history=False)
    wait("document.querySelector('#terminal-output')?.textContent.includes('row 23')", 10)
    assert js("document.querySelector('.terminal-older').hidden") is True


def test_history_body_survives_the_conversation_tab_round_trip(phone):
    _, js, wait, state = phone
    _reopen_with_history(js, state)
    wait("document.querySelector('.terminal-older:not([hidden])')!==null", 10)
    js("document.querySelector('.terminal-older').click()")
    wait("document.querySelector('.terminal-latest:not([hidden])')!==null", 10)
    shown = js("document.querySelector('#terminal-output').textContent")
    rows = js("document.querySelector('#terminal-output').textContent.split(String.fromCharCode(10)).length")

    js("document.querySelector('.reader-bar [aria-label=Conversation]').click()")
    wait("document.querySelector('.conversation-list')!==null", 10)
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent.length>0", 10)
    assert js("document.querySelector('#terminal-output').textContent") == shown

    js("document.querySelector('.terminal-older').click()")
    wait(f"document.querySelector('#terminal-output').textContent.split(String.fromCharCode(10)).length>{rows}", 10)
    tail = js("document.querySelector('#terminal-output').textContent")
    assert tail.endswith('row 299')
