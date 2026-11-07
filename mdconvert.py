#!/usr/bin/env python3
import os
import sys
import glob
from subprocess import call
from bs4 import BeautifulSoup
from markdownify import markdownify as md


import re

def extract_tables_as_markdown(html_content):
    """
    Parse the HTML, pull out every <table> element, and convert only
    those to markdown.  Falls back to full-page conversion if no tables
    are found (shouldn't normally happen).
    """
    # Pre-clean orphaned <td> tags that VSiN emits without <tr>
    html_content = re.sub(r'(?i)(</tr>\s*)(<td class="text-center no-bottom-border)', r'\1<tr>\2', html_content)

    # Use lxml for robust parsing of malformed HTML tables, fallback to html.parser
    try:
        soup = BeautifulSoup(html_content, "lxml")
    except Exception:
        soup = BeautifulSoup(html_content, "html.parser")

    tables = soup.find_all("table")

    # Pre-clean VSiN ProPicks single-row elements (tr.pp-row) before markdown conversion
    # so rank badges (#1) and market tags (e.g. "2nd half total", "PP") don't glue onto pick text
    for pp_row in soup.select("tr.pp-row"):
        for rank_el in pp_row.select(".pp-rank"):
            rank_el.decompose()
        for tag_el in pp_row.select(".pp-play .pp-tag"):
            tag_txt = tag_el.get_text(strip=True).upper()
            classes = tag_el.get("class") or []
            if tag_txt == "PP" or "player" in classes:
                tag_el.replace_with(" PP")
            else:
                tag_el.decompose()

    if not tables:
        # Fallback: strip scripts/styles then convert everything
        for tag in soup(["script", "style", "head", "nav", "footer"]):
            tag.decompose()
        return md(str(soup), heading_style="ATX").strip()

    parts = []
    for table in tables:
        # Include a caption/heading if there's a nearby <h2>/<h3>/<caption>
        caption = table.find("caption")
        heading = ""
        if caption:
            heading = f"### {caption.get_text(strip=True)}\n\n"
        else:
            # Walk backwards in siblings to find the nearest heading
            for sibling in table.find_all_previous(["h1", "h2", "h3", "h4", "th"]):
                text = sibling.get_text(strip=True)
                if text:
                    heading = f"### {text}\n\n"
                    break

        parts.append(heading + md(str(table), heading_style="ATX").strip())

    return "\n\n---\n\n".join(parts)


if len(sys.argv) >= 2:
    one_file = sys.argv[1]
else:
    one_file = None

repo_dir = os.path.dirname(os.path.abspath(__file__))
folder_path = os.path.join(repo_dir, 'todays_splits')
os.makedirs(folder_path, exist_ok=True)
tennis_list = []
cbase_list = []
soccer_list = []
ufc_list = []


def combine_markdown_files(markdown_list, output_name):
    combined_content = "\n\n---\n\n".join(markdown_list)
    with open(output_name, "w", encoding='utf-8') as f:
        f.write(combined_content)


if one_file:
    with open(one_file, 'r', encoding='utf-8', errors='ignore') as f:
        html_content = f.read()
    destination_name = os.path.splitext(one_file)[0] + '.md'
    markdown_content = extract_tables_as_markdown(html_content)
    with open(destination_name, 'w', encoding='utf-8') as f:
        f.write(markdown_content)
    call(["rm", one_file])
    sys.exit(0)
else:
    for local_html_path in glob.glob(os.path.join(folder_path, '*.html')):
        with open(local_html_path, 'r', encoding='utf-8', errors='ignore') as f:
            html_content = f.read()

        markdown_content = extract_tables_as_markdown(html_content)

        destination_name = os.path.splitext(local_html_path)[0] + '.md'

        if "TEN" in destination_name:
            tennis_list.append(markdown_content)
        elif "CBASE" in destination_name:
            cbase_list.append(markdown_content)
        elif "SOC" in destination_name or "WC" in destination_name:
            soccer_list.append(markdown_content)
        elif "UFC" in destination_name:
            ufc_list.append(markdown_content)
        else:
            with open(destination_name, 'w', encoding='utf-8') as f:
                f.write(markdown_content)
            if "vsin.picks" not in destination_name:
                call(["rm", local_html_path])

        print(f"Saved {destination_name}")

combine_markdown_files(tennis_list, os.path.join(folder_path, "TEN.md"))
print("Saved TEN.md")
combine_markdown_files(cbase_list, os.path.join(folder_path, "CBASE.md"))
print("Saved CBASE.md")
combine_markdown_files(soccer_list, os.path.join(folder_path, "SOCCER.md"))
print("Saved SOCCER.md")
combine_markdown_files(ufc_list, os.path.join(folder_path, "UFC.md"))
print("Saved UFC.md")
