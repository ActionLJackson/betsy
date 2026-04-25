#!/usr/bin/env python3
import os

SHEBANG = '#!/usr/bin/env python3\n'

for root, dirs, files in os.walk('.'):
    if '.git' in dirs:
        dirs.remove('.git')
    if 'venv' in dirs:
        dirs.remove('venv')
    for file in files:
        if not file.endswith('.py'):
            continue
        path = os.path.join(root, file)
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            content = f.read()
        if content.startswith('#!'):
            continue  # already has a shebang
        with open(path, 'w', encoding='utf-8') as f:
            f.write(SHEBANG + content)
        print(f"Added shebang: {path}")

print("Done.")
