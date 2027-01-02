"""A reply in the phone Reader has one Copy for all of it, and copies what was recorded."""
import pytest

from mobile_reader_browser import wait_until
from test_mobile_history import run
from test_mobile_sticker_row_browser import FILE, reader, said

REPLY = 'Keep the **large cache**.  \n\n- Long: `996`\n- Short: same\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```sh\nls\n```\n\nLast line. '
LONG = 'Compare them again, and also look at the short inputs, the memory they need and how long the first run takes. ' * 2
COPY = '.conversation-reply-copy'
PLACES = """()=>{const list=document.querySelector('.conversation-list');
  return [list.scrollTop,list.scrollHeight,list.scrollWidth,...[...list.children].flatMap(row=>{const box=row.getBoundingClientRect();return [box.top,box.height]})]}"""


# What Codex records between two messages: the end of one turn and the start of the next. Both rows are hidden.
MARKS = [dict(said(phase, ''), kind='tool', role='assistant', step_turn=dict(id=turn * 32, phase=phase)) for phase, turn in (('end', 'a'), ('start', 'b'))]


def reply(key, text=REPLY, **more):
    return dict(said(key, text, **more), role='assistant')


def test_only_a_whole_reply_has_it():
    run(r'''
      const copied=[],named=(root,name)=>root.all().filter(n=>n.className.split(' ').includes(name));let works=true;
      context.navigator={clipboard:{writeText:async text=>{if(!works)throw Error('refused');copied.push(text);}}};
      const row=(id,role,text,more={})=>({id,kind:'text',role,text,ts:'',truncated:false,...more}),whole='# Title\n\n- **one**  \n\n```sh\nls\n```\n';
      reply=async()=>page([row('mine','user','Hello'),row('update','assistant','Reading it now.',{variant:'update'}),
        row('cut','assistant','The first part',{truncated:true}),row('tool','assistant','Read',{kind:'tool'}),
        row('mail','assistant','Result',{kind:'mail',mail:[{direction:'sent',sender:'Vega',recipients:['Lead'],subject:'Result',body:'Fine.',coverage:'complete'}]}),
        row('shell','user','<bash-input>ls</bash-input>'),row('one','assistant',whole),row('two','assistant','Done.')]);
      const root=C.mount('Vega');body.append(root);await settle();
      const holders=named(root,'conversation-reply-copy');
      assert.deepEqual(holders.map(n=>n.parent.parent.dataset.id),['one','two']);
      assert.deepEqual(named(root,'read-reply').map(n=>n.parent.parent.dataset.id),['cut','one','two']);
      const button=holders[0].children[0];assert.equal(button.getAttribute('aria-label'),'Copy reply');
      const reset=()=>{const [id,timer]=[...timers].find(([,t])=>t.ms===1800);timers.delete(id);timer.f();};
      await button.onclick();assert.deepEqual([copied,button.textContent],[[whole],'Copied']);reset();assert.equal(button.textContent,'Copy');
      works=false;await button.onclick();assert.deepEqual([copied.length,button.textContent],[1,'Copy unavailable']);reset();
      assert.equal(button.textContent,'Copy');C.unmount();
    ''')


@pytest.mark.parametrize('works,words', [(True, 'Copied'), (False, 'Copy unavailable')])
def test_a_tap_copies_the_record_and_moves_nothing(works, words):
    with reader([said('ask', 'Which one?'), reply('first'), said('next', LONG), reply('last', 'Done.')]) as page:
        page.evaluate("""works=>Object.defineProperty(navigator,'clipboard',{configurable:true,
          value:{writeText:async text=>{window.copied=text;if(!works)throw Error('refused')}}})""", works)
        copy = page.locator(f'[data-id=first] {COPY}')
        copy.scroll_into_view_if_needed()
        before = page.evaluate(PLACES)
        copy.locator('button').tap()
        copy.locator('[role=status]', has_text=words).wait_for(state='attached')
        assert page.evaluate('window.copied') == REPLY
        page.wait_for_timeout(700)  # The words roll in.
        assert page.evaluate(PLACES) == before
        page.wait_for_timeout(1500)
        assert copy.locator('button').text_content() == 'Copy' and page.evaluate(PLACES) == before


