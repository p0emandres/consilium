#!/usr/bin/env python3
"""make_demo.py: a made-up desk to try Consilium on, with no Hermes install and nothing of yours in it.

    python3 examples/make_demo.py [folder]        (default: ./demo)

Writes a pretend Hermes home (two agents with a little history and a scheduled job each), a pretend workspace (notes,
a plan, reports, drafts, a lead list, one open question) and a config that names the owner "Sam" and keeps the desk
offline, then prints the command that serves it. Everything in it is invented: Fernhouse is not a real shop.
Standard library only.
"""
import json, os, sqlite3, subprocess, sys, time
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else 'demo').resolve()
H, W = OUT / 'hermes', OUT / 'workspace'
NOW, TODAY = time.time(), date.today()
day = lambda n: str(TODAY + timedelta(days=n))                      # noqa: E731
head = lambda n: f'{(TODAY + timedelta(days=n)).day} {(TODAY + timedelta(days=n)):%b %Y}'   # noqa: E731  "4 Dec 2026"


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.lstrip('\n'))


def store(home, turns):
    """A Hermes state.db with one conversation: (seconds ago, role, text, [(tool, args)])."""
    home.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(home / 'state.db')
    c.executescript('''
        create table sessions (id text primary key, source text, display_name text, title text, model text, started_at real,
                               input_tokens integer, output_tokens integer, billing_provider text);
        create table messages (id integer primary key, session_id text, timestamp real, role text, content text, tool_calls text,
                               tool_call_id text, tool_name text, reasoning text, reasoning_content text, display_kind text);''')
    c.execute('insert into sessions values (?,?,?,?,?,?,?,?,?)', ('s1', 'cli', '', 'Bot Chat', 'demo-model', NOW - 7200, 1200, 800, 'demo'))
    n = 0
    for ago, role, text, calls in turns:
        tc = []
        for tool, args in calls:
            n += 1
            tc.append({'id': f'c{n}', 'function': {'name': tool, 'arguments': json.dumps(args)}})
        c.execute('insert into messages (session_id, timestamp, role, content, tool_calls) values (?,?,?,?,?)',
                  ('s1', NOW - ago, role, text, json.dumps(tc) if tc else None))
        for i, x in enumerate(tc):
            c.execute('insert into messages (session_id, timestamp, role, content, tool_call_id, tool_name) values (?,?,?,?,?,?)',
                      ('s1', NOW - ago + 2 + i, 'tool', '{"ok": true}', x['id'], x['function']['name']))
    c.commit(); c.close()


def job(home, jid, name, schedule, report):
    (home / 'cron' / 'output' / jid).mkdir(parents=True, exist_ok=True)
    last = datetime.now() - timedelta(hours=5)
    put(home / 'cron' / 'jobs.json', json.dumps({'jobs': [{
        'id': jid, 'name': name, 'enabled': True, 'state': 'scheduled', 'schedule_display': schedule, 'last_status': 'ok',
        'last_run_at': last.isoformat(timespec='seconds'), 'next_run_at': (last + timedelta(days=1)).isoformat(timespec='seconds'),
        'provider': 'demo', 'model': 'demo-model'}]}, indent=1))
    put(home / 'cron' / 'output' / jid / f'{last:%Y-%m-%d_%H-%M-%S}.md',
        f'# Cron Job: {name}\n\n**Run Time:** {last:%Y-%m-%d %H:%M}\n**Status:** ok\n\n## Response\n\n{report}\n')
    c = sqlite3.connect(home / 'cron' / 'executions.db')
    c.execute('create table executions (job_id text, claimed_at text, started_at text, status text, error text)')
    c.execute('insert into executions values (?,?,?,?,?)', (jid, last.isoformat(), last.isoformat(), 'ok', None))
    c.commit(); c.close()


if OUT.exists() and any(OUT.iterdir()):
    sys.exit(f'{OUT} is not empty: pick another folder, or delete it first.')

