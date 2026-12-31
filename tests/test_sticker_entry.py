"""Sticker entry positioning on the isolated mobile relay."""
import pytest

from mobile_reader_browser import phone
from test_mobile_home import start


@pytest.mark.parametrize('phone', [(360, 800), (390, 867), (834, 1112), (1112, 834)], indirect=True)
def test_sticker_entry(phone):
    client, js, wait, _ = phone
    if js("innerWidth<740"):
        start(js, wait)
    else:
        js("OrreryMobileTerminal.close()")
    js("""window.entry=document.querySelector('.sticker-pill');
        window.rect=()=>entry.getBoundingClientRect();
        window.count=n=>OrreryStickers.observe({revision:500,count:n,origin_instance:'f'.repeat(32)});
        if(innerWidth===360)document.documentElement.dataset.demo='on';
        count(0)""")
    assert js("entry.hidden && !entry.offsetWidth")
    for value in (1, 3, 100):
        js(f"count({value})")
        assert js("entry.querySelector('.sticker-count').textContent") == ('99+' if value > 99 else str(value))
        assert js("rect().width===52 && rect().height===44 && rect().right<=innerWidth-8")
    if js("innerWidth>=740"):
        assert js("!!entry.closest('.activity-head')")
        js("document.documentElement.classList.add('graph-fullscreen')")
        wait("entry.parentNode===document.body && rect().right===innerWidth-18")
        return
    assert js("rect().left>=document.querySelector('.mobile-brand').getBoundingClientRect().right+8")
    js("""window.key='orrery.mobile.sticker-spot';
        localStorage.setItem(key+'.preview','unchanged');count(3)""")
    x, y = js("[rect().left+22,rect().top+22]")

    def drag(a, b, end_x, end_y):
        for kind, left, top in [('mousePressed', a, b), ('mouseMoved', end_x, end_y),
                                ('mouseReleased', end_x, end_y)]:
            client.call('Input.dispatchMouseEvent', type=kind, x=left, y=top,
                        button='left', buttons=int(kind!='mouseReleased'), clickCount=1)

    drag(x, y, 120, 300)
    assert js("rect().width===44 && !!localStorage.getItem(key) && !document.querySelector('.sticker-deck').open")
    js("window.layer=document.createElement('div'); layer.className='conversation-ink-layer drawing';document.body.append(layer)")
    assert js("getComputedStyle(entry).visibility==='hidden'")
    js("layer.remove()")
    drag(120, 300, x, y)
    assert js("rect().width===52 && !localStorage.getItem(key) && localStorage.getItem(key+'.preview')==='unchanged'")
