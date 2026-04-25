#!/usr/bin/env python3
import os
import re

# In .py files: ["python3", "script.py" -> ["./script.py"
# Handles both single and double quotes
PY_PATTERN = re.compile(
    r'''([\[\(,]\s*)(['"])python3\2,\s*(['"])([a-zA-Z0-9_\-]+\.py)\3''',
)

# In .sh files: python3 script.py -> ./script.py
SH_PATTERN = re.compile(
    r'(?<!\w)python3 ([a-zA-Z0-9_\-]+\.py)'
)

py_files = 0
sh_files = 0

for root, dirs, files in os.walk('.'):
    if '.git' in dirs:
        dirs.remove('.git')
    if 'venv' in dirs:
        dirs.remove('venv')
    for file in files:
        if file in ['shorten_calls.py']:
            continue
        path = os.path.join(root, file)
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
        except Exception:
            continue

        new_content = content

        if file.endswith('.py'):
            # Replace "python3", "script.py" with "./script.py" preserving surrounding bracket/quote style
            new_content = PY_PATTERN.sub(lambda m: m.group(1) + m.group(3) + './' + m.group(4) + m.group(3), new_content)
            if new_content != content:
                py_files += 1
                print(f"Updated .py: {path}")

        elif file.endswith('.sh'):
            new_content = SH_PATTERN.sub(r'./\1', new_content)
            if new_content != content:
                sh_files += 1
                print(f"Updated .sh: {path}")

        if new_content != content:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(new_content)

print(f"\nDone. Updated {py_files} Python files and {sh_files} shell files.")
