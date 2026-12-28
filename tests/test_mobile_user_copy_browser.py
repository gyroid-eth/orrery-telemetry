"""Copy the words the sender wrote, from recorded phone and desktop messages."""
from urllib.parse import parse_qs, urlsplit

import pytest

from mobile_reader_browser import wait_until
from test_mobile_reply_copy_browser import MARKS, PLACES, reply
from test_mobile_sticker_row_browser import FILE, reader, said

COPY = '.conversation-message-copy'
REF = 'Reference: CopperFixture · assistant\nRecorded message: line1\n> First source\n\n'
NEXT = 'Reference: CopperFixture · assistant\nRecorded message: line2\n> Next source\n\n'
DOC = 'Reference: CopperFixture · document | File: "book.md" | Quote: "A \\u007c B"'
PATH = './.orrery-input-files/' + 'b' * 32 + '.txt'
IMAGE = './.orrery-input-images/' + 'c' * 32 + '.png'
THERE = '/home/fixture/My Work/.orrery-input-'
ATTACHED = REF + 'Comment on quote 1:\nWhy?\nAttachments: "proof.txt (' + PATH + ')"\n\nMessage:\nDone'
PINNED = ('Overall: "最後" | Note 1: File: "book.md" | Quote: "page" | Instruction: "先に"'
          ' | Note 2: File: "b.md" | Quote: "a" | Attachments: "proof.txt"'
          ' | Note 3: File: "c.md" | Quote: "b" | Instruction: "二つ\\n続き"'
          ' | Note 4: File: "d.md" | Quote: "c" | Instruction: "三つ"')
WORDS = '先に\n\n二つ\n続き\n\n三つ\n\n最後'
PASTED = 'Text\nReference: CopperFixture · document | File: "a.md" | Quote: "q" | Reply: kept'
PLAIN = '  **前**  \n\n- 一つ\n- 二つ  \n'
VOICE = ' [Voice 0123abcd · Reply briefly in spoken language.]'


def mine(key, text, *, truncated=False, **extra):
    return said(key, text, truncated=truncated, **extra)


def caption(key, text, display, image=False):
    return mine(key, text, input_display_text=display, shown=image,
                files=[FILE if image else dict(FILE, kind='file', label='proof.txt')])


def clipboard(page, works=True):
    page.evaluate("""works=>{
      window.writes=[];
      Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
        writeText:async text=>{writes.push(text);if(!works)throw Error('refused')}
      }});
    }""", works)


def test_copy_only_author_words_from_both_composers():
    cases = [
        (mine('plain', PLAIN), PLAIN),
        (mine('single', REF + '**Yes**\nNext line'), '**Yes**\nNext line'),
        (mine('phone', 'Reference: CopperFixture · assistant | Recorded message: line1 | Quote: "He said \\"A | Reply: B\\""'
                       ' | Reply: \nFirst | Reply: kept\nLast'), '\nFirst | Reply: kept\nLast'),
        (mine('pasted', REF + PASTED), PASTED),
        (mine('pastedblock', REF + NEXT + 'Kept as typed'), NEXT + 'Kept as typed'),
        (mine('passage', DOC + ' | Around: "Context" | Reply: Try again'), 'Try again'),
        (mine('shortquote', DOC + ' (shortened) | Reply: Keep all'), 'Keep all'),
        (mine('many', REF + 'Comment on quote 1:\nFirst\nline\n\n' + NEXT +
              'Comment on quote 2:\n**Second**\n\nMessage:\nFinish\nlater'), 'First\nline\n\n**Second**\n\nFinish\nlater'),
        (mine('onlycomment', REF + 'Comment on quote 1:\nWhy?'), 'Why?'),
        (caption('attachedcomment', ATTACHED + '\n\n' + PATH, ATTACHED), 'Why?\n\nDone'),
        (mine('pinned', PINNED), WORDS),
        (mine('inline', 'Document notes: "CopperFixture" | File: "a.md" | Note 1: Quote: "Page"'
              ' | Instruction: "Check." | Reply: Done | Reply: kept'), 'Check.\n\nDone | Reply: kept'),
        (mine('block', 'Document notes\nFile: "book.md"\n\nNote 1:\nQuote: "One"\nInstruction: "Keep\\nthis"\n\nReply: "After"\n'),
         'Keep\nthis\n\nAfter'),
        (mine('sticker', '[Sticker] Do this?\n\n**Yes**\nPlease'), '**Yes**\nPlease'),
        (mine('voice', REF + 'Say it' + VOICE), 'Say it'),
        (caption('photo', "See this [image: '" + IMAGE + "']", 'See this', True), 'See this'),
        (mine('later', REF + NEXT + 'Message:\n' + PASTED), PASTED),
        (mine('unquoted', 'Say it' + VOICE), 'Say it'),
        (caption('onlyfile', ATTACHED.replace('Why?\n', '') + '\n\n' + PATH, ATTACHED.replace('Why?\n', '')), 'Done'),
    ]
    with reader([event for event, _ in cases], provider='codex') as page:
        clipboard(page)
        keys = page.evaluate("""selector=>Array.from(document.querySelectorAll(selector),holder=>{
          const button=holder.querySelector('button');button.click();
          return [holder.parentElement.dataset.id,button.getAttribute('aria-label')];
        })""", COPY)
        assert keys == [[event['id'], 'Copy my message'] for event, _ in cases]
        assert page.evaluate('writes') == [words for _, words in cases]


