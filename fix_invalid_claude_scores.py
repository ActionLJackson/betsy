#!/usr/bin/env python3
"""
Fixes invalid model scores (> 10 or improperly parsed) in temp.picks table by re-evaluating
stored prediction text using a strict regex (bounded between 0.0 and 10.0).
"""
import re
import os
import psycopg2

def extract_valid_score(text):
    if not text:
        return None
    
    # 1. Match confidence_score / score / rating label explicitly
    m = re.search(r'(?:confidence_score|confidence|score|rating):\s*([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
    if m:
        try:
            val = float(m.group(1))
            if 0 <= val <= 10:
                return val
        except ValueError:
            pass

    # 2. Match X/10 explicit ratio format bounded between 0 and 10
    m2 = re.search(r'\b([0-9]+(?:\.[0-9]+)?)\s*/\s*10\b', text)
    if m2:
        try:
            val = float(m2.group(1))
            if 0 <= val <= 10:
                return val
        except ValueError:
            pass

    # 3. Keyword fallback
    if "MAD_GOOD_BET" in text:
        return 8.0
    if "VERY_BAD_BET" in text:
        return 2.0
    
    return 5.0


def fix_scores(dry_run=False):
    db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
    conn = psycopg2.connect(db_dsn)
    conn.autocommit = True
    c = conn.cursor()

    # Find rows with invalid scores > 10 or non-null prediction text
    c.execute("""
        SELECT mid, score_openai, score_gemini, score_claude,
               prediction_openai_text, prediction_gemini_text, prediction_claude_text
        FROM temp.picks
        WHERE score_openai > 10 OR score_gemini > 10 OR score_claude > 10
           OR (score_claude IS NULL AND prediction_claude_text IS NOT NULL)
           OR (score_openai IS NULL AND prediction_openai_text IS NOT NULL)
           OR (score_gemini IS NULL AND prediction_gemini_text IS NOT NULL)
    """)
    rows = c.fetchall()
    print(f"[fix_scores] Found {len(rows)} candidate rows to verify in temp.picks.")

    fixed_count = 0

    for mid, s_o, s_g, s_c, t_o, t_g, t_c in rows:
        new_o = extract_valid_score(t_o) if t_o else s_o
        new_g = extract_valid_score(t_g) if t_g else s_g
        new_c = extract_valid_score(t_c) if t_c else s_c

        # Ensure no score exceeds 10.0
        if new_o is not None and new_o > 10: new_o = 5.0
        if new_g is not None and new_g > 10: new_g = 5.0
        if new_c is not None and new_c > 10: new_c = 5.0

        if (new_o != s_o and s_o is not None) or (new_g != s_g and s_g is not None) or (new_c != s_c and s_c is not None) or (s_c is None and new_c is not None):
            print(f"[fix_scores] mid={mid}: OpenAI ({s_o} -> {new_o}), Gemini ({s_g} -> {new_g}), Claude ({s_c} -> {new_c})")
            if not dry_run:
                c.execute("""
                    UPDATE temp.picks
                    SET score_openai = %s,
                        score_gemini = %s,
                        score_claude = %s
                    WHERE mid = %s
                """, (new_o, new_g, new_c, mid))
                fixed_count += 1

    print(f"[fix_scores] Verification & fix complete. Updated {fixed_count} rows.")
    conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Fix invalid model scores in temp.picks")
    parser.add_argument("--dry-run", action="store_true", help="Print fixes without updating DB")
    args = parser.parse_args()

    fix_scores(dry_run=args.dry_run)
