#!/usr/bin/env bash
# ==============================================================================
# backfill_cfb_pikkit_all.sh
#
# Comprehensive Backfill & Probing Pipeline for College Football (CFB) Pikkit Splits
# Across All Seasons & Active Zones (2024, 2025, and Current 2026).
#
# Focuses on enriching sports.data games that have existing DraftKings (dk_id)
# and Circa splits, leveraging local disk caches in pikkit_db/clean/ & pikkit_splits/
# (over 640+ cached CFB responses load instantly with 0s network delay).
#
# Database Audit Summary (CFB Games with Both DK & Circa Needing Pikkit):
# - 2024 Season: 71 games missing PK (Nov 16 - Dec 27, Weeks 11-14 & Bowls)
# - 2025 Season: 140 games missing PK (Sep 06 - Nov 29, Weeks 2-14)
# - 2026 Season: 0 games missing with both DK & Circa (Weeks 0-2 already 100% cached on disk)
#
# Key Prefixes & Range Mappings:
# 1. 2024 Early Season (Weeks 0 - 3):        661fc8de49881a8b80 [0xa21200 -> 0xa21950]
# 2. 2024 Mid Season (Weeks 4 - 7):          661fc8df49881a8b80 [0xa21970 -> 0xa22000]
# 3. 2024 Late October (Weeks 8 - 10):       661fc8df49881a8b80 [0xa22000 -> 0xa22400]
# 4. 2024 November / Rivalry (Weeks 11 - 14): 661fc8df49881a8b80 [0xa22400 -> 0xa22980] (🔥 66 DK+Circa games)
# 5. 2024 Postseason & Bowls:                675622452bfaf1b363 [0xa69da0 -> 0xa6a200] (🔥 5 DK+Circa games)
# 6A. 2025 September Slate (Weeks 0 - 5):    68022383924b5b1211 [0x8eab00 -> 0x8eaf80] (🔥 27 DK+Circa games)
# 6B. 2025 October Slate (Weeks 6 - 9):      68022383924b5b1211 [0x8eaf80 -> 0x8eb480] (🔥 30 DK+Circa games)
# 6C. 2025 November / Rivalry (Weeks 10-14): 68022383924b5b1211 [0x8eb480 -> 0x8ebaa0] (🔥 83 DK+Circa games)
# 6D. 2025 Championship Week (Week 15):      68022383924b5b1211 [0x8ebaa0 -> 0x8ebe90]
# 7. 2025 Postseason & Bowls:                6936a1dfaaaa647e25 [0x4a4da0 -> 0x4a4df0]
# 8. 2026 Season Opening Slate (Weeks 0 - 3): 6a2fcd5ee5287fb776 [0xf69d20 -> 0xf69e20] (189 cached)
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DELAY=10.0
STRIDE=4

TARGET_ZONE="${1:-ALL}"

PREFIX_2024_DE="661fc8de49881a8b80"
PREFIX_2024_DF="661fc8df49881a8b80"
PREFIX_2024_BOWL="675622452bfaf1b363"

PREFIX_2025_REG="68022383924b5b1211"
PREFIX_2025_BOWL="6936a1dfaaaa647e25"

PREFIX_2026_CURR="6a2fcd5ee5287fb776"

echo "======================================================================"
echo "🏈 College Football (CFB) Targeted Pikkit Probing & DB Backfill"
echo "Target Zone: $TARGET_ZONE | Delay: ${DELAY}s | Stride: $STRIDE"
echo "Cache: pikkit_db/clean/ & pikkit_splits/ (cached files load with 0s delay)"
echo "Timestamp: $(date)"
echo "======================================================================"


# ----------------------------------------------------------------------
# ZONE 3: 2024 Late October (Oct 19 - Nov 02, Weeks 8 - 10)
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "3" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [3/10] 2024 Late October Slate: Oct 19 - Nov 02 (Weeks 8 - 10)"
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
    echo "✅ Zone 3 complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 4: 2024 November & Rivalry (Nov 09 - Nov 30, Weeks 11 - 14)
# 🔥 KEY TARGET: 66 games with both DK and Circa needing Pikkit
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "4" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [4/10] 2024 November / Rivalry Slate: Nov 09 - Nov 30 (Weeks 11 - 14)"
    echo "    Prefix: $PREFIX_2024_DF"
    echo "    Range:  0xa22400 -> 0xa22980 [🔥 66 Games with DK + Circa]"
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
    echo "✅ Zone 4 complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 5: 2024 Postseason & Bowls (Dec 20, 2024 - Jan 02, 2025)
# 🔥 KEY TARGET: 5 games with both DK and Circa needing Pikkit
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "5" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [5/10] 2024 Postseason & Bowls: Dec 20 - Jan 02"
    echo "    Prefix: $PREFIX_2024_BOWL"
    echo "    Range:  0xa69da0 -> 0xa6a200 [🔥 5 Games with DK + Circa]"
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
    echo "✅ Zone 5 complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 6A: 2025 September Slate (Aug 23 - Sep 27, 2025, Weeks 0 - 5)
