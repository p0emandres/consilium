"""One person's setup, in one place.

Nothing about who runs Consilium, where their files are or what they are working toward lives in the code. It comes
from here, in this order: an environment variable, then the config file, then a default that works on a plain
Hermes install. The config file is ~/.consilium/config.json (or the path in CONSILIUM_CONFIG); see config.example.json.
Standard library only.
"""
import json, os, re
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get('CONSILIUM_CONFIG') or HOME / '.consilium' / 'config.json').expanduser()


def _file():
    try:
        v = json.loads(CONFIG_PATH.read_text())
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


FILE = _file()


def get(key, default=None, env=None):
    """A dotted key from the config file ('owner.name'), unless the environment variable `env` is set."""
    if env and os.environ.get(env) not in (None, ''):
        return os.environ[env]
    v = FILE
    for part in key.split('.'):
        v = v.get(part) if isinstance(v, dict) else None
    return default if v in (None, '') else v


def _slug(s, default):
    s = re.sub(r'[^a-z0-9_-]+', '-', str(s or '').lower()).strip('-')
    return s or default


# ---- where things are
PORT = int(get('port', 4791, 'CONSILIUM_PORT'))
HERMES = Path(get('hermes_home', HOME / '.hermes', 'HERMES_HOME')).expanduser()
WORKSPACE = get('workspace', '', 'CONSILIUM_WORKSPACE')         # '' = the folder Hermes mounts at SANDBOX_MOUNT
SANDBOX_MOUNT = '/' + str(get('sandbox_mount', '/workspace')).strip('/')   # what the agents call the workspace
STATE = Path(get('state', REPO / 'state', 'CONSILIUM_STATE')).expanduser()  # the Desk's own notes: marks, chats, caches
DOCKER_HOST = get('docker_host', '', 'DOCKER_HOST')             # '' = Docker's default socket
OFFLINE = str(get('offline', '', 'CONSILIUM_OFFLINE')).lower() in ('1', 'true', 'yes')   # look only: never start or call Hermes or Docker

# ---- who the owner is (the person the agents work for)
OWNER_ID = _slug(get('owner.id', 'owner', 'CONSILIUM_OWNER_ID'), 'owner')     # the id plans and notes use for them
OWNER = str(get('owner.name', '', 'CONSILIUM_OWNER') or 'the owner')         # how sentences name them
OWNER_SHOWN = str(get('owner.name', '', 'CONSILIUM_OWNER') or 'You')         # how the page names them
OTHER_PEOPLE = [_slug(x, '') for x in (get('owner.partners') or []) if _slug(x, '')]   # humans who also own steps in a plan
ABOUT = str(get('about', '') or '')                             # one or two lines on what the work is, for the helpers' prompts

# ---- the seats
AGENTS = get('agents') or {}                                    # {agent id: {"name", "role", "color"}}; all optional
DEFAULT_PLAN = str(get('default_plan', '') or '')               # the project folder used when a command names none
CLAUDE = {'enabled': bool(get('claude.enabled', False)), 'model': get('claude.model', '', 'CONSILIUM_CLAUDE_MODEL'),
          'bin': get('claude.bin', '', 'CONSILIUM_CLAUDE_BIN'), 'dirs': [str(Path(d).expanduser()) for d in (get('claude.dirs') or [])],
          'cwd': get('claude.cwd', ''), 'may_edit_desk': bool(get('claude.may_edit_desk', False))}
TEACHER = {'enabled': bool(get('teacher.enabled', True)), 'model': get('teacher.model', 'haiku')}


def agent_name(aid):
    a = AGENTS.get(aid) if isinstance(AGENTS, dict) else None
    if isinstance(a, dict) and a.get('name'):
        return str(a['name'])
    return 'Hermes' if aid == 'default' else str(aid).capitalize()


def owner_words():
    """A regex that matches the owner in the agents' notes: their name, their id, or the plain word."""
    names = {re.escape(x.lower()) for x in (OWNER_ID, OWNER, 'owner', 'the owner') if x}
    return '(?:' + '|'.join(sorted(names, key=len, reverse=True)) + ')'


def people():
    """Ids of the humans in a plan: the owner and their partners."""
    return (OWNER_ID, *OTHER_PEOPLE)


def public():
    """What the page may know about the setup. Never a path outside the workspace, never a key."""
    return {'owner': {'id': OWNER_ID, 'name': OWNER_SHOWN, 'named': OWNER != 'the owner'}, 'partners': OTHER_PEOPLE,
            'agents': {k: {x: str(v[x]) for x in ('name', 'role', 'color') if isinstance(v, dict) and v.get(x)} for k, v in (AGENTS.items() if isinstance(AGENTS, dict) else [])},
            'claude': CLAUDE['enabled'], 'teacher': TEACHER['enabled'], 'offline': OFFLINE, 'default_plan': DEFAULT_PLAN}


def helper_setup():
    """What the agents' copies of ask.py / plan.py need to know (written next to them as desk.json)."""
    return {'owner_id': OWNER_ID, 'owner': OWNER, 'people': list(people()), 'default_plan': DEFAULT_PLAN, 'mount': SANDBOX_MOUNT}
