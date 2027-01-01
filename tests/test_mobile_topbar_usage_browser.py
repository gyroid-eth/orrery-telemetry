"""Topbar ring-meter usage on phone and iPad home."""
import time

import pytest

from mobile_reader_browser import phone


@pytest.mark.parametrize('phone', [(390, 844), (1112, 834)], indirect=True)
def test_unchanged_usage_keeps_dials_and_grid(phone):
    _, js, wait, state = phone
    state['usage'] = quotas(time.time())
    js("location.reload()")
    wait("document.querySelectorAll('#usage-readings .usage-compact').length===5")
    js("""OrreryUsage.open(document.querySelector('#usage-strip'));
        document.querySelector('#usage-close').click();
        window.stripFirst=document.querySelector('#usage-readings').firstChild;
        window.grid=document.body.appendChild(document.createElement('div'));
        grid.className='provider-grid';OrreryUsage.summary(grid);
        window.cell=grid.firstChild;window.widthReads=0;
        const width=Object.getOwnPropertyDescriptor(Element.prototype,'clientWidth').get;
        Object.defineProperty(grid,'clientWidth',{get(){widthReads++;return width.call(this)}})""")
    assert js("""widthReads=0;OrreryUsage.open(document.querySelector('#usage-strip'));
        stripFirst===document.querySelector('#usage-readings').firstChild && cell===grid.firstChild && !widthReads""")
    state['usage']['providers'][0]['windows'][0]['remaining_percent'] = 42
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("grid.firstChild.querySelector('b').textContent==='42%'")
    assert js("widthReads") > 0


def quotas(now):
    return dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider='claude', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=22, status='available',
                 observed_at=now - 20, resets_at=now + 7200)]),
        dict(provider='codex', status='available', windows=[
            dict(window_seconds=604800, remaining_percent=10, status='available',
                 observed_at=now - 20, resets_at=now + 500_000)]),
        dict(provider='antigravity', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=4, status='available',
                 observed_at=now - 20, resets_at=now + 7200)]),
        dict(provider='opencode-go', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=68, status='available',
                 observed_at=now - 20, resets_at=now + 7200)]),
        dict(provider='dsh', status='available', windows=[], balance_usd='12.40',
             balance_available=True, observed_at=now - 20),
    ])


GEOMETRY = """(() => {
    const box = e => { const r = e.getBoundingClientRect(); return {left:r.left, right:r.right, top:r.top, bottom:r.bottom, width:r.width, height:r.height}; };
    const brand = q('.mobile-brand'), crest = q('.phone-saturn'), word = q('.mobile-brand strong');
    const strip = q('#usage-strip'), readings = q('#usage-readings');
    const items = [...readings.querySelectorAll('.usage-compact')];
    const rect = box(strip), readingsRect = box(readings);
    return {
      layout: document.body.classList.contains('tablet-layout') ? 'tablet' : 'phone',
      crest: box(crest), word: box(word), brand: box(brand), strip: rect, readings: readingsRect,
      items: items.map(el => {
        const b = el.querySelector('b'), r = box(el);
        return {provider: el.dataset.provider, text: b.textContent, left: r.left, right: r.right,
          top: r.top, bottom: r.bottom, width: r.width, height: r.height,
          logo: box(el.querySelector('.usage-logo')), valueVisible: !!b.offsetWidth};
      }),
      rings: items.map(el => ({
        svg: !!el.querySelector('.usage-ring'),
        track: !!el.querySelector('.usage-ring-track'),
        fill: !!el.querySelector('.usage-ring-fill'),
        dash: getComputedStyle(el.querySelector('.usage-ring-fill')).strokeDasharray})),
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      orbit: q('#orbit-entry') ? box(q('#orbit-entry')) : null,
      more: q('#home-more') ? box(q('#home-more')) : null,
      pane: q('#terminal-sheet').open ? box(q('#terminal-sheet')) : null,
      demo: getComputedStyle(brand, '::after').content,
    };
})()"""


