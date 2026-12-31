"""Tablet home shares the phone actions without replacing Orbit."""
import pytest

from mobile_reader_browser import phone


@pytest.mark.parametrize("phone", [(1180, 820), (820, 1180)], indirect=True)
def test_tablet_panels(phone):
    _, js, wait, _ = phone
    js("""window.q=s=>document.querySelector(s);
        window.rect=s=>q(s).getBoundingClientRect();
        window.tap=s=>q(s).click();
        OrreryMobileTerminal.close();
        OrreryStickers.observe({revision:41,count:12,origin_instance:'f'.repeat(32)})""")
    wait("q('#tablet-tabs .auto-slot')?.offsetWidth===52")
    assert js("""!rect('#home-tabs').height && rect('#orbit-entry').bottom<=rect('#net').top &&
        rect('.mobile-brand').right<rect('#orbit-entry').left &&
        (innerWidth>innerHeight ? rect('.mobile-sidebar').width===354 :
        rect('#net').bottom<=rect('.mobile-sidebar').top)""")
    js("tap('#tablet-trees')")
    wait("rect('.mobile-sidebar .wt-view').height>0")
    assert js("getComputedStyle(q('#net')).visibility==='visible'&&!rect('#activity').height")
    js("tap('#tablet-fold')")
    assert js("""!rect('.wt-view').width && rect('#tablet-fold').width>=44 &&
        rect('#home-more').right<=rect('.auto-slot').left""")
    js("tap('#tablet-fold');tap('#entry-work')")
    wait("!!q('#orbit-detail .person-row')")
    js("tap('#orbit-detail .person-row')")
    wait("q('#terminal-sheet').open && rect('.reader-bar .auto-slot').width===52")
    assert js("""innerWidth>innerHeight ? rect('#net').right<=rect('#terminal-sheet').left &&
        Math.abs(rect('#terminal-sheet').width-614)<1 :
        rect('#net').bottom<=rect('#terminal-sheet').top""")
    js("tap('.reader-bar .terminal-close')")
    wait("rect('.wt-view').height>0 && !!q('#tablet-tabs .auto-slot')")
    js("tap('#tablet-activity');tap('#home-more');tap('[data-home=info]')")
    wait("q('#usage-sheet').open")
    js("history.back()")
    wait("!q('#usage-sheet').open && rect('#activity').height>0")


@pytest.mark.parametrize("phone", [{"agent_fields": {"act_state": "question"}}], indirect=True)
def test_attention_reveals_tablet_activity(phone):
    client, js, wait, state = phone
    js("""window.q=s=>document.querySelector(s);
        window.tap=s=>q(s).click();
        OrreryMobileTerminal.close()""")
    client.call("Emulation.setDeviceMetricsOverride", width=1180, height=820,
                deviceScaleFactor=2, mobile=True)
    wait("q('#tablet-tabs').offsetWidth>0 && !!q('.attention-row')")
    for opener, panel in (("#home-more", "#home-menu"), ("#entry-open", "#orbit-controls")):
        for folded in (False, True):
            js("tap('#tablet-trees')")
            if folded:
                js("tap('#tablet-fold')")
            assert js("!q('.wt-view').hidden && !q('.attention-row').offsetWidth")
            js(f"tap('{opener}')")
            wait(f"q('{panel} .home-needs')?.offsetWidth>0")
            js(f"tap('{panel} .home-needs')")
            assert js("""q('#tablet-fold').getAttribute('aria-expanded')==='true' &&
                q('#tablet-activity').getAttribute('aria-pressed')==='true' &&
                q('.wt-view').hidden && q('#activity').offsetHeight>0 &&
                q('.attention-row').offsetWidth>0 && q('.attention-row').offsetHeight>0""")
    assert not state.get('sent')
