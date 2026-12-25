#!/usr/bin/env python3
"""memory-lint: mechanical check of memory directories (links, wikilinks, frontmatter, public IPs, secret assignments, style, router size, router listing).
Usage: python3 ~/.claude/scripts/memory-lint.py <memory dir>... [--days N] [--allow-ip 8.8.8.8] [--archive]
  --style       print style counts (em/en dash etc.) (off by default)
  --days N      style and frontmatter checks cover only files modified in the last N days (default 2). Links, IPs, secrets are always checked in full
  --allow-ip P  public IPs or CIDRs to allow (comma separated, e.g. public service VIPs). Without it: allow_ip of memory-lint.json in the install folder
                (the parent of scripts/, ~/.claude by default - the file the SessionStart hook reads), and 8.8.8.8,8.8.4.4 when that is not set.
                A memory-lint.json that cannot be used ends the run with exit code 2 and the reason. The option wins, the file is not read then.
                An entry that is neither an IP nor a CIDR, in the file or in the option, also ends the run with exit code 2: the reason names its place, not its value
                (entry <n>, counted after the whole list is split at commas - a blank entry keeps its place)
  --archive     also scan archive/ for IPs and secrets (default is live files only)
Output hides values (first IP octet, secret length only) and prints file:line only.

File classes (subfolders included, recursively):
  archive = anywhere under an archive/ folder / router = the parent folder is named router / live = every other .md
  Two layouts are supported - flat (files at the root, optionally a root router/) and type folders (feedback/ and reference/, each with its own archive/, optionally one root router/).
  Level 1 = MEMORY.md, the index a session reads first. Level 2 = the router chapters (router/<chapter>.md), one line per memory file: "- [title](../path.md) - description".
Exit code 1 (hard) = broken links (level 1 and every router), public IPs, secret assignments, JWTs, level 1 over 24,000B,
  UNLISTED (a live file no index points to, in a memory that has a router - a file inside a type folder needs a main link in a router chapter, a root file of the type-folder layout (todo_, project_ ...) needs either a level 1 link or a router line),
  STRAY (a feedback_ or reference_ file outside its type folder feedback/ or reference/, or a file with another prefix inside a type folder.
    Also checked in a memory with neither a router nor type folders - the very first such file goes into its folder. A flat memory that has only a router is not checked),
  ROUTER-UNLISTED (a router file whose path MEMORY.md does not mention).
Warnings (soft) = DUP (two or more router links to the same file, inside one chapter or across chapters), AUX-MAIN (a main link line under a router's neighbor section - a line appended at the end of the chapter instead of its topic section),
  DUP-TAIL (two or more router lines of one memory share the same trailing description - copied from a grouped line. Tails that are only a source mark (parentheses, a date) or under 12 characters do not count),
  SKIPPED (a .md file or a folder that could not be read, such as a dangling symlink, or a symlinked folder, which is not followed -
    it is not checked, the rest of the run goes on. The result line ends with the number of skipped entries, the exit code does not change),
  not-listed summary (type folders without a router - number of files level 1 does not link), WIKI?,
  size (level 1 = 10,000B for the Global memory (the one with IDENTITY.md), 22,000B for a Local one / 20,000B per router chapter).
Values the secret check skips: one that starts with `$` (a variable), one with `<`, wrapper, masked, REDACTED or placeholder in it,
  and the stock words changeit, postgres, password. A key may be quoted or bold and the value may sit in backticks; in those shapes only a value with a letter and a digit is reported.
Prose exception of the secret check: "key: word" is skipped only when the value is all lowercase letters and Korean text follows.
  Limit: in an English sentence, a key word (secret, token, password ...) followed by a colon and a word of 6 or more letters is reported as SECRET?,
  because a lowercase secret with a note after it looks the same. Drop the colon or reorder the words to avoid it.
Marks read inside memory files (each has a Korean and an English form):
  redirect stub = the first non-empty line after the frontmatter starts with "> Moved:" (or its Korean form) - exempt from UNLISTED
  neighbor section = a router heading that starts with "## Neighbor chapter lessons" (or its Korean form) - names of lessons whose main line lives in another chapter"""
import argparse
import ipaddress
import json
import os
import re
import sys
import time
import unicodedata

CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'memory-lint.json')  # shared with memory-lint-hook.py
DEFAULT_ALLOW_IP = '8.8.8.8,8.8.4.4'


