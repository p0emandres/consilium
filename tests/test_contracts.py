"""The rules agents used to be told in prose, as checks. Every test builds its own throwaway workspace:
nothing here reads or writes a real workspace.

    python3 -m unittest discover -s tests -v
"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

WATCH = Path(__file__).resolve().parent.parent / 'server'
os.environ['CONSILIUM_CONFIG'] = os.devnull      # the defaults, whatever this machine's own config says
sys.path.insert(0, str(WATCH))
import ask, plan  # noqa: E402

PLAN = '''{
  "schema": "plan/1",
  "about": {"what": "test plan", "updated": "2026-12-01", "updated_by": "test"},
  "gates": [
    {"id": "A", "name": "Company", "status": "open",
     "facts": [
       {"what": "Hosting fee", "v": 500, "tag": "Verified", "checked": "2026-12-01", "src": "shop/REPORTS/hosting.md", "q": "Hosting costs $500"}
     ],
     "steps": [
       {"id": "A1", "what": "Hosting route costed", "kind": "prep", "owner": "scout", "status": "done", "done_on": "2026-12-01", "evidence": ["shop/REPORTS/hosting.md"]},
       {"id": "A2", "what": "Write the refund policy", "kind": "prep", "owner": "scout", "status": "open"},
       {"id": "A3", "what": "Send the supplier email", "kind": "act", "owner": "owner", "status": "open"}
     ]}
  ],
  "milestones": [{"id": "M01", "what": "Shop opened", "due": "2027-01-10", "owner": "owner", "status": "open"}],
  "decisions": [
    {"id": "D1", "status": "decided", "decided": "2026-12-01", "ask": "Monthly or yearly?"},
    {"id": "D2", "status": "open", "ask": "Which print service?"}
  ],
  "conflicts": [{"id": "A1", "title": "shares an id with a step on purpose", "status": "open"}]
}
'''


class Workspace(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix='desk-test-'))
        (self.ws / '_desk' / 'bin').mkdir(parents=True)
        (self.ws / '_desk' / 'questions').mkdir()
        (self.ws / '_desk' / 'answers').mkdir()
        (self.ws / 'shop' / 'REPORTS').mkdir(parents=True)
        (self.ws / 'shop' / 'plan.json').write_text(PLAN)
        (self.ws / 'shop' / 'REPORTS' / 'hosting.md').write_text('# Hosting\n\n**Hosting costs $500** one time.\nPrinting: Inkly is $49 a month.\n')
        (self.ws / 'shop' / 'DECISIONS.md').write_text('# Decisions\n\n## 1 Dec 2026\n- Yearly.\n')
        (self.ws / 'shop' / 'STATUS.md').write_text('# Status\n')
        for f in ('ask.py', 'context.py', 'plan.py'):
            shutil.copy(WATCH / f, self.ws / '_desk' / 'bin' / f)
        self.env = dict(os.environ, DESK_WORKSPACE=str(self.ws), DESK_AGENT='scout')
        plan._texts.clear()

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def run_py(self, script, *args):
        return subprocess.run([sys.executable, str(self.ws / '_desk' / 'bin' / script), *args], env=self.env, capture_output=True, text=True)

    def plan_text(self):
        return (self.ws / 'shop' / 'plan.json').read_text()

    def set_plan(self, old, new):
        t = self.plan_text()
        self.assertEqual(t.count(old), 1, old)
        (self.ws / 'shop' / 'plan.json').write_text(t.replace(old, new))
        plan._texts.clear()

    def rules_hit(self):
        return {r for r, _ in plan.check(str(self.ws), 'shop')[0]}


class PlanCheck(Workspace):
    def test_a_sound_plan_passes(self):
        self.assertEqual(plan.check(str(self.ws), 'shop')[0], [])

    def test_tag_must_be_one_of_the_four(self):
        self.set_plan('"tag": "Verified"', '"tag": "Confirmed"')
        self.assertIn('tag', self.rules_hit())

    def test_quote_must_still_be_in_its_source(self):
        self.set_plan('Hosting costs $500', 'Hosting costs $400')
        self.assertIn('cite', self.rules_hit())

    def test_cited_file_must_exist(self):
        self.set_plan('"src": "shop/REPORTS/hosting.md"', '"src": "shop/REPORTS/gone.md"')
        self.assertIn('cite', self.rules_hit())

    def test_done_needs_evidence(self):
        self.set_plan('"owner": "scout", "status": "open"}', '"owner": "scout", "status": "done"}')
        self.assertIn('done', self.rules_hit())

    def test_done_evidence_must_exist(self):
        self.set_plan('"evidence": ["shop/REPORTS/hosting.md"]', '"evidence": ["shop/REPORTS/never-written.md"]')
        self.assertIn('done', self.rules_hit())

    def test_decided_claim_must_be_in_decisions_md(self):
        self.set_plan('"tag": "Verified", "checked": "2026-12-01"', '"tag": "Decided", "decided": "2026-11-20"')
        self.assertIn('decided', self.rules_hit())

    def test_decided_decision_needs_its_date(self):
        self.set_plan('"status": "decided", "decided": "2026-12-01"', '"status": "decided"')
        self.assertIn('decision', self.rules_hit())

    def test_broken_json_is_reported_not_raised(self):
        (self.ws / 'shop' / 'plan.json').write_text(self.plan_text()[:-9])
        self.assertEqual(self.rules_hit(), {'json'})

    def test_step_and_conflict_may_share_an_id(self):
        self.assertNotIn('json', self.rules_hit())


class PlanEdits(Workspace):
    def test_done_changes_one_object_and_keeps_the_formatting(self):
        before = self.plan_text().splitlines()
        r = self.run_py('plan.py', 'done', 'A2', '--evidence', '/workspace/shop/REPORTS/hosting.md', '--on', '2026-12-04')
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.plan_text().splitlines()
        changed = [i for i, (x, y) in enumerate(zip(before, after)) if x != y]
        self.assertEqual(len(before), len(after))
        self.assertEqual(len(changed), 2, 'only the step and the about stamp change')
        step = next(s for s in json.loads(self.plan_text())['gates'][0]['steps'] if s['id'] == 'A2')
        self.assertEqual((step['status'], step['done_on'], step['evidence']), ('done', '2026-12-04', ['shop/REPORTS/hosting.md']))
        self.assertEqual(self.rules_hit(), set())

    def test_done_refuses_missing_evidence(self):
        before = self.plan_text()
        r = self.run_py('plan.py', 'done', 'A2', '--evidence', 'shop/REPORTS/not-there.md')
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.plan_text(), before)

    def test_only_the_owner_finishes_their_own_acts(self):
        before = self.plan_text()
        r = self.run_py('plan.py', 'done', 'A3', '--evidence', 'shop/REPORTS/hosting.md')
        self.assertEqual(r.returncode, 2)
        self.assertIn('owner-only', r.stderr)
        self.assertEqual(self.plan_text(), before)
        r = self.run_py('plan.py', 'done', 'A3', '--evidence', 'shop/STATUS.md')      # where the owner's word is recorded
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_done_is_not_rewritten(self):
        r = self.run_py('plan.py', 'done', 'A1', '--evidence', 'shop/STATUS.md')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('already done', r.stderr)

    def test_fact_needs_an_exact_quote(self):
        before = self.plan_text()
        r = self.run_py('plan.py', 'fact', 'A', '--what', 'Inkly', '--v', '39', '--tag', 'Verified', '--src', 'shop/REPORTS/hosting.md', '--q', 'Inkly is $39 a month')
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.plan_text(), before)

    def test_fact_is_added_and_dated(self):
        r = self.run_py('plan.py', 'fact', 'A', '--what', 'Inkly', '--v', '49', '--tag', 'Verified', '--src', 'shop/REPORTS/hosting.md', '--q', 'Inkly is $49 a month')
        self.assertEqual(r.returncode, 0, r.stderr)
        fact = json.loads(self.plan_text())['gates'][0]['facts'][-1]
        self.assertEqual((fact['v'], fact['tag'], bool(fact['checked'])), (49, 'Verified', True))
        self.assertEqual(self.rules_hit(), set())

    def test_a_suggestion_is_not_a_decision(self):
        r = self.run_py('plan.py', 'fact', 'A', '--what', 'Printing', '--v', 'Inkly', '--tag', 'Decided', '--src', 'shop/REPORTS/hosting.md', '--q', 'Inkly is $49 a month')
        self.assertNotEqual(r.returncode, 0)                                         # no --decided date
        r = self.run_py('plan.py', 'fact', 'A', '--what', 'Printing', '--v', 'Inkly', '--tag', 'Decided', '--decided', '2026-12-03',
                        '--src', 'shop/REPORTS/hosting.md', '--q', 'Inkly is $49 a month')
        self.assertEqual(r.returncode, 2)                                            # DECISIONS.md has nothing that day
        self.assertIn('DECISIONS.md', r.stderr)


class Asking(Workspace):
    ASK = ('new', '--type', 'choice', '--question', 'Which print service: Pressa or Inkly?', '--why', 'Gate D waits on it.',
           '--option', 'Pressa | free tier', '--option', 'Inkly | $49 a month', '--recommend', 'b',
           '--reason', 'Inkly ships faster.', '--answer-format', 'I book the chosen one in the plan.')

    def questions(self):
        return list((self.ws / '_desk' / 'questions').glob('scout/*.json'))

    def test_a_good_question_is_written_and_valid(self):
        r = self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md', '--decision', 'D2')
        self.assertEqual(r.returncode, 0, r.stderr)
        q = json.loads(self.questions()[0].read_text())
        self.assertEqual(ask.validate(q, agent='scout', fid=q['id']), [])
        self.assertEqual((q['decision'], q['plan'], q['recommend']), ('D2', 'shop', 'b'))

    def test_a_recommendation_needs_evidence(self):
        r = self.run_py('ask.py', *self.ASK)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.questions(), [])

    def test_evidence_must_exist(self):
        r = self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/imagined.md')
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.questions(), [])

    def test_a_settled_decision_is_not_asked_again(self):
        r = self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md', '--decision', 'D1')
        self.assertEqual(r.returncode, 2)
        self.assertIn('decided', r.stderr)

    def test_an_unknown_decision_is_refused(self):
        r = self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md', '--decision', 'D99')
        self.assertEqual(r.returncode, 2)

    def test_unread_answers_come_first(self):
        (self.ws / '_desk' / 'answers' / 'scout.jsonl').write_text(json.dumps(
            {'schema': 'desk-answer/1', 'event': 'answer', 'id': 'scout-old', 'agent': 'scout', 'answer': 'yes', 'at': '2026-12-04T10:00:00'}) + '\n')
        r = self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md')
        self.assertEqual(r.returncode, 2)
        self.assertIn('unread', r.stderr)
        self.assertEqual(self.run_py('ask.py', 'answers').returncode, 0)             # reading them clears the way
        r = self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_same_question_is_not_asked_twice(self):
        self.assertEqual(self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md').returncode, 0)
        self.assertEqual(self.run_py('ask.py', *self.ASK, '--evidence', 'shop/REPORTS/hosting.md').returncode, 2)

    def test_two_decisions_in_one_question_are_refused(self):
        q = {'schema': ask.SCHEMA, 'id': 'scout-x-two', 'agent': 'scout', 'asked_at': '2026-12-04T10:00:00', 'type': 'text',
             'question': 'Which printer?\nAnd which bank?', 'why': 'Both block gate A.', 'answer_format': 'I act on it.',
             'reason': 'Only the owner knows.', 'recommend': None}
        self.assertTrue(any('one decision' in e for e in ask.validate(q)))

    def test_the_contract_is_in_the_tool(self):
        for cmd in ('rules', 'schema'):
            r = self.run_py('ask.py', cmd)
            self.assertEqual(r.returncode, 0)
            self.assertGreater(len(r.stdout), 200)
        self.assertEqual(self.run_py('plan.py', 'rules').returncode, 0)
        shown = self.run_py('ask.py', 'schema').stdout
        for field in ask.FIELDS - {'schema', 'status_at', 'withdrawn_reason', 'answered_at', 'later_until', 'currency'}:
            self.assertIn(field, shown, f'schema output is missing {field}')


if __name__ == '__main__':
    unittest.main()