# ---------------------------------------------------------------- the workspace
put(W / 'shop' / 'STATUS.md', f'''
# Fernhouse care letter: status

_Last updated: {head(0)}_

## Waiting on you
- **Pick the launch price.** Monthly at $6 or yearly at $60; the report compares both. Needed by {day(5)}.
- **Approve the three supplier notes** in `outreach/drafts/` before anything is sent.

## Done this week
- Compared four newsletter tools and wrote up the two that fit.
- Built the first lead list of local growers.
''')
put(W / 'shop' / 'TODO.md', f'''
# To do

- [x] Compare newsletter tools. Owner: scout.
- [~] Draft the first three care letters. Owner: scout. Due by {day(9)}.
- [ ] Sign up for the chosen newsletter tool. Owner: Sam.
- [?] Should the first letter go to the existing customer list?
''')
put(W / 'shop' / 'DECISIONS.md', f'''
# Decisions

## {head(-6)}
- **The letter is paid from the first issue.** No free tier. _(Sam)_
''')
put(W / 'shop' / 'BRIEF.md', '''
# Fernhouse care letter: the brief

Fernhouse is a (made-up) neighbourhood plant shop. The plan: a paid monthly care letter for its customers, with a
plant-of-the-month box later. One person owns the shop; an agent researches and drafts, and nothing is sent or bought
without the owner.
''')
put(W / 'shop' / 'REPORTS' / 'newsletter-tools.md', f'''
# Newsletter tools compared

Checked {day(-3)} on each tool's own pricing page.

| Tool | Price | Paid letters |
|---|---|---|
| Postbox | **Postbox is free up to 500 readers** | yes |
| Leaflet | Leaflet costs $15 a month | yes |

Recommendation: start on Postbox, move when the list passes 500.
''')
put(W / 'shop' / 'REPORTS' / 'pricing' / 'monthly-vs-yearly.md', '''
# Monthly or yearly?

Our own maths, not a quote: at 80 readers, **monthly at $6 brings about $480 a month**; yearly at $60 brings the same
money up front but fewer sign-ups. Shops like ours mostly start monthly.
''')
put(W / 'shop' / 'outreach' / 'growers.csv', '''
name,contact,town,why
Greenhouse Co,hello@greenhouse.example,Northfield,Sells the ferns we feature
Moss & Stone,team@mossandstone.example,Eastby,Terrarium supplies
Petal Works,info@petalworks.example,Northfield,Seasonal cut flowers
''')
put(W / 'shop' / 'outreach' / 'drafts' / 'README.md', '# Supplier notes\n\nThree short notes to local growers. Nothing here has been sent.\n')
for n, (slug, name, mail) in enumerate([('greenhouse-co', 'Greenhouse Co', 'hello@greenhouse.example'), ('moss-stone', 'Moss & Stone', 'team@mossandstone.example'),
                                        ('petal-works', 'Petal Works', 'info@petalworks.example')], 1):
    put(W / 'shop' / 'outreach' / 'drafts' / f'{n:02d}-{slug}.md', f'''
<!-- Sam sends this from the shop's own address. -->
# Note to {name}

**To:** {name}
**Subject:** A feature in the Fernhouse care letter

Hello, I run Fernhouse, a small plant shop nearby. We are starting a monthly care letter and would like to feature
one of your plants in the first issue. Could we talk this week?

## Before Sam sends
- Check the name of the person who answers their email.

## How to send
Email {mail} from the shop's address.
''')
put(W / 'journal' / 'STATUS.md', f'''
# Shop journal

## Done
- Tidied last month's sales notes into one table.

## Needs you
- **Confirm the shop's holiday hours** so the letter can print them. By {day(12)}.
''')
put(W / 'journal' / 'sales-notes.md', '# Sales notes\n\nFerns and pothos sell best; cacti are slow in winter.\n')