def config_allow_ip():
    """allow_ip of the config file as a comma list, or the default. ValueError with the reason when it cannot be used.
    The hook checks the file by the same rules (settings() in memory-lint-hook.py)."""
    try:
        with open(CONFIG, encoding='utf-8') as f:
            config = json.load(f)
    except FileNotFoundError:
        return DEFAULT_ALLOW_IP
    except OSError:
        raise ValueError('cannot be read') from None
    except (ValueError, RecursionError):
        raise ValueError('is not valid JSON') from None
    if not isinstance(config, dict):
        raise ValueError('must be an object')
    if 'allow_ip' not in config:
        return DEFAULT_ALLOW_IP
    ips = [config['allow_ip']] if isinstance(config['allow_ip'], str) else config['allow_ip']
    if not isinstance(ips, list) or not all(isinstance(p, str) for p in ips):
        raise ValueError('allow_ip must be a string or a list of strings')
    return ','.join(ips)


def networks(allow_ip):
    """The networks of a comma list of IPs and CIDRs. ValueError when an entry is neither: it tells the place of the entry, never its value
    (the hook passes the reason on to the session). The place is counted in the list as split at commas; a blank entry is skipped but keeps its place."""
    found = []
    for nth, part in enumerate((p.strip() for p in allow_ip.split(',')), 1):
        if not part:
            continue
        try:
            found.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            raise ValueError(f'allow_ip entry {nth} is not an IP or a CIDR') from None
    return found


ap = argparse.ArgumentParser()
ap.add_argument('dirs', nargs='+')
ap.add_argument('--days', type=int, default=2)
ap.add_argument('--allow-ip', help='exact IPs or CIDRs (comma separated). Prefix exemptions are not accepted. Default: allow_ip of memory-lint.json, else ' + DEFAULT_ALLOW_IP)
ap.add_argument('--archive', action='store_true')
ap.add_argument('--style', action='store_true', help='also print em/en dash, middle dot, and corner bracket counts (off by default because old files are exempt)')
ap.add_argument('--desc-dates', action='store_true', help='DESC-STALE when the latest date in description is older than the latest date in the body (warning only)')
a = ap.parse_args()
try:
    allow = networks(config_allow_ip() if a.allow_ip is None else a.allow_ip)
except ValueError as e:
    print(f"memory-lint: [check failed] {CONFIG if a.allow_ip is None else '--allow-ip'}: {e}", file=sys.stderr)
    sys.exit(2)


