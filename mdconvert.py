#!/usr/bin/env python3
import os
import sys
import glob
from subprocess import call
from markdownify import markdownify as md


if len(sys.argv) >= 2:
    one_file = sys.argv[1]
else:
    one_file = None

folder_path = 'todays_splits'
tennis_list = []
cbase_list = []
soccer_list = []
def combine_markdown_files(markdown_list, output_name):
    # Join the files with extra newlines and a separator
    # \n\n---\n\n creates a visual and structural break
    combined_content = "\n\n---\n\n".join(markdown_list)
    with open(output_name, "w", encoding='utf-8') as f:
        f.write(combined_content)


if one_file:
     with open(one_file, 'r', encoding='utf-8') as f:
        html_content = f.read()
        destination_name = os.path.splitext(one_file)[0] + '.md' 
        markdown_content = md(html_content, heading_style="ATX")
        with open(destination_name, 'w', encoding='utf-8') as f:
            f.write(markdown_content)
        call(["rm", one_file])
        sys.exit(0)
else:
    for local_html_path in glob.glob(os.path.join(folder_path, '*.html')):
        with open(local_html_path, 'r', encoding='utf-8') as f:
            html_content = f.read()

        #Convert HTML to Markdown
        # strip=['a', 'img'] can be used to remove links and images if not needed
        markdown_content = md(html_content, heading_style="ATX")

        destination_name = os.path.splitext(local_html_path)[0] + '.md' 

        if "TEN" in destination_name:
            tennis_list.append(markdown_content)
        elif "CBASE" in destination_name:
            cbase_list.append(markdown_content)
        elif "SOC" in destination_name:
            soccer_list.append(markdown_content)
        else: 
            with open(destination_name, 'w', encoding='utf-8') as f:
                f.write(markdown_content)
            call(["rm", local_html_path])
            
        print(f"Saved {destination_name}")

combine_markdown_files(tennis_list, "todays_splits/TEN.md")
print("Saved TEN.md")
combine_markdown_files(cbase_list, "todays_splits/CBASE.md")
print("Saved CBASE.md")
combine_markdown_files(soccer_list, "todays_splits/SOCCER.md")
print("Saved SOCCER.md")


