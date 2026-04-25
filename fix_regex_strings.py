#!/usr/bin/env python3
import os
import re

# Match re.match/re.search/re.compile/re.sub/re.findall/re.fullmatch/re.split
# called with a plain string literal (not already raw) that contains regex escapes
RE_CALL = re.compile(
    r"""(re\.(?:match|search|compile|sub|findall|fullmatch|split|subn|finditer))\s*\(\s*(['"])""",
    re.MULTILINE
)

def fix_file(path):
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        content = f.read()

    lines = content.splitlines(keepends=True)
    new_lines = []
    changed = False

    for line in lines:
        new_line = line
        # Only touch lines with a re. call and a string literal starting without 'r'
        if re.search(r're\.(match|search|compile|sub|findall|fullmatch|split|subn|finditer)\s*\(', line):
            # Replace  re.xxx('pattern'  or  re.xxx("pattern"  (not already raw)
            def make_raw(m):
                before_quote = m.group(1)  # e.g. ', or "
                return f'r{before_quote}'

            # Match a non-raw string literal immediately after re.xxx(
            new_line = re.sub(
                r"""(re\.(?:match|search|compile|sub|findall|fullmatch|split|subn|finditer)\s*\()\s*(?!r['"])(['"])""",
                lambda m: m.group(1) + 'r' + m.group(2),
                new_line
            )
            if new_line != line:
                changed = True
        new_lines.append(new_line)

    if changed:
        print(f"Fixed regex strings in {path}")
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(new_lines)

for root, dirs, files in os.walk('.'):
    if '.git' in dirs:
        dirs.remove('.git')
    if 'venv' in dirs:
        dirs.remove('venv')
    for file in files:
        if file.endswith('.py') and file != 'fix_regex_strings.py':
            fix_file(os.path.join(root, file))

print("Done.")