def allowed(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return any(addr in n for n in allow)


PRIV = re.compile(r'^(10\.|127\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|0\.|255\.|169\.254\.)')
IP = re.compile(r'(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?!\d|\.\d)')
SEC = re.compile(r'(?i)(password|passwd|pgpassword|_pw\b|secret|token|api[_-]?key|access[_-]?key)([\'"`*]{0,3})\s*([=:])(\*{0,2})\s*([\'"`]?)([A-Za-z0-9!@#$%^&*._/+-]{6,})')
JWT = re.compile(r'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}')
LINK = re.compile(r'\]\(([^)#\s]+)')
ROUTER_WARN = 20000
ROUTER_LINE = re.compile(r'^- \[.*\]\(([^)#\s]+\.md)\)(.*)$')
ROUTER_TAG = re.compile(r'\[\[router_[A-Za-z0-9_]+\]\]')
# Korean marks and character ranges are written as escapes, outside any f-string (Python 3.11 forbids backslashes there).
AUX_SECTION = ('Neighbor chapter lessons', '\uc774\uc6c3 \uc7a5 \uad50\ud6c8')
REDIRECT_MARK = ('> Moved:', '> \uc774\ub3d9:')
LINK_UNSAFE = re.compile(r'[^A-Za-z0-9._/\uac00-\ud7a3-]')  # \uac00-\ud7a3 = the Hangul syllable block
SOURCE_MARK = re.compile(r'\([^()]*\)|\d+/\d+(?:~\d+)?|\d+\ud68c|\s')  # \ud68c = the Korean counter 'times'
TAIL_MIN = 12
EXEMPT = {'MEMORY.md', 'IDENTITY.md', 'user_profile.md'}
TYPE_PREFIX = ('feedback', 'reference')
now = time.time()
home = os.path.expanduser('~')


def rel(p):
    return os.path.relpath(p, home)


def read(p):
    return open(p, encoding='utf-8', errors='replace').read()


def safe(s):
    return LINK_UNSAFE.sub('?', s)[:80]


def classify(d, onerror):
    """Split the .md files under d into (live, routers, archive) lists of absolute paths. Symlinked folders are not followed, only noted in UNREAD."""
    live, routers, arch = [], [], []
    for dp, dns, fns in os.walk(d, onerror=onerror):
        dns.sort()
        UNREAD[d].update({os.path.join(dp, dn): 'symlinked folder' for dn in dns if os.path.islink(os.path.join(dp, dn))})
        r = os.path.relpath(dp, d)
        parts = [] if r == '.' else r.split(os.sep)
        for fn in sorted(fns):
            if not fn.endswith('.md'):
                continue
            p = os.path.join(dp, fn)
            if 'archive' in parts:
                arch.append(p)
            elif parts and parts[-1] == 'router':
                routers.append(p)
            else:
                live.append(p)
    return live, routers, arch


def readable(files, d):
    """Drop the files that cannot be read (a dangling symlink, no permission) and note them in UNREAD, so one of them does not end the whole run."""
    kept = []
    for f in files:
        try:
            read(f)
        except OSError as e:
            UNREAD[d][f] = type(e).__name__
        else:
            kept.append(f)
    return kept


def is_redirect_stub(path):
    """True when the first non-empty line after the frontmatter is a redirect mark (exempt from UNLISTED)."""
    t = read(path)
    m = re.match(r'---\n.*?\n---\n', t, re.S)
    body = t[m.end():] if m else t
    for l in body.split('\n'):
        if l.strip():
            return l.lstrip().startswith(REDIRECT_MARK)
    return False


def local_links(text):
    return [l for l in LINK.findall(text) if not l.startswith(('http://', 'https://'))]


def nfc(path):
    """One spelling for a name: a link written in NFC finds a file that macOS stored in NFD, but the two strings differ."""
    return unicodedata.normalize('NFC', path)


DIRS = [os.path.abspath(os.path.expanduser(x)) for x in a.dirs]
SCAN = {}
UNREAD = {}  # per memory: path -> reason (exception name, symlinked folder), printed as SKIPPED
names = set()
for d in DIRS:
    UNREAD[d] = {}
    live, routers, arch = classify(d, lambda e: UNREAD[d].update({e.filename: type(e).__name__}))
    live, routers = readable(live, d), readable(routers, d)
    arch = readable([f for f in arch if a.archive or os.path.basename(os.path.dirname(f)) == 'archive'], d)
    SCAN[d] = (live, routers, arch)
    for group, files in (('live', live), ('router', routers), ('archive', arch)):
        for f in files:
            if group == 'archive' and os.path.basename(os.path.dirname(f)) != 'archive':
                continue  # names inside a bundle subfolder (archive/<bundle>/x.md) are not wikilink targets
            b = os.path.basename(f)[:-3]
            names.add(b)
            if group == 'router':
                names.add('router_' + b)
            if group == 'archive':
                names.add('archive/' + b)
            m = re.search(r'^name:\s*(.+)$', read(f), re.M)
            if m:
                names.add(m.group(1).strip().strip('"'))


def check_structure(d, live, routers):
    """Router links, size and listing, UNLISTED, STRAY, DUP, AUX-MAIN, DUP-TAIL. Without a router and type folders only STRAY is checked. Returns the number of hard issues."""
    type_dirs = {p for p in TYPE_PREFIX if os.path.isdir(os.path.join(d, p))}
    hard = 0
    if not routers and not type_dirs:
        for f in live:
            pre = os.path.basename(f).split('_')[0]
            if pre in TYPE_PREFIX:
                print(f'  STRAY {os.path.relpath(f, d)} (move it to {pre}/ and add a MEMORY.md line - create the folder if it is missing)'); hard += 1
        return hard
    tails = {}
    l1_path = os.path.join(d, 'MEMORY.md')
    level1 = read(l1_path) if os.path.exists(l1_path) and l1_path not in UNREAD[d] else ''
    l1_targets = {nfc(os.path.normpath(os.path.join(d, l))) for l in local_links(level1)}
    primary = {}
    for r in routers:
        t = read(r)
        rname = os.path.relpath(r, d)
        links = local_links(t)
        bad = []
        for l in links:
            tgt = os.path.normpath(os.path.join(os.path.dirname(r), l))
            if os.path.exists(tgt):
                primary.setdefault(nfc(tgt), []).append(rname[:-3])
            else:
                bad.append(l)
        size = os.path.getsize(r)
        print(f'- {rname} {size:,}B {"WARN over 20,000B" if size > ROUTER_WARN else "OK"}, links {len(links)}, broken links {len(bad)}')
        for b in bad:
            print(f'  BROKEN {rname}: {safe(b)}'); hard += 1
        in_aux = False
        for i, line in enumerate(t.split('\n'), 1):
            if line.startswith('## '):
                in_aux = line[3:].strip().startswith(AUX_SECTION)
                continue
            m = ROUTER_LINE.match(line)
            if not m:
                continue
            if in_aux:
                print(f'  AUX-MAIN {rname}:{i} {os.path.basename(m.group(1))} (main line under the neighbor section - move it to a topic section)')
            tail = ROUTER_TAG.sub('', m.group(2)).strip(' -')
            # a tail that is only a source mark (parentheses, a date, a count, a one-word project name) is not a description
            residue = SOURCE_MARK.sub('', tail).strip(',-')
            if len(tail) >= TAIL_MIN and len(residue) >= 8:
                tails.setdefault(tail, []).append(f'{rname[:-3]}:{i}')
        # the whole path, not a piece of a longer one (feedback/router/x.md does not name router/x.md); an unreadable MEMORY.md names nothing either way
        if l1_path not in UNREAD[d] and not re.search(r'(?<![\w./-])(?:\./)?' + re.escape(nfc(rname)), nfc(level1)):
            print(f'  ROUTER-UNLISTED {rname}'); hard += 1
    for tail, where in tails.items():
        if len(where) > 1:
            print(f'  DUP-TAIL {", ".join(where)} same trailing description ({len(tail)} chars)')
    router_dirs = {os.path.dirname(os.path.dirname(r)) for r in routers}
    root_router = d in router_dirs
    root_unlisted = []
    for f in live:
        b = os.path.basename(f)
        parent = os.path.dirname(f)
        name = os.path.relpath(f, d)
        pre = b.split('_')[0]
        if parent == d and b in EXEMPT:
            continue
        in_type_dir = os.path.dirname(parent) == d and os.path.basename(parent) in type_dirs
        if type_dirs and pre in TYPE_PREFIX and parent != os.path.join(d, pre):
            print(f'  STRAY {name} (move it to {pre}/ and add a {"router" if routers else "MEMORY.md"} line)'); hard += 1
            continue
        if in_type_dir and pre != os.path.basename(parent):
            print(f'  STRAY {name} (prefix is not {os.path.basename(parent)}_)'); hard += 1
            continue
        if is_redirect_stub(f):
            continue
        owners = primary.get(nfc(f), [])
        if len(owners) > 1:
            print(f'  DUP {name} {",".join(owners)}')
        if parent == d and type_dirs and routers:
            # root file of the type-folder layout (todo_, project_ ...): a level 1 link or a router line is enough
            if not owners and nfc(f) not in l1_targets:
                print(f'  UNLISTED {name}'); hard += 1
        elif root_router or parent in router_dirs or (routers and parent != d):
            if not owners:
                print(f'  UNLISTED {name}'); hard += 1
        elif not routers and (parent == d or in_type_dir):
            if nfc(f) not in l1_targets:
                root_unlisted.append(name)
    if root_unlisted:
        print(f'- not listed {len(root_unlisted)} file(s) (MEMORY.md does not link them - warning): {", ".join(root_unlisted[:5])}{" ..." if len(root_unlisted) > 5 else ""}')
    return hard


hard = 0
for d in DIRS:
    live, routers, arch = SCAN[d]
    scan_arch = arch if a.archive else []
    print(f'### {rel(d)} (live {len(live)} files)')
    for f, why in UNREAD[d].items():
        print(f'  SKIPPED {os.path.relpath(f, d)} ({why} - not checked)')
    # 1. level 1 links and size
    router = os.path.join(d, 'MEMORY.md')
    if os.path.exists(router) and router not in UNREAD[d]:
        t = read(router)
        bad = [l for l in local_links(t) if not os.path.exists(os.path.normpath(os.path.join(d, l)))]
        size = os.path.getsize(router)
        long_lines = [(i, len(l.encode())) for i, l in enumerate(t.split('\n'), 1) if len(l.encode()) > 300]
        if size > 24000:
            hard += 1
        # level 1 warning line: a Global memory (the one with IDENTITY.md) is a trigger list the session reads itself, 10,000B; a Local one stays ahead of the harness auto-load limit (24.4KB), 22,000B
        warn_at = 10000 if os.path.exists(os.path.join(d, 'IDENTITY.md')) else 22000
        print(f'- router {size:,}B {"WARN over 24,000B" if size > 24000 else (f"WARN over {warn_at:,}B" if size > warn_at else "OK")}, broken links {len(bad)}, lines over 300B {len(long_lines)}')
        for b in bad:
            print(f'  BROKEN {safe(b)}'); hard += 1
        for i, n in long_lines:
            print(f'  LONG MEMORY.md:{i} {n}B')
    # 1b. routers and listing
    hard += check_structure(d, live, routers)
    # 2. wikilinks + frontmatter (recent files, router chapters included)
    recent = [f for f in live + routers if now - os.path.getmtime(f) < a.days * 86400 and f != router]
    for f in recent:
        t = read(f)
        name = os.path.relpath(f, d)
        for w in sorted(set(re.findall(r'\[\[([^\]|]+)', t))):
            if w.strip() and w.strip() not in names:
                print(f'  WIKI? {name} -> {w}')
        m = re.search(r'^---\n(.*?)\n---', t, re.S)
        if not m:
            print(f'  NO-FRONTMATTER {name}'); continue
        ty = re.search(r'^\s*type:\s*(\w+)', m.group(1), re.M); ty = ty.group(1) if ty else None
        pre = os.path.basename(f).split('_')[0]
        exp = {'feedback': 'feedback', 'project': 'project', 'reference': 'reference', 'todo': 'project'}.get(pre)
        if exp and ty != exp and f not in routers:
            print(f'  TYPE {name} type={ty} expected={exp}')
        if not re.search(r'^description:', m.group(1), re.M):
            print(f'  NO-DESC {name}')
        if a.desc_dates:
            dm = re.search(r'^description:\s*(.+)$', m.group(1), re.M)

            def _dates(x):
                out = [(int(yy), int(mo), int(dd)) for yy, mo, dd in re.findall(r'(20\d{2})-(\d{2})-(\d{2})', x)]
                out += [(changed.tm_year, int(mo), int(dd)) for mo, dd in re.findall(r'(?<![\d/.:-])(\d{1,2})/(\d{1,2})(?![\d/%])', x) if 1 <= int(mo) <= 12 and 1 <= int(dd) <= 31]
                return out
            if dm:
                changed = time.localtime(os.path.getmtime(f)); mtd = (changed.tm_year, changed.tm_mon, changed.tm_mday)
                dd, bd = _dates(dm.group(1)), [x for x in _dates('\n'.join(l for l in t[m.end():].split('\n') if not l.lstrip().startswith('>'))) if x <= mtd]
                if dd and bd and max(bd) > max(dd):
                    print(f'  DESC-STALE {name} description latest {max(dd)[1]}/{max(dd)[2]} < body latest {max(bd)[1]}/{max(bd)[2]}')
        c = {'dash': t.count('—') + t.count('–'), 'middle-dot': t.count('·'), 'corner-bracket': t.count('「') + t.count('」')}
        c = {k: v for k, v in c.items() if v}
        if c and a.style:
            print(f'  STYLE {name} {c}')
    # 3. public IPs, secrets (all live and router files + archive when asked)
    for f in live + routers + scan_arch:
        for i, l in enumerate(open(f, encoding='utf-8', errors='replace'), 1):
            for m in IP.finditer(l):
                ip = m.group(0); o = [int(x) for x in m.groups()]
                if any(v > 255 for v in o) or PRIV.match(ip) or allowed(ip):
                    continue
                print(f'  IP {rel(f)}:{i} {o[0]}.x.x.x'); hard += 1
            for m in SEC.finditer(l):
                v = m.group(6)
                if (m.group(2) or m.group(4) or m.group(5) == '`') and not (re.search(r'[A-Za-z]', v) and re.search(r'\d', v)):
                    continue  # a quoted or bold key, a value in backticks: mostly prose, so only a value with a letter and a digit counts
                if v.startswith('$') or re.search(r'<|wrapper|masked|REDACTED|\uc608\uc2dc|placeholder', v, re.I) or v in ('changeit', 'postgres', 'password'):
                    continue
                if m.group(3) == ':' and re.fullmatch(r'[a-z]+', v) and re.match(r'\s*[\uac00-\ud7a3]', l[m.end():]):
                    continue  # prose: a lowercase word after the colon, then Korean text
                print(f'  SECRET? {rel(f)}:{i} {m.group(1)}=<len {len(v)}>'); hard += 1
            if JWT.search(l):
                print(f'  JWT {rel(f)}:{i}'); hard += 1
skipped = sum(len(v) for v in UNREAD.values())
note = f', skipped {skipped} (not checked)' if skipped else ''
print(f'=== result: {str(hard) + " issue(s) (links/IP/secrets)" if hard else "links, IP, secrets: 0"}{note} ===')
sys.exit(1 if hard else 0)