@pytest.mark.parametrize('provider,file,heading,quote', [
    (provider, 'picture.png', 'Image area · 1,2–30,40 px',
     'Image area: pixels x0,y0,x1,y1=1,2,30,40 of 640x480; oriented top-left; SHA-256 '
     + 'a' * 64 + '; crop: ' + prefix + IMAGE + '.')
    for provider, prefix in [('codex', ''), ('claude-code', '@')]
] + [
    ('codex', 'book.pdf', 'Ink · 2', 'Annotated page 2 · ' + IMAGE),
    ('codex', 'clip.mp4', 'Video · 1.0s – 3.0s',
     'Video frame at 1.500000 s, top-left x0,y0,x1,y1=1,2,30,40 px of 640x480. '
     'Video range [1.0, 3.0) s (end excluded). Frame: ' + IMAGE + '.'),
], ids=['image', 'claude-image', 'pdf-ink', 'video-range'])
def test_copy_region_comments(provider, file, heading, quote):
    intro = ('Read the handwritten marks and numbered comments. List the edits by number before revising. '
             'Highlights may be for emphasis only. Ask about unclear marks.\\n' if file == 'book.pdf' else '')
    text = (f'Overall: "全体の文" | Note 1: File: "{file}" | Heading: "{heading}" | Quote: "{quote}"'
            f' | Instruction: "{intro}ここを確認"')
    receipt = ('@' if provider == 'claude-code' else '') + IMAGE
    events = [caption(key, shown + '\n\n' + receipt, shown, True) for key, shown in [
        ('region', text), ('unsafecomment', text.replace('ここを確認', '確認 ' + receipt)),
        ('unsafeoverall', text.replace('全体の文', '確認 ' + PATH)),
    ]]
    with reader(events, provider=provider) as page:
        clipboard(page)
        assert page.locator(COPY).count() == 1
        page.locator('[data-id="region"] ' + COPY + ' button').tap()
        assert page.evaluate('writes') == ['ここを確認\n\n全体の文']


