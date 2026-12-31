"""Topbar ring-meter usage on phone and iPad home."""
import time

import pytest

from mobile_reader_browser import phone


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
          scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
          valueScrollWidth: b.scrollWidth, valueClientWidth: b.clientWidth};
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


@pytest.mark.parametrize("phone", [(390, 844), (360, 740), (1180, 820)], indirect=True)
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_topbar_ring_usage_fits_and_opens_sheet(phone, theme):
    _, js, wait, state = phone
    now = int(time.time())
    state['usage'] = quotas(now)
    js("location.reload()")
    wait("document.querySelectorAll('#usage-readings .usage-compact').length===5")
    js(f"""document.documentElement.dataset.colorTheme='{theme}';
        OrreryMobileTerminal.close();
        window.q=s=>document.querySelector(s);window.box=e=>e.getBoundingClientRect()""")
    wait("!q('#terminal-sheet').open && document.body.matches('.phone-layout,.tablet-layout')")
    wait("q('#usage-strip').offsetWidth>0 && q('.phone-saturn').getBoundingClientRect().width>0 && "
         "q('.mobile-brand strong').offsetWidth>0")
    assert js("getComputedStyle(q('.phone-saturn')).display!=='none' && "
              "getComputedStyle(q('.mobile-brand strong')).display!=='none'"), theme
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
    assert all(item['scrollWidth'] <= item['clientWidth'] + 1
               and item['valueScrollWidth'] <= item['valueClientWidth'] + 1
               for item in data['items']), data['items']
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
    assert all(item['scrollWidth'] <= item['clientWidth'] + 1
               and item['valueScrollWidth'] <= item['valueClientWidth'] + 1
               for item in demo['items']), demo['items']

    # A sixth provider stays contained by the strip instead of widening the page.
    js("const extra=q('#usage-readings .usage-compact').cloneNode(true);"
       "extra.dataset.provider='extra';q('#usage-readings').append(extra)")
    assert js("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
    assert js("q('#usage-readings').scrollWidth > q('#usage-readings').clientWidth")
    js("q('#usage-readings .usage-compact:last-child').remove()")

    if data['layout'] == 'tablet':
        # Opening the Reader pane keeps the topbar clear of the right pane.
        js("OrreryMobileTerminal.open('SampleAgent')")
        wait("q('#terminal-sheet').open")
        wait("q('#usage-strip').offsetWidth>0")
        pane = js(GEOMETRY)
        assert pane['strip']['right'] <= pane['pane']['left'] + .5
        js("OrreryMobileTerminal.close()")
        wait("!q('#terminal-sheet').open")
