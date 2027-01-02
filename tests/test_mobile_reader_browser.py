"""Selected full-screen mobile Conversation, using synthetic local APIs."""
import time
import json
import threading

import pytest

from mobile_reader_browser import AREA, MAIL_MARKDOWN, assert_mail_markdown, fail_snapshot_fetch, phone  # noqa: F401


@pytest.mark.parametrize('phone', [(390, 844), (1112, 834)], indirect=True)
def test_identical_conversation_poll_skips_layout(phone):
    _, js, wait, state = phone
    # Let the initial ResizeObserver, theme and fonts settle before comparing polls.
    js("window.firstPoll=OrreryMobileConversation.voiceHistoryAt();OrreryMobileConversation.refresh()")
    wait("OrreryMobileConversation.voiceHistoryAt()>firstPoll")
    js("""window.reads=0;
        const list=document.querySelector('[data-id=question]').parentElement;
        const getter=Object.getOwnPropertyDescriptor(Element.prototype,'scrollHeight').get;
        Object.defineProperty(list,'scrollHeight',{get(){reads++;return getter.call(this)}});
        window.again=()=>{reads=0;window.last=OrreryMobileConversation.voiceHistoryAt();OrreryMobileConversation.refresh()};
        again()""")
    wait("OrreryMobileConversation.voiceHistoryAt()>last")
    assert js("reads") == 0
    state['events'][-1]['text'] += '…'
    js("again()")
    wait("OrreryMobileConversation.voiceHistoryAt()>last")
    assert js("reads") > 0  # Same ID, edited content still takes the normal path.
    state['events'].append(dict(state['events'][-1], id='reply', text='Next'))
    js("again()")
    wait("document.querySelector('[data-id=reply]')!==null")
    assert js("reads") > 0


def capture_reader_poll(js, wait):
    # Run the real scheduled callback without sleeping through each 13s cycle.
    js("""(() => {
      const schedule=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>{
        // The conversation has its own 5s poll(). A follow-up at 0ms must still run.
        if(fn.name==='poll'&&ms>0&&String(fn).includes('/view/snapshot?window=')){window.nextPoll=fn;window.pollDelay=ms;return 0;}
        return schedule(fn,ms,...args);
      };
      document.dispatchEvent(new Event('visibilitychange'));
    })()""")
    wait("window.pollDelay===13000")


def test_open_reader_collects_refresh_before_expiry_once(phone):
    _, js, wait, state = phone
    capture_reader_poll(js, wait)
    data = state["snapshot"]
    source = data["sources"]["agents"]
    for age in (18, 13):
        data["refreshing"] = True
        source.update(age_seconds=age, observed_at=time.time()-age)
        js("window.nextPoll()")
        delay = js("window.pollDelay")
        assert age + delay/1000 <= 30
        assert delay == 2000
        assert js("!OrreryMobileAgent.forName('SampleAgent').stale")
        data["refreshing"] = False
        source.update(age_seconds=2, observed_at=time.time()-2)
        js("window.nextPoll()")
        assert js("window.pollDelay") == 13000

    # A slow refresh gets one extra read, never a two-second retry loop.
    data["refreshing"] = True
    for expected in (2000, 11000, 13000):
        js("window.nextPoll()")
        assert js("window.pollDelay") == expected
    source.update(status="unavailable", age_seconds=None, observed_at=None)
    js("window.nextPoll()")
    assert js("window.pollDelay") == 13000
    assert js("OrreryMobileAgent.forName('SampleAgent').stale")


def test_open_reader_four_second_refresh_does_not_extend_the_poll_cycle(phone):
    _, js, wait, state = phone
    capture_reader_poll(js, wait)
    # The relay refreshes for four seconds. Each snapshot takes one second
    # to reach the reader, so the early read still gets the previous sample.
    data = state["snapshot"]
    data["refreshing"] = True
    observed, started, now = 100, None, 114
    for expected in (2, 11) * 3:
        if started is not None and now >= started + 4:
            observed, started = started, None
        if started is None:
            started = now
        data["sources"]["agents"].update(age_seconds=now-observed, observed_at=observed)
        js("window.nextPoll()")
        delay = js("window.pollDelay") / 1000
        now += delay + 1
        assert now - observed <= 30
        assert delay == expected


def test_open_reader_does_not_offer_stop_after_graph_expires(phone):
    _, js, wait, state = phone
    # The relay returns the union, so a working row can come only from the graph.
    state["snapshot"]["sources"]["graph"] = dict(status="available", observed_at=time.time()-26, age_seconds=26)
    capture_reader_poll(js, wait)
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-stop')?.hidden===false")
    wait("OrreryMobileAgent.forName('SampleAgent').stale", timeout=10)
    wait("document.querySelector('#terminal-stop')?.hidden===true")
    assert not any(op == "interrupt" for op, _ in state["calls"])


@pytest.mark.parametrize("disconnect", [True, False], ids=["link-lost", "pending-past-expiry"])
def test_open_reader_does_not_extend_activity_while_waiting_for_poll(phone, disconnect):
    _, js, wait, _ = phone
    capture_reader_poll(js, wait)
    js("""(() => {
      const request=window.fetch, now=performance.now.bind(performance);
      window.elapsed=13000;
      performance.now=()=>now()+window.elapsed;
      window.fetch=(url,opts)=>{
        if(!String(url).startsWith('/view/snapshot?'))return request(url,opts);
        return new Promise((_,reject)=>{
          window.disconnect=()=>reject(new TypeError('Network lost'));
          opts.signal.addEventListener('abort',window.disconnect);
        });
      };
      window.nextPoll();
    })()""")
    assert js("typeof window.disconnect==='function' && !OrreryMobileAgent.forName('SampleAgent').stale")
    js("window.disconnect()" if disconnect else "window.elapsed=31000")
    # A rejected fetch marks the display immediately. A hung one cannot
    # suppress the normal five-second age check until the eight-second abort.
    wait("document.querySelector('.reader-state').dataset.state==='unknown'", timeout=1 if disconnect else 6)
    assert js("OrreryMobileAgent.forName('SampleAgent').stale")
    assert js("document.querySelector('.conversation-activity')?.textContent") == "Activity observation unavailable"


def test_mobile_lists_update_an_antigravity_context_meter(phone):
    _, js, wait, state = phone
    agent = state["snapshot"]["agents"][0]
    agent.update(provider="google", model="gemini-4-argon", ctx_used=None)
    refresh = "document.dispatchEvent(new Event('visibilitychange'))"
    js("OrreryMobileTerminal.close();OrreryMobileGraph.show();" + refresh)
    working = "document.querySelector('#graph-working-agents [data-name=SampleAgent]')"
    wait(working + "!==null")
    wait("OrreryMobileGraph.agents()[0]?.provider==='google'")
    js("document.querySelector('[data-agent-status=work] summary').click()")
    meter = working + "?.querySelector('.agent-context-meter')"
    assert js(meter + "===null")

    agent["ctx_used"] = 14
    js(refresh)
    wait(meter + "?.getAttribute('aria-valuenow')==='86'")
    assert js(meter + ".firstElementChild.style.width") == "86%"

    js("OrreryMobileWorkspace.readerEntry('SampleAgent',null).click()")
    picker = "document.querySelector('.workspace-agent-choice .agent-context-meter')"
    wait(picker + "?.getAttribute('aria-valuenow')==='86'")
    assert js(picker + ".getBoundingClientRect().width") > 0

    agent["ctx_used"] = 100
    js(refresh)
    wait(picker + "?.getAttribute('aria-valuenow')==='0'")
    state["snapshot"]["sources"]["agents"] = dict(status="stale", observed_at=time.time() - 45, age_seconds=45)
    js(refresh)
    wait(picker + "===null && " + meter + "===null")


OFF_HELP = ('This status covers only tools provided by ORRERY. '
            'It excludes programs run directly from the shell.')


SUMMARY = ("[...document.querySelectorAll('.reader-summary>span')]"
           ".filter(s=>!s.classList.contains('reader-chev')).map(s=>[s.className,s.textContent])")


