import os
import glob
from markdownify import markdownify as md

folder_path = 'todays_splits'

for local_html_path in glob.glob(os.path.join(folder_path, '*.html')):
    with open(local_html_path, 'r', encoding='utf-8') as f:
        html_content = f.read()

    # Convert HTML to Markdown
    # strip=['a', 'img'] can be used to remove links and images if not needed
    markdown_content = md(html_content, heading_style="ATX")

    destination_name = os.path.splitext(local_html_path)[0] + '.md'
    with open(destination_name, 'w', encoding='utf-8') as f:
        f.write(markdown_content)
        
    print(f"Saved {destination_name}")
