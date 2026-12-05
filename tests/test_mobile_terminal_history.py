"""Real phone page: viewport-sized terminal tails and paged earlier rows."""
from mobile_reader_browser import phone  # noqa: F401


def _reopen_with_history(js, state, *, total=300):
    state['preview_history'] = [f'row {index}' for index in range(total)]
    state['preview_lines'] = 200
    state['preview_bytes'] = 16384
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
              lines:p.textContent.split('\\n').length,
              before:p._preview.before,atTop:p._preview.at_top};})()""")
    assert geometry['preview'] >= 300
    assert geometry['output'] >= 250
    assert geometry['older'] >= 32 and geometry['hidden'] is False
    assert geometry['lines'] == 200
    assert geometry['before'] == 200 and geometry['atTop'] is False

    assert js("""(()=>{const p=document.querySelector('#terminal-output');p.scrollTop=200;
      const line=parseFloat(getComputedStyle(p).lineHeight),height=p.scrollHeight,rows=p.textContent.split('\\n').length;
      p.__before={top:p.scrollTop,height,rows,line};return true;})()""")
    js("document.querySelector('.terminal-older').click()")
    wait("document.querySelector('#terminal-output').textContent.split('\\n').length>200", 10)
    result = js("""(()=>{const p=document.querySelector('#terminal-output'),before=p.__before,
      added=p.textContent.split('\\n').length-before.rows;
      return {top:p.scrollTop,expected:before.top+(p.scrollHeight-before.height),added,
              starts:p.textContent.startsWith('row '),stillEnds:p.textContent.endsWith('row 299')};})()""")
    assert result['added'] > 0
    assert abs(result['top'] - result['expected']) <= 2
    assert result['starts'] is True and result['stillEnds'] is True
    pages = [payload for operation, payload in state['calls']
             if operation == 'preview' and payload.get('before')]
    assert pages and pages[-1].get('history_size') == 300


def test_terminal_paging_tests_are_not_shown_for_a_pane_without_history(phone):
    _, js, wait, state = phone
    state['preview_history'] = [f'row {index}' for index in range(24)]
    js("OrreryMobileTerminal.close()")
    js("OrreryMobileTerminal.open('SampleAgent')")
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent.includes('row 23')", 10)
    assert js("document.querySelector('.terminal-older').hidden") is True