def test_incomplete_automatic_and_unresolved_messages_offer_no_copy():
    partial = 'Look\n\n' + PATH
    events = [
        mine('empty', '  \n'), mine('cut', REF + 'Start', truncated=True),
        mine('corrupt', 'Reference: CopperFixture · assistant | Recorded message: line1 | Quote: "\\q" | Reply: Text'),
        mine('badnote', 'Note 1: File: "book.md" | Quote: "page" | Instruction: "missing'),
        mine('brokencomment', REF + 'Comment on quote 1:\nFirst\nAttachments: "missing'),
        caption('filesonly', PATH, ''), mine('unresolved', partial),
        caption('partial', partial + '\n' + IMAGE, partial, True),
        mine('noteonly', 'Note 1: File: "book.md" | Quote: "page" | Attachments: "proof.txt"'),
        mine('bundled', "Document notes: [file: '" + PATH + "']"),
        mine('legacy', 'Read the attached document review notes and follow each instruction in order: ' + PATH),
        mine('question', '[Sticker] Question?'), mine('command', '<bash-input>echo ready</bash-input>'),
        mine('automatic', 'You are CopperFixture. The parent agent is JadeFixture. The child name CopperFixture '
                          'is already reserved, so do not register under another name.'),
        mine('mixed', 'Hello\nORRERY Mail notification: message 1'), mine('marker', '[Image #2] Maybe', shown=True, files=[FILE]),
        mine('suffix', 'Maybe\n[image attachment]', shown=True, files=[FILE]), mine('badvoice', 'Hi' + VOICE[:-1]),
        mine('wrongnumber', REF + 'Comment on quote 2:\nWrong'), mine('noend', PINNED + ' more'),
        caption('shortcaption', 'Keep the rest too', 'Keep'), caption('wrongpath', ATTACHED + '\n\n' + IMAGE, ATTACHED),
        dict(mine('tool', 'Result'), kind='tool'), dict(mine('mail', 'Sent'), kind='mail', mail=[]),
        reply('update', 'Working', variant='update'), said('unknown', 'Length unavailable'),
        reply('answer', 'Done'),
    ]
    with reader(events, provider='codex') as page:
        clipboard(page)
        page.evaluate("""()=>{
          OrreryMobileConversation.beginPending('Waiting');
          OrreryMobileConversation.addPending('Receipt only');
        }""")
        assert page.locator('.conversation-pending').count() == 2
        assert page.locator(COPY).count() == 0
        assert page.locator('.conversation-reply-copy').count() == 1 and page.evaluate('writes') == []


OFFERED = "selector=>Array.from(document.querySelectorAll(selector),holder=>holder.parentElement.dataset.id)"


def test_files_sent_from_another_computer_offer_no_copy():
    # The record has the full path, and Claude's has an @ in front and a space behind.
    paths = [THERE + 'images/' + 'c' * 32 + '.png', THERE + 'files/' + 'b' * 32 + '.csv']
    heads = dict(plain='', sticker='[Sticker] Which?\n\n', quote=REF, passage=DOC + ' | Reply: ',
                 comment=REF + 'Comment on quote 1:\nWhy?\n\nMessage:\n')
    events = [mine('-'.join((name, words or 'only', 'at' if mark else 'bare')),
                   head + (words and words + '\n\n') + '\n'.join(mark + path for path in paths) + end)
              for name, head in heads.items() for words in ('', 'Mine') for mark, end in (('', ''), ('@', ' '))]
    with reader([mine('words', 'Mine'), *events], provider='codex') as page:
        assert page.locator('.conversation-bubble.user').count() == len(events) + 1
        assert page.evaluate(OFFERED, COPY) == ['words']


