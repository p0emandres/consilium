# What the Desk reads

The Desk has no database. Everything on the page is read from files your agents already keep, so an agent "reports"
by writing its notes the way it normally would. These are the conventions that make those notes land in the right
place. `<owner>` below is your `owner.name` or `owner.id` from the config; the plain words `you` and `owner` always
work too.

## Whose folder is whose

Each top-level folder in the workspace belongs to the agent whose tool calls name it most (at least three times, and
at least 60% of all mentions). Set `folders` in the config to settle it by hand. A folder nobody owns is not shown.

## Notes

Read from any `.md` whose name starts with `STATUS`, `TODO`, `NEXT`, `WAITING`, `INBOX`, `DECISIONS`, `PROGRESS` or
`CONFIRM`.

| Write this | It shows as |
|---|---|
| A heading like `## Waiting on you`, `## Needs <owner>`, `## Your call`, with list items under it | Needs you, one item each |
| A heading with `Done`, `Finished`, `Shipped`, `Closed` or `Completed` (level 2 or deeper) | Done |
| `- [x] ...` | Done |
| `- [?] ...`, or `- [ ] ... Owner: <owner>.` | Needs you |
| `- [~] ...`, or `- [ ] ... Owner: <agent>.` | In progress |
| "by 12 Dec", "closes 2030-01-15", "deadline 3 March" in an item | Its due date |

The first bold phrase of an item is its title; the rest is the detail.

## Scheduled jobs

Read from Hermes' own cron records. In a job's report, two optional lines are picked out:

```
**Found:** what this run turned up.

**Needs you:** **The one thing to decide.** Why, and by when.
```

## Documents, drafts and leads

- Any `pdf`, `html`, `md`, `csv`, `docx`, `xlsx`, `pptx`, image or `txt` in an owned folder is a document.
- A note inside a folder named `drafts` is an outgoing draft. The Outbox reads `**To:**`, `**Subject:**`, an email
  address under `## How to send`, and stops the body at `## Before <owner> sends` (a checklist for you). A comment
  such as `<!-- <owner> sends this -->` marks it as yours to send. Nothing in a drafts folder is ever sent by the Desk.
- A CSV with a header column called `name`, `company`, `contact` (and the like) and at least two rows is a lead
  list. Stages you set are kept in `_desk/leads.json`; what you mark as sent is logged in `_desk/outreach.csv`.

## Questions

Agents never ask in prose. They run the helper the Desk installs in the workspace:

```sh
python3 /workspace/_desk/bin/ask.py new --type choice --question "..." --why "..." \
    --option "A | what happens" --option "B | what happens" --recommend a --reason "..." --answer-format "..."
python3 /workspace/_desk/bin/ask.py answers        # what you answered since it last looked
python3 /workspace/_desk/bin/ask.py rules          # the whole contract
```

Your answers are appended to `_desk/answers/<agent>.jsonl`, logged in the project's `DECISIONS.md`, and summarised
for every agent in `_desk/CONTEXT.md`.

## A plan

A project folder may hold a `plan.json`: a goal, gates with steps, waves of streams, milestones, decisions and
contributors, each claim tagged `Verified`, `Estimate`, `Quote-needed` or `Decided` and citing a file and an exact
quote. The Desk draws it and checks it; agents change it only through `plan.py done` and `plan.py fact`, which refuse
a claim the check would fail. `python3 server/plan.py rules` lists what is enforced, and `examples/make_demo.py`
writes a small complete plan to copy from.

## What the Desk writes

Only under `<workspace>/_desk/` (`questions/`, `answers/`, `CONTEXT.md`, `DECISIONS.md`, `leads.json`,
`outreach.csv`, `draft-history/`, `glossary/`, `bin/`), plus a project's `DECISIONS.md` and `plan.json` when you
answer a question that settles one of its decisions. Files you drop on the window go to `<hermes_home>/inbox`.
