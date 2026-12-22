#!/usr/bin/env python3
"""SessionStart hook: runs memory-lint on the current project's Local memory + Global memory and reports briefly
via additionalContext only when there are broken links, public IPs, secret assignments, JWTs, a router over 24,000B,
UNLISTED files (no index points to them), ROUTER-UNLISTED chapters, STRAY files (outside their type folder), or SKIPPED files (could not be read).
- Up to 5 lines, most urgent first: SECRET?, JWT, IP, router size, BROKEN, SKIPPED, then the listing problems
- The same result, a failed check included, is reported once per session (session_id) (not re-injected on resume, clear, or compact restarts)
- Local memory is located by the git common dir (a worktree session sees the main checkout's Local)
- Under paths listed in MEMORY_LINT_SKIP_DIRS (comma list, empty by default) Local is not checked
- A failed check (timeout, a lint that died before its result line, a missing lint script, a config file that is broken or has a value of the wrong type)
  is a [check failed] line, distinct from the normal silent result. Problem lines the lint printed before it stopped follow it, same order and limits.
  Without any memory folder the hook stays silent. Exit 0 on any exception
Config = ~/.claude/memory-lint.json {"allow_ip": ["8.8.8.8"], "max_bytes": 1000}
Manual test: printf '{"cwd":"/path","session_id":"x"}' | python3 ~/.claude/hooks/memory-lint-hook.py"""
import json, os, re, sys, subprocess, hashlib
HOME = os.path.expanduser('~')
LINT = os.path.join(HOME, '.claude', 'scripts', 'memory-lint.py')
CFG = os.path.join(HOME, '.claude', 'memory-lint.json')
SKIP_DIRS = [d for d in os.environ.get('MEMORY_LINT_SKIP_DIRS', '').split(',') if d]
STATE = os.path.join(HOME, '.claude', 'logs', 'memory-lint-hook.state')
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
    """The head line, then up to 5 items within max_bytes, then the number left out."""
    out = [head]
    for it in items[:5]:
        if len(('\n'.join(out + [it])).encode()) > max_bytes:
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
def settings():
    """(allow_ip as a comma list, max_bytes) from the config file. ValueError with the reason when a value has the wrong type."""
    try:
        cfg = json.load(open(CFG, encoding='utf-8'))
    except FileNotFoundError:
        cfg = {}  # no config file = defaults
    except OSError:
        raise ValueError('cannot be read') from None
    except ValueError:
        raise ValueError('is not valid JSON') from None
    if not isinstance(cfg, dict):
        raise ValueError('must be an object')
    allow = cfg.get('allow_ip', ['8.8.8.8'])
    allow = [allow] if isinstance(allow, str) else allow
    if not isinstance(allow, list) or not all(isinstance(p, str) for p in allow):
        raise ValueError('allow_ip must be a string or a list of strings')
    try:
        return ','.join(allow), int(cfg.get('max_bytes', 1000))
    except (TypeError, ValueError, OverflowError):
        raise ValueError('max_bytes must be a number') from None
def local_dir(cwd):
    if any(d in cwd + '/' for d in SKIP_DIRS):
        return None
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
    d = os.path.join(HOME, '.claude', 'projects', re.sub(r'[^A-Za-z0-9]', '-', root), 'memory')  # Claude Code encoding: every non-alphanumeric becomes '-' (user_name → user-name)
    return d if os.path.isdir(d) else None
def read_payload():
    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except Exception:
        payload = {}
    return payload if isinstance(payload, dict) else {}
def main(payload, sid):
    cwd = (payload.get('cwd') or os.getcwd()).rstrip('/')
    dirs = [d for d in (local_dir(cwd), os.path.join(HOME, '.claude', 'memory')) if d and os.path.isdir(d)]
    if not dirs:
        return
    if not os.path.exists(LINT):
        fail(sid, '~/.claude/scripts/memory-lint.py is missing'); return
    try:
        allow, max_bytes = settings()
    except ValueError as e:
        fail(sid, f'memory-lint.json: {e}'); return
    try:
        r = subprocess.run([sys.executable, '-u', LINT, *dirs, '--allow-ip', allow, '--days', '1'], capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired as e:
        partial = e.stdout.decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else e.stdout or ''
        fail(sid, f'timeout {TIMEOUT}s - run python3 ~/.claude/scripts/memory-lint.py by hand', hard_lines(partial), max_bytes); return
    items = hard_lines(r.stdout)
    if r.returncode not in (0, 1) or not (r.stdout.strip().splitlines() or [''])[-1].startswith(RESULT):
        why = f'rc={r.returncode} {error_name(r.stderr or "")}'.rstrip()
        fail(sid, why + ' - run python3 ~/.claude/scripts/memory-lint.py by hand', items, max_bytes); return
    if not items or not first_time(sid, '\n'.join(items)):
        return
    head = f'memory-lint (SessionStart): {len(items)} issue(s) - mask values with a wrapper reference, fix links. Full report = python3 ~/.claude/scripts/memory-lint.py <Local> ~/.claude/memory'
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