plan = {
    'schema': 'plan/1',
    'about': {'what': 'The Fernhouse care letter, from idea to first paid issue.', 'narrative': 'shop/BRIEF.md', 'started': day(-10),
              'updated': day(0), 'updated_by': 'scout', 'paths': 'relative to the workspace'},
    'goal': {'text': '100 paying readers of the Fernhouse care letter within three months.', 'short': '100 paying readers', 'by': day(80),
             'tag': 'Decided', 'decided': day(-6), 'src': 'shop/DECISIONS.md', 'q': 'The letter is paid from the first issue',
             'money_now': {'v': 0, 'tag': 'Verified', 'checked': day(0), 'note': 'Nothing is on sale yet.', 'src': 'shop/STATUS.md', 'q': 'Pick the launch price'},
             'targets': []},
    'gates': [
        {'id': 'A', 'name': 'Choose the tools', 'short': 'tools', 'unlocks': 'a place to publish and take payment', 'owner': 'owner', 'status': 'open',
         'cost': {'floor': {'v': 0, 'tag': 'Verified', 'checked': day(-3), 'src': 'shop/REPORTS/newsletter-tools.md', 'q': 'Postbox is free up to 500 readers'}},
         'facts': [{'what': 'Fallback tool', 'v': 15, 'tag': 'Verified', 'checked': day(-3), 'src': 'shop/REPORTS/newsletter-tools.md', 'q': 'Leaflet costs $15 a month'}],
         'steps': [{'id': 'A1', 'what': 'Compare newsletter tools', 'kind': 'prep', 'owner': 'scout', 'status': 'done', 'done_on': day(-3), 'evidence': ['shop/REPORTS/newsletter-tools.md']},
                   {'id': 'A2', 'what': 'Sign up for the chosen tool', 'kind': 'act', 'owner': 'owner', 'status': 'open'}],
         'src': 'shop/REPORTS/newsletter-tools.md', 'q': 'start on Postbox'},
        {'id': 'B', 'name': 'First issue out', 'short': 'issue one', 'unlocks': 'the first paying readers', 'owner': 'owner', 'status': 'open',
         'cost': {}, 'facts': [],
         'steps': [{'id': 'B1', 'what': 'Draft the first three care letters', 'kind': 'prep', 'owner': 'scout', 'status': 'open'},
                   {'id': 'B2', 'what': 'Send the supplier notes', 'kind': 'act', 'owner': 'owner', 'status': 'open'}],
         'src': 'shop/BRIEF.md', 'q': 'a paid monthly care letter'}],
    'waves': [
        {'id': 0, 'name': 'The letter', 'when': 'month 1', 'cash': 'about $480 a month at 80 readers', 'gates': ['A', 'B'], 'src': 'shop/BRIEF.md', 'q': 'a paid monthly care letter',
         'streams': [{'id': 'letter', 'name': 'Care letter', 'price': '$6 a month', 'price_tag': 'Estimate', 'gates': ['A', 'B'], 'owner': 'owner', 'status': 'open',
                      'src': 'shop/REPORTS/pricing/monthly-vs-yearly.md', 'q': 'monthly at $6 brings about $480 a month',
                      'facts': [{'what': 'Money at 80 readers', 'v': 480, 'tag': 'Estimate', 'src': 'shop/REPORTS/pricing/monthly-vs-yearly.md', 'q': 'monthly at $6 brings about $480 a month'}]}]},
        {'id': 1, 'name': 'The box', 'when': 'later', 'cash': 'not costed yet', 'gates': ['B'], 'src': 'shop/BRIEF.md', 'q': 'plant-of-the-month box later',
         'streams': [{'id': 'box', 'name': 'Plant-of-the-month box', 'price': '?', 'gates': ['B'], 'owner': 'owner', 'status': 'blocked',
                      'src': 'shop/BRIEF.md', 'q': 'plant-of-the-month box later', 'facts': []}]}],
    'milestones': [
        {'id': 'M01', 'what': 'Launch price chosen', 'due': day(5), 'owner': 'owner', 'status': 'open', 'gate': 'A', 'src': 'shop/STATUS.md', 'q': 'Pick the launch price'},
        {'id': 'M02', 'what': 'Three care letters drafted', 'due': day(9), 'owner': 'scout', 'status': 'open', 'gate': 'B', 'src': 'shop/TODO.md', 'q': 'Draft the first three care letters'},
        {'id': 'M03', 'what': 'First issue sent', 'due': day(24), 'owner': 'owner', 'status': 'blocked', 'gate': 'B', 'src': 'shop/BRIEF.md', 'q': 'a paid monthly care letter'}],
    'decisions': [
        {'id': 'D1', 'status': 'decided', 'decided': day(-6), 'ask': 'Free tier or paid from the start?', 'blocks': [], 'src': 'shop/DECISIONS.md', 'q': 'The letter is paid from the first issue'},
        {'id': 'D2', 'status': 'open', 'ask': 'Monthly at $6 or yearly at $60?', 'due': day(5), 'due_why': 'the sign-up page needs a price', 'blocks': ['M01', 'letter'],
         'read': 'Monthly: easier to say yes to, and the report expects the same money.', 'match': 'launch price', 'src': 'shop/REPORTS/pricing/monthly-vs-yearly.md', 'q': 'Shops like ours mostly start monthly'}],
    'conflicts': [], 'found': [], 'superseded': [],
    'contributors': [
        {'id': 'owner', 'name': 'Sam', 'kind': 'human', 'role': 'Owns the shop; decides, sends and pays', 'src': 'shop/BRIEF.md', 'q': 'One person owns the shop'},
        {'id': 'scout', 'name': 'Scout', 'kind': 'agent', 'profile': 'scout', 'role': 'Research and drafts', 'src': 'shop/BRIEF.md', 'q': 'an agent researches and drafts',
         'now': [{'what': 'Drafting the first three care letters', 'src': 'shop/TODO.md', 'q': 'Draft the first three care letters'}],
         'jobs': [{'name': 'shop-morning-scan', 'expect': 'on', 'every_days': 1}]}]}
put(W / 'shop' / 'plan.json', json.dumps(plan, indent=1) + '\n')