@pytest.mark.parametrize('provider', ['antigravity', '', 'codex'])
def test_two_sends_in_one_antigravity_record(provider):
    # Messages queued during a turn are recorded as one text, a newline apart.
    following = dict(quote=REF + 'Next', phone='Reference: CopperFixture · assistant | Recorded message: line1'
                     ' | Quote: "Theirs" | Reply: Next', passage=DOC + ' | Reply: Next', sticker='[Sticker] Which?\n\nNext',
                     notes='Document notes: "CopperFixture" | File: "a.md" | Note 1: Quote: "Page" | Reply: Next',
                     block='Document notes\nFile: "a.md"\n\nNote 1:\nQuote: "Page"\n\nReply: "Next"\n',
                     overall='Overall: "Next" | Note 1: File: "a.md" | Quote: "page"',
                     pins='Note 1: File: "a.md" | Quote: "page" | Instruction: "Next"',
                     sent=SENT + '\n\nNext', addressed=ADDRESSED + '\n\nNext')
    before = dict(quote=REF + 'Mine', comment=REF + 'Comment on quote 1:\nMine',
                  message=COMMENT + 'Mine', sticker='[Sticker] Now?\n\nMine')
    joined = [mine('plain-' + second, 'Mine\n' + tail) for second, tail in following.items()]
    joined += [mine(first + '-' + second, head + '\n' + following[second])
               for first, head in before.items() for second in ('quote', 'sticker', 'sent')]
    kept = [(mine('both', 'Mine\nAnd mine'), 'Mine\nAnd mine'), (mine('after', REF + 'Mine\nAnd mine'), 'Mine\nAnd mine')]
    # An earlier conversation does not say which provider it was held on.
    earlier = [mine('past.k.joined', 'Mine\n' + REF + 'Next'), mine('past.k.one', 'Mine')]
    with reader([*earlier, *joined, *(event for event, _ in kept)], provider=provider) as page:
        clipboard(page)
        offered = page.evaluate(OFFERED, COPY)
        assert 'past.k.joined' not in offered
        if provider == 'codex':  # A record of one send can quote an example.
            assert 'plain-quote' in offered
            return
        assert offered == ['past.k.one', 'both', 'after']
        for event, words in kept:
            page.evaluate("([selector,id])=>document.querySelector('[data-id='+id+'] '+selector+' button').click()", [COPY, event['id']])
            assert page.evaluate('writes.at(-1)') == words


@pytest.mark.parametrize('here,there', [('codex', 'antigravity'), ('codex', ''), ('antigravity', 'codex')])
def test_a_record_opened_from_the_search_goes_by_its_own_provider(here, there):
    # An older relay on another computer may name no provider.
    key, at = 'record-c11111111', 1767257100
    names = ['older', 'around', 'after', 'newer']

    def part(name):
        return [mine(name + '-joined', 'Mine\n' + REF + 'Next'), mine(name + '-one', 'Mine'),
                reply(name + '-text', 'Needle. ' * 200)]

    links = dict(older=dict(older=None), around=dict(older='older'), after=dict(older=None, newer='newer'),
                 newer=dict(older=None, newer=None))

    def record(route):
        name = parse_qs(urlsplit(route.request.url).query)['page'][0]
        route.fulfill(json=dict(ok=True, agent=key, provider=there, events=part(name), limited=False,
                                omitted=False, tail_only=False, **links[name]))

    def matches(route):
        found = route.request.post_data_json['name'] == key
        hit = dict(id='around-text', role='assistant', ts='2026-01-01T08:45:00Z', excerpt='Needle.',
                   page='around', next='after')
        route.fulfill(json=dict(ok=True, hits=[hit] if found else [], read=3, before=None, since=hit['ts'],
                                limited=False, blocked=False))

    def everywhere(route):
        hit = dict(id='c1:1', ts=at, agent='CoralFixture', harness=there, kind='agent', excerpt='Needle.',
                   live=False, record=key)
        route.fulfill(json=dict(ok=True, hits=[hit], next=None, back=None, unnamed=0, unread=0))

    def offered(name, provider):
        return [name + '-joined'] * (provider == 'codex') + [name + '-one']

    with reader(part('here'), provider=here) as page:
        page.route(lambda url: '/view/conversation?name=' + key in url, record)
        page.route('**/view/conversation/find', matches)
        page.route('**/view/find', everywhere)
        assert page.evaluate(OFFERED, COPY) == offered('here', here)
        page.evaluate("OrreryMobileConversation.find()")
        page.locator('.conversation-find input').fill('Needle')
        page.locator('.conversation-find-more').tap()
        page.locator('.conversation-find-hit').tap()
        page.locator('[data-id=around-text].conversation-find-landed').wait_for()
        page.locator('.conversation-older').evaluate('button=>button.click()')
        page.locator('[data-id=older-one]').wait_for(state='attached')
        page.evaluate("document.querySelector('.conversation-list').scrollTop=1e6")
        page.locator('[data-id=newer-one]').wait_for(state='attached')
        assert page.evaluate(OFFERED, COPY) == [row for name in names for row in offered(name, there)]
        page.locator('.conversation-find-close').tap()
        page.locator('[data-id=here-one]').wait_for(state='attached')
        assert page.evaluate(OFFERED, COPY) == offered('here', here)


