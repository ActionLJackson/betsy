from __future__ import print_function, unicode_literals
import subprocess
import gzip
import os
import datetime
import re
import requests
from bs4 import BeautifulSoup

# Configuration
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Both scripts and cookies.txt are in the same directory
SELENIUM_SCRIPT = os.path.join(BASE_DIR, 'test_dk_gz_cookie.py')
NHL_URL = 'https://vsin.com/nhl'
OUTPUT_GZ = os.path.join(BASE_DIR, 'nhl.html.gz')
PICKS_FILE = os.path.join(BASE_DIR, 'jd_picks.txt')

def run_downloader(url, output_path):
    """
    Runs the selenium downloader script.
    Executes from BASE_DIR so it can find 'cookies.txt'.
    """
    script_path = os.path.abspath(SELENIUM_SCRIPT)
    output_abs_path = os.path.abspath(output_path)
    
    # Use lowercase 'python' for the command
    cmd = ['python', script_path, url, output_abs_path]
    print("Executing: " + ' '.join(cmd))
    
    # Run from BASE_DIR to ensure cookies.txt is found
    try:
        subprocess.check_call(cmd, cwd=BASE_DIR)
    except subprocess.CalledProcessError as e:
        print("Error running selenium script: {}".format(e))
        # Continue anyway if file exists, might be debugging
        if not os.path.exists(output_abs_path):
            raise

def get_todays_links(html_content):
    soup = BeautifulSoup(html_content, 'html.parser')
    today = datetime.date.today()
    
    # VSiN typically uses formats like "January 28, 2026" or "Jan 28, 2026"
    date_formats = [
        '%B %-d, %Y', # January 28, 2026
        '%b %-d, %Y', # Jan 28, 2026
        '%B %d, %Y',  # January 28, 2026
    ]
    
    target_dates = set()
    for fmt in date_formats:
        try:
            d_str = today.strftime(fmt)
            # Ensure we are working with unicode in Py2
            if isinstance(d_str, bytes):
                d_str = d_str.decode('utf-8')
            target_dates.add(d_str)
        except (ValueError, UnicodeDecodeError):
            pass # Handle platforms where %-d is not supported
            
    # Fallback/Additional manual format
    manual_date = "{} {}, {}".format(today.strftime('%B'), today.day, today.year)
    target_dates.add(manual_date)
    print("Searching for articles with dates: {}".format(target_dates))
    
    links = []
    
    # Find text containing the date and traverse up to find the link
    for date_str in target_dates:
        elements = soup.find_all(string=re.compile(re.escape(date_str)))
        for elem in elements:
            parent = elem.parent
            found_link = None
            for _ in range(6): # Search up to 6 levels
                if not parent: break
                
                if parent.name == 'a' and parent.get('href'):
                    found_link = parent['href']
                    break
                
                if parent.name in ['div', 'article', 'li', 'h1', 'h2', 'h3', 'h4']:
                    inner_links = parent.find_all('a', href=True)
                    for l in inner_links:
                        href = l['href']
                        if '/nhl/' in href or 'vsin.com' in href:
                            found_link = href
                            break
                    if found_link:
                        break
                parent = parent.parent
            
            if found_link:
                links.append(found_link)

    unique_links = list(set(links))
    final_links = []
    for link in unique_links:
        if not link.startswith('http'):
            link = 'https://vsin.com' + link if link.startswith('/') else 'https://vsin.com/' + link
        final_links.append(link)
        
    return final_links

def extract_picks_from_url(url):
    print("Scanning {} for picks...".format(url))
    
    try:
        headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.114 Safari/537.36'}
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            html = resp.text
        else:
            raise Exception("Status {}".format(resp.status_code))
    except Exception:
        temp_gz = os.path.join(BASE_DIR, 'temp_sub_page.html.gz')
        run_downloader(url, temp_gz)
        with gzip.open(temp_gz, 'rb') as f:
            html = f.read().decode('utf-8')
        if os.path.exists(temp_gz):
            os.remove(temp_gz)

    soup = BeautifulSoup(html, 'html.parser')
    text = soup.get_text(separator='\n')
    lines = text.split('\n')
    
    picks = []
    unit_regex = re.compile(r'(\d+(?:\.\d+)?)\s*[-]?\s*units?', re.IGNORECASE)
    
    for line in lines:
        clean_line = line.strip()
        if not clean_line: continue
        
        match = unit_regex.search(clean_line)
        if match:
            try:
                val = float(match.group(1))
                if val >= 1.0:
                    picks.append(clean_line)
            except ValueError:
                continue
                
    return picks

def main():
    print("Downloading NHL page...")
    run_downloader(NHL_URL, OUTPUT_GZ)
    
    if not os.path.exists(OUTPUT_GZ):
        print("Error: Output file not found.")
        return

    with gzip.open(OUTPUT_GZ, 'rb') as f:
        content = f.read().decode('utf-8')
        
    links = get_todays_links(content)
    print("Found {} links for today: {}".format(len(links), links))
    all_picks = []
    
    for link in links:
        try:
            picks = extract_picks_from_url(link)
            if picks:
                all_picks.append("\nSource: {}".format(link))
                all_picks.extend(picks)
        except Exception as e:
            print("Error processing {}: {}".format(link, e))
            
    if all_picks:
        with open(PICKS_FILE, 'wb') as f:
            header = "Picks extracted on {}\n".format(datetime.datetime.now())
            divider = "----------------------------------------\n"
            f.write(header.encode('utf-8'))
            f.write(divider.encode('utf-8'))
            picks_text = "\n".join(all_picks)
            f.write(picks_text.encode('utf-8'))
            f.write(b"\n")
        print("Success! Saved {} pick entries to {}".format(len(all_picks), PICKS_FILE))
    else:
        print("No 1-unit+ picks found in today's posts.")

if __name__ == "__main__":
    main()
