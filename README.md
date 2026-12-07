# Consilium

A desk for working with your [Hermes](https://github.com/NousResearch/hermes-agent) agents: what each one did, what
it made, and what is waiting on you, with the controls to answer, approve and steer. It is a small local server, one
page, and an optional native Mac window around it.

Consilium is a frame, not a product with opinions about your work. It knows nothing about who you are or what you are
building: your name, your agents' names, your folders and your goals come from a config file and from the files your
agents already keep.

## What it shows

- **The table.** Every agent at a glance: idle, working or stuck, and how much each needs from you.
- **An agent's page.** Needs you, Outbox (drafts shown as the messages they will become), Done, Files, Leads,
  Schedule, and a live step-by-step view of the task it is running.
- **Questions.** Agents ask through one script (`ask.py`); you answer one card at a time; the answer is written to
  the record and handed back to the agent that asked.
- **The plan.** A project's `plan.json` drawn as gates, money, calendar and decisions, with every claim in it checked
  against the files it cites.
- **Agent setup.** Hermes' own settings for each profile, through Hermes' public gateway.
- **Learn this.** Highlight any text and have it taught from the source files (optional; uses the Claude CLI).

## Try it without Hermes

```sh
python3 examples/make_demo.py demo        # writes a made-up desk into ./demo
CONSILIUM_CONFIG=demo/config.json python3 server/server.py
open http://127.0.0.1:4799/hud
```

The demo is offline: it reads its own pretend files and never starts or calls Hermes or Docker.

## Use it with your agents

Needs macOS and Python 3.9 or newer. The server uses the standard library only; `pip install websockets` adds the
live link to the Hermes gateway (without it, messages go through the `hermes` command line).

```sh
mkdir -p ~/.consilium && cp config.example.json ~/.consilium/config.json    # then edit it
python3 server/server.py                                                     # http://127.0.0.1:4791/hud
cd app && ./build.sh                                                         # optional: Consilium.app
```

The app is a window onto the same page, with a Dock badge, notifications, file drop and native PDF windows. It
starts the server by itself and remembers where this repo was when it was built.

### Config

`~/.consilium/config.json`, or the path in `CONSILIUM_CONFIG`. Every key is optional.

| Key | What it is | Default |
|---|---|---|
| `owner.name` | Your name, as the page and the agents' messages use it | "You" / "the owner" |
| `owner.id` | The id plans and notes use for you (`"owner": "..."`) | `owner` |
| `owner.partners` | Ids of other people who own steps in a plan | none |
| `about` | A line or two on what the work is (background for the teacher and the Claude seat) | empty |
| `hermes_home` | Where Hermes keeps its profiles (`HERMES_HOME` also works) | `~/.hermes` |
| `workspace` | The folder your agents share | the folder Hermes mounts at `sandbox_mount` |
| `sandbox_mount` | What the agents call that folder | `/workspace` |
| `port` | Where the page is served (`CONSILIUM_PORT`) | `4791` |
| `state` | The Desk's own notes: marks, chats, caches | `./state` |
| `offline` | Look only: never start or call Hermes or Docker | `false` |
| `agents.<id>` | `name`, `role` and `color` for a profile; the order here is the order on the page | from the profile's name |
| `folders` | `{"folder": "agent id"}` when ownership should not be worked out | worked out |
| `default_plan` | The project folder a command means when it names none | the only one |
| `plan_aliases` | `{"folder": "regex"}`: other words that mean that project | none |
| `teacher` | `enabled`, `model`: "Learn this", through the Claude CLI with no tools | on, `haiku` |
| `claude` | An optional Claude Code seat beside the agents: `enabled`, `model`, `dirs`, `allow`, `deny` | off |
| `phone_container`, `docker_host`, `book.paper_since` | Optional extras; see `server/consilium_config.py` | off |

What the Desk reads in your workspace, and the few conventions that make an agent's notes show up in the right
place, are in [docs/CONVENTIONS.md](docs/CONVENTIONS.md).

## How it is built

```
server/   server.py            the HTTP server (127.0.0.1 only) and the read-only view of what agents are doing
          desk.py              everything the page shows, read from the workspace and Hermes' own stores
          desk_act.py          what you can do from the page: talk, mark, approve, run a job, share a file
          hermes_bridge.py     the link to the Hermes gateway (its public client contract, nothing private)
          ask.py plan.py context.py   the helpers agents run; the Desk copies them into <workspace>/_desk/bin
          questions.py learn.py bookstats.py
          consilium_config.py  the one place a setup is described
          hud/                 the page: index.html (all CSS and most JS), setup.js, bookstats.js
app/      the Mac window (Swift, no Xcode project: build.sh and the Command Line Tools)
docs/     CONVENTIONS.md, ui/RULES.md (the look, as rules a linter checks)
tests/ tools/   `sh tools/check.sh` runs the helper contracts and the UI lint
```

## What it can and cannot touch

- It listens on `127.0.0.1` only and refuses requests whose Host is not that address. Routes that can drive an agent
  need a key made fresh at every start and handed only to the Desk's own page.
- It reads your workspace and Hermes' stores read-only. It writes only: its own `state/`, `<workspace>/_desk/`
  (questions, answers, the shared digest, lead stages), a draft you edit by hand, and, when you answer a question
  that settles a plan decision, that project's `DECISIONS.md` and `plan.json`.
- It never sends anything outside your Mac. Drafts open in Mail for you to send.
- Agent setup can change Hermes settings, including keys, because that is what it is for. It goes through Hermes'
  own API and checks.

## Status

This was pulled out of one person's working setup and generalised. The helper contracts are covered by tests and
the page has been walked against the demo desk. It was built against Hermes Agent 0.23; the live gateway link depends
on Hermes' client contract and has had less testing here than the rest. Expect rough edges, and please say where.

One optional module is specific: the **Book** tab appears only for an agent whose profile has a plugin folder named
`hyperliquid` or `equity`, and reads that account from the exchange read-only. If you do not trade, you will never
see it.

## Licence

MIT. See [LICENSE](LICENSE).
