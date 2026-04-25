#!/usr/bin/env python3
import os
import re

def migrate():
    py_pattern = re.compile(r'(?<=\[|\()\s*([\'"])python([\'"])\s*(?=[,\]])')
    sh_pattern = re.compile(r'(?<!\w)python\s+([a-zA-Z0-9_\-\.]+?\.py)(?!\w)')
    
    count_py = 0
    count_sh = 0
    
    for root, dirs, files in os.walk('.'):
        if '.git' in dirs:
            dirs.remove('.git')
        if 'venv' in dirs:
            dirs.remove('venv')
            
        for file in files:
            if not file.endswith('.py') and not file.endswith('.sh'):
                continue
                
            if file in ['convert_python3.py']:
                continue
                
            path = os.path.join(root, file)
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    content = f.read()
            except Exception:
                continue
                
            new_content = content
            if file.endswith('.py'):
                new_content = py_pattern.sub(r'\g<1>python3\g<2>', new_content)
                if new_content != content:
                    count_py += 1
            elif file.endswith('.sh'):
                new_content = sh_pattern.sub(r'python3 \1', new_content)
                if new_content != content:
                    count_sh += 1
            
            if new_content != content:
                print(f"Updating {path}")
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(new_content)
                    
    print(f"Updated {count_py} python files and {count_sh} shell files.")

if __name__ == '__main__':
    migrate()
