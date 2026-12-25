#!/usr/bin/env python3
"""SessionStart hook: runs memory-lint on the current project's Local memory + Global memory and reports briefly
via additionalContext only when there are broken links, public IPs, secret assignments, JWTs, a router over 24,000B,
UNLISTED files (no index points to them), ROUTER-UNLISTED chapters, STRAY files (outside their type folder), or SKIPPED files (could not be read).
- Up to 5 lines, most urgent first: SECRET?, JWT, IP, router size, BROKEN, SKIPPED, then the listing problems
- The same result, a failed check included, is reported once per session (session_id) (not re-injected on resume, clear, or compact restarts)
- Local memory is located by the git common dir (a worktree session sees the main checkout's Local)
- The script, the config and the state file belong to the folder this hook is installed in (the parent of hooks/, ~/.claude by default).
  Memory is looked for in that folder and in ~/.claude, a folder reached by both names once
- Under the folders listed in MEMORY_LINT_SKIP_DIRS (comma list, empty by default) Local is not checked. /a/b or ~/a = that folder and everything below it,
  a name (node_modules) = a folder of that name anywhere. Whole names only, never a piece of one.
  An absolute entry that is not an existing folder (/.keep-out) also matches anywhere, as it did when entries were compared as text
- A failed check (timeout, a lint that died before its result line, a missing lint script, a config file that is broken, has a value of the wrong type
  or an allow_ip entry that is neither an IP nor a CIDR)
  is a [check failed] line, distinct from the normal silent result. Problem lines the lint printed before it stopped follow it, same order and limits.
  Without any memory folder the hook stays silent. Exit 0 on any exception
Config = memory-lint.json in the install folder {"allow_ip": ["8.8.8.8", "8.8.4.4"], "max_bytes": 1000}. The lint reads the same file and holds
  the default allow_ip, so the command in a notice gives the same result by hand
Manual test: printf '{"cwd":"/path","session_id":"x"}' | python3 ~/.claude/hooks/memory-lint-hook.py"""
import json, os, re, shlex, sys, subprocess, hashlib, ipaddress
HOME = os.path.expanduser('~')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the install folder. Not realpath: a symlinked hook belongs to the folder of the link
LINT = os.path.join(ROOT, 'scripts', 'memory-lint.py')
CFG = os.path.join(ROOT, 'memory-lint.json')
STATE = os.path.join(ROOT, 'logs', 'memory-lint-hook.state')
MEMORY_HOMES = (ROOT, os.path.join(HOME, '.claude'))  # Claude Code keeps its memory in ~/.claude even when the hook is installed elsewhere
TIMEOUT = 4  # seconds
RESULT = '=== result: '  # the last line of a finished lint run - without it the lint died, and an uncaught exception also exits 1
OVERSIZE = 'over 24,000B'
# Notice order, most urgent first, so that the 5-line cut never hides a secret behind listing problems
ORDER = ('  SECRET? ', '  JWT ', '  IP ', OVERSIZE, '  BROKEN ', '  SKIPPED ', '  ROUTER-UNLISTED ', '  UNLISTED ', '  STRAY ')
def emit(msg):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': msg}}, ensure_ascii=False))
def hard_lines(stdout):
    """Problem lines of a lint run, most urgent first. The text after the last newline is dropped: a killed run can end in the middle of a line."""
    lines = stdout.split('\n')[:-1]
    return [l.strip() for kind in ORDER for l in lines if (kind in l if kind == OVERSIZE else l.startswith(kind))]
def body(head, items, max_bytes):
    """The head line, then up to 5 items within max_bytes, then the number left out. The first item always fits: long folder names in the head must not hide a secret."""
    out = [head]
    for it in items[:5]:
        if len(out) > 1 and len(('\n'.join(out + [it])).encode()) > max_bytes:
            break
        out.append(it)
    more = len(items) - (len(out) - 1)
    return '\n'.join(out + [f'(+{more} more)'] if more > 0 else out)
def first_time(sid, text):
    """True when this session has not seen this text yet, and remember it. True as well when the state file cannot be used."""
    if not sid:   # no session id: nothing to tell sessions apart by, so tell every time
        return True
    key = f'{sid}:{hashlib.sha256(text.encode()).hexdigest()[:16]}'
    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        seen = open(STATE).read().split('\n') if os.path.exists(STATE) else []
        if key in seen:
            return False
        keep = [s for s in seen if s][-200:] + [key]
        open(STATE, 'w').write('\n'.join(keep) + '\n')
    except Exception:
        pass
    return True
def fail(sid, why, items=(), max_bytes=1000):
    head = f'memory-lint (SessionStart): [check failed] {why}'
    if first_time(sid, '\n'.join([head, *items])):
        emit(body(head, items, max_bytes))
def error_name(stderr):
    """Exception type on the last stderr line, or an empty string. Never the message: it can hold a path or a value."""
    m = re.match(r'([A-Za-z_][\w.]*(?:Error|Exception|Interrupt))(?::|$)', (stderr.strip().splitlines() or [''])[-1])
    return m.group(1) if m else ''
def shown(path):
    """A path for a notice, ready to paste into a shell: ~/ for the user home, quoted when it needs to be."""
    return '~/' + shlex.quote(path[len(HOME) + 1:]) if path.startswith(HOME + os.sep) else shlex.quote(path)