# 🔥 KEY TARGET: 27 games with both DK and Circa needing Pikkit
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "6A" ] || [ "$TARGET_ZONE" = "6" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [6/10] 2025 September Slate: Aug 23 - Sep 27 (Weeks 0 - 5)"
    echo "    Prefix: $PREFIX_2025_REG"
    echo "    Range:  0x8eab00 -> 0x8eaf80 [🔥 27 Games with DK + Circa]"
    echo "----------------------------------------------------------------------"
    python3 pikkit_probe_event_range.py \
        --prefix "$PREFIX_2025_REG" \
        --start 8eab00 \
        --end 8eaf80 \
        --target-sport CFB \
        --stride "$STRIDE" \
        --delay "$DELAY" \
        --probabilistic \
        --import-db
    echo "✅ Zone 6A complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 6B: 2025 October Slate (Oct 03 - Oct 28, 2025, Weeks 6 - 9)
# 🔥 KEY TARGET: 30 games with both DK and Circa needing Pikkit
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "6B" ] || [ "$TARGET_ZONE" = "6" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [7/10] 2025 October Slate: Oct 03 - Oct 28 (Weeks 6 - 9)"
    echo "    Prefix: $PREFIX_2025_REG"
    echo "    Range:  0x8eaf80 -> 0x8eb480 [🔥 30 Games with DK + Circa]"
    echo "----------------------------------------------------------------------"
    python3 pikkit_probe_event_range.py \
        --prefix "$PREFIX_2025_REG" \
        --start 8eaf80 \
        --end 8eb480 \
        --target-sport CFB \
        --stride "$STRIDE" \
        --delay "$DELAY" \
        --probabilistic \
        --import-db
    echo "✅ Zone 6B complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 6C: 2025 November & Rivalry (Nov 01 - Nov 29, 2025, Weeks 10 - 14)
# 🔥 KEY TARGET: 83 games with both DK and Circa needing Pikkit
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "6C" ] || [ "$TARGET_ZONE" = "6" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [8/10] 2025 November / Rivalry Slate: Nov 01 - Nov 29 (Weeks 10 - 14)"
    echo "    Prefix: $PREFIX_2025_REG"
    echo "    Range:  0x8eb480 -> 0x8ebaa0 [🔥 83 Games with DK + Circa]"
    echo "----------------------------------------------------------------------"
    python3 pikkit_probe_event_range.py \
        --prefix "$PREFIX_2025_REG" \
        --start 8eb480 \
        --end 8ebaa0 \
        --target-sport CFB \
        --stride "$STRIDE" \
        --delay "$DELAY" \
        --probabilistic \
        --import-db
    echo "✅ Zone 6C complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 6D: 2025 Conference Championships (Dec 05 - Dec 13, 2025, Week 15)
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "6D" ] || [ "$TARGET_ZONE" = "6" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [9/10] 2025 Conference Championships: Dec 05 - Dec 13 (Week 15)"
    echo "    Prefix: $PREFIX_2025_REG"
    echo "    Range:  0x8ebaa0 -> 0x8ebe90"
    echo "----------------------------------------------------------------------"
    python3 pikkit_probe_event_range.py \
        --prefix "$PREFIX_2025_REG" \
        --start 8ebaa0 \
        --end 8ebe90 \
        --target-sport CFB \
        --stride "$STRIDE" \
        --delay "$DELAY" \
        --probabilistic \
        --import-db
    echo "✅ Zone 6D complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 7: 2025 Postseason & Bowls (Dec 19, 2025 - Jan 02, 2026)
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "7" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [10/10] 2025 Postseason & Bowls: Dec 19 - Jan 02"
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
    echo "✅ Zone 7 complete: $(date)"
    echo ""
fi

# ----------------------------------------------------------------------
# ZONE 8: 2026 Current Season Slate (Aug 27 - Sep 13, 2026, Weeks 0 - 3)
# ----------------------------------------------------------------------
if [ "$TARGET_ZONE" = "ALL" ] || [ "$TARGET_ZONE" = "8" ]; then
    echo "----------------------------------------------------------------------"
    echo "▶️ [Current] 2026 Season Slate: Aug 27 - Sep 13 (Weeks 0 - 3)"
    echo "    Prefix: $PREFIX_2026_CURR"
    echo "    Range:  0xf69d20 -> 0xf69e20 (189 cached files on disk)"
    echo "----------------------------------------------------------------------"
    python3 pikkit_probe_event_range.py \
        --prefix "$PREFIX_2026_CURR" \
        --start f69d20 \
        --end f69e20 \
        --target-sport CFB \
        --stride "$STRIDE" \
        --delay "$DELAY" \
        --probabilistic \
        --import-db
    echo "✅ Zone 8 complete: $(date)"
    echo ""
fi

echo "======================================================================"
echo "🎉 College Football (CFB) Targeted Pikkit Probing Completed!"
echo "Finished at: $(date)"
echo "======================================================================"
