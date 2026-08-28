#!/usr/bin/env bash
# ==============================================================================
# Backfill 2024 College Football (CFB) Pikkit Splits & Enrich DraftKings Games
#
# Key Insights & Architecture:
# 1. 2024 CFB spans TWO Unix-timestamp batch prefixes:
#    - Prefix DE (661fc8de49881a8b80): Aug 24 -> Sep 14 (Weeks 0 - 3) [0xa21250 -> 0xa21950]
#    - Prefix DF (661fc8df49881a8b80): Sep 21 -> Nov 30 (Weeks 4 - 14) [0xa21970 -> 0xa22980]
# 2. Linear + Stride 4 probing is used so binary search does NOT jump over games.
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DELAY=8.0
STRIDE=4
PREFIX_DE="661fc8de49881a8b80"
PREFIX_DF="661fc8df49881a8b80"

echo "======================================================================"
echo "🏈 Starting 2024 CFB Pikkit Probing & DraftKings DB Enrichment Pipeline"
echo "Delay: ${DELAY}s | Stride: $STRIDE | Mode: Linear Probing"
echo "Timestamp: $(date)"
echo "======================================================================"
echo ""

# ----------------------------------------------------------------------
# BATCH 1: Prefix DE (Early Season: Aug 24 - Sep 14)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [1/4] Early Season Slate: Aug 24 - Sep 14 (Weeks 0 - 3) [Resuming from 0xa21700]"
echo "    Prefix: $PREFIX_DE"
echo "    Range:  0xa21700 -> 0xa21950 (~150 DK Games remaining)"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_DE" \
    --start a21700 \
    --end a21950 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Batch 1 (Prefix DE) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# BATCH 2: Prefix DF (Mid Season: Sep 21 - Oct 12)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [2/4] Mid Season Slate: Sep 21 - Oct 12 (Weeks 4 - 7)"
echo "    Prefix: $PREFIX_DF"
echo "    Range:  0xa21970 -> 0xa22000 (~400 DK Games waiting)"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_DF" \
    --start a21970 \
    --end a22000 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Batch 2 complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# BATCH 3: Prefix DF (Late October: Oct 19 - Nov 02)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [3/4] Late October Slate: Oct 19 - Nov 02 (Weeks 8 - 10)"
echo "    Prefix: $PREFIX_DF"
echo "    Range:  0xa22000 -> 0xa22400 (~380 DK Games waiting)"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_DF" \
    --start a22000 \
    --end a22400 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Batch 3 complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# BATCH 4: Prefix DF (November / Rivalry Weeks: Nov 09 - Nov 30)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [4/4] November & Rivalry Slate: Nov 09 - Nov 30 (Weeks 11 - 14)"
echo "    Prefix: $PREFIX_DF"
echo "    Range:  0xa22400 -> 0xa22980 (~230 DK Games waiting)"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_DF" \
    --start a22400 \
    --end a22980 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "======================================================================"
echo "🎉 All 2024 College Football Pikkit Backfill Batches Completed!"
echo "Finished at: $(date)"
echo "======================================================================"