def test_demo_masks_only_the_copied_voice_words():
    with reader([mine('typed', 'Ask Orchid'), mine('voice', 'Ask Orchid' + VOICE), reply('answer', 'Orchid')]) as page:
        clipboard(page)
        page.evaluate("""()=>{
          window.OrreryDemo={on:true,mask:text=>text.replaceAll('Orchid','******')};
          for(const button of document.querySelectorAll('.conversation-message-copy button,.conversation-reply-copy button'))button.click();
        }""")
        assert page.evaluate('writes') == ['Ask Orchid', 'Ask ******', 'Orchid']


def test_folded_comments_original_selection_and_a_different_record():
    events = [mine('notes', PINNED), mine('text', REF + 'Just these words.'), reply('other', 'Answer.')]
    with reader(events) as page:
        clipboard(page)
        card = page.locator('[data-id=notes]')
        assert card.locator(COPY).count() == 1
        assert not card.locator('details').evaluate('box=>box.open')
        card.locator(COPY + ' button').tap()
        card.locator('summary').tap()
        card.locator('button[title="Copy original message"]').tap()
        page.locator('.conversation-reply-copy button').tap()
        assert page.evaluate('writes') == [WORDS, PINNED, 'Answer.']
        wait_until(page, 'OrreryMobileTerminal.canReference()')
        page.evaluate("""()=>{
          const row=document.querySelector('[data-id=text]');
          window.previous=row.querySelector('.conversation-message-copy button');
          const text=row.querySelector('.conversation-text');text.scrollIntoView({block:'center'});
          getSelection().selectAllChildren(text);document.dispatchEvent(new Event('selectionchange'));
        }""")
        assert page.evaluate('getSelection().toString()') == 'Just these words.'
        page.locator('.reader-selection-reference').wait_for(state='attached')
        # Reuse the IDs on a different page, with the roles reversed.
        events[:] = [reply('text', 'Different answer'), mine('other', 'Different question')]
        page.evaluate("()=>{getSelection().removeAllRanges();OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')}")
        page.locator('[data-id=other].user').wait_for()
        page.evaluate("previous.click()")
        page.locator('[data-id=other] ' + COPY + ' button').press('Enter')
        page.locator('[data-id=text] .conversation-reply-copy button').tap()
        assert page.evaluate('writes') == [WORDS, PINNED, 'Answer.', 'Different question', 'Different answer']


@pytest.mark.parametrize('width,works', [(320, False), (390, True)])
def test_tapping_copy_leaves_text_stickers_and_input_in_place(width, works):
    events = [mine('voice', 'Yes' + VOICE), mine('short', 'OK'), *MARKS, mine('answer', '[Sticker] Continue?\n\nYes'),
              mine('final', 'Last line')]
    with reader(events, provider='codex') as page:
        page.set_viewport_size(dict(width=width, height=844))
        clipboard(page, works)
        assert page.locator(COPY).count() == 4
        page.locator('.conversation-voice-source').focus()
        page.keyboard.press('Tab')
        assert page.locator('[data-id=voice] ' + COPY + ' button:focus').count() == 1
        page.evaluate("document.querySelector('.conversation-list').scrollTop=0")
        before = page.evaluate(PLACES)
        button = page.locator('[data-id=short] ' + COPY + ' button')
        button.tap()
        status = 'Copied' if works else 'Copy unavailable'
        page.locator('[data-id=short] [role=status]', has_text=status).wait_for(state='attached')
        assert page.evaluate('writes') == ['OK'] and page.evaluate(PLACES) == before
        checks = page.evaluate("""selector=>Array.from(document.querySelectorAll(selector),holder=>{
          const box=holder.getBoundingClientRect(),row=holder.parentElement;
          const words=row.querySelector('.conversation-text').getBoundingClientRect();
          const hit=(x,y)=>holder.contains(document.elementFromPoint(x,y));
          return box.left>=0 && box.right<=innerWidth && box.height>=24 && box.top>=words.bottom &&
            box.bottom<=document.querySelector('.reader-input-bar').getBoundingClientRect().top &&
            hit(box.left+12,box.top+1) && hit(box.left+12,box.bottom-1);
        })""", COPY)
        assert all(checks)
        page.locator('.conversation-voice-source').tap()
        assert page.locator('.conversation-voice-source').get_attribute('aria-expanded') == 'true'
        box = page.locator('[data-id=answer]').bounding_box()
        page.touchscreen.tap(box['x'] + 20, box['y'] - 9)
        assert page.locator('.conversation-sticker-question').get_attribute('aria-expanded') == 'true'
        assert page.evaluate('writes') == ['OK']


