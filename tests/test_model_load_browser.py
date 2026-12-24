"""Real phone page: the loading state of Local models is asked for only where a Local model is on screen."""
from contextlib import contextmanager

from dashboard.mobile_spawn import MobileSpawn
from mobile_reader_browser import wait_until
from test_sticker_move_browser import open_page

HARNESS = [{'id': 'dsh', 'label': 'dsh', 'available': True, 'default': True}]


def provider(name, locality, rows):
    return {'id': name, 'label': name.title(), 'locality': locality, 'models': [
        {'id': model, 'label': model, 'harnesses': HARNESS, **extra} for model, extra in rows]}


def local(state):
    return {'url_index': 0, 'url_key': 'a' * 64, 'model_state': state}


CLOUD = provider('deepseek', 'cloud', [('deepseek-chat', {'default': True})])
LOCAL = provider('shop', 'local', [('juniper', local('loaded')), ('harbor', local('unloaded')), ('sable', local('unloaded'))])


@contextmanager
def new_agent(providers):
    """The model sheet of New agent, the questions it asked and the answer it gets."""
    source = {'providers': providers, 'dirs': [{'path': '/workspace', 'label': 'Workspace'}]}
    with open_page(spawn_catalog=MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)) as view:
        asks, answer = [], {'loads': []}

        def load(route):
            asks.append(route.request.url)
            route.fulfill(json=answer)

        view.page.route('**/view/model-load*', load)
        wait_until(view.page, "document.querySelector('#mobile-new-agent')?.hidden===false")
        view.js("()=>{OrreryMobileTerminal.close();document.querySelector('#mobile-new-agent').click()}")
        wait_until(view.page, "document.querySelector('#spawn-editor')?.hidden===false")
        view.js("()=>document.querySelector('#spawn-model-chip').click()")
        wait_until(view.page, "!!document.querySelector('.spawn-model-choice')?.getClientRects().length")
        yield view, asks, answer


def test_without_a_local_model_nothing_is_asked():
    with new_agent([CLOUD]) as (view, asks, _):
        view.page.wait_for_timeout(500)
        assert asks == []


def test_the_local_list_asks_when_it_is_shown_and_lets_go_of_loading():
    states = "[...document.querySelectorAll('.spawn-model-choice')].map(r=>r.querySelector('.model-load-state')?.textContent||'')"
    with new_agent([CLOUD, LOCAL]) as (view, asks, answer):
        view.page.wait_for_timeout(300)
        assert asks == []
        answer['loads'] = [{'provider': 'shop', 'url_index': 0, 'id': 'harbor', 'phase': 'loading', 'elapsed': 20, 'estimate': 50}]
        view.js("()=>document.querySelector('#spawn-provider-tabs [aria-label=Local]').click()")
        wait_until(view.page, "!!document.querySelector('.spawn-model-choice .load-orbit')")
        assert view.js(states) == ['', 'Loading', 'Not loaded']
        answer['loads'] = []
        view.page.wait_for_timeout(3000)
        wait_until(view.page, "!document.querySelector('.spawn-model-choice .load-orbit')")
        assert view.js(states) == ['', '', 'Not loaded']
        assert len(asks) == 2