@pytest.mark.parametrize('width', [320, 390])
def test_it_fits_under_the_reply_without_moving_a_row(width):
    ends = ['One line.', '- one\n- two', '| A |\n|---|\n| 1 |', '```sh\nls\n```', '### Heading', '> quoted']
    after = [said('user', LONG), said('sticker', '[Sticker] Keep it?\n\nYes'), dict(reply('tool', 'Read'), kind='tool'), said('shell', '<bash-input>ls</bash-input>')]
    rows = [reply(f'end{index}', text) for index, text in enumerate(ends)]
    for index, row in enumerate(after):
        rows += [reply(f'before{index}', 'One line.'), row]
    with reader([*rows, reply('film', '![Demo](/workspace/demo.mp4)', files=[dict(FILE, kind='file', label='demo.mp4')]), said('end', 'Thanks')]) as page:
        page.set_viewport_size(dict(width=width, height=844))
        # The words above, the row below, the pixels in which a finger meets Copy, and those it would take from something else.
        seen = page.evaluate("""selector=>[...document.querySelectorAll(selector)].map(copy=>{
          copy.scrollIntoView({block:'center'});
          const row=copy.closest('[data-id]'),box=copy.getBoundingClientRect(),words=document.createRange();
          words.selectNodeContents(row.querySelector('.conversation-text'));
          const above=Math.max(...[...words.getClientRects()].filter(line=>line.height<40).map(line=>line.bottom),
            row.querySelector('.conversation-files')?.getBoundingClientRect().bottom??0);
          let next=row.nextElementSibling;while(!next.getBoundingClientRect().height)next=next.nextElementSibling;
          let finger=0;for(let y=box.top-10;y<box.bottom+10;y++)if(copy.contains(document.elementFromPoint(box.left+20,y+.5)))finger++;
          copy.style.visibility='hidden';let taken=0;for(let y=box.top+1;y<box.bottom-1;y++)if(document.elementFromPoint(box.left+20,y+.5)?.closest('button,a'))taken++;copy.style.visibility='';
          return {id:row.dataset.id,taken,above:copy.querySelector('.reader-copy-roll').getBoundingClientRect().top-above,
            below:next.getBoundingClientRect().top-box.bottom,finger}})""", COPY)
        assert [item['id'] for item in seen] == [f'end{index}' for index in range(6)] + [f'before{index}' for index in range(4)] + ['film']
        assert all(item['above'] >= 0 and item['below'] > -.1 and 24 <= item['finger'] <= 25 and not item['taken'] for item in seen), seen
        # The rows stand where they would without it. Only the file chip and the sticker question needed room.
        page.evaluate("document.querySelectorAll('[data-id=film],[data-id=sticker]').forEach(row=>row.remove())")
        with_copy = page.evaluate(PLACES)
        page.evaluate(f"document.querySelectorAll('{COPY}').forEach(copy=>copy.remove())")
        assert page.evaluate(PLACES) == with_copy


def test_it_is_not_part_of_selected_text():
    with reader([reply('one', 'First reply.'), reply('two', 'Second reply.')]) as page:
        assert page.locator(COPY).count() == 2
        taken = page.evaluate("()=>{getSelection().selectAllChildren(document.querySelector('.conversation-list'));return getSelection().toString()}")
        assert 'First reply.' in taken and 'Second reply.' in taken and 'Cop' not in taken


@pytest.mark.parametrize('hidden', [0, 1, 2])
def test_a_sticker_question_below_keeps_its_touches(hidden):
    with reader([reply('one'), *MARKS[:hidden], said('sticker', '[Sticker] Keep it?\n\nYes')], provider='codex') as page:
        assert (page.locator(COPY).count(), page.locator('.conversation-list>[data-id][hidden]').count()) == (1, hidden)
        # The question takes touches from 10px above its row.
        row = page.locator('[data-id=sticker]').bounding_box()
        page.touchscreen.tap(row['x'] + 20, row['y'] - 9)
        assert page.locator('.conversation-sticker-question').get_attribute('aria-expanded') == 'true'
        assert page.locator(f'{COPY} button').text_content() == 'Copy'


@pytest.mark.parametrize('home_screen', [True, False])
def test_the_last_one_ends_above_the_input_bar(home_screen):
    events = [said('ask', LONG), *(reply(f'reply{index}') for index in range(4))]
    with reader(events, provider='codex') as page:
        events.append(MARKS[0])  # Hidden, so reader() could not wait for it.
        if home_screen:  # There the record ends right at the bar.
            page.add_init_script("Object.defineProperty(navigator,'standalone',{value:true})")
        page.reload()
        wait_until(page, 'window.OrreryMobileTerminal?.inputAvailable()')
        page.evaluate("OrreryMobileTerminal.open('SampleAgent')")
        page.locator('[data-id=end]').wait_for(state='attached')
        assert page.locator('#terminal-sheet[data-reader-viewport]').count() == home_screen
        # An agent at rest has no "Working" line below its last reply.
        room, finger = page.evaluate("""selector=>{
          window.OrreryMobileAgent={forName:()=>({running:true,stale:false,state:'wait'})};OrreryMobileConversation.refreshActivity();
          const list=document.querySelector('.conversation-list'),copy=[...list.querySelectorAll(selector)].at(-1);list.scrollTop=list.scrollHeight;
          const box=copy.getBoundingClientRect();let finger=0;for(let y=box.top-10;y<box.bottom+10;y++)if(copy.contains(document.elementFromPoint(box.left+20,y+.5)))finger++;
          return [document.querySelector('.reader-input-bar').getBoundingClientRect().top-box.bottom,finger]}""", COPY)
        assert room > -.1 and 24 <= finger <= 25, (room, finger)