SENT = 'Also sent to JadeFixture, AmberFixture. You can contact each other via ORRERY Mail.'
ADDRESSED = 'Also addressed to JadeFixture@desk. You can contact each other via ORRERY Mail.'
BODY = '\n\n  **Keep**\nNext line  '
COMMENT = REF + 'Comment on quote 1:\nWhy?\n\nMessage:\n'
AMBIGUOUS = COMMENT + 'Still my comment\n\n' + NEXT
THIRD = NEXT.replace('line2', 'line3')
PARTIAL = 'Reference: CopperFixture · assistant\nRecorded message: line2\n\nNo quote follows'
PASTED_LEAD = 'An example follows.\n\n' + SENT + '\n\nExample text'
PASTED_BLOCK = 'I pasted this:\n\n' + NEXT + 'Quoted example'
ORDINARY = 'Also sent to the library.\n\nA copy is on the desk.'
BOUNDARIES = {
    'sent': (SENT + BODY, None),
    'addressed': (ADDRESSED + BODY, None),
    'quotedSent': (REF + SENT + BODY, None),
    'quotedAddressed': (REF + ADDRESSED + BODY, None),
    'commentAndSent': (COMMENT + SENT + BODY, None),
    'commentOnlySent': (COMMENT + SENT, None),
    'passageAddressed': (DOC + ' | Reply: ' + ADDRESSED + BODY, None),
    'aroundAddressed': (DOC + ' | Around: "Context" | Reply: ' + ADDRESSED + BODY, None),
    'ambiguous': (AMBIGUOUS + 'Comment on quote 2:\nLater\n\nMessage:\nFinish', None),
    'ambiguousBare': (AMBIGUOUS.rstrip(), None),
    'ambiguousNoNote': (AMBIGUOUS + 'Message:\nFinish', None),
    'ambiguousMessage': (COMMENT + 'Still my comment\n\nMessage:\nFinish', None),
    'ambiguousPasted': (REF + 'Comment on quote 1:\nStill my comment\n\n' + THIRD + 'Message:\nPasted\n\n' +
                        NEXT + 'Message:\nFinish', None),
    'ambiguousSecond': (REF + NEXT + 'Comment on quote 2:\nStill my comment\n\n' + THIRD + 'Pasted', None),
    'tagged': ('Still my comment on <system-reminder> tags', None),
    'pastedLead': (REF + PASTED_LEAD, PASTED_LEAD),
    'pastedBlock': (COMMENT + PASTED_BLOCK, 'Why?\n\n' + PASTED_BLOCK),
    'pastedPartial': (REF + 'Comment on quote 1:\nWhy?\n\n' + PARTIAL, 'Why?\n\n' + PARTIAL),
    'ordinaryLead': (ORDINARY, ORDINARY),
}


@pytest.mark.parametrize('key', BOUNDARIES)
def test_recipient_and_comment_boundaries(key):
    text, expected = BOUNDARIES[key]
    with reader([mine(key, text), reply('other', 'Answer.')], provider='codex') as page:
        clipboard(page)
        assert page.locator('.user .conversation-text').text_content() == text.removeprefix(REF).removeprefix(DOC + ' | Reply: ')
        page.locator('.conversation-reply-copy button').tap()
        assert page.evaluate('writes') == ['Answer.']
        page.evaluate("selector=>document.querySelector(selector+' button')?.click()", COPY)
        assert page.evaluate('writes.slice(1)') == ([] if expected is None else [expected])
        assert page.locator(COPY).count() == int(expected is not None)
