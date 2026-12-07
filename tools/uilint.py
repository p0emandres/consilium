#!/usr/bin/env python3
"""Consilium UI rules, as a check.  python3 tools/uilint.py [dir] [-v]   (exit 1 on any violation)

The rules live here as data; docs/ui/RULES.md says the same thing in words.  Every rule is a yes/no test on the
source text of server/hud/{index.html,setup.js,bookstats.js}: nothing here needs a browser or a judgement call.
"""
import re, sys, collections
from pathlib import Path

HUD = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else Path(__file__).resolve().parent.parent / 'server' / 'hud'
VERBOSE = '-v' in sys.argv
FILES = ['index.html', 'setup.js', 'bookstats.js']

# ---- the allowed values (change the design here, then make the code match)
SIZES = {10, 11, 12, 13, 14, 15, 17, 20, 24, 28}                       # font-size px
WEIGHTS = {'400', '500', '600'}
TRACKING = {'0', '.02em', '.06em', '.1em', '.16em', '.34em'}           # letter-spacing
RADII = {'0', '4px', '8px', '12px', '16px', '24px', '999px', '50%', 'inherit',
         'var(--m1)', 'var(--m2)', 'var(--m3)'}                         # m1..m3 = the living "membrane" corners
TIMES = {'.15s', '.2s', '.35s', '.45s', '.6s', '.75s'}                 # any transition/animation time under 1s
BLURS = {'var(--blur)', 'blur(6px)'}                                   # floating glass, and the veil behind a modal
LAYERS = {1, 2, 3, 4, 40, 50, 51, 52, 53, 55, 58, 60, 70, 72, 73, 74, 80}
FAMILIES = {'--serif', '--sans', '--mono', '--read'}
RETIRED = ['holo', 'holo2', 'holoGlow', 'gold', 'goldGlow', 'marble', 'stone', 'dim', 'amber', 'green', 'paper', 'glass', 'glass2']
BUDGET = {'index.html': 406_000, 'setup.js': 67_500, 'bookstats.js': 13_200}     # bytes; only ever lowered

out = collections.defaultdict(list)
def bad(rule, f, n, msg): out[rule].append(f'{f}:{n}  {msg}')

def css_contexts(name, text):
    """(line number, css text) for every place CSS is written: the <style> block, CSS template strings, style="" attributes."""
    ctx = []
    for m in re.finditer(r'<style>(.*?)</style>', text, re.S):
        ctx.append((text[:m.start(1)].count('\n') + 1, m.group(1), 'sheet'))
    for m in re.finditer(r'(?:const|let) (?:CSS|css) = `(.*?)`;', text, re.S):
        ctx.append((text[:m.start(1)].count('\n') + 1, m.group(1), 'sheet'))
    for m in re.finditer(r'style="([^"]*)"', text):
        ctx.append((text[:m.start(1)].count('\n') + 1, m.group(1), 'inline'))
    return ctx

