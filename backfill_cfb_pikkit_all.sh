#!/usr/bin/env bash
# ==============================================================================
# backfill_cfb_pikkit_all.sh
#
# Comprehensive Backfill & Probing Pipeline for College Football (CFB) Pikkit Splits
# Across All Seasons & Active Zones (2024, 2025, and Current 2026).
#
# Enriches sports.data games that have existing DraftKings (dk_id) or Circa splits.
#
# Key Prefixes & Range Mappings:
# 1. 2024 Early Season (Weeks 0 - 3):        661fc8de49881a8b80 [0xa21250 -> 0xa21950]
# 2. 2024 Mid Season (Weeks 4 - 7):          661fc8df49881a8b80 [0xa21970 -> 0xa22000]
# 3. 2024 Late October (Weeks 8 - 10):       661fc8df49881a8b80 [0xa22000 -> 0xa22400]
# 4. 2024 November / Rivalry (Weeks 11 - 14): 661fc8df49881a8b80 [0xa22400 -> 0xa22980]
# 5. 2024 Postseason & Bowls:                675622452bfaf1b363 [0xa69da0 -> 0xa6a200]
# 6. 2025 Regular Season (Weeks 0 - 15):     68022383924b5b1211 [0x8eab00 -> 0x8ebe80]
# 7. 2025 Postseason & Bowls:                6936a1dfaaaa647e25 [0x4a4da0 -> 0x4a4df0]
# 8. 2026 Opening Slate (Weeks 0 - 2):       6a2fcd5ee5287fb776 [0xf69d20 -> 0xf69df0]
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DELAY=8.0
STRIDE=4

PREFIX_2024_DE="661fc8de49881a8b80"
PREFIX_2024_DF="661fc8df49881a8b80"
PREFIX_2024_BOWL="675622452bfaf1b363"

PREFIX_2025_REG="68022383924b5b1211"
PREFIX_2025_BOWL="6936a1dfaaaa647e25"

PREFIX_2026_CURR="6a2fcd5ee5287fb776"

echo "======================================================================"
echo "🏈 Starting College Football (CFB) All-Zone Pikkit Probing & DB Enrichment"
echo "Delay: ${DELAY}s | Stride: $STRIDE | Mode: Linear + Probabilistic Jump"
echo "Timestamp: $(date)"
echo "======================================================================"
echo ""

# ----------------------------------------------------------------------
# ZONE 1: 2024 Early Season (Aug 24 - Sep 14, Weeks 0 - 3)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [1/8] 2024 Early Season Slate: Aug 24 - Sep 14 (Weeks 0 - 3)"
echo "    Prefix: $PREFIX_2024_DE"
echo "    Range:  0xa21250 -> 0xa21950"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2024_DE" \
    --start a21250 \
    --end a21950 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 1 (2024 Early Season) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 2: 2024 Mid Season (Sep 21 - Oct 12, Weeks 4 - 7)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [2/8] 2024 Mid Season Slate: Sep 21 - Oct 12 (Weeks 4 - 7)"
echo "    Prefix: $PREFIX_2024_DF"
echo "    Range:  0xa21970 -> 0xa22000"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2024_DF" \
    --start a21970 \
    --end a22000 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 2 (2024 Mid Season) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 3: 2024 Late October (Oct 19 - Nov 02, Weeks 8 - 10)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [3/8] 2024 Late October Slate: Oct 19 - Nov 02 (Weeks 8 - 10)"
echo "    Prefix: $PREFIX_2024_DF"
echo "    Range:  0xa22000 -> 0xa22400"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2024_DF" \
    --start a22000 \
    --end a22400 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 3 (2024 Late October) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 4: 2024 November & Rivalry (Nov 09 - Nov 30, Weeks 11 - 14)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [4/8] 2024 November / Rivalry Slate: Nov 09 - Nov 30 (Weeks 11 - 14)"
echo "    Prefix: $PREFIX_2024_DF"
echo "    Range:  0xa22400 -> 0xa22980"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2024_DF" \
    --start a22400 \
    --end a22980 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 4 (2024 November / Rivalry) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 5: 2024 Postseason & Bowls (Dec 20, 2024 - Jan 02, 2025)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [5/8] 2024 Postseason & Bowls: Dec 20 - Jan 02"
echo "    Prefix: $PREFIX_2024_BOWL"
echo "    Range:  0xa69da0 -> 0xa6a200"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2024_BOWL" \
    --start a69da0 \
    --end a6a200 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 5 (2024 Postseason / Bowls) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 6: 2025 Regular Season (Aug 23 - Dec 13, 2025, Weeks 0 - 15)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [6/8] 2025 Regular Season Slate: Aug 23 - Dec 13 (Weeks 0 - 15)"
echo "    Prefix: $PREFIX_2025_REG"
echo "    Range:  0x8eab00 -> 0x8ebe80"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2025_REG" \
    --start 8eab00 \
    --end 8ebe80 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 6 (2025 Regular Season) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 7: 2025 Postseason & Bowls (Dec 19, 2025 - Jan 19, 2026)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [7/8] 2025 Postseason & Bowls: Dec 19 - Jan 19"
echo "    Prefix: $PREFIX_2025_BOWL"
echo "    Range:  0x4a4da0 -> 0x4a4df0"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2025_BOWL" \
    --start 4a4da0 \
    --end 4a4df0 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "✅ Zone 7 (2025 Postseason / Bowls) complete: $(date)"
echo ""

# ----------------------------------------------------------------------
# ZONE 8: 2026 Current Season Opening Slate (Aug 27 - Sep 06, 2026)
# ----------------------------------------------------------------------
echo "----------------------------------------------------------------------"
echo "▶️ [8/8] 2026 Season Opening Slate: Aug 27 - Sep 06"
echo "    Prefix: $PREFIX_2026_CURR"
echo "    Range:  0xf69d20 -> 0xf69df0"
echo "----------------------------------------------------------------------"
python3 pikkit_probe_event_range.py \
    --prefix "$PREFIX_2026_CURR" \
    --start f69d20 \
    --end f69df0 \
    --target-sport CFB \
    --stride "$STRIDE" \
    --delay "$DELAY" \
    --probabilistic \
    --import-db

echo ""
echo "======================================================================"
echo "🎉 All College Football (CFB) Pikkit Backfill Zones Completed!"
echo "Finished at: $(date)"
echo "======================================================================"