# ---------------------------------------------------------------- the pretend Hermes home
put(H / 'config.yaml', f'model:\n  default: demo-model\n  provider: demo\nterminal:\n  docker_volumes:\n    - {W}:/workspace\n')
put(H / 'SOUL.md', '## Who you are\nThe shop\'s general helper. Keep the journal tidy and say plainly what you did.\n')
store(H, [(5400, 'user', 'Tidy last month\'s sales notes.', []),
          (5390, 'assistant', '', [('read_file', {'path': '/workspace/journal/sales-notes.md'}), ('write_file', {'path': '/workspace/journal/sales-notes.md'}),
                                   ('write_file', {'path': '/workspace/journal/STATUS.md'})]),
          (5300, 'assistant', 'Done: the notes are one table now, and the journal says so.', [])])
job(H, 'a1b2c3d4e5f6', 'journal-weekly-tidy', 'every Monday 08:00', '**Found:** Nothing new to file this week.')

S = H / 'profiles' / 'scout'
put(S / 'config.yaml', 'model:\n  default: demo-model\n  provider: demo\n')
put(S / 'SOUL.md', '## Who you are\nScout: research and first drafts for the care letter.\n\n## Lines\nNever send, sign up or pay. Those are the owner\'s.\n')
put(S / 'memories' / 'MEMORY.md', 'The letter is paid from the first issue.§Postbox is the first tool to try.')
put(S / 'skills' / 'research' / 'web-notes' / 'SKILL.md', '---\nname: web-notes\ndescription: "Read a page and write down what it says, with the quote."\n---\n')
store(S, [(3600, 'user', 'Compare newsletter tools for a paid letter.', []),
          (3590, 'assistant', '', [('web_search', {'query': 'paid newsletter tools small shop'}), ('web_extract', {'url': 'https://postbox.example/pricing'})]),
          (3500, 'assistant', '', [('write_file', {'path': '/workspace/shop/REPORTS/newsletter-tools.md'}), ('write_file', {'path': '/workspace/shop/STATUS.md'}),
                                   ('write_file', {'path': '/workspace/shop/outreach/growers.csv'}), ('write_file', {'path': '/workspace/shop/plan.json'})]),
          (3400, 'assistant', 'Two tools fit. The report is in REPORTS, and the price question is waiting on you.', [])])
job(S, 'f6e5d4c3b2a1', 'shop-morning-scan', 'every day 07:30',
    '**Found:** Greenhouse Co lists two new ferns this week.\n\n**Needs you:** **Say whether the new ferns belong in issue one.** They would need a photo by ' + day(7) + '.')
put(H / 'inbox' / 'README.txt', 'Files dropped on the Desk land here.\n')

# ---------------------------------------------------------------- the config, then one real question through ask.py
put(OUT / 'config.json', json.dumps({
    'owner': {'name': 'Sam'}, 'about': 'Fernhouse, a made-up plant shop starting a paid monthly care letter.', 'offline': True,
    'hermes_home': str(H), 'workspace': str(W), 'state': str(OUT / 'state'), 'port': 4799, 'teacher': {'enabled': False},
    'agents': {'scout': {'name': 'Scout', 'role': 'Research & drafts', 'color': '#a6c9a0'}, 'default': {'name': 'Hermes', 'role': 'Shop journal'}}}, indent=1) + '\n')
env = dict(os.environ, CONSILIUM_CONFIG=str(OUT / 'config.json'), DESK_WORKSPACE=str(W), DESK_AGENT='scout')
(W / '_desk').mkdir(exist_ok=True)
r = subprocess.run([sys.executable, str(REPO / 'server' / 'ask.py'), 'new', '--type', 'choice', '--question', 'Monthly at $6 or yearly at $60?',
                    '--why', 'The sign-up page needs a price before issue one.', '--option', 'Monthly | $6 a month; easiest to say yes to',
                    '--option', 'Yearly | $60 up front; fewer sign-ups', '--recommend', 'a', '--reason', 'Same money in the report, lower barrier.',
                    '--answer-format', 'I put the price on the sign-up page draft.', '--decision', 'D2', '--plan', 'shop', '--due', day(5), '--match', 'launch price',
                    '--evidence', 'shop/REPORTS/pricing/monthly-vs-yearly.md'], env=env, capture_output=True, text=True)
if r.returncode:
    print('ask.py refused the demo question:\n' + r.stdout + r.stderr, file=sys.stderr)

print(f'''The demo desk is in {OUT}

Serve it:   CONSILIUM_CONFIG={OUT / "config.json"} python3 {REPO / "server" / "server.py"}
Open it:    http://127.0.0.1:4799/hud

It is offline: it reads the files above and never starts or calls Hermes or Docker. Delete the folder when done.''')
