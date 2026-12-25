"""The sticker ORRERY sends while an agent waits at its terminal has no OK: a reply there allows nothing."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
import uuid

from agentstack_mail import peer_stickers
from dashboard import human_wait, mobile_stickers
from mobile_reader_browser import phone  # noqa: F401
from test_human_wait import sample
from test_sticker_swipe_browser import CARD, Deck


def sent_by_the_monitor(tmp_path):
    ids = []
    monitor = human_wait.Monitor(tmp_path / 'human-waits.json', None, sticker_close=lambda *_: 'closed',
                                 sticker_send=lambda row, screen, request: ids.append(request) or 'shown')
    for capture in range(0, human_wait.PARENTLESS_STICKER_WAIT_SECONDS + 10, 10):
        monitor.tick([sample(capture, human_wait.Screen('approval', ('esc to cancel',)), parent='')])
    return ids[0]


def test_only_the_automatic_sticker_is_marked(tmp_path):
    path = tmp_path / 'fixture.db'
    actor = SimpleNamespace(id=1, name='Example', project_id=1, credential_generation=1, registration_token=uuid.uuid4().hex)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE mail_instances(id,instance_id);
            INSERT INTO mail_instances VALUES(1,'fixture');
            CREATE TABLE projects(id,human_key);
            INSERT INTO projects VALUES(1,'test');
            CREATE TABLE agents(id,name,project_id,credential_generation,registration_token,retired_at,program);
        """)
        db.execute("INSERT INTO agents VALUES(1,'Example',1,1,?,NULL,'codex')", (actor.registration_token,))
        for request in ('hw-1', sent_by_the_monitor(tmp_path)):  # An agent may choose a name like the first.
            peer_stickers._record_request(path, actor, dict(sender='Example', id=1, request=request, question='Question', detail=None))
        rows = mobile_stickers.page(db)['items']
        db.commit()
        assert [row.get('human_wait') for row in rows] == [True, None] and not any('request_id' in row for row in rows)
        assert 'human_wait' not in mobile_stickers.page(db, summary=True)['items'][0]


def test_the_automatic_sticker_takes_words_but_no_ok(phone):  # noqa: F811
    deck = Deck(phone, count=2, detail=human_wait._STICKER_DETAIL)
    assert deck.js(f"!!{CARD}.querySelector('.sticker-ok')")  # A computer that does not mark it yet.
    deck.js("window.rows[0].human_wait=true;window.revision++;document.querySelector('[title=\"Back to Reader\"]').click()")
    deck.wait("!!document.querySelector('.sticker-pill:not([hidden]) [title=\"Open stickers\"]')")
    deck.js("document.querySelector('[title=\"Open stickers\"]').click()")
    deck.wait(f"{CARD}&&!{CARD}.querySelector('.sticker-ok')")
    assert deck.question() == 'Question 1?'
    deck.write('見ました')
    deck.rest()
    deck.tap('[title="Send reply"]')
    deck.wait("%s.querySelector('h3').textContent==='Question 2?'" % CARD)
    assert [sent['text'] for sent in deck.js('window.sent')] == ['見ました']
    assert deck.js(f"!!{CARD}.querySelector('.sticker-ok')")
