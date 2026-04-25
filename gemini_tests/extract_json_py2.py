#!/usr/bin/env python2
# -*- coding: utf-8 -*-

import re
import sys

def main():
    if len(sys.argv) != 2:
        print("Usage: python2 extract_picks.py response.json")
        sys.exit(1)

    raw = open(sys.argv[1], "rb").read()

    # Fix common HTML / Gemini artifacts
    raw = raw.replace(")]}'", "")

    # Regex to capture text blocks inside:
    #   "text": " ... "
    pattern = r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"'

    matches = re.findall(pattern, raw)

    if not matches:
        print("No text fields extracted.")
        return

    out = open("picks.txt", "wb")

    for m in matches:
        # Unescape escaped characters (\n, \", etc.)
        try:
            txt = m.decode("unicode_escape")
        except:
            txt = m

        # Clean weird control chars
        txt = "".join(ch for ch in txt if ord(ch) >= 32 or ch in "\n\r\t")

        out.write(txt.encode("utf-8"))
        out.write("\n\n---\n\n")

    out.close()

    print(("Extracted %d picks/text blocks into picks.txt" % len(matches)))

if __name__ == "__main__":
    main()