@pytest.mark.parametrize("phone", [(320, 640), (360, 740), (390, 844), (430, 932), (1112, 834), (834, 1112)], indirect=True)
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_topbar_ring_usage_fits_and_opens_sheet(phone, theme):
    _, js, wait, state = phone
    now = int(time.time())
    state['usage'] = quotas(now)
    js("location.reload()")
    wait("document.querySelectorAll('#usage-readings .usage-compact').length===5")
    js(f"""OrreryMobileTerminal.close();
        window.q=s=>document.querySelector(s);window.box=e=>e.getBoundingClientRect();
        if (document.documentElement.dataset.colorTheme !== '{theme}') q('#mobile-theme').click();""")
    wait(f"document.documentElement.dataset.colorTheme==='{theme}'")
    wait("!q('#terminal-sheet').open && document.body.matches('.phone-layout,.tablet-layout')")
    wait("q('#usage-strip').offsetWidth>0 && q('.phone-saturn').getBoundingClientRect().width>0 && "
         "q('.mobile-brand strong').offsetWidth>0")
    assert js("getComputedStyle(q('.phone-saturn')).display!=='none' && "
              "getComputedStyle(q('.mobile-brand strong')).display!=='none'"), theme
    colors = js("""(()=>{
        const rules = AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables;
        const bg = getComputedStyle(document.body).backgroundColor.match(/[0-9.]+/g).slice(0, 3).map(Number);
        return {label: q('#mobile-theme').getAttribute('aria-label'),
          image: q('.mobile-brand img').getAttribute('src'),
          bg, lightBg: rules['--bg']};
    })()""")
    assert colors['label'] == ('Use light theme' if theme == 'dark' else 'Use dark theme')
    assert colors['image'] == ('/assets/orbit-light.svg' if theme == 'light' else '/assets/orbit.svg')
    luma = sum(colors['bg']) / 3
    assert (luma > 150 if theme == 'light' else luma < 80), colors
    data = js(GEOMETRY)
    assert data['crest']['width'] > 0 and data['word']['width'] > 0 and data['strip']['width'] > 0
    assert len(data['items']) == 5
    assert [item['provider'] for item in data['items']] == [
        'claude', 'codex', 'antigravity', 'opencode-go', 'dsh']
    assert [item['text'] for item in data['items']] == ['22%', '10%', '4%', '68%', '$12.40']
    assert all(ring['svg'] and ring['track'] and ring['fill'] for ring in data['rings'])
    assert all(ring['dash'] != '0px 100px' for item, ring in zip(data['items'], data['rings'])
               if item['text'].endswith('%')), data['rings']
    # The crest and wordmark sit on the left; the ring meter starts to their right.
    assert data['brand']['left'] >= 0 and data['brand']['right'] <= data['strip']['left'] + .5
    assert data['overflow'] <= 0
    first = data['items'][0]
    assert all(abs(item['top'] - first['top']) <= 1 for item in data['items']), data['items']
    assert data['strip']['height'] >= 44
    assert 'DeepSeek $12.40' in js("q('#usage-strip').getAttribute('aria-label')")
    assert data['readings']['left'] >= data['strip']['left'] - .5
    assert data['readings']['right'] <= data['strip']['right'] + .5
    for left, right in zip(data['items'], data['items'][1:]):
        assert left['right'] <= right['left'] + .5, (left, right)
    # On iPad the strip stays clear of the one-line Orbit summary and the More button.
    if data['layout'] == 'tablet':
        assert data['orbit'] and data['more']
        assert data['strip']['right'] <= data['orbit']['left'] + .5
        assert data['strip']['right'] <= data['more']['left'] + .5

    js("q('#usage-strip').click()")
    wait("q('#usage-sheet').open && q('#usage-sheet').matches(':modal')")
    details = js("q('#usage-details').innerText")
    assert '22%' in details and '$12.40' in details
    js("q('#usage-close').click()")
    wait("!q('#usage-sheet').open && q('#usage-strip').getAttribute('aria-expanded')==='false'")
    wait("document.activeElement===q('#usage-strip')")

    # Demo keeps its badge and does not change the topbar fit.
    js("document.documentElement.dataset.demo='on'")
    wait("getComputedStyle(q('.mobile-brand'),'::after').content.includes('DEMO')")
    demo = js(GEOMETRY)
    assert 'DEMO' in demo['demo']
    assert demo['brand']['right'] <= demo['strip']['left'] + .5
    assert demo['overflow'] <= 0

    # A sixth provider stays contained by the strip instead of widening the page.
    js("const extra=q('#usage-readings .usage-compact').cloneNode(true);"
       "extra.dataset.provider='extra';q('#usage-readings').append(extra)")
    assert js("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
    if data['layout'] == 'phone':
        for items in (data['items'], demo['items'], js(GEOMETRY)['items']):
            assert all(not i['valueVisible'] and i['width'] == i['height'] == 20
                       and i['logo']['width'] == i['logo']['height'] == 10 for i in items)
            assert items[0]['left'] >= data['strip']['left']
            assert items[-1]['right'] == data['strip']['right']
            assert all(b['left'] - a['right'] == 14 for a, b in zip(items, items[1:]))
    else:
        assert not any(i['valueVisible'] for i in data['items'])
        assert js("getComputedStyle(q('.usage-mark'),'::before').content") == '"22"'
        assert js("q('#usage-readings').scrollWidth <= q('#usage-readings').clientWidth")
    js("q('#usage-readings .usage-compact:last-child').remove()")

    # A pending sticker auto-slot stays clear of the topbar Usage strip.
    js("OrreryStickers.observe({revision:41,count:12,origin_instance:'f'.repeat(32)})")
    wait("q('.sticker-pill')?.offsetWidth===52")
    sticker = js("""(()=>{
        const p = q('.sticker-pill'), s = q('#usage-strip');
        const pr = p.getBoundingClientRect(), sr = s.getBoundingClientRect();
        return {left:pr.left, right:pr.right, top:pr.top, bottom:pr.bottom,
          stripLeft:sr.left, stripRight:sr.right, stripTop:sr.top, stripBottom:sr.bottom,
          auto:p.classList.contains('auto-slot'), onBody:p.parentElement===document.body,
          host:p.parentElement?.id || p.parentElement?.className || p.parentElement?.tagName};
    })()""")
    separated = (sticker['right'] <= sticker['stripLeft'] + .5
                 or sticker['bottom'] <= sticker['stripTop'] + .5
                 or sticker['left'] >= sticker['stripRight'] - .5
                 or sticker['top'] >= sticker['stripBottom'] - .5)
    assert separated, sticker
    if data['layout'] == 'phone':
        assert sticker['auto'] and sticker['onBody'], sticker
        assert sticker['top'] >= sticker['stripBottom'] - .5, sticker

    if data['layout'] == 'tablet':
        # The Reader is alongside Orbit in landscape and below it in portrait.
        js("OrreryMobileTerminal.open('SampleAgent')")
        wait("q('#terminal-sheet').open")
        wait("q('#usage-strip').offsetWidth>0")
        pane = js(GEOMETRY)
        assert (pane['strip']['right'] <= pane['pane']['left'] + .5 or
                pane['strip']['bottom'] <= pane['pane']['top'] + .5)
        js("OrreryMobileTerminal.close()")
        wait("!q('#terminal-sheet').open")


@pytest.mark.parametrize('phone', [(1112, 834), (834, 1112)], indirect=True)
def test_tablet_dials_through_split_resize(phone):
    _, js, wait, state = phone
    state['usage'] = quotas(int(time.time()))
    providers = state['usage']['providers']
    providers[0]['windows'][0]['remaining_percent'] = 100
    providers[1].update(status='unavailable', windows=[])
    providers[-1]['balance_usd'] = '1999.00'
    js('location.reload()')
    wait("document.querySelectorAll('#usage-readings .usage-mark').length===5")
    js("""window.q=s=>document.querySelector(s);
        window.key=k=>q('.tablet-grip').dispatchEvent(new KeyboardEvent('keydown',{key:k}));
        document.documentElement.dataset.demo='on';
        q('#usage-readings').append(q('.usage-compact').cloneNode(true))""")
    assert '$1,999.00' in js("q('#usage-strip').getAttribute('aria-label')")

    def check():
        wait("!document.body.classList.contains('tablet-snapping')")
        assert js("""(()=>{
          const strip=q('#usage-strip').getBoundingClientRect();
          const marks=[...document.querySelectorAll('#usage-readings .usage-mark')];
          if(marks.map(m=>m.dataset.dial).join()!=='100,–,4,68,$1k,100')return false;
          for(const m of marks){
            const r=m.getBoundingClientRect(), logo=m.querySelector('img').getBoundingClientRect();
            const width=parseFloat(getComputedStyle(m,'::before').width);
            if(r.width<27 || !(width>0 && width<r.width*.8) || logo.right>strip.right+.1)return false;
          }
          return ['#orbit-entry','#home-more','#terminal-sheet','.mobile-sidebar'].every(s=>{
            const e=q(s), r=e.getBoundingClientRect();
            return !r.width || getComputedStyle(e).visibility==='hidden' || r.top>=strip.bottom || r.left>=strip.right-.1;
          });
        })()""")

    for reader in (False, True):
        if reader:
            js("OrreryMobileTerminal.open('SampleAgent')")
            wait("q('#terminal-sheet').open")
        else:
            js("q('#tablet-trees').click()")
        check()
        js("for(let i=0;i<32;i++)key(innerWidth>innerHeight?'ArrowLeft':'ArrowUp')")
        check()
        js("key('End')")
        check()
        js("q('.tablet-restore').click()")
        check()
    js("key('Home')")
    wait("document.body.classList.contains('tablet-panel-only')")
    assert js("getComputedStyle(q('#usage-strip')).visibility==='hidden'")