for name in FILES:
    p = HUD / name
    if not p.exists(): bad('files', name, 0, 'missing'); continue
    text = p.read_text()
    if len(text.encode()) > BUDGET[name]: bad('R14 size budget', name, 0, f'{len(text.encode())} bytes > {BUDGET[name]}')
    tok = re.search(r'/\* tokens \*/(.*?)/\* end tokens \*/', text, re.S)
    for ln0, css, kind in css_contexts(name, text):
        body = css.replace(tok.group(1), '\n' * tok.group(1).count('\n')) if tok and kind == 'sheet' and tok.group(1) in css else css
        frames = [(m.start(), m.end()) for m in re.finditer(r'@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}', body)]
        in_frames = lambda i: any(a <= i < b for a, b in frames)
        def at(i): return ln0 + body[:i].count('\n')
        for m in re.finditer(r'#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d', body):          # R1
            decl = body[body.rfind(';', 0, m.start()) + 1:m.start()]; decl = decl[decl.rfind('{') + 1:]
            if m.group(0).lower() in ('#000', '#0000') and 'mask' in decl: continue
            bad('R1 colour only from tokens', name, at(m.start()), body[max(0, m.start() - 30):m.end() + 14].strip())
        for m in re.finditer(r'var\(--(' + '|'.join(RETIRED) + r')\)', body):       # R2
            bad('R2 retired token', name, at(m.start()), m.group(0))
        for m in re.finditer(r'font(?:-family)?:([^;}"`]*)', body):                 # R3
            v = m.group(1)
            v = re.sub(r"var\(--[a-z]+\)", "", v)
            if re.search(r'"[A-Z][^"]*"|\b(monospace|sans-serif|serif|Optima|Georgia|Menlo|Baskerville)\b', v):
                bad('R3 font family only via --serif/--sans/--mono/--read', name, at(m.start()), m.group(0)[:70])
        for m in re.finditer(r'font(?:-size)?:([^;}"`]*)', body):                   # R4
            for s in re.findall(r'(?<![\w.-])(\d*\.?\d+)px', m.group(1).split('/')[0]):
                if float(s) not in SIZES: bad('R4 type scale', name, at(m.start()), m.group(0)[:60])
        for m in re.finditer(r'font(?:-weight)?:\s*(?:italic |normal )?(\d{3})\b', body):   # R5
            if m.group(1) not in WEIGHTS: bad('R5 weight', name, at(m.start()), m.group(0))
        for m in re.finditer(r'letter-spacing:\s*([^;}"]+)', body):                # R6
            if m.group(1).strip() not in TRACKING: bad('R6 tracking', name, at(m.start()), m.group(0))
        for m in re.finditer(r'border(?:-[a-z]+-[a-z]+)?-radius:\s*([^;}"]+)', body):   # R7
            if in_frames(m.start()): continue
            for v in m.group(1).replace('!important', '').replace('/', ' ').split():
                if v not in RADII and not re.fullmatch(r'\d+%', v): bad('R7 corner scale', name, at(m.start()), m.group(0)[:60]); break
        for m in re.finditer(r'(?:transition|animation)(?:-duration|-delay)?:([^;}"]+)', body):   # R8
            if 'cubic-bezier' in m.group(1): bad('R8 easing only via --out/--in/--pop', name, at(m.start()), m.group(0)[:80])
            for t in re.findall(r'(?<![\w.-])(\d*\.?\d+)s\b', re.sub(r'calc\([^;]*', '', m.group(1))):
                if 0 < float(t) < 1 and ('.' + t.split('.')[-1] + 's') not in TIMES: bad('R8 motion times', name, at(m.start()), m.group(0)[:80])
        for m in re.finditer(r'backdrop-filter:\s*([^;}"]+)', body):                # R9
            if m.group(1).strip() not in BLURS: bad('R9 blur', name, at(m.start()), m.group(0)[:60])
        for m in re.finditer(r'z-index:\s*(-?\d+)', body):                         # R10
            if int(m.group(1)) not in LAYERS: bad('R10 layer ladder', name, at(m.start()), m.group(0))
        if kind == 'sheet':
            for m in re.finditer(r'!important', body):                             # R11
                rule = body[body.rfind('}', 0, m.start()) + 1:m.start()]
                if not re.search(r'reduced-motion|\.leaving|\.closed|\.full\b|\[hidden\]', body[max(0, body.rfind('@media', 0, m.start())):m.start()] if 'reduced-motion' in body[max(0, m.start() - 400):m.start()] else rule):
                    bad('R11 no !important', name, at(m.start()), rule.strip()[:70])
            seen = collections.Counter()                                            # R13 one definition per selector
            flat = re.sub(r'@(media|keyframes)[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}', '', body)
            for sel in re.findall(r'(?:^|\})\s*([^{}@/]+?)\s*\{', re.sub(r'/\*.*?\*/', '', flat, flags=re.S)):
                seen[re.sub(r'\s+', ' ', sel.strip())] += 1          # the same selector list written twice = one rule split in two
            for s, n in seen.items():
                if n > 1 and s: bad('R13 one rule per selector', name, ln0, f'{s} ×{n}')
        if kind == 'inline' and css.strip() != 'display:none' and '${' not in css and not re.fullmatch(r'\s*(--[\w-]+:[^;]*;?\s*)+', css) and css.strip():   # R12
            bad('R12 no fixed inline style (use a class)', name, ln0, css[:70])
    # R13b: every class and animation the sheet defines is used somewhere
    if name == 'index.html':
        sheet = re.search(r'<style>(.*?)</style>', text, re.S).group(1)
        rest = text.replace(sheet, '') + ''.join((HUD / f).read_text() for f in FILES[1:] if (HUD / f).exists())
        dyn = re.findall(r'[\w-]*\$\{', rest)                                       # class names built in code: "mood-${m}"
        dyn_prefix = {d[:-2] for d in dyn if d[:-2]}
        for c in sorted(set(re.findall(r'\.([a-zA-Z_][\w-]*)', re.sub(r'url\([^)]*\)|\d\.\d|\.\d', '', sheet)))):
            if not re.search(r'(?<![\w-])' + re.escape(c) + r'(?![\w-])', rest) and not any(c.startswith(d) for d in dyn_prefix if len(d) > 1):
                bad('R13 no dead class', name, 0, '.' + c)
        for k in set(re.findall(r'@keyframes\s+([\w-]+)', sheet)):
            if len(re.findall(r'(?<![\w-])' + k + r'(?![\w-])', text)) < 2: bad('R13 no dead animation', name, 0, k)

total = sum(len(v) for v in out.values())
for rule in sorted(out):
    print(f'{rule}: {len(out[rule])}')
    if VERBOSE:
        for l in out[rule][:400]: print('   ', l)
print(f'{"FAIL" if total else "OK"}: {total} violation{"" if total == 1 else "s"} in {HUD}')
sys.exit(1 if total else 0)