def settings():
    """(allow_ip as a comma list or None when it is not set, max_bytes) from the config file. ValueError with the reason when a value has the wrong type
    or an allow_ip entry is neither an IP nor a CIDR.
    The reading rules and the reasons for allow_ip are the same as in config_allow_ip() and networks() of memory-lint.py."""
    try:
        cfg = json.load(open(CFG, encoding='utf-8'))
    except FileNotFoundError:
        cfg = {}  # no config file = defaults
    except OSError:
        raise ValueError('cannot be read') from None
    except (ValueError, RecursionError):
        raise ValueError('is not valid JSON') from None
    if not isinstance(cfg, dict):
        raise ValueError('must be an object')
    allow = cfg.get('allow_ip', [])
    allow = [allow] if isinstance(allow, str) else allow
    if not isinstance(allow, list) or not all(isinstance(p, str) for p in allow):
        raise ValueError('allow_ip must be a string or a list of strings')
    for nth, part in enumerate((p.strip() for p in ','.join(allow).split(',')), 1):
        if not part:   # skipped, but it keeps its place in the count
            continue
        try:
            ipaddress.ip_network(part, strict=False)
        except ValueError:   # the place of the entry, never its value: this text reaches the session
            raise ValueError(f'allow_ip entry {nth} is not an IP or a CIDR') from None
    try:
        return ','.join(allow) if 'allow_ip' in cfg else None, int(cfg.get('max_bytes', 1000))
    except (TypeError, ValueError, OverflowError):
        raise ValueError('max_bytes must be a number') from None
def names(path):
    """The components of a path."""
    return [p for p in os.path.normpath(path).split(os.sep) if p]
def matches(entry, cwd):
    """True when cwd is under this entry of MEMORY_LINT_SKIP_DIRS (rules in the docstring at the top).
    The given and the real path count on both sides: a link in a skipped folder is under it, wherever the link points."""
    entry = os.path.expanduser(entry)
    paths, want = (names(cwd), names(os.path.realpath(cwd))), names(entry)
    if os.path.isabs(entry):
        if any(path[:len(base)] == base for path in paths for base in (want, names(os.path.realpath(entry)))):
            return True
        if os.path.isdir(entry):
            return False
    return any(path[i:i + len(want)] == want for path in paths for i in range(len(path)))
def skipped(cwd):
    entries = [e.strip() for e in os.environ.get('MEMORY_LINT_SKIP_DIRS', '').split(',')]
    return any(matches(e, cwd or os.sep) for e in entries if e)
def project_root(cwd):
    """The main checkout for a worktree, cwd itself outside git."""
    root = cwd
    try:
        r = subprocess.run(['git', '-C', cwd, 'rev-parse', '--git-common-dir'], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            common = r.stdout.strip()
            if not os.path.isabs(common):
                common = os.path.normpath(os.path.join(cwd, common))
            root = os.path.dirname(common) if os.path.basename(common) == '.git' else root
    except Exception:
        pass
    return root
def identity(folder):
    """What makes two paths the same folder: device and inode, since realpath keeps the letter case it was given. The real path when stat fails."""
    try:
        found = os.stat(folder)
    except OSError:
        return os.path.realpath(folder)
    return found.st_dev, found.st_ino
def memory_dirs(cwd):
    """The memory folders that exist, Local ones first, each real folder once."""
    dirs = [os.path.join(home, 'memory') for home in MEMORY_HOMES]
    if not skipped(cwd):
        project = re.sub(r'[^A-Za-z0-9]', '-', project_root(cwd))  # Claude Code encoding: every non-alphanumeric becomes '-' (user_name → user-name)
        dirs = [os.path.join(home, 'projects', project, 'memory') for home in MEMORY_HOMES] + dirs
    first = {}
    for d in dirs:
        if os.path.isdir(d):
            first.setdefault(identity(d), d)
    return list(first.values())
def read_payload():
    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except Exception:
        payload = {}
    return payload if isinstance(payload, dict) else {}
def main(payload, sid):
    cwd = (payload.get('cwd') or os.getcwd()).rstrip('/')
    dirs = memory_dirs(cwd)
    if not dirs:
        return
    if not os.path.exists(LINT):
        fail(sid, f'{shown(LINT)} is missing'); return
    try:
        allow, max_bytes = settings()
    except ValueError as e:
        fail(sid, f'memory-lint.json: {e}'); return
    by_hand = ' '.join(['python3', *map(shown, [LINT, *dirs])])
    option = [] if allow is None else ['--allow-ip', allow]  # not set: the lint uses its own default
    try:
        r = subprocess.run([sys.executable, '-u', LINT, *dirs, *option, '--days', '1'], capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired as e:
        partial = e.stdout.decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else e.stdout or ''
        fail(sid, f'timeout {TIMEOUT}s - run by hand: {by_hand}', hard_lines(partial), max_bytes); return
    items = hard_lines(r.stdout)
    if r.returncode not in (0, 1) or not (r.stdout.strip().splitlines() or [''])[-1].startswith(RESULT):
        why = f'rc={r.returncode} {error_name(r.stderr or "")}'.rstrip()
        fail(sid, f'{why} - run by hand: {by_hand}', items, max_bytes); return
    if not items or not first_time(sid, '\n'.join(items)):
        return
    head = f'memory-lint (SessionStart): {len(items)} issue(s) - mask values with a wrapper reference, fix links. Full report = {by_hand}'
    emit(body(head, items, max_bytes))
if __name__ == '__main__':
    payload = read_payload()
    sid = str(payload.get('session_id') or '')
    try:
        main(payload, sid)
    except Exception as e:
        fail(sid, type(e).__name__)
        print(f'memory-lint-hook: skip ({type(e).__name__})', file=sys.stderr)
    sys.exit(0)
