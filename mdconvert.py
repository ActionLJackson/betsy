import os
import glob
from subprocess import call
from markdownify import markdownify as md

folder_path = 'todays_splits'
tennis_list = []
def combine_markdown_files(markdown_list, output_name):
    # Join the files with extra newlines and a separator
    # \n\n---\n\n creates a visual and structural break
    combined_content = "\n\n---\n\n".join(markdown_list)
    with open(output_name, "w") as f:
        f.write(combined_content)

for local_html_path in glob.glob(os.path.join(folder_path, '*.html')):
    with open(local_html_path, 'r', encoding='utf-8') as f:
        html_content = f.read()

    # Convert HTML to Markdown
    # strip=['a', 'img'] can be used to remove links and images if not needed
    markdown_content = md(html_content, heading_style="ATX")

    destination_name = os.path.splitext(local_html_path)[0] + '.md' 

    if "TEN" in destination_name:
        tennis_list.append(markdown_content)
        call(["rm", local_html_path])
    else: 
        with open(destination_name, 'w', encoding='utf-8') as f:
            f.write(markdown_content)
    
    print(f"Saved {destination_name}")

combine_markdown_files(tennis_list, "todays_splits/TEN.md")
print("Saved TEN.md")