def test_reader_summary_line_names_the_model_and_opens_its_detail(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    agent.update(model='claude-opus-4-5-20251101', model_display='Opus 4.5', harness='claude',
                 effort='xhigh', effort_step=4, effort_index=3, effort_count=5, ctx_used=38)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait(SUMMARY + ".length===3")
    assert js(SUMMARY) == [['reader-model', 'Opus 4.5'], ['reader-harness', 'Claude Code'],
                           ['reader-ticks', '']]
    assert js("[...document.querySelectorAll('.reader-ticks i.on')].length") == 4
    # The raw identifier stays off the line; it is inside the detail and behind a press.
    assert js("document.querySelector('.reader-summary').textContent.includes('claude-opus')") is False
    assert js("document.querySelector('.reader-summary').getAttribute('aria-expanded')") == 'false'

    # The name opens the detail without adding a second row.
    assert js("""(() => {
        const bar = document.querySelector('.reader-bar').getBoundingClientRect();
        const line = document.querySelector('.reader-name h2').getBoundingClientRect();
        const first = document.querySelector('.conversation-byline')?.getBoundingClientRect();
        return bar.height === 48 && line.height > 0 && line.top >= bar.top && line.bottom <= bar.bottom
            && line.right <= innerWidth && (!first || first.top >= bar.bottom);
    })()""")

    # A press opens the detail; the bar's height and the record do not move.
    height = js("document.querySelector('.reader-bar').offsetHeight")
    js("document.querySelector('.reader-name h2').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    assert js("document.querySelector('.reader-summary').getAttribute('aria-expanded')") == 'true'
    rows = js("[...document.querySelectorAll('.reader-detail-row')].map(r=>r.getAttribute('aria-label'))")
    assert rows == ['Model', 'Model id', 'Harness', 'Effort', 'Context', 'Computer use', 'Browser use']
    # The desktop's rule: an icon carries the row, the name lives in the tooltip.
    assert js("[...document.querySelectorAll('.reader-detail-row')].every(r=>r.querySelector('svg.reader-detail-icon'))")
    # The icons are drawn with the shared sprite's stroke, not as filled blobs.
    assert js("[...document.querySelectorAll('.reader-detail-row svg')].every(s=>s.classList.contains('mobile-icon')" +
              "&&getComputedStyle(s).stroke!=='none'&&parseFloat(getComputedStyle(s).strokeWidth)>0" +
              "&&s.getBoundingClientRect().width>=14)")
    # Focus lands on the panel for a screen reader; a programmatic focus on the
    # close button would paint its ring every time the panel opens.
    assert js("document.activeElement===document.querySelector('.reader-detail')")
    assert js("document.querySelector('.reader-detail-close').getBoundingClientRect().width>0")
    assert js("document.querySelector('.reader-detail .reader-detail-word').textContent") == 'xhigh'
    # A scrubber with one stop per level: five for Claude, four ticks between
    # them, the thumb on xhigh — and no numbers anywhere in the row.
    assert js("document.querySelectorAll('.reader-scrubber').length") == 1
    assert js("document.querySelector('.reader-scrubber').getAttribute('role')") == 'slider'
    assert js("document.querySelector('.reader-scrubber').getAttribute('aria-disabled')") == 'true'
    assert js("document.querySelector('.reader-scrubber').getAttribute('aria-valuemin')") == '1'
    assert js("document.querySelector('.reader-scrubber').getAttribute('aria-valuemax')") == '5'
    assert js("document.querySelector('.reader-scrubber').getAttribute('aria-valuetext')") == 'xhigh'
    assert js("document.querySelectorAll('.reader-scrubber-ticks i').length") == 4
    assert js("Math.round(parseFloat(document.querySelector('.reader-scrubber-fill').style.width))") == 75
    assert js("getComputedStyle(document.querySelector('.reader-scrubber')).pointerEvents") == 'none'
    assert js("document.querySelector('.reader-scrubber').querySelectorAll('button,[tabindex]').length") == 0
    assert not js("[...document.querySelectorAll('.reader-detail-row')][3].innerText.match(/\\d/)")
    assert js("document.querySelector('.reader-detail .reader-detail-context b').textContent") == '38% used'
    # Effort is shown, never offered as a control.
    assert js("[...document.querySelectorAll('.reader-detail button')].filter(b=>/low|max|xhigh/.test(b.textContent)).length") == 0
    assert js("document.querySelector('.reader-bar').offsetHeight") == height

    js("document.querySelector('.reader-detail-close').click()")
    wait("!document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    assert js("document.querySelector('.reader-summary').getAttribute('aria-expanded')") == 'false'

    # Press again opens, a press on the line closes, Escape closes too.
    js("document.querySelector('.reader-name h2').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    js("document.querySelector('.reader-name h2').click()")
    wait("!document.querySelector('.reader-detail')?.hasAttribute('data-open')")


@pytest.mark.parametrize('phone', [{'session': True}], indirect=True)
def test_reader_detail_offers_the_session_controls_for_permissions(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    agent.update(running=True, computer_use='view', browser_use=False)
    state['gate'] = threading.Event()
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.agent('SampleAgent')?.computer_use==='view'")
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    assert js("[...document.querySelectorAll('.reader-detail-change')].map(b=>b.textContent)") == [
        'View›', 'Off›']
    assert js("document.querySelector('.reader-detail-note').textContent") == OFF_HELP
    assert OFF_HELP in js("document.querySelectorAll('.reader-detail-change')[1].getAttribute('aria-label')")
    assert OFF_HELP in js("document.querySelector('.reader-session-trigger').getAttribute('aria-label')")
    js("document.querySelector('.reader-detail-change').click()")
    wait("document.querySelector('.reader-session-sheet')?.open===true")


def test_reader_summary_long_press_copies_the_model_id(phone):
    _, js, wait, state = phone
    raw = 'claude-opus-4-5-20251101'
    state['snapshot']['agents'][0].update(model=raw, model_display='Opus 4.5',
                                          harness='claude', effort='xhigh', effort_step=4)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-summary .reader-model')?.textContent==='Opus 4.5'")
    js("""(() => {
        window.__copied = [];
        Object.defineProperty(navigator, 'clipboard', {configurable: true,
            value: {writeText: text => { window.__copied.push(text); return Promise.resolve(); }}});
    })()""")
    js("document.querySelector('.reader-name h2').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}))")
    time.sleep(.6)
    js("document.querySelector('.reader-name h2').dispatchEvent(new PointerEvent('pointerup',{bubbles:true}))")
    js("document.querySelector('.reader-name h2').click()")
    wait("window.__copied.length===1")
    assert js("window.__copied[0]") == raw
    # The hold is a copy, not a chip: the toast carries the outcome only, and
    # the panel stays shut.
    wait("document.querySelector('.reader-toast').classList.contains('on')===true", 3)
    assert js("document.querySelector('.reader-toast').textContent") == 'Copied'
    assert js("document.querySelector('.reader-toast').textContent.includes('claude')") is False
    assert js("document.querySelector('.reader-detail')?.hasAttribute('data-open')") is not True
    # iOS must not raise its callout or start a text selection under the hold.
    assert js("getComputedStyle(document.querySelector('.reader-name h2')).userSelect") == 'none'
    assert js("document.querySelector('.reader-name h2').title") == 'Agent details. Hold to copy the model id.'


def test_reader_detail_shows_decode_speed_only_while_running(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    refresh = "document.dispatchEvent(new Event('visibilitychange'))"

    def rows():
        js("document.querySelector('.reader-summary').click()")
        wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
        labels = js("[...document.querySelectorAll('.reader-detail-row')].map(r=>r.getAttribute('aria-label'))")
        text = js("document.querySelector('.reader-detail-row[aria-label=Decode] .reader-detail-value')?.textContent")
        dim = js("document.querySelector('.reader-detail-row[aria-label=Decode] .reader-detail-value')?.classList.contains('dim')")
        js("document.querySelector('.reader-detail-close').click()")
        wait("!document.querySelector('.reader-detail')?.hasAttribute('data-open')")
        return labels, text, dim

    baseline, _, _ = rows()
    assert 'Decode' not in baseline

    agent.update(decode_tps=120, decode_avg_tps=95, decode_active=True)
    js(refresh)
    wait("OrreryMobileProfile.agent('SampleAgent')?.decode_tps===120")
    labels, text, dim = rows()
    assert 'Decode' in labels and text == '~120 tok/s · avg 95' and dim is False

    agent['decode_active'] = False
    js(refresh)
    wait("OrreryMobileProfile.agent('SampleAgent')?.decode_active===false")
    labels, text, dim = rows()
    assert 'Decode' in labels and text == '~120 tok/s · avg 95' and dim is True

    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail[data-open] [aria-label=Decode]')!==null")
    for key in ('decode_tps', 'decode_avg_tps', 'decode_active'):
        agent.pop(key, None)
    js(refresh)
    wait("OrreryMobileProfile.agent('SampleAgent')?.decode_tps===undefined")
    wait("document.querySelector('.reader-detail[data-open]')!==null && "
         "document.querySelector('.reader-detail [aria-label=Decode]')===null")
    js("document.querySelector('.reader-detail-close').click()")
    labels, _, _ = rows()
    assert labels == baseline


@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
@pytest.mark.parametrize('elapsed_seconds', [0, 701])
def test_snapshot_fetch_failure_hides_decode_in_open_reader_details(phone, elapsed_seconds):
    _, js, wait, state = phone
    state['snapshot']['agents'][0].update(decode_tps=400, decode_avg_tps=600,
                                         decode_active=False, decode_estimated=True)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.agent('SampleAgent')?.decode_tps===400")
    js("document.querySelector('.reader-summary').click()")
    detail = "document.querySelector('.reader-detail[data-open]')"
    decode = detail + "?.querySelector('[aria-label=Decode] .reader-detail-value')"
    wait(decode + "?.textContent==='~400 tok/s · avg 600'")

    fail_snapshot_fetch(js, wait, elapsed_seconds=elapsed_seconds)
    assert js(detail + "!==null")
    assert js(decode + "===null")
    assert js("OrreryMobileProfile.agent('SampleAgent')?.act_state==='work'")


def test_reader_browser_row_uses_the_desktop_words(phone):
    _, js, wait, state = phone
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    for mode, shown in (('off', 'Off'), ('temporary', 'Temporary'), ('personal', 'My Browser')):
        state['snapshot']['agents'][0].update(browser_use=True, browser_mode=mode)
        js("document.dispatchEvent(new Event('visibilitychange'))")
        wait("OrreryMobileProfile.agent('SampleAgent')?.browser_mode===" + repr(mode))
        js("document.querySelector('.reader-detail-close').click()")
        time.sleep(.25)
        js("document.querySelector('.reader-summary').click()")
        wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
        assert js("[...document.querySelectorAll('.reader-detail-row')].at(-1).innerText") == shown, mode
    # A row with no recorded mode keeps the coarse boolean, never a made-up mode.
    state['snapshot']['agents'][0].update(browser_use=True, browser_mode=None)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.agent('SampleAgent')?.browser_mode===undefined||OrreryMobileProfile.agent('SampleAgent')?.browser_mode===null")
    js("document.querySelector('.reader-detail-close').click()")
    time.sleep(.25)
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    assert js("[...document.querySelectorAll('.reader-detail-row')].at(-1).innerText") == 'On'


def test_reader_header_stays_one_line_with_or_without_runtime(phone):
    _, js, wait, state = phone
    with_values = "document.querySelector('.reader-bar').offsetHeight"
    state['snapshot']['agents'][0].update(model='claude-opus-4-5-20251101', model_display='Opus 4.5',
                                          harness='claude', effort='xhigh', effort_step=4)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-summary')?.hidden===false")
    tall = js(with_values)
    # Removing model data must not move the conversation.
    state['snapshot']['agents'][0].update(model='', model_display='', harness=None, effort=None, effort_step=None)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-summary')?.hidden===true")
    short = js(with_values)
    assert (tall, short) == (48, 48), (tall, short)
    assert js("document.querySelector('.reader-bar h2').textContent") == 'SampleAgent'


def test_reader_detail_keeps_recorded_default_effort_visible(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0].update(model='gpt-6-sol', model_display='GPT-6 Sol', harness='codex',
                                          effort='default', effort_step=0, effort_count=6)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-summary .reader-harness')?.textContent==='Codex CLI'")
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    # A recorded `default` is not one of the six detents: no fill, no thumb, but
    # still a named level rather than "not recorded".
    assert js("document.querySelector('.reader-detail .reader-detail-word').textContent") == 'default'
    assert js("document.querySelector('.reader-scrubber').getAttribute('aria-valuemax')") == '6'
    assert js("document.querySelector('.reader-scrubber-fill').style.width") == '0%'
    assert js("document.querySelector('.reader-scrubber-thumb').classList.contains('is-off')")
    assert js("!document.querySelector('.reader-scrubber').hasAttribute('aria-valuenow')")
    assert js("!document.querySelector('.reader-detail').innerText.includes('not recorded')")
    # And it still counts as a fact on the summary line: the meter is drawn.
    assert js("document.querySelectorAll('.reader-summary .reader-ticks i').length") == 5


def test_reader_detail_closes_on_outside_tap_after_a_redraw(phone):
    _, js, wait, _ = phone
    wait("document.querySelector('.reader-summary')!==null")
    # A redraw replaces the bar and the panel; the outside tap must still close
    # the panel that is on screen now, not one that left with the old bar.
    for _ in range(2):
        js("OrreryMobileTerminal.open('SampleAgent')")
        wait("document.querySelector('.reader-summary')!==null")
        js("document.querySelector('.reader-summary').click()")
        wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
        js("document.querySelector('.conversation').click()")
        wait("!document.querySelector('.reader-detail')?.hasAttribute('data-open')")
        assert js("document.querySelector('.reader-summary').getAttribute('aria-expanded')") == 'false'


@pytest.mark.parametrize('phone', [{'session': True}], indirect=True)
def test_reader_change_row_leaves_the_detail_open_when_the_sheet_cannot_open(phone):
    _, js, wait, _ = phone
    wait("document.querySelector('.reader-session-trigger')!==null")
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    # A trigger that cannot fire (review wait, no epoch) must not eat the panel.
    js("document.querySelector('.reader-session-trigger').disabled=true")
    js("document.querySelector('.reader-detail-change').click()")
    assert js("document.querySelector('.reader-detail').hasAttribute('data-open')")
    assert js("document.querySelector('.reader-summary').getAttribute('aria-expanded')") == 'true'


def test_reader_model_id_row_wraps_a_long_id(phone):
    _, js, wait, state = phone
    long_id = 'meta-llama/Llama-3.3-70B-Instruct-Turbo-Quality-2026-v2'
    state['snapshot']['agents'][0].update(model=long_id, model_display='Llama 3.3 70B', harness='hermes')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-summary .reader-model')?.textContent==='Llama 3.3 70B'")
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail')?.hasAttribute('data-open')")
    # The id is readable in full: it wraps inside the row rather than ending in
    # an ellipsis, and the row carries it as a tooltip too.
    assert js("document.querySelector('.reader-detail .reader-detail-value.mono').textContent") == long_id
    assert js("getComputedStyle(document.querySelector('.reader-detail .reader-detail-value.mono')).whiteSpace") == 'normal'
    assert js("""(() => {
        const el = document.querySelector('.reader-detail .reader-detail-value.mono');
        return el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().height > 20;
    })()""")
    assert js("document.querySelector('.reader-detail .reader-detail-value.mono').title") == long_id


def test_local_inkling_uses_thinking_machines_logo_in_reader(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0].update(provider='local', locality='local', model='inkling-2-mini')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('SampleAgent')?.model === 'inkling-2-mini'")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.conversation-avatar .provider-logo[data-provider=thinking-machines]') !== null")
    assert js("""(async()=>{
        const logo=document.querySelector('.conversation-avatar .provider-logo[data-provider=thinking-machines]');
        const source=logo.getAttribute('href');
        const image=new Image();
        image.src=source;
        await image.decode();
        return source;
    })()""") == '/assets/thinking-machines.svg'


@pytest.mark.parametrize('model,maker', [
    ('muse-glimmer-1.5-30b', 'meta'),
    ('muse-glimmer-1.5-30b-uncensored', 'meta'),
    ('nemochonk-nano-95b-heretic', 'mistral'),
])
def test_local_meta_and_mistral_logos_decode_in_reader(phone, model, maker):
    _, js, wait, state = phone
    state['snapshot']['agents'][0].update(provider='local', locality='local', model=model)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait(f"OrreryMobileProfile.forName('SampleAgent')?.model === {json.dumps(model)}")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait(f"document.querySelector('.conversation-avatar .provider-logo[data-provider={maker}]') !== null")
    assert js(f"""(async()=>{{
        const logo=document.querySelector('.conversation-avatar .provider-logo[data-provider={maker}]');
        const source=logo.getAttribute('href');
        const image=new Image();
        image.src=source;
        await image.decode();
        return source;
    }})()""") == f'/assets/{maker}.svg'


def test_reader_unknown_permissions_disclose_reasons_without_resizing_header(phone):
    _, js, wait, state = phone
    height = js("document.querySelector('.reader-bar').offsetHeight")
    state['snapshot']['agents'][0].update(
        computer_use_reason='Screen relay mode could not be verified',
        browser_use_reason='Chrome launch flag was not recorded')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-permission-reasons')?.textContent.includes('Screen relay mode could not be verified')")
    assert js("document.querySelector('.reader-permission-summary').textContent") == 'Unknown'
    assert js("document.querySelectorAll('.reader-permission[data-state=unknown]').length") == 2
    assert not js("document.querySelector('.reader-permission-details').open")
    js("document.querySelector('.reader-permission-summary').click()")
    assert js("document.querySelector('.reader-permission-details').open")
    assert js("[...document.querySelector('.reader-permission-reasons').children].map(row=>row.textContent)") == [
        'Computer use: Screen relay mode could not be verified',
        'Browser use: Chrome launch flag was not recorded',
    ]
    assert js("document.querySelector('.reader-bar').offsetHeight") == height


def test_reader_shows_known_and_unknown_permission_states_without_harness_specific_markup(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    assert js("document.querySelector('.reader-permission-summary').textContent") == 'Unknown'
    agent.update(computer_use='view', browser_use=False)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-permission[data-state=view]') !== null")
    assert js("Array.from(document.querySelectorAll('.reader-permission')).map(mark=>mark.title)") == [
        'Computer use: View', 'Browser use: Off. ' + OFF_HELP]
    agent.update(computer_use_source='relay', browser_use_source='launch')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-permission[data-state=view]')?.title.includes('Current screen relay')")
    assert js("Array.from(document.querySelectorAll('.reader-permission')).map(mark=>mark.title)") == [
        'Computer use: View. Current screen relay', 'Browser use: Off. ORRERY launch selection. ' + OFF_HELP]


def test_off_icons_explain_tool_scope_without_session_controls(phone):
    _, js, wait, state = phone
    height = js("document.querySelector('.reader-bar').offsetHeight")
    state['snapshot']['agents'][0].update(computer_use='off', browser_use=False)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelectorAll('.reader-permission[data-state=off]').length===2")
    assert js("document.querySelector('.reader-permission-summary').innerText") == ''
    assert js("document.querySelector('.reader-permission-summary').getAttribute('aria-label')") == (
        'Computer use: Off. Browser use: Off. ' + OFF_HELP)
    assert js("[...document.querySelectorAll('.reader-permission')].every(m=>m.title===m.getAttribute('aria-label'))")
    js("document.querySelector('.reader-permission-summary').click()")
    assert OFF_HELP in js("document.querySelector('.reader-permission-details[open]').innerText")
    assert js("document.querySelector('.reader-bar').offsetHeight") == height


def two_pane_targets():
    return [
        dict(choice='fixture-choice', name='SampleAgent', pane_label='Window 0 · pane 0',
             revision='fixture-revision'),
        dict(choice='fixture-second', name='SampleAgent', pane_label='Window 2 · pane 2',
             revision='fixture-second-revision'),
    ]


def send_when_ready(phone):
    """The field opens with the pane; Review waits for that pane's first preview."""
    _, js, wait, _ = phone
    wait("document.querySelector('#terminal-review')?.disabled===false")
    js("document.querySelector('#terminal-review').click()")


def open_with_two_panes(phone, index=0):
    _, js, wait, state = phone
    state['targets'] = two_pane_targets()
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelectorAll('.terminal-choices button').length===2")
    assert js("document.querySelector('#terminal-text').disabled&&document.querySelector('.reader-input-target')===null")
    js(f"document.querySelectorAll('.terminal-choices button')[{index}].click()")
    wait("document.querySelector('#terminal-text')?.disabled===false")


@pytest.mark.parametrize('theme',['dark','light'])
def test_image_path_sends_once(phone,tmp_path,theme):
    import base64
    import io
    import os
    from pathlib import Path
    from PIL import Image, ImageDraw
    client,js,wait,state=phone
    if theme=='light':
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    def capture(stage):
        folder=Path(os.environ.get('MOBILE_IMAGE_CAPTURE_DIR',str(tmp_path)))
        folder.mkdir(parents=True,exist_ok=True)
        data=client.call('Page.captureScreenshot',format='png',captureBeyondViewport=False)['data']
        (folder/(theme+'-'+stage+'.png')).write_bytes(base64.b64decode(data))
    state['images']=True
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-image-add')&&!document.querySelector('#terminal-image-add').hidden")
    capture('plus')
    js("document.querySelector('#terminal-text').value='Inspect this';document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")
    image=Image.new('RGB',(320,180),'#f4eee2');draw=ImageDraw.Draw(image);draw.ellipse((25,45,100,120),fill='#dd713f');draw.rectangle((215,45,290,120),fill='#427aa3');draw.text((125,85),'7342',fill='#263540');out=io.BytesIO();image.save(out,'PNG')
    js("""(()=>{const bytes=Uint8Array.from(atob(DATA),c=>c.charCodeAt(0)),files=new DataTransfer();files.items.add(new File([bytes],'phone.png',{type:'image/png'}));const f=document.querySelector('#terminal-image-file');f.files=files.files;f.dispatchEvent(new Event('change'));})()""".replace('DATA',json.dumps(base64.b64encode(out.getvalue()).decode())))
    wait("document.querySelector('.reader-image-thumb')!==null")
    wait("document.querySelector('.reader-image-thumb').complete")
    capture('thumbnail')
    value=js("document.querySelector('#terminal-text').value")
    assert value=='Inspect this'
    complete=value+" [image: '/workspace/.orrery-input-images/"+'a'*32+".png']"
    assert js("document.querySelector('.reader-input-count').textContent")==str(len(complete.encode()))+' / 4096 bytes'
    js("document.querySelector('#terminal-text').value='x'.repeat(4050);document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")
    assert js("document.querySelector('#terminal-review').disabled")
    assert js("parseInt(document.querySelector('.reader-input-count').textContent)>4096")
    js("document.querySelector('#terminal-text').value='Inspect this';document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])
    js("document.querySelector('#terminal-review').click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    assert state['draft']==complete
    assert sum(op=='commit' for op,_ in state['calls'])==1
    assert not js("document.querySelector('.reader-image-thumb')!==null")
    capture('sent')


@pytest.mark.parametrize('case',['remove','invalid_type','too_large','full_folder','full_draft'])
def test_image_failure_and_removal_never_send_or_lose_original_draft(phone,case):
    client,js,wait,state=phone
    state['images']=True
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-image-add')&&!document.querySelector('#terminal-image-add').hidden")
    draft='x'*4096 if case=='full_draft' else 'Keep these spaces  '
    js("document.querySelector('#terminal-text').value="+json.dumps(draft)+";document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")
    if case=='full_folder':state['image_error']='image_folder_full'
    kind='image/heic' if case=='invalid_type' else 'image/png'
    content='new Uint8Array(10*1024*1024+1)' if case=='too_large' else "Uint8Array.from([137,80,78,71])"
    js("""(()=>{const files=new DataTransfer();files.items.add(new File([CONTENT],'phone-image',{type:KIND}));const f=document.querySelector('#terminal-image-file');f.files=files.files;f.dispatchEvent(new Event('change'));})()""".replace('CONTENT',content).replace('KIND',json.dumps(kind)))
    if case=='remove':
        wait("document.querySelector('.reader-image-remove')!==null")
        js("document.querySelector('.reader-image-remove').click()")
        assert js("document.querySelector('.reader-image-thumb')===null")
    else:
        reason={'invalid_type':'JPEG','too_large':'10 MiB','full_folder':'50 images','full_draft':'4096 bytes'}[case]
        # Once its upload has started, a file's refusal stands in its own row.
        place='.upload-note' if case in {'full_folder','full_draft'} else '.terminal-message'
        wait("document.querySelector("+json.dumps(place)+")?.textContent.includes("+json.dumps(reason)+")")
        assert not js("document.querySelector('.reader-image-thumb')!==null")
    assert js("document.querySelector('#terminal-text').value")==draft
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])


@pytest.mark.parametrize('theme',['dark','light'])
def test_open_mail_thread_tracks_sender_and_body_end(phone,theme):
    client,js,wait,state=phone
    if theme=='light':
        from pathlib import Path
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    names=['RecipientAlpha','RecipientBeta','RecipientGamma','UnregisteredPeer']
    state['snapshot']['agents'].extend(dict(name=n,provider='anthropic') for n in names[:-1])
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('RecipientAlpha')!==null")
    state['events'].append(dict(id='mail-thread',kind='mail',role='assistant',text='',ts='2026-01-01T08:45:00Z',mail=[dict(direction='sent',sender='SampleAgent',recipients=names,importance='high',subject='Generated subject',body='First line\nA longer second line for wrapping. '+('確認 '*20)+'\nLast line',coverage='request',truncated=False)]))
    wait("document.querySelector('[data-id=mail-thread]')!==null",8)
    js("window.threadCard=document.querySelector('[data-id=mail-thread] .conversation-mail')")
    assert js("threadCard.querySelector('.conversation-mail-thread')!==null")
    assert js("threadCard.querySelector('.conversation-mail-thread').getClientRects().length===0")
    js("threadCard.click()")
    wait("threadCard.querySelector('.conversation-mail-thread').getBoundingClientRect().height>0")
    def geometry():
        return js("""(()=>{const t=threadCard.querySelector('.conversation-mail-thread'),l=t.getBoundingClientRect(),a=threadCard.querySelector('.conversation-mail-sender .conversation-avatar').getBoundingClientRect(),b=threadCard.querySelector('.conversation-mail-body').getBoundingClientRect();return {x:Math.abs((l.left+l.width/2)-(a.left+a.width/2)),top:l.top-a.bottom,end:Math.abs(l.bottom-b.bottom),width:l.width,decorative:t.getAttribute('aria-hidden')==='true'&&getComputedStyle(t).userSelect==='none'&&getComputedStyle(t).pointerEvents==='none',empty:t.textContent==='',right:b.left+parseFloat(getComputedStyle(threadCard.querySelector('.conversation-mail-body')).paddingLeft)>l.right}})()""")
    value=geometry()
    assert value['x']<=1 and value['end']<=1 and value['width']==1 and 0<=value['top']<=4,value
    assert value['decorative'] and value['empty'] and value['right'],value
    # The initials take the place of a missing portrait only after its request has failed.
    wait("threadCard.querySelector('.conversation-mail-sender .initials')!==null")
    assert js("threadCard.querySelector('.conversation-mail-recipients').dataset.mode==='wrap'")
    client.call('Emulation.setDeviceMetricsOverride',width=280,height=844,deviceScaleFactor=1,mobile=True)
    wait("innerWidth===280")
    js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    value=geometry()
    assert value['x']<=1 and value['end']<=1,value
    js("threadCard.click()")
    wait("threadCard.querySelector('.conversation-mail-thread').getClientRects().length===0")


def test_light_reader_provider_badge_uses_original_artwork_on_ink(phone):
    _, js, wait, _ = phone
    js("document.querySelector('#mobile-theme').click()")
    wait("document.querySelector('.conversation-avatar .provider-logo')!==null")
    assert js("""(()=>{
        const badge=document.querySelector('.conversation-avatar .provider-badge:has(.provider-logo)');
        const seat=getComputedStyle(badge.querySelector('.provider-seat'));
        const logo=getComputedStyle(badge.querySelector('.provider-logo'));
        return [seat.fill,seat.stroke,logo.filter];
    })()""") == ['rgb(37, 35, 31)', 'rgb(131, 129, 121)', 'none']


def test_open_long_mail_refresh_and_poll_keep_reader_position(phone):
    _,js,wait,state=phone
    state['events'].append(dict(id='longmail',kind='mail',role='assistant',text='',ts='2026-11-10T07:12:00Z',mail=[dict(
        direction='received',sender='SampleAgent',recipients=['Recipient'],importance='normal',subject='A long message to review with wrapping.',
        body='A long recorded message with many words, 0123456789. '*120,coverage='complete',truncated=False)]))
    wait("document.querySelector('[data-id=longmail]')!==null",8)
    value=js("""(()=>{const c=document.querySelector('[data-id=longmail] .conversation-mail'),l=document.querySelector('.conversation-list');
      c.click();l.scrollTop=l.scrollHeight-l.clientHeight-60;l.dispatchEvent(new Event('scroll'));
      window.mailReadingTop=l.scrollTop;window.keptLongMail=c;window.mailThreadChanges=0;
      window.threadObserver=new MutationObserver(records=>mailThreadChanges+=records.length);
      threadObserver.observe(c,{attributes:true});threadObserver.observe(c.querySelector('.conversation-mail-thread'),{attributes:true});
      OrreryMobileConversation.refreshProfiles();return {before:mailReadingTop,after:l.scrollTop,delta:l.scrollTop-mailReadingTop};})()""")
    assert value['before']>1000 and abs(value['delta'])<=1,value
    # A new record proves that the ordinary asynchronous poll also finished.
    state['events'].append(dict(id='after-long-mail',kind='text',role='assistant',text='A later record.',ts=''))
    wait("document.querySelector('[data-id=after-long-mail]')!==null",8)
    assert abs(js("document.querySelector('.conversation-list').scrollTop-mailReadingTop"))<=1
    assert js("document.querySelector('[data-id=longmail] .conversation-mail')===keptLongMail&&keptLongMail.getAttribute('aria-expanded')==='true'")
    assert js('mailThreadChanges')==0
    js('threadObserver.disconnect()')


@pytest.mark.parametrize('place', ['end', 'earlier', 'paused', 'selected'])
def test_only_a_reader_at_the_end_follows_a_growing_input_bar(phone, place):
    client, js, wait, state = phone

    def record(key, text):
        state['events'].append(dict(id=key, kind='text', role='assistant', text=text, ts=''))

    def arrive(key):
        record(key, 'The run finished and every check passed.')
        wait(f"document.querySelector('[data-id={key}]')!==null", 8)

    def look():
        time.sleep(.5)  # The bar grows over a few frames.
        return js("""(()=>{const list=document.querySelector('.conversation-list');return {top:list.scrollTop,
          covered:[...list.querySelectorAll(':scope>[data-id]')].at(-1).getBoundingClientRect().bottom
            -document.querySelector('.reader-input-bar').getBoundingClientRect().top};})()""")

    def type_text(text):
        js("(()=>{const f=document.querySelector('#terminal-text');f.value=" + json.dumps(text)
           + ";f.dispatchEvent(new Event('input',{bubbles:true}))})()")

    def visible_height(pixels):
        js(f"Object.defineProperty(visualViewport,'height',{{configurable:true,value:{pixels}}});visualViewport.dispatchEvent(new Event('resize'))")

    def slow_notice(shown):
        state['error'] = 'history_slow' if shown else None
        wait(f"document.querySelector('.conversation-retry').hidden==={json.dumps(not shown)}", 8)

    for number in range(20):
        record(f'long{number}', 'A recorded message that fills the screen. ' * 4)
    wait("document.querySelector('[data-id=long19]')!==null", 8)
    js("(()=>{const l=document.querySelector('.conversation-list');l.scrollTop=l.scrollHeight})()")
    if place == 'earlier':
        js("document.querySelector('.conversation-list').scrollTop-=200")
    elif place in ('paused', 'selected'):  # A reply that arrives during a text selection is not followed.
        js("getSelection().selectAllChildren(document.querySelector('[data-id=long19] .conversation-text'))")
        arrive('unread')
        if place == 'paused':
            js('getSelection().removeAllRanges()')
    before = look()
    assert (before['covered'] <= 0) == (place == 'end'), before
    for change in [
        lambda: slow_notice(True),  # Takes the place of the paused note and makes the record shorter.
        lambda: type_text('One\nTwo\nThree\nFour\nFive'),
        lambda: visible_height(460),  # The phone keyboard.
        lambda: slow_notice(False),
        lambda: arrive('reply'),
        lambda: visible_height(844),
        lambda: type_text(''),
        # Without motion, the bar takes several lines at once.
        lambda: client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')]),
        lambda: type_text('One\nTwo\nThree\nFour\nFive'),
        lambda: arrive('later'),
    ]:
        change()
        after = look()
        if place == 'end':
            assert after['covered'] <= 0, after
        else:
            assert abs(after['top'] - before['top']) <= 1, (before, after)


@pytest.mark.parametrize('place', ['end', 'near the end', 'earlier', 'unread below'])
def test_turning_the_phone_keeps_the_end_or_the_place_being_read(phone, place):
    client, js, wait, state = phone
    for number in range(20):
        state['events'].append(dict(id=f'long{number}', kind='text', role='assistant', text='A recorded message that fills the screen. ' * 8, ts=''))
    wait("document.querySelector('[data-id=long19]')!==null", 8)
    js("(()=>{const l=document.querySelector('.conversation-list');l.scrollTop=l.scrollHeight})()")
    time.sleep(.3)
    if place == 'unread below':  # A reply that arrives during a text selection is not followed.
        js("getSelection().selectAllChildren(document.querySelector('[data-id=long19] .conversation-text'))")
        state['events'].append(dict(id='unread', kind='text', role='assistant', text='The run finished. ' * 40, ts=''))
        wait("document.querySelector('[data-id=unread]')!==null", 8)
        js('getSelection().removeAllRanges()')
    elif place != 'end':
        js(f"document.querySelector('.conversation-list').scrollTop-={200 if place == 'near the end' else 1500}")

    def look():
        time.sleep(.5)
        return js("""(()=>{const rows=[...document.querySelectorAll('.conversation-list>[data-id]')],top=document.querySelector('.reader-bar').getBoundingClientRect().bottom;
          return {reading:rows.find(r=>r.getBoundingClientRect().bottom>top+1).dataset.id,
            covered:rows.at(-1).getBoundingClientRect().bottom-document.querySelector('.reader-input-bar').getBoundingClientRect().top};})()""")
    before = look()
    assert (before['covered'] <= 0) == (place == 'end'), before
    for width, height in [(844, 390), (390, 844)]:
        client.call('Emulation.setDeviceMetricsOverride', width=width, height=height, deviceScaleFactor=2, mobile=True)
        wait(f"innerWidth==={width}")
        after = look()
        if place == 'end':
            assert after['covered'] <= 0, after
        else:
            assert after['reading'] == before['reading'], (before, after)
    if place == 'end':  # A press on what is shown does not stop the following.
        js("document.querySelector('[data-id=long19] .conversation-text').click()")
        state['events'].append(dict(id='next', kind='text', role='assistant', text='The run finished. ' * 40, ts=''))
        wait("document.querySelector('[data-id=next]')!==null", 8)
        assert look()['covered'] <= 0


@pytest.mark.parametrize('opened', ['mail', 'full mail', 'output'])
def test_turning_the_phone_stays_in_what_was_opened_at_the_end(phone, opened):
    client, js, wait, state = phone
    long = 'A recorded line to read.\n\n' * 80
    for number in range(8):
        state['events'].append(dict(id=f'long{number}', kind='text', role='assistant', text='A recorded message that fills the screen. ' * 8, ts=''))
    if opened == 'output':
        state['events'].append(dict(id='last', kind='text', role='user', ts='', text=f'<bash-stdout>{long}</bash-stdout><bash-stderr></bash-stderr>'))
    else:
        state['events'].append(dict(id='last', kind='mail', role='assistant', text='', ts='2026-01-01T08:45:00Z', mail=[dict(
            direction='received', sender='OtherAgent', recipients=['SampleAgent'], importance='normal', subject='Generated subject',
            body=long if opened == 'mail' else 'A short preview', message_id=7, incomplete=opened == 'full mail',
            coverage='complete' if opened == 'mail' else 'preview', truncated=False)]))
    wait("document.querySelector('[data-id=last]')!==null", 8)

    def to_the_end():
        js("(()=>{const l=document.querySelector('.conversation-list');l.scrollTop=l.scrollHeight})()")
        time.sleep(.3)

    def covered():
        time.sleep(.5)
        return js("document.querySelector('[data-id=last]').getBoundingClientRect().bottom-document.querySelector('.reader-input-bar').getBoundingClientRect().top")
    to_the_end()
    if opened == 'full mail':  # The rest of the Mail arrives after the press.
        js("document.querySelector('[data-id=last] .conversation-mail').click()")
        to_the_end()
        js("(()=>{const real=fetch,mail={subject:'Generated subject',body:" + json.dumps(long) + "},event={key:'k',event_at:Date.parse('2026-01-01T08:45:00Z')/1000};"
           "window.fetch=(url,options)=>/^\\/view\\/(mail|message)\\?/.test(url)?new Promise(done=>setTimeout(()=>done(new Response(JSON.stringify("
           "url.includes('/mail?')?{events:[event]}:mail))),100)):real(url,options)})()")
    assert covered() <= 0
    js("document.querySelector('[data-id=last] " + {'mail': '.conversation-mail', 'full mail': '.conversation-mail-full',
                                                     'output': '.conversation-output-toggle'}[opened] + "').click()")
    assert covered() > 500
    for width, height in [(844, 390), (390, 844)]:
        client.call('Emulation.setDeviceMetricsOverride', width=width, height=height, deviceScaleFactor=2, mobile=True)
        wait(f"innerWidth==={width}")
        assert covered() > 500


def test_tool_group_keyboard_keeps_position_open_state_and_nodes_on_poll(phone):
    client, js, wait, state = phone
    # A working agent's current tools are rendered as Steps. This fixture
    # exercises the fallback group for older records without step metadata.
    state['snapshot']['agents'][0]['act_state'] = 'wait'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileAgent.forName('SampleAgent')?.state==='wait'")
    state['events'].extend(dict(id='tool-'+str(i),kind='tool',role='assistant',text=t,ts='2026-01-01T08:45:00Z')
                           for i,t in enumerate(['Read','Bash','Read','Edit','Read','Bash']))
    wait("document.querySelector('.conversation-tool-group')!==null",8)
    assert js("document.querySelector('.conversation-tool-count').textContent==='6 tool calls'")
    assert js("document.querySelector('.conversation-tool-names').textContent==='· Read ×3, Bash ×2, Edit ×1'")
    assert js("[...document.querySelectorAll('.conversation-tool')].every(e=>e.hidden)")
    js("window.__group=document.querySelector('.conversation-tool-group');window.__tool=document.querySelector('[data-id=tool-0]');__group.focus({preventScroll:true});window.__top=__group.getBoundingClientRect().top")
    client.call('Input.dispatchKeyEvent',type='keyDown',key='Enter',code='Enter',windowsVirtualKeyCode=13)
    client.call('Input.dispatchKeyEvent',type='char',text='\r',unmodifiedText='\r',key='Enter',windowsVirtualKeyCode=13)
    client.call('Input.dispatchKeyEvent',type='keyUp',key='Enter',code='Enter',windowsVirtualKeyCode=13)
    wait("__group.getAttribute('aria-expanded')==='true'")
    assert js("Math.abs(__group.getBoundingClientRect().top-__top)<=1")
    state['events'].append(dict(id='tool-extra',kind='tool',role='assistant',text='Read',ts='2026-01-01T08:46:00Z'))
    wait("document.querySelector('[data-id=tool-extra]')!==null",8)
    assert js("document.querySelector('.conversation-tool-group')===__group&&document.activeElement===__group&&document.querySelector('[data-id=tool-0]')===__tool")
    assert js("__group.getAttribute('aria-expanded')==='true'&&document.querySelector('[data-id=tool-extra]').hidden===false")
    js("window.__top=__group.getBoundingClientRect().top")
    client.call('Input.dispatchKeyEvent',type='keyDown',key=' ',code='Space',windowsVirtualKeyCode=32)
    client.call('Input.dispatchKeyEvent',type='keyUp',key=' ',code='Space',windowsVirtualKeyCode=32)
    wait("__group.getAttribute('aria-expanded')==='false'")
    assert js("Math.abs(__group.getBoundingClientRect().top-__top)<=1")
    assert js("document.querySelector('.conversation-tool-group').scrollWidth<=document.querySelector('.conversation-tool-group').clientWidth+1")


def test_received_mail_without_recipient_uses_owner_portrait_and_sent_is_explicit(phone):
    _,js,wait,state=phone
    for direction in ['received','sent']:
        state['events'].append(dict(id='no-recipient-'+direction,kind='mail',role='assistant',text='',ts='',mail=[dict(
            direction=direction,sender='Lead',recipients=[],importance='normal',subject='Recorded subject',
            body='Recorded body',coverage='complete',truncated=False)]))
    wait("document.querySelector('[data-id=no-recipient-sent]')!==null",8)
    assert js("document.querySelector('[data-id=no-recipient-received] .conversation-mail-recipients .conversation-mail-peer-name').textContent==='SampleAgent'")
    assert js("document.querySelector('[data-id=no-recipient-received] .conversation-mail-recipients .conversation-avatar')!==null")
    assert js("document.querySelector('[data-id=no-recipient-sent] .conversation-mail-recipients .conversation-mail-peer-name').textContent==='recorded recipient unavailable'")


def test_reader_speaker_has_no_model_element_or_label(phone):
    _,js,wait,state=phone
    state['snapshot']['agents'][0]['model']='gpt-6.1-sol'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('SampleAgent').model==='gpt-6.1-sol'")
    assert js("document.querySelector('.conversation-speaker-model')===null")
    assert js("[...document.querySelectorAll('.conversation-byline')].every(e=>!e.textContent.includes('GPT-6.1-Sol'))")
    assert js("document.querySelector('.conversation-avatar')!==null&&document.querySelector('.conversation-byline time').textContent.length>0")


def test_reader_speaker_keeps_provider_identity_and_missing_portrait_initials(phone):
    _, js, wait, state = phone
    assert js("document.querySelector('[data-id=question] .conversation-speaker-name')?.textContent==='SampleAgent'")
    wait("document.querySelector('[data-id=question] .conversation-avatar .initials')!==null")
    assert js("document.querySelector('[data-id=question] .conversation-avatar .initials').textContent==='S'")
    state['snapshot']['agents'][0].update(model='gpt-6.1-sol')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('SampleAgent').model==='gpt-6.1-sol'")
    assert js("document.querySelector('.conversation-speaker-model')===null")
    assert js("document.querySelector('[data-id=question] .conversation-byline time').textContent.length>0")
    assert js("document.querySelector('[data-id=question] .conversation-avatar [data-provider=openai]')!==null")
    state['events'].append(dict(id='recorded-model',kind='text',role='assistant',text='Recorded reply',model='claude-opus-5-5',ts=''))
    wait("document.querySelector('[data-id=recorded-model]')!==null",8)
    assert js("document.querySelector('[data-id=recorded-model] .conversation-speaker-model')===null")
    assert js("document.querySelector('[data-id=recorded-model] [data-provider=anthropic]')!==null")


@pytest.mark.parametrize('theme',['dark','light'])
def test_reader_mail_route_keeps_recipient_count_and_unknown_peer_has_no_logo(phone,theme):
    _, js, wait, state = phone
    if theme=='light':
        from pathlib import Path
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("(()=>{document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))})()")
    recipients=['ExtraordinarilyLongRecipientName'+str(i) for i in range(12)]
    state['events'].append(dict(id='route',kind='mail',role='assistant',text='',ts='2026-01-01T08:45:00Z',mail=[dict(
        direction='sent',sender='SampleAgent',recipients=recipients,importance='high',subject='Long subject '+('確認 '*25),
        body='Recorded body',coverage='request',truncated=False)]))
    wait("document.querySelector('[data-id=route]')!==null",8)
    assert js("document.querySelector('[data-id=route] .conversation-mail-more')===null")
    assert js("document.querySelectorAll('[data-id=route] .conversation-mail-recipients .conversation-mail-peer').length===12")
    assert js("document.querySelector('[data-id=route] .conversation-mail-recipients').dataset.mode==='wrap'")
    assert js("document.querySelector('[data-id=route] .conversation-mail-sender .conversation-avatar')!==null")
    assert js("[...document.querySelectorAll('[data-id=route] .conversation-mail-recipients .conversation-mail-peer')].every(p=>p.querySelector('.conversation-avatar')===null)")
    assert js("document.querySelector('[data-id=route] [data-importance=high]')?.getAttribute('aria-label')==='High importance'")
    assert js("(()=>{const c=document.querySelector('[data-id=route]'),p=c.getBoundingClientRect(),names=[...c.querySelectorAll('.conversation-mail-recipients .conversation-mail-peer')];return c.scrollWidth<=c.clientWidth+1&&names.every(n=>{const r=n.getBoundingClientRect();return getComputedStyle(n.querySelector('.conversation-mail-peer-name')).display!=='none'&&r.left>=p.left-1&&r.right<=p.right+1})})()")
    js("document.querySelector('[data-id=route] .conversation-mail').click()")
    assert js("document.querySelector('[data-id=route] .conversation-mail').getAttribute('aria-expanded')==='true'&&document.querySelector('[data-id=route] .conversation-mail-body').hidden===false")


def test_selection_across_replies_excludes_decorative_avatar_initials(phone):
    _, js, wait, state = phone
    texts = ['COPY_BEGIN', 'COPY_MIDDLE', 'COPY_END']
    state['events'].extend(dict(id='copy-'+str(i), kind='text', role='assistant', text=text, ts='')
                           for i, text in enumerate(texts))
    wait("document.querySelector('[data-id=copy-2] .conversation-avatar .initials')!==null", 8)
    selected = js("""(()=>{
      const first=document.querySelector('[data-id=copy-0] .conversation-text'),
        last=document.querySelector('[data-id=copy-2] .conversation-text');
      const start=document.createTreeWalker(first,NodeFilter.SHOW_TEXT).nextNode(),
        walker=document.createTreeWalker(last,NodeFilter.SHOW_TEXT);
      let end,node;while(node=walker.nextNode())end=node;
      const range=document.createRange();range.setStart(start,0);range.setEnd(end,end.length);
      const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
      return selection.toString();
    })()""")
    assert all(text in selected for text in texts)
    assert 'SampleAgent' in selected
    assert 'S' not in selected.splitlines(), selected


def test_mail_uses_registered_peer_portraits_without_copying_initials(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'].append(dict(name='Recipient', provider='anthropic', model='claude-opus-5-5'))
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('Recipient')!==null")
    state['events'].extend([
        dict(id='mail-copy-before',kind='text',role='assistant',text='MAIL_BEGIN',ts=''),
        dict(id='portrait-route',kind='mail',role='assistant',text='',ts='',mail=[dict(
            direction='sent',sender='SampleAgent',recipients=['Recipient','Unknown'],importance='urgent',
            subject='Mail subject',body='Mail body',coverage='request',truncated=False)]),
        dict(id='mail-copy-after',kind='text',role='assistant',text='MAIL_END',ts='')])
    wait("document.querySelector('[data-id=mail-copy-after]')!==null",8)
    wait("document.querySelectorAll('[data-id=portrait-route] .conversation-avatar .initials').length===2")
    assert js("[...document.querySelectorAll('[data-id=portrait-route] .conversation-avatar')].every(e=>{const s=e.getBoundingClientRect();return s.width>=16&&s.width<=18&&s.height===s.width})")
    assert js("document.querySelector('[data-id=portrait-route] [data-provider=openai]')!==null&&document.querySelector('[data-id=portrait-route] [data-provider=anthropic]')!==null")
    selected = js("""(()=>{
      const range=document.createRange();
      range.setStartBefore(document.querySelector('[data-id=mail-copy-before] .conversation-text'));
      range.setEndAfter(document.querySelector('[data-id=mail-copy-after] .conversation-text'));
      const s=getSelection();s.removeAllRanges();s.addRange(range);return s.toString();
    })()""")
    assert all(text in selected for text in ['MAIL_BEGIN','Mail subject','MAIL_END'])
    assert not {'S','R'}.intersection(selected.splitlines()), selected


def test_mail_recipients_adapt_to_width_and_preserve_sender(phone):
    client, js, wait, state = phone
    names = ['RecipientAlpha','RecipientBeta','RecipientGamma','RecipientDelta',
             'RecipientEpsilon','RecipientZeta','RecipientEta','UnregisteredPeer']
    state['snapshot']['agents'].extend(dict(name=n,provider='anthropic',model='claude-opus-5-5') for n in names[:-1])
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('RecipientEta')!==null")
    for count in [1,3,8]:
        state['events'].append(dict(id='adaptive-'+str(count),kind='mail',role='assistant',text='',ts='2026-01-01T08:45:00Z',mail=[dict(
            direction='sent',sender='SampleAgent',recipients=names[:count],importance='normal',
            subject='Recipients '+str(count),body='Recorded body',coverage='request',truncated=False)]))
    wait("document.querySelector('[data-id=adaptive-8]')!==null",8)
    assert js("document.querySelector('[data-id=adaptive-3] .conversation-mail-recipients')!==null")
    for width in [1200,600,360,1200]:
        client.call('Emulation.setDeviceMetricsOverride',width=width,height=844,deviceScaleFactor=2,mobile=True)
        mode = 'wrap' if width==360 else 'names'
        wait("document.querySelector('[data-id=adaptive-3] .conversation-mail-recipients').dataset.mode==='"+mode+"'")
        assert js("document.querySelector('[data-id=adaptive-1] .conversation-mail-recipients').dataset.mode==='single'")
        if width!=360:
            assert js("(()=>{const c=document.querySelector('[data-id=adaptive-3]'),r=c.querySelector('.conversation-mail-recipients').getBoundingClientRect(),s=c.querySelector('.conversation-mail-route').getBoundingClientRect();return Math.abs(r.top-s.top)<8})()")
        assert js("""[...document.querySelectorAll('[data-id^=adaptive-] .conversation-mail')].every(card=>{
          const label=card.querySelector('.conversation-mail-sender .conversation-mail-peer-name');
          return card.scrollWidth<=card.clientWidth+1&&label.scrollWidth<=label.clientWidth+1;
        })""")
        assert js("document.querySelector('[data-id=adaptive-8] .conversation-mail-recipients').getAttribute('aria-label').includes('UnregisteredPeer')")
        assert js("document.querySelector('[data-id=adaptive-8] .conversation-mail-recipients').title.includes('RecipientAlpha')")
        assert js("""[...document.querySelectorAll('[data-id^=adaptive-] .conversation-mail-recipients .conversation-mail-peer-name')].every(name=>getComputedStyle(name).display!=='none')""")
        if width==360:
            assert js("""(()=>{const c=document.querySelector('[data-id=adaptive-8]'),r=c.querySelector('.conversation-mail-recipients'),
              peers=[...r.querySelectorAll('.conversation-mail-peer')],box=c.getBoundingClientRect();
              return r.dataset.mode==='wrap'&&peers.length===8&&c.querySelector('.conversation-mail-more')===null&&
                peers.every(p=>{const b=p.getBoundingClientRect();return b.left>=box.left-1&&b.right<=box.right+1})&&
                r.getBoundingClientRect().top>=c.querySelector('.conversation-mail-route').getBoundingClientRect().bottom-1;})()""")


def test_mail_recipient_names_wrap_at_narrow_width_and_large_text(phone):
    client, js, wait, state = phone
    names=['RecipientWithAnUnusuallyLongNameAlpha','RecipientWithAnUnusuallyLongNameBeta','RecipientWithAnUnusuallyLongNameGamma']
    pair=['RecipientAlpha','RecipientBeta']
    state['snapshot']['agents'].extend(dict(name=n,provider='anthropic',model='claude-opus-5-5') for n in names+pair)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.forName('RecipientWithAnUnusuallyLongNameGamma')!==null&&OrreryMobileProfile.forName('RecipientBeta')!==null")
    client.call('Emulation.setDeviceMetricsOverride',width=360,height=844,deviceScaleFactor=2,mobile=True)
    def add(prefix):
        for count in [2,3]:
            state['events'].append(dict(id=prefix+'-'+str(count),kind='mail',role='assistant',text='',ts='2026-01-01T08:45:00Z',mail=[dict(
                direction='sent',sender='SampleAgent',recipients=names[:count],importance='normal',
                subject='Recipients '+str(count),body='Recorded body',coverage='request',truncated=False)]))
    def check(prefix,allow_ellipsis):
        for count in [2,3]:
            value=js("""(()=>{const c=document.querySelector('[data-id=PREFIX-COUNT]'),r=c.querySelector('.conversation-mail-recipients'),
              peers=[...r.querySelectorAll('.conversation-mail-peer')],box=c.getBoundingClientRect(),time=c.querySelector('.conversation-mail-time');
              const names=peers.map(p=>p.querySelector('.conversation-mail-peer-name'));
              return {mode:r.dataset.mode,text:names.map(n=>n.textContent),
                visible:peers.every(p=>getComputedStyle(p.querySelector('.conversation-mail-peer-name')).display!=='none'),
                whole:names.every(n=>n.scrollWidth<=n.clientWidth+1),
                ellipsis:names.every((n,i)=>n.scrollWidth<=n.clientWidth+1||(getComputedStyle(n).textOverflow==='ellipsis'&&peers[i].title===n.textContent)),
                truncated:names.some(n=>n.scrollWidth>n.clientWidth+1),
                contained:peers.every(p=>{const b=p.getBoundingClientRect();return b.left>=box.left-1&&b.right<=box.right+1})&&c.scrollWidth<=c.clientWidth+1,
                wrapped:r.getBoundingClientRect().top>=c.querySelector('.conversation-mail-route').getBoundingClientRect().bottom-1,
                timeOnSenderLine:!time||time.getBoundingClientRect().top<r.getBoundingClientRect().top};})()""".replace('PREFIX',prefix).replace('COUNT',str(count)))
            assert value['mode']=='wrap',value
            assert value['text']==names[:count],value
            assert value['visible'] and value['contained'] and value['wrapped'] and value['timeOnSenderLine'],value
            assert value['ellipsis'] and (allow_ellipsis or not value['truncated']),value
    add('long-names')
    wait("document.querySelector('[data-id=long-names-3]')!==null",8)
    wait("document.querySelector('[data-id=long-names-3] .conversation-mail-recipients').dataset.mode==='wrap'")
    check('long-names',False)
    state['events'].append(dict(id='wrapped-pair',kind='mail',role='assistant',text='',ts='2026-01-01T08:45:00Z',mail=[dict(
        direction='sent',sender='SampleAgent',recipients=pair,importance='normal',
        subject='Two recipients on one wrapped row',body='Recorded body',coverage='request',truncated=False)]))
    wait("document.querySelector('[data-id=wrapped-pair]')!==null",8)
    wait("document.querySelector('[data-id=wrapped-pair] .conversation-mail-recipients').dataset.mode==='wrap'")
    assert js("(()=>{const c=document.querySelector('[data-id=wrapped-pair]'),r=c.querySelector('.conversation-mail-recipients'),peers=[...r.querySelectorAll('.conversation-mail-peer')],top=peers[0].getBoundingClientRect().top;return peers.length===2&&peers.every(p=>Math.abs(p.getBoundingClientRect().top-top)<1)&&r.getBoundingClientRect().top>=c.querySelector('.conversation-mail-route').getBoundingClientRect().bottom-1})()")
    # A larger browser text setting scales the mail type without widening the phone.
    js("""(()=>{const css=document.createElement('style');
      css.textContent='.conversation-mail-head,.conversation-mail-peer{font-size:14.3px}.conversation-mail-peer.is-counterpart{font-size:16.9px}.conversation-mail-time{font-size:11.7px}.conversation-mail-arrow,.conversation-mail-chevron{font-size:13px}';
      document.head.append(css);})()""")
    add('large-text')
    wait("document.querySelector('[data-id=large-text-3]')!==null",8)
    wait("document.querySelector('[data-id=large-text-3] .conversation-mail-recipients').dataset.mode==='wrap'")
    check('large-text',True)
    assert js("""(()=>{const c=document.querySelector('[data-id=large-text-3]'),ns=[...c.querySelectorAll('.conversation-mail-peer-name')];return ns.some(n=>n.scrollWidth>n.clientWidth+1)})()""")


def test_compact_record_stays_a_short_activity_line(phone):
    _, js, wait, state=phone
    state['events'].append(dict(id='compact',kind='tool',role='assistant',text='Context compacted',ts=''))
    wait("document.querySelector('[data-id=compact]')!==null",8)
    assert js("document.querySelector('[data-id=compact]').classList.contains('conversation-tool')")
    assert js("document.querySelector('[data-id=compact] .conversation-speaker-name')===null")


@pytest.mark.parametrize('provider,elapsed', [
    ('claude', '12s'), ('codex', '2m 03s'), ('dsh', '7s'), ('dsh', '1m 3s'),
    ('hermes', '9s'), ('hermes', ''),
])
def test_mobile_compaction_observation_and_record(phone, provider, elapsed):
    import base64
    import os
    from pathlib import Path
    from dashboard.mobile_history import project_page
    from dashboard.mobile_projection import project_agent
    from test_mobile_steps import fixtures, raw

    client, js, wait, state = phone
    sequence = fixtures(provider)[:3] if provider in {'claude', 'codex'} else [
        {**raw('prompt', 'text', 'user'), 'text': 'Please keep the main findings.'}]

    def set_record():
        state.update(provider=provider, events=project_page(dict(
            ok=True, provider=provider, events=sequence))[0])

    def refresh():
        js("document.dispatchEvent(new Event('visibilitychange'))")

    folder = os.environ.get('MOBILE_COMPACTION_CAPTURE_DIR')

    def capture(stage):
        if folder and elapsed:
            for theme in ('dark', 'light'):
                js("if(document.documentElement.dataset.colorTheme!==" + json.dumps(theme) + ")document.querySelector('#mobile-theme').click()")
                js('document.fonts.ready')
                image = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)['data']
                (Path(folder) / f'{provider}-{elapsed.split()[0]}-{theme}-{stage}.png').write_bytes(base64.b64decode(image))

    roster = state['snapshot']['agents']
    base = {**roster[0], 'work_disp': '41s'}
    if provider in {'dsh', 'hermes'}:
        # Their general activity probe can be unknown during manual compaction.
        base['act_state'] = None
    roster[0] = project_agent({**base, 'reader_phase': 'compacting', 'reader_phase_elapsed': elapsed})
    set_record()
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    refresh()
    label = """[...document.querySelectorAll('.conversation-activity, .conversation-steps:not([hidden]) .conversation-steps-heading')]
      .filter(el=>el.textContent.startsWith('Compacting context…'))"""
    wait(label + '.length===1')
    wait("document.querySelector('[data-id=" + sequence[0]['id'] + "]')!==null")
    assert js(label + "[0].className") == 'conversation-activity'
    assert js(label + '[0].textContent') == 'Compacting context…' + (' · '+elapsed if elapsed else '')
    if provider in {'claude', 'codex'}:
        assert js("document.querySelector('.conversation-steps:not([hidden]) .conversation-steps-heading').textContent") == ''
    assert js(label + "[0].getBoundingClientRect().width<=document.querySelector('.conversation-list').clientWidth")
    capture('active')

    # Stale roster data must not continue to advertise compaction.
    if not elapsed:
        state['snapshot']['sources']['agents'] = {**state['snapshot']['sources']['agents'], 'status': 'stale'}
        refresh()
        wait(label + '.length===0')

    finished = {**raw('compacted', 'system', 'system'), 'text': 'Context compacted',
                'detail': 'Earlier context was summarized.'}
    sequence.append(finished)
    if provider == 'claude':
        sequence.extend([
            {**raw('compact-command', 'text', 'user'), 'text':
                '<command-name>/compact</command-name><command-message>compact</command-message><command-args>Keep findings</command-args>'},
            {**raw('compact-output', 'text', 'user'), 'text':
                '<local-command-stdout>\x1b[32mCompacted (ctrl+o to see full summary)\x1b[0m</local-command-stdout>'},
            {**raw('other-output', 'text', 'user'), 'text':
                '<local-command-stdout>\x1b[32mReady\x1b[0m</local-command-stdout><local-command-stderr>\x9b1mWarning\x9b0m</local-command-stderr>'},
        ])
    # A completion must stay visible among adjacent tools.
    sequence.extend([{**raw('next-tool'), 'text': 'Read'}, {**raw('next-tool-2'), 'text': 'Read'}])
    roster[0] = project_agent({**base, 'act_state': 'wait'})
    set_record()
    refresh()
    wait("document.querySelector('[data-id=compacted]')!==null&&"+label+'.length===0')
    assert js("document.querySelector('[data-id=compacted]').innerText") == 'Context compacted'
    assert not js("document.querySelector('[data-id=compacted]').hidden")
    assert js("document.querySelectorAll('.conversation-tool-label').length") >= 3
    if provider == 'claude':
        for element in ('compact-command', 'compact-output'):
            assert js(f"document.querySelector('[data-id={element}]').hidden")
        assert js("[...document.querySelectorAll('[data-id=other-output] code')].map(c=>c.textContent)") == ['Ready', 'Warning']
    capture('record')


@pytest.mark.parametrize('phone', [(390, 844), (360, 800)], indirect=True)
def test_body_uses_at_least_eighty_percent(phone):
    _, js, _, _ = phone
    assert js(AREA) >= 80
    assert js("document.querySelector('#terminal-text')!==null&&document.querySelector('.reader-compose-toggle')===null")


def test_bar_composer_and_guarded_send(phone):
    _, js, wait, state = phone
    assert js("document.querySelector('.reader-info-toggle')===null")
    js("document.querySelector('#terminal-text').focus()")
    wait("document.activeElement.id==='terminal-text'")
    js("document.querySelector('#terminal-sheet').dispatchEvent(new Event('cancel',{cancelable:true}))")
    assert js("document.activeElement.id==='terminal-sheet'&&document.querySelector('#terminal-text')!==null")
    js("document.querySelector('#terminal-text').focus();const f=document.querySelector('#terminal-text');f.value='Please continue';f.dispatchEvent(new Event('input',{bubbles:true}))")
    wait("document.querySelector('#terminal-review').disabled===false")
    js("document.querySelector('#terminal-review').click()")
    wait("document.querySelector('.reader-receipt.accepted strong')?.textContent==='Sent to terminal'")
    assert not js("!!document.querySelector('.reader-review')")
    assert [body['text'] for op,body in state['calls'] if op=='prepare']==['Please continue']
    assert sum(op == 'commit' for op, _ in state['calls']) == 1


def test_empty_input_is_a_stop_only_while_the_selected_turn_runs(phone):
    _, js, wait, state = phone
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-text')!==null&&document.querySelector('#terminal-output')!==null")
    # The fixture roster reports a fresh running turn, so an empty input shows
    # the icon-only stop in the send button's place.
    wait("document.querySelector('#terminal-stop').hidden===false")
    assert js("document.querySelector('#terminal-review').hidden===true")
    assert js("document.querySelector('#terminal-stop').textContent.trim()===''")
    assert js("document.querySelector('#terminal-stop').title") == 'Stop'
    assert js("document.querySelector('#terminal-stop').getAttribute('aria-label')") == 'Stop'
    assert js("document.querySelector('#terminal-stop .reader-stop-square').getBoundingClientRect().width") > 8
    assert js("document.querySelector('#terminal-stop').getBoundingClientRect().width") == 44

    # One press is one interrupt, carrying the same verified pane revision.
    js("const b=document.querySelector('#terminal-stop');b.click();b.click()")
    wait("document.querySelector('.terminal-message')?.textContent==='Interrupted'")
    interrupts = [body for op, body in state['calls'] if op == 'interrupt']
    assert len(interrupts) == 1
    assert set(interrupts[0]) == {'epoch', 'choice', 'revision'}
    assert interrupts[0]['revision'] == 'fixture-revision'
    assert interrupts[0]['choice'] == 'fixture-choice'

    # Typing brings the send button back; clearing the input brings the stop.
    js("(()=>{const f=document.querySelector('#terminal-text');f.value='Next task';f.dispatchEvent(new Event('input',{bubbles:true}))})()")
    assert js("document.querySelector('#terminal-stop').hidden===true")
    assert js("document.querySelector('#terminal-review').hidden===false")
    js("(()=>{const f=document.querySelector('#terminal-text');f.value='';f.dispatchEvent(new Event('input',{bubbles:true}))})()")
    wait("document.querySelector('#terminal-stop').hidden===false")

    # A turn that finishes returns the button to send on the next observation.
    state['snapshot']['agents'][0].update(act_state='wait')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('#terminal-stop').hidden===true")
    assert js("document.querySelector('#terminal-review').hidden===false")


def test_markdown_copy_safe_links_and_shell(phone):
    _, js, wait, state = phone
    assert js("document.querySelector('[data-id=result] strong').textContent==='Benchmark result'")
    assert js("document.querySelectorAll('[data-id=result] table tr').length===4")
    js("window.__copied='';Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async t=>{window.__copied=t}}});document.querySelector('.conversation-code-copy').click()")
    wait("window.__copied.includes('python bench.py')")
    state['events'].extend([
        dict(id='markup', kind='text', role='assistant', text='# Heading\n\n- **one**\n- two\n\n[bad](javascript:alert(1)) <img src=x onerror=alert(1)> [safe](https://example.test/path)', ts=''),
        dict(id='shell-input', kind='text', role='user', text='<bash-input>printf &gt; file</bash-input>', ts=''),
        dict(id='shell-out', kind='text', role='user', text='<bash-stdout>done</bash-stdout><bash-stderr></bash-stderr>', ts='')])
    wait("document.querySelector('[data-id=markup]')!==null", 8)
    assert js("document.querySelector('[data-id=markup] h1').textContent==='Heading'")
    assert js("document.querySelectorAll('[data-id=markup] li').length===2")
    # The speaker's portrait stays an image until its request fails; the message itself must add none.
    assert js("document.querySelector('[data-id=markup] img:not(.face>img)')===null&&document.querySelector('[data-id=markup] a').protocol==='https:'")
    assert js("document.querySelectorAll('.conversation-shell').length===1&&document.querySelector('.conversation-shell').innerText.includes('SHELL')&&document.querySelector('.conversation-shell').innerText.includes('done')")


def test_markdown_table_copy_status_leaves_the_line_and_border_uncovered(phone):
    _, js, wait, state = phone
    state['events'].append(dict(id='table-status', kind='text', role='assistant', ts='',
                                text='**Before the table**\n\n| Name | Value |\n|---|---|\n| Cache | 512 |'))
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('.reader-fullscreen [data-id=table-status] th')")
    js("""document.querySelector('[data-id=table-status] strong').scrollIntoView({block:'center'});
        Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{}}});""")
    layout = """(() => {
        const row = document.querySelector('[data-id=table-status]');
        const line = row.querySelector('strong');
        const cell = row.querySelector('th');
        const status = row.querySelector('.conversation-table > .conversation-status');
        const style = getComputedStyle(status);
        const label = line.getBoundingClientRect(), corner = cell.getBoundingClientRect();
        const cellStyle = getComputedStyle(cell);
        return {
            paddingTop: style.paddingTop,
            position: style.position,
            clip: style.clipPath,
            lineUncovered: document.elementFromPoint(label.left + 1, (label.top + label.bottom) / 2) === line,
            borderUncovered: cellStyle.borderTopWidth === '1px' && cellStyle.borderLeftWidth === '1px' &&
                document.elementFromPoint(corner.left + 1, corner.top + 1) === cell,
        };
    })()"""
    expected = dict(paddingTop='0px', position='absolute', clip='inset(50%)',
                    lineUncovered=True, borderUncovered=True)
    assert js(layout) == expected

    js("document.querySelector('[data-id=table-status] .conversation-table-copy').click()")
    wait("document.querySelector('[data-id=table-status] [role=status]').textContent==='Markdown copied'")
    assert js(layout) == expected

    js("document.querySelector('#terminal-sheet > .terminal-message').textContent='Terminal notice'")
    assert js(layout)['paddingTop'] == '0px'


def test_errors_remain_visible_without_opening_composer(phone):
    _, js, wait, state = phone
    state['error'] = 'history_unconfirmed'
    wait("document.querySelector('.conversation-status').innerText.includes('not verified')", 8)
    assert js("document.querySelector('.conversation-status').getBoundingClientRect().height>0")
    state['preview_error'] = True
    wait("document.querySelector('.terminal-message').innerText.includes('Preview unavailable')", 8)
    assert js("document.querySelector('.terminal-message').getBoundingClientRect().height>0")
    assert js("document.querySelector('.terminal-message').getBoundingClientRect().bottom<=document.querySelector('.conversation-status').getBoundingClientRect().top+1")


def test_close_and_back(phone):
    _, js, wait, _ = phone
    js("document.querySelector('.terminal-close').click()")
    wait("!document.querySelector('#terminal-sheet').open")
    wait("history.state?.orreryConversation!==true")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-sheet').open")
    js('history.back()')
    wait("!document.querySelector('#terminal-sheet').open")


def test_visual_viewport_keeps_the_composer_above_the_keyboard(phone):
    _, js, wait, _ = phone
    js("document.querySelector('#terminal-text').focus();Object.defineProperty(visualViewport,'height',{configurable:true,value:460});Object.defineProperty(visualViewport,'offsetTop',{configurable:true,value:24});visualViewport.dispatchEvent(new Event('resize'))")
    assert js("(()=>{const s=document.querySelector('#terminal-sheet').getBoundingClientRect(),f=document.querySelector('#terminal-text').getBoundingClientRect();return Math.abs(s.top-24)<1&&Math.abs(s.bottom-484)<1&&f.top>=24&&f.bottom<=484;})()")
    js("document.querySelector('#terminal-sheet').dispatchEvent(new Event('cancel',{cancelable:true}))")
    wait("document.activeElement.id==='terminal-sheet'")


def test_preview_back_and_escape_peel_the_front_layer(phone):
    _, js, wait, state = phone
    state['events'].append(dict(id='file', kind='tool', role='assistant', text='Read', files=[dict(ref='a'*32, kind='file', label='notes.txt')], ts=''))
    wait("document.querySelector('.previewable')!==null", 8)
    js("document.querySelector('.previewable').click()")
    wait("document.querySelector('pre.conversation-preview-text')?.textContent==='File contents'")
    assert js("document.querySelector('.conversation-preview-toggle')===null")
    js('history.back()')
    wait("document.querySelector('.conversation-preview')===null")
    assert js("document.querySelector('#terminal-sheet').open")
    js("document.querySelector('#terminal-text').focus()")
    js("document.querySelector('#terminal-sheet').dispatchEvent(new Event('cancel',{cancelable:true}))")
    wait("document.activeElement.id==='terminal-sheet'")
    assert js("document.querySelector('#terminal-sheet').open&&document.querySelector('#terminal-text')!==null")


def test_markdown_file_preview_renders_and_downloads_edited_source(phone):
    _, js, wait, state = phone
    source = (MAIL_MARKDOWN + '\n[Unsafe](javascript:alert%281%29)\n').replace('\n', '\r\n')
    state['file_preview'] = dict(ok=True, kind='text', text=source, truncated=True)
    state['events'].append(dict(id='file', kind='tool', role='assistant', text='Read',
                                files=[dict(ref='a'*32, kind='file', label='notes.MD')], ts=''))
    wait("document.querySelector('.previewable')!==null", 8)
    js("document.querySelector('.previewable').click()")
    wait("document.querySelector('.conversation-preview-markdown')!==null")
    # The path probe unwraps the unavailable local link to plain text.
    wait("!document.querySelector('.conversation-preview-markdown [data-path-candidate]')")
    assert_mail_markdown(js, '.conversation-preview-markdown', probed=True)
    assert js("!document.querySelector('.conversation-preview-markdown a[href^=javascript]')")
    assert js("document.querySelector('.conversation-preview-status').textContent") == 'Showing the start of the file.'

    js("""window.downloads=[]; const createURL=URL.createObjectURL;
          URL.createObjectURL=blob=>{downloads.push({type:blob.type,text:blob.text()});return createURL(blob)};
          document.addEventListener('click',event=>{
            if(event.target.matches('.conversation-preview a[download]')){
              downloads.at(-1).name=event.target.download;event.preventDefault();
            }
          });""")
    save = "document.querySelector('.conversation-preview-save')"
    toggle = "document.querySelector('.conversation-preview-toggle')"
    field = "document.querySelector('.conversation-preview-source')"
    saved = "(async()=>{const {name,type,text}=downloads.at(-1);return [name,type,await text]})()"
    js(f"{save}.click()")
    assert js(saved) == ['notes.MD', 'text/plain;charset=utf-8', source]
    assert js(f"[{toggle}.textContent,{toggle}.title,{toggle}.getAttribute('aria-label')]") == [
        '', 'Edit Markdown source', 'Edit Markdown source']
    js(f"{toggle}.click()")
    assert js(f"{toggle}.getAttribute('aria-label')") == 'Show rendered Markdown'
    assert js(f"{field}.value") == source.replace('\r\n', '\n')
    assert js(f"document.activeElement==={field}")
    edited = '# Updated heading\n\nLiteral <b data-edited>still text</b>.'
    js(f"{field}.value={json.dumps(edited)};{save}.click()")
    assert js(saved) == ['notes.MD', 'text/plain;charset=utf-8', edited]
    js(f"{toggle}.click()")
    assert js("document.querySelector('.conversation-preview-markdown h1').textContent") == 'Updated heading'
    assert js("!document.querySelector('.conversation-preview-markdown [data-edited]')")
    js(f"{toggle}.click()")
    assert js(f"{field}.value") == edited
    assert len([path for path in state['get_calls'] if '/view/conversation/preview?' in path]) == 1


MARKDOWN_FILE_WITH_PROPERTIES = '''---
title: Release notes
tags:
  - docs
  - mobile
---

# Release notes

> [!note] Remember
> Check the ==highlight==.
'''


@pytest.mark.parametrize('reference', [True, False], ids=['with-reference', 'without-reference'])
def test_markdown_file_preview_renders_properties_with_and_without_reference(phone, reference):
    _, js, wait, state = phone
    preview = dict(ok=True, kind='text', text=MARKDOWN_FILE_WITH_PROPERTIES, truncated=False)
    if reference:
        preview['document'] = 'd' * 32
    state['file_preview'] = preview
    state['events'].append(dict(id='properties-file', kind='tool', role='assistant', text='Read',
                                files=[dict(ref='a' * 32, kind='file', label='notes.md')], ts=''))
    js("OrreryMobileConversation.refresh()")
    wait("document.querySelector('.previewable')!==null", 8)
    js("document.querySelector('.previewable').click()")
    wait("document.querySelector('.conversation-preview-markdown')!==null", 8)
    wait("document.querySelector('.conversation-preview-markdown .markdown-properties')!==null")
    assert js("""[...document.querySelectorAll('.conversation-preview-markdown .markdown-property dt')].map(n=>n.textContent)""") == [
        'title', 'tags']
    assert js("document.querySelector('.conversation-preview-markdown .markdown-property dd').textContent") == 'Release notes'
    assert js("""[...document.querySelectorAll('.conversation-preview-markdown .markdown-property-tag')].map(n=>n.textContent)""") == [
        'docs', 'mobile']
    assert js("!document.querySelector('.conversation-preview-markdown .markdown-front-matter')")
    assert js("!!document.querySelector('.conversation-preview-markdown .markdown-callout')")
    assert js("!!document.querySelector('.conversation-preview-markdown .markdown-highlight')")


def test_markdown_reply_leading_front_matter_stays_a_code_block(phone):
    _, js, wait, state = phone
    state['events'].append(dict(id='reply-front-matter', kind='text', role='assistant', ts='',
                                text='---\ntitle: Reply\n---\n\nVisible answer.'))
    js("OrreryMobileConversation.refresh()")
    wait("document.querySelector('[data-id=reply-front-matter] .conversation-text')!==null", 8)
    assert js("document.querySelector('[data-id=reply-front-matter] .markdown-front-matter')!==null")
    assert js("document.querySelector('[data-id=reply-front-matter] .markdown-properties')===null")


@pytest.mark.parametrize('phone', [(393, 852)], indirect=True)
@pytest.mark.parametrize('skew', [-5000, 5000])
def test_pending_mid_turn_attachment_before_seen_tool(phone, skew):
    from dashboard.mobile_history import project_event

    _, js, wait, state = phone
    text = "Check the circled word [image: '/workspace/.orrery-input-images/" + 'a'*32 + ".png']"
    js(f"""window.realNow = Date.now;
        Date.now = () => realNow() + {skew};
        const field = document.querySelector('#terminal-text');
        field.value = {json.dumps(text)};
        field.dispatchEvent(new Event('input'));
        document.querySelector('#terminal-review').click()""")
    wait("!!document.querySelector('.conversation-pending[data-state=accepted]')")
    sent = js("realNow()")

    def stamp(offset):
        return js(f"new Date({sent + offset}).toISOString()")

    state['events'].append(dict(id='compact', kind='tool', role='assistant', text='Context compacted', ts=stamp(-2000)))
    js("OrreryMobileConversation.refresh()")
    wait("!!document.querySelector('[data-id=compact]')")
    # Enqueue and remove are separate queue events. Only the queued_command
    # attachment reaches the phone, with the original prompt timestamp.
    state['events'].append(dict(id='work', kind='tool', role='assistant', text='Reading', ts=stamp(9000)))
    js("OrreryMobileConversation.refresh()")
    wait("!!document.querySelector('[data-id=work]')")
    receipt = dict(kind='text', role='user', text=text, queue_attachment=True)
    for key, offset in [('prior', -3000), ('delivered', 100)]:
        state['events'].insert(-1, project_event(dict(receipt, id=key, ts=stamp(offset))))
        js("OrreryMobileConversation.refresh()")
        wait(f"!!document.querySelector('[data-id={key}]')")
        pending = js("document.querySelector('.conversation-pending')?.textContent")
        if offset < 0:
            assert 'Sent to terminal' in pending
        else:
            assert pending is None


def test_pending_codex_skill_needs_a_new_matching_record(phone):
    _, js, wait, state = phone
    state['provider'] = 'codex'

    def record(key, text):
        state['events'].append(dict(id=key, kind='text', role='user', text=text, ts=''))
        js('OrreryMobileConversation.refresh()')
        wait(f"!!document.querySelector('[data-id={key}]')", 8)

    record('old', '$log 引数')
    js("OrreryMobileConversation.addPending('/log 引数')")
    record('other', '$logout 引数')
    record('args', '$log 別')
    assert js("!!document.querySelector('.conversation-pending')")
    record('fresh', '$log 引数')
    wait("!document.querySelector('.conversation-pending')")


def test_pending_shell_matching_and_dismiss_keep_focus(phone):
    _, js, wait, state = phone
    state['events'].append(dict(id='old-shell', kind='text', role='user', text='<bash-input>echo ok</bash-input>', ts=''))
    wait("document.querySelector('[data-id=old-shell]')!==null", 8)
    js("OrreryMobileConversation.addPending('! echo ok')")
    wait("document.querySelector('.conversation-pending')!==null")
    state['events'].append(dict(id='new-shell', kind='text', role='user', text='<bash-input>echo ok</bash-input>', ts=''))
    wait("document.querySelector('.conversation-pending')===null", 8)
    js("OrreryMobileConversation.addPending('different text');document.querySelector('.conversation-dismiss').focus();document.querySelector('.conversation-dismiss').click()")
    assert js("document.activeElement.classList.contains('conversation-list')")


def test_reply_needed_is_a_small_visible_red_row(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['act_state'] = 'question'
    wait("document.querySelector('.reply-needed')!==null", 20)  # next snapshot: 13 seconds
    assert js("document.querySelector('.reply-needed').textContent==='Reply needed · question'")
    assert js("getComputedStyle(document.querySelector('.reply-needed')).color===getComputedStyle(document.querySelector('.reply-needed'),'::before').color")


def test_reader_display_activity_keeps_raw_state(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    agent.update(act_state='wait', act_disp='work', work_disp='12s')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileAgent.forName('SampleAgent')?.state==='wait'")
    assert js("document.querySelector('.reader-state').title") == 'Working'
    assert js("document.querySelector('.reader-state').dataset.state") == 'work'
    assert not js("document.querySelector('#terminal-stop:not([hidden])')")
    assert js("document.querySelector('.conversation-activity')?.textContent") == 'Working · 12s'
    del agent['act_disp']
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.reader-state').title==='Waiting'")
    assert not js("document.querySelector('.conversation-activity')")


def test_working_shows_only_an_upstream_duration(phone):
    _, js, wait, state = phone
    assert js("document.querySelector('.conversation-activity').textContent==='Working'")
    state['snapshot']['agents'][0]['work_disp'] = '2m05s'
    wait("document.querySelector('.conversation-activity').textContent==='Working · 2m05s'", 20)  # next snapshot: 13 seconds


def test_reader_mail_uses_the_conversation_markdown_and_keeps_links_interactive(phone):
    _, js, wait, state = phone
    state['events'].append(dict(id='markdown-mail', kind='mail', role='assistant', text='', ts='2026-01-01T08:47:00Z',
                               mail=[dict(direction='sent', sender='SampleAgent', recipients=['OtherAgent'],
                                          subject='Fixture subject', body=MAIL_MARKDOWN, coverage='full')]))
    card = '[data-id=markdown-mail] .conversation-mail'
    wait(f"document.querySelector('{card} .conversation-mail-toggle')!==null", 8)
    js(f"document.querySelector('{card} .conversation-mail-toggle').click()")
    assert_mail_markdown(js, card + ' .conversation-mail-body')
    js(f"""(()=>{{const a=document.querySelector('{card} .conversation-mail-body a');
        a.addEventListener('click',event=>event.preventDefault(),{{once:true}});a.click();}})()""")
    assert js(f"document.querySelector('{card}').getAttribute('aria-expanded')==='true'")
    assert js(f"document.querySelector('{card} .conversation-mail-subject').textContent==='Fixture subject'")
    js(f"document.querySelector('{card} .conversation-mail-toggle').click()")
    assert js(f"document.querySelector('{card} .conversation-mail-body').hidden")


@pytest.mark.parametrize('view', ['activity', 'graph'])
def test_mail_detail_fetches_and_displays_body_from_both_views(phone, view):
    _, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
    peer = dict(state['snapshot']['agents'][0], name='OtherAgent')
    state['snapshot']['agents'].append(peer)
    state['snapshot']['graph']['nodes'].append(peer)
    event = dict(key='a'*32, source='SampleAgent', target='OtherAgent', kind='to', event_at=time.time())
    state['mail'] = event
    state['message_body'] = MAIL_MARKDOWN
    state['snapshot']['timeline']['mail'] = [event]
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target='OtherAgent', kind='to', count=1, last_ts=event['event_at'])]
    js("window.__mailErrors=[];addEventListener('unhandledrejection',e=>{__mailErrors.push(String(e.reason));e.preventDefault()});document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('#events .mail-route')!==null")
    if view == 'graph':
        js("document.querySelector('[data-view=graph]').click()")
        wait("document.querySelector('#gsvg .edge-hit[data-kind=comm]')!==null")
        js("document.querySelector('#gsvg .edge-hit[data-kind=comm]').dispatchEvent(new MouseEvent('click',{bubbles:true}))")
        wait("document.querySelector('#pair-sheet').open&&document.querySelector('#pair-events .mail-route')!==null")
        js("document.querySelector('#pair-events .mail-route').click()")
    else:
        js("document.querySelector('[data-view=activity]').click();document.querySelector('#events .mail-route').click()")
    wait("__mailErrors.length>0||document.querySelector('#message-body table')!==null")
    assert js('window.__mailErrors') == []
    # A Mail comet on the graph may ask for the subject of the same event.
    assert [p for p in state['get_calls'] if p.startswith('/view/message?') and 'mode=subject' not in p] == [
        '/view/message?window=day&event=' + event['key']]
    assert js("document.querySelector('#message-sheet').open&&document.querySelector('#message-subject').textContent==='Fixture subject'")
    assert_mail_markdown(js, '#message-body')
    assert js("history.state?.orreryConversation!==true")


@pytest.mark.parametrize(('operation', 'outcome'), [('prepare', 'accepted'), ('commit', 'accepted'), ('commit', 'unknown')])
def test_pending_send_cannot_change_pane_or_discard_its_receipt(phone, operation, outcome):
    _, js, wait, state = phone
    open_with_two_panes(phone)
    js("document.querySelector('#terminal-text').focus();window.__oldPaneAction=document.querySelector('.reader-composer .terminal-pane-button').onclick")
    js("window.__realFetch=fetch;window.__release=null;window.fetch=async(...args)=>{const response=await __realFetch(...args);if(String(args[0]).endsWith('/'+" + json.dumps(operation) + "))return new Promise((resolve,reject)=>{__release=()=>" + ("reject(Error('Fixture response lost'))" if outcome == 'unknown' else "resolve(response)") + "});return response};const field=document.querySelector('#terminal-text');field.value='/One fixture action';field.dispatchEvent(new Event('input',{bubbles:true}))")
    wait("document.querySelector('#terminal-review').disabled===false")
    js("document.querySelector('#terminal-review').click()")
    wait('window.__release!==null')
    before = list(state['calls'])
    assert js("[...document.querySelectorAll('.terminal-pane-button')].every(b=>b.disabled)")
    assert js("[...document.querySelectorAll('.reader-bar [aria-pressed]')].every(b=>b.disabled)")
    if operation == 'prepare':
        assert js("document.querySelector('.reader-composer .terminal-pane-button').disabled")
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    # A callback retained from before the operation must obey the same guard.
    js("__oldPaneAction();OrreryMobileTerminal.open('OtherAgent')")
    assert state['calls'] == before
    js('window.__release();void 0')
    wait("!!document.querySelector('.reader-receipt.'+"+json.dumps(outcome)+")")
    assert state['draft']=='/One fixture action'
    assert sum(op == 'commit' for op, _ in state['calls']) == 1
    assert not any(op == 'cancel' for op, _ in state['calls'])
    if outcome == 'unknown':
        state['targets'][0]['revision']='changed-revision'
        wait("document.querySelector('.terminal-message').innerText==='Pane could not be verified. Check receipt before writing again.'",8)
        assert js("document.querySelector('.reader-receipt.unknown')!==null&&document.querySelector('#terminal-text').readOnly&&document.querySelector('.reader-input-target').disabled")
        js('__oldPaneAction()')
        assert not any(op=='cancel' for op,_ in state['calls'])
        js("[...document.querySelectorAll('button')].find(b=>b.textContent==='Check receipt').click()")
        wait("document.querySelector('#terminal-sheet').innerText.includes('Receipt unavailable')")
        assert next(p for op, p in state['calls'] if op == 'status')['intent'] == 'fixture-intent'
        assert sum(op == 'commit' for op, _ in state['calls']) == 1


@pytest.mark.parametrize('initial_tab', ['Conversation', 'Terminal'])
def test_one_tap_send_returns_to_conversation_tail(phone, initial_tab):
    _, js, wait, state = phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    if initial_tab == 'Terminal':
        js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    assert js("document.querySelector('.reader-input-target')===null")
    assert not js("document.querySelector('.reader-input-bar').innerText.includes('SampleAgent')")
    js("document.querySelector('#terminal-text').focus();const field=document.querySelector('#terminal-text');field.value='/A fixture reply';field.dispatchEvent(new Event('input',{bubbles:true}))")
    wait("document.querySelector('#terminal-review').disabled===false")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")
    assert js("document.querySelector('.conversation-list')?.isConnected===true&&document.querySelector('#terminal-output')===null&&document.querySelector('.reader-input-bar')!==null")
    assert js("document.querySelector('.conversation-pending').innerText.includes('/A fixture reply')")
    assert js("document.querySelector('.reader-compose-toggle')===null&&document.querySelector('#terminal-text').value===''")
    assert sum(op == 'commit' for op, _ in state['calls']) == 1
    # A deliberate switch after receipt keeps the new Terminal reading layout.
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    assert js("document.querySelector('.reader-receipt')!==null&&document.querySelector('#terminal-sheet>.terminal-actions')===null")


@pytest.mark.parametrize('phone', [(390, 844), (360, 800)], indirect=True)
def test_bar_has_large_touch_targets_without_info_and_tabs_open_by_touch(phone):
    client, js, wait, _ = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True, maxTouchPoints=1)
    sizes = js("[...document.querySelectorAll('.reader-bar>button')].map(b=>{const r=b.getBoundingClientRect();return {width:r.width,height:r.height}})")
    min_width = 40 if js("matchMedia('(width < 380px)').matches") else 44
    assert all(r['width'] >= min_width and r['height'] >= 44 for r in sizes), sizes
    assert js("document.querySelector('.reader-info-toggle')===null")
    assert len(sizes) == 3
    assert js("!document.querySelector('.reader-tools').offsetWidth")

    def touch(selector):
        point = js("(()=>{const r=document.querySelector('"+selector+"').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(**point, radiusX=10, radiusY=10, force=1)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

    for tab in ('terminal','conversation'):
        touch('.reader-more')
        selector = '.reader-tools:popover-open [data-tab='+tab+']'
        wait("document.querySelector('"+selector+"')?.offsetWidth>=44")
        touch(selector)
        wait("document.querySelector('.reader-tools [data-tab="+tab+"]')?.getAttribute('aria-pressed')==='true'")


@pytest.mark.parametrize('phone', [(390, 844), (360, 800)], indirect=True)
def test_terminal_fills_the_screen_with_tail_at_the_bottom_and_notes_below(phone):
    _, js, wait, _ = phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent.includes('Generated terminal tail')===true")
    assert js("(()=>{const r=document.querySelector('#terminal-output').getBoundingClientRect();return r.height>=innerHeight*.75;})()")
    assert js("getComputedStyle(document.querySelector('.terminal-preview-head')).display==='none'&&getComputedStyle(document.querySelector('.terminal-observed')).display==='none'")
    assert js("(()=>{const pre=document.querySelector('#terminal-output'),range=document.createRange();range.selectNodeContents(pre);const text=range.getBoundingClientRect(),box=pre.getBoundingClientRect();return text.bottom<=box.bottom+1&&box.bottom-text.bottom<12;})()")
    assert js("document.querySelector('.reader-terminal-meta').innerText.includes('120 lines')&&document.querySelector('.reader-terminal-meta').innerText.includes('Shown')")


def test_terminal_long_output_pauses_while_reading_and_failures_stay_visible(phone):
    _, js, wait, state = phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    old = 'X'*180 + '\n' + '\n'.join('fixture line '+str(i) for i in range(40))
    new = '\n'.join('fixture line '+str(i) for i in range(100, 140))
    state['preview_text'] = old
    wait("document.querySelector('#terminal-output').textContent.includes('fixture line 39')", 8)
    assert js("document.querySelector('#terminal-output').scrollWidth<=document.querySelector('#terminal-output').clientWidth+1")
    js("{const pre=document.querySelector('#terminal-output');pre.scrollTop=0;pre.dispatchEvent(new Event('scroll'))}")
    state['preview_text'] = new
    wait("document.querySelector('.reader-terminal-state').textContent==='New output · paused'", 8)
    assert js("document.querySelector('#terminal-output').textContent") == old
    js("{const pre=document.querySelector('#terminal-output');pre.scrollTop=pre.scrollHeight;pre.dispatchEvent(new Event('scroll'))}")
    wait("document.querySelector('#terminal-output').textContent.includes('fixture line 139')")
    state['preview_error'] = True
    wait("document.querySelector('.terminal-message').textContent.includes('Preview unavailable')", 8)
    assert js("document.querySelector('.terminal-message').getBoundingClientRect().height>0")


@pytest.mark.parametrize('phone', [(390,844), (430,932)], indirect=True)
@pytest.mark.parametrize('provider', ['Claude', 'Codex'])
def test_expanded_terminal_tail_fills_phone_and_retains_all_120_lines(phone, provider):
    client, js, wait, state = phone
    lines = [f'{i:03d} {provider} · 計測結果を確認しています。処理は正常に完了しました。' for i in range(120)]
    text = '\n'.join(lines)
    assert 6144 < len(text.encode()) <= 12288
    state['preview_text'] = text
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent.startsWith('000')===true")
    assert js("document.querySelector('#terminal-output').textContent") == text
    got = js("""(()=>{const p=document.querySelector('#terminal-output'),r=p.getBoundingClientRect();
        const bar=document.querySelector('.reader-bar').getBoundingClientRect();
        const meta=document.querySelector('.reader-terminal-meta').getBoundingClientRect();
        const input=document.querySelector('.reader-input-bar').getBoundingClientRect();
        return {top:r.top,bar:bar.bottom,bottom:r.bottom,metaTop:meta.top,metaBottom:meta.bottom,
                inputTop:input.top,height:r.height,scroll:p.scrollHeight,at:p.scrollTop};
    })()""")
    # The tail and its metadata fill the space between the header and input
    # dock, whose heights depend on the viewport and displayed controls.
    assert -1 <= got['top'] - got['bar'] <= 16, got
    assert abs(got['bottom'] - got['metaTop']) <= 1, got
    assert -1 <= got['inputTop'] - got['metaBottom'] <= 16, got
    assert got['scroll'] > got['height']
    assert abs(got['scroll'] - got['height'] - got['at']) <= 2


def test_older_preview_limits_are_reported_accurately_below_terminal(phone):
    client, js, wait, state = phone
    state.update(preview_lines=40, preview_bytes=6144, preview_text="Legacy preview fixture")
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent==='Legacy preview fixture'")
    assert js("document.querySelector('.reader-terminal-meta').innerText.includes('40 lines · up to 6 KiB')")


def touch_swipe(client, start, end):
    client.call('Emulation.setTouchEmulationEnabled', enabled=True, maxTouchPoints=1)
    point=lambda x,y:dict(x=x,y=y,radiusX=6,radiusY=6,force=1,id=0)
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[point(*start)])
    for step in range(1,7):
        time.sleep(.025)
        x=start[0]+(end[0]-start[0])*step/6
        y=start[1]+(end[1]-start[1])*step/6
        client.call('Input.dispatchTouchEvent',type='touchMove',touchPoints=[point(x,y)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])


def synthetic_swipe(js, selector, start=(280,400), end=(90,404)):
    return js("""(()=>{const node=document.querySelector(SELECTOR),start=START,end=END,cancelled=[];
      const touch=p=>new Touch({identifier:7,target:node,clientX:p[0],clientY:p[1]});
      for(const [type,p]of [['touchstart',start],['touchmove',end],['touchend',end]]){
       const t=touch(p);cancelled.push(!node.dispatchEvent(new TouchEvent(type,{bubbles:true,cancelable:true,touches:type==='touchend'?[]:[t],changedTouches:[t]}))); 
      }return cancelled;})()""".replace('SELECTOR',json.dumps(selector)).replace('START',json.dumps(start)).replace('END',json.dumps(end)))


def test_terminal_wrap_keeps_indentation_and_clips_only_rules(phone):
    _,js,wait,state=phone
    line='    artifacts/mobile-reader/'+ 'android-preview-results/'*8 + 'report.json'
    content='\n'.join(['Earlier output '+str(i) for i in range(40)]+['日本語の長い説明を最後まで読めるように折り返します。'*8,line,'─'*100,'━'*100,'═'*100,'<b>literal text</b>'])
    state['preview_text']=content
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait('document.querySelector("#terminal-output").textContent==='+json.dumps(content),8)
    got=js("""(()=>{const p=document.querySelector('#terminal-output'),lines=[...p.querySelectorAll('.terminal-output-line')],path=lines.find(n=>n.textContent.startsWith('    artifacts/'));if(!path)return {lines:0};const text=path.firstChild,r=document.createRange();r.setStart(text,4);r.setEnd(text,5);const first=r.getBoundingClientRect();let next=null;for(let i=5;i<text.length;i++){r.setStart(text,i);r.setEnd(text,i+1);const b=r.getBoundingClientRect();if(b.top>first.top+1){next={left:b.left,top:b.top};break;}}return {lines:lines.length,width:p.clientWidth,scroll:p.scrollWidth,first:{left:first.left,top:first.top},next,rules:[...p.querySelectorAll('.terminal-output-rule')].map(n=>({height:n.getBoundingClientRect().height,width:n.clientWidth,scroll:n.scrollWidth})),html:p.querySelector('b')!==null}})()""")
    assert got['lines']==46,got
    assert got['scroll']<=got['width']+1,got
    assert got['next'] and abs(got['next']['left']-got['first']['left'])<=1,got
    assert all(r['height']<21 and r['scroll']>r['width'] for r in got['rules']),got
    assert got['html'] is False
    # A held snapshot keeps its exact text and character geometry after a poll.
    js("(()=>{const p=document.querySelector('#terminal-output');p.scrollTop=40;p.dispatchEvent(new Event('scroll'))})()")
    before=js("document.querySelector('#terminal-output').scrollTop")
    state['preview_text']=content+'\nNew terminal output'
    wait("document.querySelector('.terminal-stream').textContent==='New output · paused'",8)
    assert js("document.querySelector('#terminal-output').textContent")==content
    assert abs(js("document.querySelector('#terminal-output').scrollTop")-before)<=1
    js("(()=>{const p=document.querySelector('#terminal-output');p.scrollTop=p.scrollHeight;p.dispatchEvent(new Event('scroll'))})()")
    wait("document.querySelector('#terminal-output').textContent.endsWith('New terminal output')")
    assert js("(()=>{const p=document.querySelector('#terminal-output');return p.scrollHeight-p.clientHeight-p.scrollTop<=2})()")


def test_real_touch_swipes_switch_between_conversation_and_terminal(phone):
    client,js,wait,_=phone
    y=js("(()=>{const r=document.querySelector('[data-id=question] .conversation-text').getBoundingClientRect();return (r.top+r.bottom)/2})()")
    touch_swipe(client,(285,y),(95,y+4))
    wait("document.querySelector('.reader-bar [aria-label=Terminal]').getAttribute('aria-pressed')==='true'")
    touch_swipe(client,(95,410),(285,414))
    wait("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")


def test_real_touch_still_scrolls_wide_code_sideways(phone):
    client,js,_,_=phone
    y=js("""(()=>{const pre=document.querySelector('.conversation-code pre');pre.textContent='very_long_command_'+'x'.repeat(300);
      pre.scrollIntoView({block:'center'});const r=pre.getBoundingClientRect();return (r.top+r.bottom)/2})()""")
    touch_swipe(client,(300,y),(120,y+2))
    time.sleep(.3)
    assert js("document.querySelector('.conversation-code pre').scrollLeft")>100
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')")=='true'


@pytest.mark.parametrize('kind',['vertical','short','diagonal','left-edge','right-edge','selection','horizontal-code'])
def test_reader_swipe_ignores_other_gestures_and_scrollable_content(phone,kind):
    _,js,_,_=phone
    selector='.conversation-list';start,end=(280,400),(90,404)
    if kind=='vertical':end=(275,550)
    if kind=='short':end=(250,402)
    if kind=='diagonal':end=(160,480)
    if kind=='left-edge':start,end=(8,400),(200,404)
    if kind=='right-edge':start,end=(382,400),(190,404)
    if kind=='selection':js("getSelection().selectAllChildren(document.querySelector('[data-id=question] .conversation-text'))")
    if kind=='horizontal-code':
        selector='.conversation-code pre'
        js("document.querySelector('.conversation-code pre').textContent='very_long_command_'+ 'x'.repeat(300)")
        assert js("document.querySelector('.conversation-code pre').scrollWidth>document.querySelector('.conversation-code pre').clientWidth")
    assert not any(synthetic_swipe(js,selector,start,end))
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")


@pytest.mark.parametrize('panel',['composer','preparing','sending'])
def test_reader_swipe_is_blocked_while_editing_preparing_or_sending(phone,panel):
    _,js,wait,state=phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("document.querySelector('#terminal-text').focus()")
    if panel!='composer':
        js("window.__realFetch=fetch;window.__release=null;window.fetch=async(...args)=>{const response=await __realFetch(...args);if(String(args[0]).endsWith('/commit'))return new Promise(resolve=>__release=()=>resolve(response));return response};const f=document.querySelector('#terminal-text');f.value='/Single fixture input';f.dispatchEvent(new Event('input',{bubbles:true}))".replace("/commit","/prepare" if panel=="preparing" else "/commit"))
        wait("document.querySelector('#terminal-review').disabled===false")
        js("document.querySelector('#terminal-review').click()")
        wait('window.__release!==null')
    calls=list(state['calls'])
    assert not any(synthetic_swipe(js,'.conversation-list'))
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")
    assert state['calls']==calls
    if panel!='composer':
        js('window.__release();void 0')
        wait("document.querySelector('.reader-receipt.accepted')!==null")
        assert sum(op=='commit' for op,_ in state['calls'])==1


def test_native_vertical_scroll_and_horizontal_code_scroll_keep_their_gestures(phone):
    client,js,wait,_=phone
    js("(()=>{const p=document.querySelector('.conversation-code pre');p.textContent='command_'+ 'x'.repeat(300);p.scrollIntoView({block:'center'})})()")
    y=js("(()=>{const r=document.querySelector('.conversation-code pre').getBoundingClientRect();return (r.top+r.bottom)/2})()")
    touch_swipe(client,(285,y),(95,y+2))
    wait("document.querySelector('.conversation-code pre').scrollLeft>10")
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")
    js("(()=>{const list=document.querySelector('.conversation-list');for(let i=0;i<60;i++){const p=document.createElement('p');p.textContent='Synthetic scroll fixture '+i;list.append(p)}list.scrollTop=500})()")
    before=js("document.querySelector('.conversation-list').scrollTop")
    touch_swipe(client,(180,350),(183,520))
    wait('document.querySelector(".conversation-list").scrollTop<'+str(before-20))
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")


def test_terminal_metadata_updates_when_the_first_legacy_preview_arrives(phone):
    _,js,wait,state=phone
    js("OrreryMobileTerminal.close()")
    wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
    state.update(preview_text='First legacy preview',preview_lines=40,preview_bytes=6144)
    js("window.__realFetch=fetch;window.__release=null;window.fetch=async(...args)=>{const response=await __realFetch(...args);if(String(args[0]).endsWith('/preview'))return new Promise(resolve=>__release=()=>resolve(response));return response};OrreryMobileTerminal.open('SampleAgent')")
    wait('window.__release!==null')
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click();window.__metaBefore=document.querySelector('.reader-terminal-meta')")
    assert js("!document.querySelector('.reader-terminal-meta').innerText.includes('40 lines')")
    js('window.__release();void 0')
    wait("document.querySelector('#terminal-output').textContent==='First legacy preview'")
    assert js("document.querySelector('.reader-terminal-meta')===window.__metaBefore")
    assert js("document.querySelector('.reader-terminal-meta').innerText.includes('40 lines · up to 6 KiB')")


@pytest.mark.parametrize('phone',[(390,844),(390,640)],indirect=True)
def test_terminal_metadata_keeps_held_snapshot_position_and_pending_update(phone):
    _,js,wait,state=phone
    raw='\n'.join(['    日本語と long/path/to/'+('artifacts/'*10)+str(i) for i in range(35)]+['','\t\ttab indent','─'*120,'<b>literal</b>',''])
    state['preview_text']=raw
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait('document.querySelector("#terminal-output")?.textContent==='+json.dumps(raw),8)
    js("(()=>{const p=document.querySelector('#terminal-output');p.scrollTop=160;p.dispatchEvent(new Event('scroll'));const lines=[...p.querySelectorAll('.terminal-output-line')];window.__heldAnchor=lines.findIndex(n=>n.getBoundingClientRect().top>p.getBoundingClientRect().top+20)})()")
    position="""(()=>{const p=document.querySelector('#terminal-output'),node=p.querySelectorAll('.terminal-output-line')[window.__heldAnchor].firstChild,r=document.createRange();r.setStart(node,20);r.setEnd(node,21);return {text:p.textContent,top:p.scrollTop,character:r.getBoundingClientRect().top,observed:p._preview.observed_at,following:p._scrollView.following,pending:document.querySelector('.reader-terminal-state').textContent}})()"""
    before=js(position)
    assert before['top']==160 and before['following'] is False
    state['preview_text']=raw+'New snapshot text'
    wait("document.querySelector('.reader-terminal-state').textContent==='New output · paused'",8)
    for _ in range(4):
        js("window.dispatchEvent(new Event('resize'))")
        after=js(position)
        assert after['text']==raw
        assert abs(after['top']-before['top'])<=1
        assert abs(after['character']-before['character'])<=1
        assert after['observed']==before['observed']
        assert after['following'] is False
        assert after['pending']=='New output · paused'
    # Resuming remains explicit and must display the pending snapshot at its tail.
    js("(()=>{const p=document.querySelector('#terminal-output');p.scrollTop=p.scrollHeight;p.dispatchEvent(new Event('scroll'))})()")
    wait('document.querySelector("#terminal-output").textContent==='+json.dumps(raw+'New snapshot text'))
    assert js("(()=>{const p=document.querySelector('#terminal-output');return p.scrollHeight-p.clientHeight-p.scrollTop<=2&&document.querySelector('.reader-terminal-state').textContent==='';})()")


def test_legacy_multi_pane_reader_requires_selection_and_can_still_change_panes(phone):
    _,js,wait,state=phone
    assert js("document.querySelector('.reader-info-toggle')===null&&document.querySelector('.reader-info')===null")
    open_with_two_panes(phone)
    assert js("document.querySelector('.reader-input-target').innerText==='Window 0 · pane 0 ⌄'")
    js("document.querySelector('#terminal-text').focus();const field=document.querySelector('#terminal-text');field.value='/Original pane draft';field.dispatchEvent(new Event('input',{bubbles:true}))")
    wait("!document.querySelector('#terminal-review').disabled")
    assert js("document.querySelector('.reader-input-target').matches('button')&&document.querySelector('.reader-input-target').innerText==='Window 0 · pane 0 ⌄'")
    js("document.querySelector('.reader-input-target').click()")
    wait("document.querySelector('.terminal-choices')!==null")
    assert not any(op=='commit' for op,_ in state['calls'])
    js("document.querySelectorAll('.terminal-choices button')[1].click()")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    assert js("document.querySelector('#terminal-text').value===''")
    assert js("(()=>{const b=document.querySelector('.reader-input-target');return b.innerText==='Window 2 · pane 2 ⌄'&&b.getAttribute('aria-label')==='Change pane for SampleAgent · Window 2 · pane 2';})()")
    js("const f=document.querySelector('#terminal-text');f.value='/Input for the second pane';f.dispatchEvent(new Event('input',{bubbles:true}))")
    wait("document.querySelector('#terminal-review')?.disabled===false")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert [p['choice'] for op,p in state['calls'] if op=='prepare']==['fixture-second']


def test_pane_picker_follows_refreshed_catalog_without_resetting_the_draft(phone):
    _,js,wait,state=phone
    wait("document.querySelector('#terminal-review')!==null")
    js("""window.draftField=document.querySelector('#terminal-text');
        draftField.value='Keep this draft on pane zero';draftField.dispatchEvent(new Event('input'));
        window.fixtureHidden=false;
        Object.defineProperty(document,'hidden',{configurable:true,get:()=>fixtureHidden});""")
    assert js("document.querySelector('.reader-input-target')===null")
    for targets, expected in [(two_pane_targets(), "'Window 0 · pane 0 ⌄'"), (two_pane_targets()[:1], 'undefined')]:
        state['targets']=targets
        js("""fixtureHidden=true;document.dispatchEvent(new Event('visibilitychange'));
            fixtureHidden=false;document.dispatchEvent(new Event('visibilitychange'));""")
        wait("document.querySelector('.reader-input-target')?.innerText==="+expected+
             "&&document.querySelector('#terminal-review')?.disabled===false")
        assert js("draftField===document.querySelector('#terminal-text')&&draftField.value==='Keep this draft on pane zero'")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert next(p['choice'] for op,p in state['calls'] if op=='prepare')=='fixture-choice'


def test_terminal_metadata_is_visible_without_an_info_button(phone):
    _,js,wait,_=phone
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent.includes('Generated terminal tail')===true")
    assert js("document.querySelector('.reader-terminal-meta')?.innerText.includes('120 lines · up to 12 KiB')===true")
    assert js("document.querySelector('.reader-terminal-meta').innerText.includes('3s')&&document.querySelector('.reader-terminal-meta').innerText.includes('Shown')")
    assert js("document.querySelector('.reader-terminal-meta').getBoundingClientRect().bottom<=innerHeight")


def test_unselected_pane_shows_guidance_with_disabled_persistent_input(phone):
    client,js,wait,state=phone
    state['targets']=[]
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.reader-input-bar #terminal-text')!==null")
    assert js("document.querySelector('#terminal-text').disabled")
    assert js("document.querySelector('.reader-input-target')===null")
    assert js("document.querySelector('.reader-pane-recovery').innerText==='Refresh panes'&&document.querySelector('#terminal-review').disabled")
    assert js("document.querySelector('.reader-pane-recovery').getBoundingClientRect().bottom<=document.querySelector('#terminal-text').getBoundingClientRect().top")
    assert js("(()=>{const b=[...document.querySelectorAll('.terminal-scroll button')].find(b=>b.textContent==='Refresh panes');return !b||b.getBoundingClientRect().bottom<=document.querySelector('.reader-input-bar').getBoundingClientRect().top;})()")
    assert not any(op in ('prepare','commit') for op,_ in state['calls'])
    state['targets']=[dict(choice='fixture-choice',name='SampleAgent',pane_label='Window 0 · pane 0',revision='fixture-revision')]
    js("document.querySelector('.reader-pane-recovery').click()")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    client.call('Input.dispatchKeyEvent',type='keyDown',key='Escape',code='Escape',windowsVirtualKeyCode=27)
    client.call('Input.dispatchKeyEvent',type='keyUp',key='Escape',code='Escape',windowsVirtualKeyCode=27)
    wait("!document.querySelector('#terminal-sheet').open")


def test_single_preview_failure_keeps_input_available(phone):
    _,js,wait,state=phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("""const fetchTerminal=fetch;window.fetch=async(...args)=>{
      const response=await fetchTerminal(...args);
      if(args[0]==='/view/terminal/preview'&&response.status===503)
        window.failedPreview=performance.now();
      return response;
    };
    const field=document.querySelector('#terminal-text');
    field.value='/Keep this draft';field.dispatchEvent(new Event('input',{bubbles:true}));""")
    wait("!document.querySelector('#terminal-review').disabled")
    state['preview_failures']=1
    wait("window.failedPreview!==undefined")
    js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    assert js("document.querySelector('.terminal-message').textContent===''&&document.querySelector('.reader-pane-recovery')===null")
    assert js("document.querySelector('#terminal-text').value==='/Keep this draft'&&!document.querySelector('#terminal-review').disabled")
    js("document.querySelector('#terminal-review').click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    assert [op for op,_ in state['calls'] if op in {'prepare','commit','cancel'}]==['prepare','commit']


@pytest.mark.parametrize('restart',['relay','cockpit','background','healthy-background','prepare'])
def test_preview_renews_capability_and_pane_after_restart(phone,restart):
    _,js,wait,state=phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("""const fetchTerminal=fetch;window.fetch=async(url,options)=>{
      const response=await fetchTerminal(url,options);
      if(url==='/view/terminal/preview'&&response.ok)
        window.verifiedChoice=JSON.parse(options.body).choice;
      return response;
    };
    const field=document.querySelector('#terminal-text');
    field.value='/Keep this draft';field.dispatchEvent(new Event('input',{bubbles:true}));""")
    wait("!document.querySelector('#terminal-review').disabled")
    background=restart in {'background','healthy-background'}
    if background:
        js("""window.fixtureHidden=true;
        Object.defineProperty(document,'hidden',{configurable:true,get:()=>fixtureHidden});
        document.dispatchEvent(new Event('visibilitychange'));""")
    epoch='fixture-epoch' if restart in {'relay','healthy-background','prepare'} else 'new-epoch'
    state.update(reject_stale_terminal=True, terminal_epoch=epoch,
                 targets=[dict(choice='renewed-choice',name='SampleAgent',pane_label='Window 0 · pane 0',
                               revision='fixture-revision')])
    if restart=='healthy-background':
        state['receipt_state']='prepared'
    if background:
        js("fixtureHidden=false;document.dispatchEvent(new Event('visibilitychange'))")
    if restart=='prepare':
        js("document.querySelector('#terminal-review').click()")
    wait("window.verifiedChoice==='renewed-choice'",12)
    assert state['get_calls'].count('/view/terminal')>=3
    assert not any(op=='commit' for op,_ in state['calls'])
    wait("document.querySelector('#terminal-review')?.disabled===false",12)
    assert js("document.querySelector('#terminal-text').value==='/Keep this draft'")
    if restart=='prepare':
        assert [p['choice'] for op,p in state['calls'] if op=='prepare']==['fixture-choice']
    js("document.querySelector('#terminal-review').click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    assert [payload['epoch'] for op,payload in state['calls'] if op=='commit']==[epoch]


def test_metadata_shrink_cannot_release_paused_near_tail(phone):
    client,js,wait,state=phone
    raw='\n'.join('Synthetic terminal line '+str(i) for i in range(100))
    state['preview_text']=raw
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait('document.querySelector("#terminal-output")?.textContent==='+json.dumps(raw),8)
    js("window.p=document.querySelector('#terminal-output');p.scrollTop=p.scrollHeight-p.clientHeight-12;p.dispatchEvent(new Event('scroll'))")
    assert js('p._scrollView.following===false')
    state['preview_text']=raw+'\nNext output'
    wait("document.querySelector('.reader-terminal-state').textContent==='New output · paused'",8)
    js("p.scrollTop=p.scrollHeight-p.clientHeight-12;p.dispatchEvent(new Event('scroll'));window.beforeMetaShrink={top:p.scrollTop,height:p.clientHeight,following:p._scrollView.following,observed:p._preview.observed_at}")
    state['preview_text']=raw
    wait("document.querySelector('.terminal-preview-note').textContent===''",8)
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    print('BEFORE',js('beforeMetaShrink'),'AFTER',js('({top:p.scrollTop,height:p.clientHeight,following:p._scrollView.following,observed:p._preview.observed_at,remaining:p.scrollHeight-p.clientHeight-p.scrollTop})'))
    assert js('p._scrollView.following===false'),'removing metadata released paused reading without a user gesture'
    assert js('p._scrollView.clamped===true')
    assert js('p._preview.observed_at===beforeMetaShrink.observed'),'Shown must remain on the held snapshot'
    point=js('(()=>{const r=p.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()')
    client.call('Input.dispatchMouseEvent',type='mouseWheel',deltaX=0,deltaY=40,**point)
    wait('p._scrollView.following===true&&p._preview.observed_at>beforeMetaShrink.observed')


@pytest.mark.parametrize('tab',['Conversation','Terminal'])
def test_input_bar_is_persistent_and_commits_once(phone,tab):
    _,js,wait,state=phone
    assert js("document.querySelector('.reader-input-bar')!==null"),'input must be present without opening a panel'
    if tab=='Terminal':js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    assert js("document.querySelector('.reader-compose-toggle')===null&&document.querySelector('[aria-label=\"Add image\"]')===null")
    assert js("document.activeElement?.id!=='terminal-text'")
    js("const f=document.querySelector('#terminal-text');f.value='/Please review this result';f.dispatchEvent(new Event('input',{bubbles:true}))")
    wait("!document.querySelector('#terminal-review').disabled")
    js("const send=document.querySelector('#terminal-review');send.click();send.click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    assert sum(op=='commit' for op,_ in state['calls'])==1
    assert js("document.querySelector('#terminal-text').value===''&&document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")


@pytest.mark.parametrize('change',['revision','choice','expires_in','text'])
def test_input_bar_rejects_changed_preparation(phone,change):
    _,js,wait,state=phone
    open_with_two_panes(phone)
    js("""const original=fetch;window.fetch=async(...args)=>{
        const r=await original(...args);if(!args[0].endsWith('/prepare'))return r;
        const data=await r.json(),key=%r;
        if(key==='text')data.text+=' extra';
        else if(key==='expires_in')data.expires_in=0;
        else data.target[key]='changed';
        return new Response(JSON.stringify(data));
    };
    const f=document.querySelector('#terminal-text');f.value='/Keep this';f.dispatchEvent(new Event('input'))""" % change)
    send_when_ready(phone)
    wait("document.querySelector('#terminal-text:enabled')?.value==='/Keep this'")
    assert [op for op,_ in state['calls'] if op in ('prepare','commit')]==['prepare']


@pytest.mark.parametrize('first_state', ['refused', 'expired', 'unknown'])
def test_failed_send_keeps_text_and_attachment_for_a_manual_retry(phone, first_state):
    _, js, wait, state = phone
    state.update(images=True, commit_state=first_state, receipt_state='refused')
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-image-add')&&!document.querySelector('#terminal-image-add').hidden")
    draft = 'Keep this draft.'
    js("const f=document.querySelector('#terminal-text');f.value="+json.dumps(draft)+";f.dispatchEvent(new Event('input'))")
    js("""(()=>{
        const png='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jwioAAAAASUVORK5CYII=';
        const files=new DataTransfer();
        files.items.add(new File([Uint8Array.from(atob(png),c=>c.charCodeAt(0))],'phone.png',{type:'image/png'}));
        const input=document.querySelector('#terminal-image-file');input.files=files.files;
        input.dispatchEvent(new Event('change'));
    })()""")
    wait("document.querySelector('.reader-image-thumb')?.naturalWidth===1&&!document.querySelector('#terminal-review').disabled")
    js("document.querySelector('#terminal-review').click()")
    if first_state == 'unknown':
        wait("document.querySelector('.reader-receipt.unknown')!==null")
        assert js("document.querySelector('#terminal-text').readOnly")
        js("document.querySelector('.reader-receipt.unknown button').click()")
    wait("document.querySelector('.reader-receipt.refused')!==null")
    original=state['draft']
    assert js("document.querySelector('#terminal-text').value") == draft
    wait("document.querySelector('.reader-image-thumb')?.naturalWidth===1&&!document.querySelector('#terminal-review').disabled")
    assert sum(op=='commit' for op,_ in state['calls']) == 1
    assert sum(op=='image' and payload['image'] is not None for op,payload in state['calls']) == 1

    state['commit_state'] = 'accepted'
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state['draft']==original
    assert sum(op=='prepare' for op,_ in state['calls'])==2
    assert sum(op=='commit' for op,_ in state['calls']) == 2
    assert js("document.querySelector('#terminal-text').value===''&&document.querySelector('.reader-image-thumb')===null")


def test_input_bar_growth_and_refusal_keep_the_held_terminal_character(phone):
    _,js,wait,state=phone
    raw='\n'.join('    recorded line '+str(i)+' /long/path/to/artifacts/result.txt' for i in range(90))
    state['preview_text']=raw
    js("document.querySelector('.reader-bar [aria-label=Terminal]').click()")
    wait('document.querySelector("#terminal-output")?.textContent==='+json.dumps(raw),8)
    js("window.heldPre=document.querySelector('#terminal-output');heldPre.scrollTop=160;heldPre.dispatchEvent(new Event('scroll'));window.anchorIndex=[...heldPre.querySelectorAll('.terminal-output-line')].findIndex(n=>n.getBoundingClientRect().top>heldPre.getBoundingClientRect().top+20)")
    position="""(()=>{const p=document.querySelector('#terminal-output'),n=p.querySelectorAll('.terminal-output-line')[anchorIndex].firstChild,r=document.createRange();r.setStart(n,20);r.setEnd(n,21);return {top:p.scrollTop,y:r.getBoundingClientRect().top,text:p.textContent,observed:p._preview.observed_at,following:p._scrollView.following}})()"""
    before=js(position)
    state['preview_text']=raw+'\nNew output'
    wait("document.querySelector('.reader-terminal-state').textContent==='New output · paused'",8)
    js("const f=document.querySelector('#terminal-text');f.value='Please compare the recorded measurements and explain the difference in the longer input runs.';f.dispatchEvent(new Event('input',{bubbles:true}))")
    assert js("document.querySelector('#terminal-text').clientHeight>44")
    for action in [None,"document.querySelector('#terminal-review').click()"]:
        if action:
            state['commit_state']='refused';js(action)
            wait("!!document.querySelector('.reader-receipt.refused')")
        after=js(position)
        assert abs(after['top']-before['top'])<=1
        assert abs(after['y']-before['y'])<=1
        assert after['text']==before['text'] and after['observed']==before['observed']
        assert after['following'] is False
    assert sum(op=='commit' for op,_ in state['calls'])==1


@pytest.mark.parametrize('view', ['Conversation', 'Terminal'])
@pytest.mark.parametrize('panes', [1, 2])
def test_refresh_panes_keeps_the_view_it_was_pressed_in(phone, view, panes):
    _, js, wait, state = phone
    state['targets'] = []
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.reader-pane-recovery')!==null")
    selected = f"document.querySelector('.reader-bar [data-tab={view.lower()}]').getAttribute('aria-pressed')==='true'"
    js(f"document.querySelector('.reader-bar [data-tab={view.lower()}]').click()")
    assert js(selected)
    state['targets'] = two_pane_targets()[:panes]
    js("document.querySelector('.reader-pane-recovery').click()")
    if panes == 2:
        wait("document.querySelectorAll('.terminal-choices button').length===2")
        assert js(selected)
        # Both choices are tappable: neither sits under the input bar.
        assert js("""[...document.querySelectorAll('.terminal-choices button')].every(b=>{
            const r=b.getBoundingClientRect();
            return b.contains(document.elementFromPoint(r.x+r.width/2,r.bottom-4))})""")
        js("document.querySelectorAll('.terminal-choices button')[1].click()")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    assert js(selected)


def test_refresh_panes_after_a_pane_change_keeps_the_reading_position(phone):
    _, js, wait, state = phone
    state['events'] = [dict(id=f'event-{i}', kind='text', role='assistant', text=f'Recorded line {i}\n\n' + 'Longer detail. ' * 20,
                            ts='2026-01-01T08:45:00Z') for i in range(20)]
    state['targets'] = two_pane_targets()[:1]
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open&&history.state?.orreryConversation!==true")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    wait("document.querySelector('.conversation-list')?.textContent.includes('Recorded line 19')")
    js("""const list=document.querySelector('.conversation-list');
        list.scrollTop=300;list.dispatchEvent(new Event('scroll'));window.__list=list;""")
    # Only a pane that was verified once can change: Stop needs its first preview.
    wait("document.querySelector('#terminal-stop')?.hidden===false")
    state['targets'][0].update(revision='changed-revision', mail_instance_id='b' * 32, mail_agent_id=8)
    wait("document.querySelector('.reader-pane-recovery')!==null", 8)
    top = js('__list.scrollTop')
    js("document.querySelector('.reader-pane-recovery').click()")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')==='true'")
    assert js("__list===document.querySelector('.conversation-list')")
    assert abs(js('__list.scrollTop') - top) <= 1, (js('__list.scrollTop'), top)


def test_ordinary_reply_commits_only_the_visible_second_pane(phone):
    _, js, wait, state = phone
    open_with_two_panes(phone, index=1)
    wait("!!document.querySelector('#terminal-stop:not([hidden])')")
    selected = state['targets'][1]
    assert js("document.querySelector('.reader-input-target').innerText") == selected['pane_label'] + ' ⌄'
    js("const f=document.querySelector('#terminal-text');f.value='Use the second pane';f.dispatchEvent(new Event('input'))")
    send_when_ready(phone)
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state['prepared_target'] == selected
    assert [(p['choice'], p['revision']) for op, p in state['calls'] if op == 'prepare'] == [
        (selected['choice'], selected['revision'])]
    assert [p['intent'] for op, p in state['calls'] if op == 'commit'] == ['fixture-intent']


def test_input_bar_rejects_a_change_in_the_prepared_destination_label(phone):
    _,js,wait,state=phone
    open_with_two_panes(phone)
    wait("!!document.querySelector('#terminal-stop:not([hidden])')")
    assert js("document.querySelector('.reader-input-target').innerText==='Window 0 · pane 0 ⌄'")
    js("window.oldFetch=fetch;window.fetch=async(...args)=>{const r=await oldFetch(...args);if(!String(args[0]).endsWith('/prepare'))return r;const data=await r.json();data.target.pane_label='Window 2 · pane 3';return new Response(JSON.stringify(data),{status:200})};const f=document.querySelector('#terminal-text');f.value='Check the prepared destination';f.dispatchEvent(new Event('input',{bubbles:true}))")
    send_when_ready(phone)
    wait("document.querySelector('#terminal-text:enabled')?.value==='Check the prepared destination'")
    assert js("document.querySelector('.reader-input-target').innerText==='Window 0 · pane 0 ⌄'")
    assert not any(op=='commit' for op,_ in state['calls'])

