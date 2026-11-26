function getCookie(name) {
    const cookies = document.cookie ? document.cookie.split(";") : [];
    for (const cookie of cookies) {
        const trimmed = cookie.trim();
        if (trimmed.startsWith(`${name}=`)) {
            return decodeURIComponent(trimmed.slice(name.length + 1));
        }
    }
    return "";
}

function setGroupState(button, selectedPick, summary) {
    const group = button.closest("[data-consensus-group]");
    if (!group) return;

    group.querySelectorAll(".prediction-button").forEach((item) => {
        item.classList.toggle("is-selected", item.dataset.pick === selectedPick);
        item.disabled = false;
    });

    const summaryNode = group.querySelector("[data-consensus-summary]");
    if (summaryNode) {
        summaryNode.textContent = summary || "No picks";
    }
}

async function updateConsensus(button) {
    const group = button.closest("[data-consensus-group]");
    if (!group) return;

    group.querySelectorAll(".prediction-button").forEach((item) => {
        item.disabled = true;
    });

    const payload = {
        sports_data_id: Number(group.dataset.sportsDataId),
        market: group.dataset.market,
        pick: button.dataset.pick,
    };

    try {
        const response = await fetch(document.body.dataset.consensusUrl, {
            method: "POST",
            headers: {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-CSRFToken": getCookie("csrftoken"),
            },
            body: JSON.stringify(payload),
        });
        const contentType = response.headers.get("content-type") || "";
        let data = {};
        if (contentType.includes("application/json")) {
            data = await response.json();
        } else {
            if (response.redirected || response.status === 401 || response.status === 403) {
                window.location.assign("/accounts/login/");
                return;
            }
            throw new Error(`Server error (${response.status})`);
        }
        if (!response.ok || !data.ok) {
            if (response.status === 401 && (data.login_url || response.url)) {
                window.location.assign(data.login_url || "/accounts/login/");
                return;
            }
            throw new Error(data.error || "Consensus update failed");
        }
        setGroupState(button, data.pick, data.summary);
        if (data.detail_url) {
            window.location.assign(data.detail_url);
        } else if (data.analysis_error) {
            throw new Error(data.analysis_error);
        }
    } catch (error) {
        const summaryNode = group.querySelector("[data-consensus-summary]");
        if (summaryNode) {
            summaryNode.textContent = error.message;
        }
        group.querySelectorAll(".prediction-button").forEach((item) => {
            item.disabled = false;
        });
    }
}

document.addEventListener("click", (event) => {
    const glossaryBadge = event.target.closest("[data-glossary-url]");
    if (glossaryBadge) {
        event.preventDefault();
        event.stopPropagation();
        window.location.assign(glossaryBadge.dataset.glossaryUrl);
        return;
    }

    const button = event.target.closest(".prediction-button");
    if (button) {
        event.preventDefault();
        updateConsensus(button);
        return;
    }

    // Mobile Market Tab Switcher
    const tabBtn = event.target.closest(".mobile-tab-btn");
    if (tabBtn) {
        const targetPaneId = tabBtn.dataset.marketTab;
        const card = tabBtn.closest(".mobile-game-card");
        if (card && targetPaneId) {
            card.querySelectorAll(".mobile-tab-btn").forEach((btn) => btn.classList.remove("active"));
            tabBtn.classList.add("active");

            card.querySelectorAll(".mobile-market-pane").forEach((pane) => {
                if (pane.id === targetPaneId) {
                    pane.classList.add("active");
                } else {
                    pane.classList.remove("active");
                }
            });
        }
        return;
    }

    // Open Mobile Game List Modal
    const openModalBtn = event.target.closest("[data-open-modal]");
    if (openModalBtn) {
        const modalType = openModalBtn.dataset.openModal;
        openGameListModal(modalType);
        return;
    }

    // Modal Close Button or Backdrop
    if (event.target.closest(".game-modal-close") || event.target.classList.contains("game-modal-backdrop")) {
        closeGameListModal();
        return;
    }

    // Anchor Link Click -> Smooth Scroll & Modal Dismissal
    const anchorLink = event.target.closest('a[href*="#game-"]');
    if (anchorLink) {
        const href = anchorLink.getAttribute("href");
        if (href && href.includes("#game-")) {
            const hash = href.substring(href.indexOf("#game-"));
            event.preventDefault();
            closeGameListModal();
            scrollToGameAnchor(hash);
        }
    }
});

// ESC Key closes modal
document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
        closeGameListModal();
    }
});

// Initial Hash & Hashchange Event Handlers
document.addEventListener("DOMContentLoaded", () => {
    if (window.location.hash && window.location.hash.includes("#game-")) {
        setTimeout(() => {
            scrollToGameAnchor(window.location.hash);
        }, 250);
    }
});

window.addEventListener("hashchange", () => {
    if (window.location.hash && window.location.hash.includes("#game-")) {
        scrollToGameAnchor(window.location.hash);
    }
});

function openGameListModal(type) {
    const modal = document.getElementById("game-list-modal");
    const titleEl = document.getElementById("game-modal-title");
    const bodyEl = document.getElementById("game-modal-body");
    if (!modal || !titleEl || !bodyEl) return;

    let jsonScriptId = "actionable-games-json";
    let titleText = "⚡ Actionable Games";
    if (type === "decision_tree") {
        jsonScriptId = "decision-tree-games-json";
        titleText = "🌳 Decision Tree Plays";
    } else if (type === "ai") {
        jsonScriptId = "ai-games-json";
        titleText = "🤖 AI Graded Games";
    } else if (type === "top_signals") {
        jsonScriptId = "top-signals-json";
        titleText = "🔥 Top Signals";
    }

    const scriptNode = document.getElementById(jsonScriptId);
    let games = [];
    if (scriptNode) {
        try {
            games = JSON.parse(scriptNode.textContent);
        } catch (err) {
            console.error("Failed to parse modal games JSON:", err);
        }
        if (type === "top_signals" && scriptNode.dataset && scriptNode.dataset.thresholdText) {
            titleText = `🔥 Top Signals (${scriptNode.dataset.thresholdText})`;
        }
    }

    titleEl.textContent = `${titleText} (${games.length})`;
    bodyEl.innerHTML = "";

    if (games.length === 0) {
        bodyEl.innerHTML = '<div class="muted font-xs">No games available</div>';
    } else {
        games.forEach((game) => {
            const link = document.createElement("a");
            link.href = `#game-${game.game_id}`;
            link.className = "modal-game-item";
            link.textContent = game.label;
            bodyEl.appendChild(link);
        });
    }

    modal.classList.add("is-open");
    modal.setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
}

function openRecordModal(type) {
    const modal = document.getElementById("game-list-modal");
    const titleEl = document.getElementById("game-modal-title");
    const bodyEl = document.getElementById("game-modal-body");
    if (!modal || !titleEl || !bodyEl) return;

    let attr = "data-vsin-win";
    let titleText = "⚡ VSiN Record Games";
    if (type === "betsy") {
        attr = "data-betsy-win";
        titleText = "B Betsy AI Record Games (AI score > 7.5)";
    } else if (type === "gap") {
        attr = "data-gap75-win";
        titleText = "🔥 Gap 75+ Record Games";
    }

    const cardMap = new Map();
    document.querySelectorAll(`.market-card[${attr}]`).forEach((card) => {
        const key = `${card.dataset.gameId}_${card.dataset.marketLabel}`;
        if (!cardMap.has(key)) {
            cardMap.set(key, card);
        }
    });

    const items = [];
    let winsCount = 0;
    let lossesCount = 0;

    cardMap.forEach((card) => {
        const winVal = card.getAttribute(attr);
        if (winVal === "1") winsCount++;
        else if (winVal === "0") lossesCount++;

        items.push({
            isWin: winVal === "1",
            gameId: card.dataset.gameId || "",
            gameTitle: card.dataset.gameTitle || "Game",
            gameDate: card.dataset.gameDate || "",
            marketLabel: card.dataset.marketLabel || "",
            pickLabel: card.dataset.pickLabel || "",
            aiScore: parseFloat(card.dataset.aiScore || 0),
            combinedGap: Math.abs(parseFloat(card.dataset.combinedGap || 0)),
            rawGap: parseFloat(card.dataset.combinedGap || 0),
            vsinCount: parseInt(card.dataset.vsinCount || 0, 10),
        });
    });

    // Sort items:
    // 1. AI score descending
    // 2. Combined gap descending
    // 3. VSiN capper count descending (highest first) for VSiN & tiebreaking
    items.sort((a, b) => {
        if (b.aiScore !== a.aiScore) {
            return b.aiScore - a.aiScore;
        }
        if (b.combinedGap !== a.combinedGap) {
            return b.combinedGap - a.combinedGap;
        }
        if (b.vsinCount !== a.vsinCount) {
            return b.vsinCount - a.vsinCount;
        }
        return 0;
    });

    const totalCount = winsCount + lossesCount;
    const pct = totalCount > 0 ? (winsCount / totalCount * 100).toFixed(1) + "%" : "0.0%";
    titleEl.textContent = `${titleText} (${winsCount}W - ${lossesCount}L, ${pct})`;
    bodyEl.innerHTML = "";

    if (items.length === 0) {
        bodyEl.innerHTML = '<div class="muted font-xs" style="padding: 12px; text-align: center;">No graded record games available for this filter.</div>';
    } else {
        items.forEach((item) => {
            const link = document.createElement("a");
            link.href = `#game-${item.gameId}`;
            link.className = "record-modal-item";
            link.onclick = function(e) {
                e.preventDefault();
                scrollToGameAnchor(`game-${item.gameId}`);
            };

            const resultBadge = item.isWin ?
                '<span class="record-result-badge win">🟢 WIN</span>' :
                '<span class="record-result-badge loss">🔴 LOSS</span>';

            const scoreBadge = item.aiScore > 0 ?
                `<span class="pill pill-score">AI: ${item.aiScore.toFixed(1)}</span>` : '';

            const gapLabel = item.rawGap > 0 ? `+${item.rawGap}` : `${item.rawGap}`;
            const gapBadge = `<span class="pill pill-gap">Gap: ${gapLabel}</span>`;

            const vsinBadge = item.vsinCount > 0 ?
                `<span class="pill pill-cappers">⚡ ${item.vsinCount} Cappers</span>` : '';

            link.innerHTML = `
                <div class="record-item-top">
                    ${resultBadge}
                    <span class="record-game-title">${item.gameTitle}</span>
                    <span class="record-game-date">${item.gameDate}</span>
                </div>
                <div class="record-item-details">
                    <span class="pill pill-market">${item.marketLabel} (${item.pickLabel})</span>
                    ${scoreBadge}
                    ${gapBadge}
                    ${vsinBadge}
                </div>
            `;
            bodyEl.appendChild(link);
        });
    }

    modal.classList.add("is-open");
    modal.setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
}

function closeGameListModal() {
    const modal = document.getElementById("game-list-modal");
    if (modal) {
        modal.classList.remove("is-open");
        modal.setAttribute("aria-hidden", "true");
        document.body.style.overflow = "";
    }
}

function scrollToGameAnchor(targetId) {
    if (!targetId) return;
    const rawId = targetId.replace(/^#/, '');
    const numId = rawId.replace('game-', '');

    closeGameListModal();

    let targetEl = null;
    const isMobile = window.innerWidth < 768;

    if (isMobile) {
        // Mobile view target resolution
        targetEl = document.getElementById(rawId) ||
                   document.querySelector(`.mobile-game-card[data-game-id="${numId}"]`) ||
                   document.querySelector(`.mobile-game-card[data-game-anchor="${rawId}"]`) ||
                   document.getElementById(`${rawId}-card`);
    } else {
        // Desktop view target resolution
        targetEl = document.getElementById(`${rawId}-desktop`) ||
                   document.getElementById(rawId) ||
                   document.querySelector(`tr[data-game-id="${numId}"]`);
    }

    // Fallback if target is missing or hidden
    if (!targetEl || targetEl.offsetParent === null) {
        const candidates = [
            document.getElementById(rawId),
            document.querySelector(`.mobile-game-card[data-game-id="${numId}"]`),
            document.getElementById(`${rawId}-desktop`),
            document.getElementById(`${rawId}-card`),
            document.querySelector(`[data-game-id="${numId}"]`)
        ];
        targetEl = candidates.find(el => el && el.offsetParent !== null) || candidates.find(el => el);
    }

    if (targetEl) {
        // Update URL hash without forcing immediate default jump
        if (history.pushState) {
            history.pushState(null, null, `#${rawId}`);
        } else {
            window.location.hash = `#${rawId}`;
        }

        // If target element is hidden by in-memory pagination, flip to its page first
        if (targetEl && (targetEl.classList.contains("historical-game-row") || targetEl.classList.contains("historical-game-card"))) {
            const isMobileView = window.innerWidth < 768;
            const items = Array.from(document.querySelectorAll(isMobileView ? ".historical-game-card" : ".historical-game-row"));
            const targetIndex = items.indexOf(targetEl);
            if (targetIndex !== -1) {
                const targetPage = Math.floor(targetIndex / perPageMemory) + 1;
                if (targetPage !== currentMemoryPage) {
                    currentMemoryPage = targetPage;
                    updateInMemoryPagination();
                }
            }
        }

        targetEl.scrollIntoView({ behavior: "smooth", block: "center" });

        // Highlight animation
        targetEl.classList.remove("target-pulse-highlight");
        void targetEl.offsetWidth; // Force reflow
        targetEl.classList.add("target-pulse-highlight");

        setTimeout(() => {
            targetEl.classList.remove("target-pulse-highlight");
        }, 3000);
    }
}

// In-Memory Client-Side Pagination for Historical Board
let currentMemoryPage = 1;
const perPageMemory = 50;

function updateInMemoryPagination() {
    const desktopRows = document.querySelectorAll(".historical-game-row");
    const mobileCards = document.querySelectorAll(".historical-game-card");
    const totalRows = Math.max(desktopRows.length, mobileCards.length);
    if (totalRows === 0) return;

    const totalPages = Math.ceil(totalRows / perPageMemory) || 1;
    if (currentMemoryPage < 1) currentMemoryPage = 1;
    if (currentMemoryPage > totalPages) currentMemoryPage = totalPages;

    const startIdx = (currentMemoryPage - 1) * perPageMemory;
    const endIdx = startIdx + perPageMemory;

    desktopRows.forEach((row, i) => {
        row.style.display = (i >= startIdx && i < endIdx) ? "" : "none";
    });

    mobileCards.forEach((card, i) => {
        card.style.display = (i >= startIdx && i < endIdx) ? "" : "none";
    });

    const dividerRows = document.querySelectorAll(".ai-divider-row");
    dividerRows.forEach(divRow => {
        const prev = divRow.previousElementSibling;
        divRow.style.display = (prev && prev.style.display !== "none") ? "" : "none";
    });

    const dividerCards = document.querySelectorAll(".ai-divider-card");
    dividerCards.forEach(divCard => {
        const prev = divCard.previousElementSibling;
        divCard.style.display = (prev && prev.style.display !== "none") ? "" : "none";
    });

    const startText = document.getElementById("pagination-start-text");
    const totalText = document.getElementById("pagination-total-text");
    const pageText = document.getElementById("pagination-page-text");
    const prevBtn = document.getElementById("pagination-prev-btn");
    const nextBtn = document.getElementById("pagination-next-btn");

    if (startText) startText.textContent = `${totalRows > 0 ? startIdx + 1 : 0}–${Math.min(endIdx, totalRows)}`;
    if (totalText) totalText.textContent = totalRows;
    if (pageText) pageText.textContent = `Page ${currentMemoryPage} of ${totalPages}`;

    if (prevBtn) {
        prevBtn.disabled = (currentMemoryPage <= 1);
        prevBtn.style.opacity = (currentMemoryPage <= 1) ? "0.4" : "1";
        prevBtn.style.cursor = (currentMemoryPage <= 1) ? "default" : "pointer";
    }
    if (nextBtn) {
        nextBtn.disabled = (currentMemoryPage >= totalPages);
        nextBtn.style.opacity = (currentMemoryPage >= totalPages) ? "0.4" : "1";
        nextBtn.style.cursor = (currentMemoryPage >= totalPages) ? "default" : "pointer";
    }
}

function changeInMemoryPage(delta) {
    currentMemoryPage += delta;
    updateInMemoryPagination();
    const panel = document.querySelector(".board-panel");
    if (panel) {
        panel.scrollIntoView({ behavior: "smooth", block: "start" });
    }
}

// Real-Time Home & Road Team Search (pg_trgm Weekly Partition + Instant Client Filtering)
function initBoardSearch() {
    const searchInput = document.getElementById("board-search-input");
    const clearBtn = document.getElementById("board-search-clear");
    const countBadge = document.getElementById("board-search-count");
    const dropdown = document.getElementById("board-autocomplete-dropdown");
    const crossWeekHint = document.getElementById("board-cross-week-hint");
    if (!searchInput) return;

    let debounceTimeout = null;
    let acAbortCtrl = null;
    let activeIdx = -1;
    let currentMatches = [];
    let lastLocalMatchCount = 0;

    function normalizeTokens(rawStr) {
        return (rawStr || "")
            .toLowerCase()
            .replace(/[^a-z0-9\s]+/g, " ")
            .split(/\s+/)
            .filter((t) => t && t !== "at" && t !== "vs" && t !== "v");
    }

    function hideAutocomplete() {
        if (!dropdown) return;
        dropdown.style.display = "none";
        dropdown.innerHTML = "";
        activeIdx = -1;
        currentMatches = [];
    }

    function submitFullWeekSearch(queryStr) {
        const q = (queryStr || searchInput.value || "").trim();
        if (!q) return;
        hideAutocomplete();
        const isHist = window.location.pathname.includes("/historical");
        if (isHist) {
            const form = document.getElementById("board-filter-form");
            if (form) {
                if (typeof showBoardLoading === "function") showBoardLoading();
                form.submit();
            }
            return;
        }
        const url = new URL(window.location.origin + window.location.pathname);
        url.searchParams.set("q", q);
        url.searchParams.set("sport", "ALL");
        if (typeof showBoardLoading === "function") showBoardLoading();
        window.location.assign(url.toString());
    }

    function selectAutocompleteItem(item) {
        if (!item) return;
        hideAutocomplete();
        const localRow = document.querySelector(`[data-game-id="${item.id}"]`);
        if (localRow) {
            // Game is already on the current board: show it and scroll right to it!
            searchInput.value = `${item.away_team} ${item.home_team}`;
            filterLocalDomRows(searchInput.value);
            scrollToGameAnchor(`game-${item.id}`);
        } else {
            // Game is on another day of the active week or another sport filter: load via active-week search
            const url = new URL(window.location.origin + "/");
            url.searchParams.set("q", `${item.away_team} ${item.home_team}`);
            url.searchParams.set("sport", "ALL");
            url.hash = `game-${item.id}`;
            if (typeof showBoardLoading === "function") showBoardLoading();
            window.location.assign(url.toString());
        }
    }

    function renderAutocompleteDropdown(query, items, historicalUrl) {
        if (!dropdown) return;
        if (!query) {
            hideAutocomplete();
            return;
        }
        currentMatches = Array.isArray(items) ? items.slice(0, 14) : [];
        activeIdx = -1;
        dropdown.innerHTML = "";

        if (currentMatches.length === 0) {
            const emptyDiv = document.createElement("div");
            emptyDiv.className = "board-ac-empty";
            emptyDiv.textContent = `No Road or Home team matches for "${query}" in this week's active partition.`;
            dropdown.appendChild(emptyDiv);
        } else {
            currentMatches.forEach((item, idx) => {
                const rowEl = document.createElement("div");
                rowEl.className = "board-ac-item";
                rowEl.setAttribute("role", "option");
                rowEl.dataset.idx = String(idx);

                const leftEl = document.createElement("div");
                leftEl.style.display = "flex";
                leftEl.style.alignItems = "center";
                leftEl.style.minWidth = "0";
                leftEl.style.overflow = "hidden";

                if (item.sport) {
                    const sp = document.createElement("span");
                    sp.className = "board-ac-sport";
                    sp.textContent = item.sport;
                    leftEl.appendChild(sp);
                }

                const titleSpan = document.createElement("span");
                titleSpan.className = "board-ac-matchup";
                const awayLabel = item.away_display || item.away_team;
                const homeLabel = item.home_display || item.home_team;

                const awayNode = document.createElement("span");
                awayNode.textContent = awayLabel;
                if (item.matched_side === "road" || item.matched_side === "both") {
                    awayNode.className = "board-ac-team-hit";
                }

                const sepNode = document.createElement("span");
                sepNode.style.color = "#64748b";
                sepNode.style.fontWeight = "600";
                sepNode.textContent = " @ ";

                const homeNode = document.createElement("span");
                homeNode.textContent = homeLabel;
                if (item.matched_side === "home" || item.matched_side === "both") {
                    homeNode.className = "board-ac-team-hit";
                }

                titleSpan.appendChild(awayNode);
                titleSpan.appendChild(sepNode);
                titleSpan.appendChild(homeNode);
                leftEl.appendChild(titleSpan);

                if (item.matched_side === "road") {
                    const sideTag = document.createElement("span");
                    sideTag.className = "board-ac-side-tag board-ac-side-road";
                    sideTag.textContent = "Road";
                    leftEl.appendChild(sideTag);
                } else if (item.matched_side === "home") {
                    const sideTag = document.createElement("span");
                    sideTag.className = "board-ac-side-tag board-ac-side-home";
                    sideTag.textContent = "Home";
                    leftEl.appendChild(sideTag);
                }

                const rightEl = document.createElement("span");
                rightEl.className = "board-ac-meta";
                const metaParts = [
                    item.bucket_label || item.date_label,
                    item.time_label,
                    item.rot ? `Rot ${item.rot}` : "",
                ].filter(Boolean);
                rightEl.textContent = metaParts.join(" • ");

                rowEl.appendChild(leftEl);
                rowEl.appendChild(rightEl);

                rowEl.addEventListener("mousedown", (e) => {
                    e.preventDefault();
                });
                rowEl.addEventListener("click", (e) => {
                    e.preventDefault();
                    selectAutocompleteItem(item);
                });
                dropdown.appendChild(rowEl);
            });
        }

        // Footer bar: View all week matches (Enter) + Historical Board link
        const footerEl = document.createElement("div");
        footerEl.className = "board-ac-footer";

        if (currentMatches.length > 0 && !window.location.pathname.includes("/historical")) {
            const weekBtn = document.createElement("button");
            weekBtn.type = "button";
            weekBtn.textContent = `🔎 Show all ${currentMatches.length} "${query}" game${currentMatches.length === 1 ? "" : "s"} this week (Enter)`;
            weekBtn.addEventListener("mousedown", (e) => e.preventDefault());
            weekBtn.addEventListener("click", (e) => {
                e.preventDefault();
                submitFullWeekSearch(query);
            });
            footerEl.appendChild(weekBtn);
        } else {
            const spanInfo = document.createElement("span");
            spanInfo.textContent = "Active ~1-week search partition";
            footerEl.appendChild(spanInfo);
        }

        const histLink = document.createElement("a");
        histLink.href = historicalUrl || `/betsy/historical/?days=30&sport=ALL&q=${encodeURIComponent(query)}`;
        histLink.textContent = `📜 Search Historical Board →`;
        footerEl.appendChild(histLink);

        dropdown.appendChild(footerEl);
        dropdown.style.display = "block";

        // Update inline cross-week hint banner if 0 rows matched on current single day but matches exist this week
        if (crossWeekHint) {
            if (lastLocalMatchCount === 0 && currentMatches.length > 0 && !window.location.pathname.includes("/historical")) {
                crossWeekHint.innerHTML = "";
                const msgDiv = document.createElement("div");
                msgDiv.innerHTML = `🔎 Found <strong>${currentMatches.length}</strong> active game${currentMatches.length === 1 ? "" : "s"} for <strong></strong> this week (on other days/sports).`;
                msgDiv.querySelectorAll("strong")[1].textContent = `"${query}"`;

                const actDiv = document.createElement("div");
                actDiv.style.cssText = "display: inline-flex; align-items: center; gap: 10px; flex-wrap: wrap;";

                const showWeekBtn = document.createElement("button");
                showWeekBtn.type = "button";
                showWeekBtn.style.cssText = "background: #2563eb; color: #fff; border: 1px solid #60a5fa; border-radius: 6px; padding: 5px 12px; font-weight: 800; font-size: 0.78rem; cursor: pointer;";
                showWeekBtn.textContent = `Show All ${currentMatches.length} Week Match${currentMatches.length === 1 ? "" : "es"} →`;
                showWeekBtn.addEventListener("click", () => submitFullWeekSearch(query));

                const hLink = document.createElement("a");
                hLink.href = historicalUrl || `/betsy/historical/?days=30&sport=ALL&q=${encodeURIComponent(query)}`;
                hLink.style.cssText = "color: #93c5fd; font-weight: 800; font-size: 0.78rem; text-decoration: none;";
                hLink.textContent = "📜 Search Historical Board →";

                actDiv.appendChild(showWeekBtn);
                actDiv.appendChild(hLink);
                crossWeekHint.appendChild(msgDiv);
                crossWeekHint.appendChild(actDiv);
                crossWeekHint.style.display = "flex";
            } else {
                crossWeekHint.style.display = "none";
            }
        }
    }

    async function fetchRemoteTeamAutocomplete(query) {
        if (!query) {
            hideAutocomplete();
            if (crossWeekHint) crossWeekHint.style.display = "none";
            return;
        }
        if (acAbortCtrl) {
            acAbortCtrl.abort();
        }
        acAbortCtrl = new AbortController();
        try {
            const resp = await fetch(`/betsy/api/board/autocomplete/?q=${encodeURIComponent(query)}`, {
                headers: { "Accept": "application/json" },
                signal: acAbortCtrl.signal,
            });
            if (!resp.ok) return;
            const data = await resp.json();
            if (!data || !data.ok) return;
            if (searchInput.value.trim().toLowerCase() !== query.toLowerCase()) return;
            renderAutocompleteDropdown(query, data.items || [], data.historical_url);
        } catch (err) {
            if (err && err.name === "AbortError") return;
        }
    }

    function updateActiveHighlight() {
        if (!dropdown) return;
        const items = dropdown.querySelectorAll(".board-ac-item");
        items.forEach((el, i) => {
            el.classList.toggle("is-active", i === activeIdx);
            if (i === activeIdx) {
                el.scrollIntoView({ block: "nearest" });
            }
        });
    }

    function filterLocalDomRows(rawQuery) {
        const query = (rawQuery || "").trim();
        if (clearBtn) {
            clearBtn.style.display = query ? "flex" : "none";
        }

        const desktopRows = document.querySelectorAll(".game-row-target");
        const mobileCards = document.querySelectorAll(".mobile-game-card");
        const totalItems = Math.max(desktopRows.length, mobileCards.length);

        if (!query) {
            desktopRows.forEach((row) => { row.style.display = ""; });
            mobileCards.forEach((card) => { card.style.display = ""; });
            if (countBadge) countBadge.style.display = "none";
            if (crossWeekHint) crossWeekHint.style.display = "none";
            lastLocalMatchCount = totalItems;
            if (typeof updateInMemoryPagination === "function") {
                updateInMemoryPagination();
            }
            return;
        }

        const tokens = normalizeTokens(query);
        let matchCount = 0;

        desktopRows.forEach((row) => {
            const aliasBlob = (row.dataset.teamSearch || "").toLowerCase();
            const text = `${aliasBlob} ${(row.textContent || "").toLowerCase()}`;
            const isMatch = tokens.length === 0 || tokens.every((tok) => text.includes(tok));
            row.style.display = isMatch ? "" : "none";
            if (isMatch) matchCount++;
        });

        let mobileMatchCount = 0;
        mobileCards.forEach((card) => {
            const aliasBlob = (card.dataset.teamSearch || "").toLowerCase();
            const text = `${aliasBlob} ${(card.textContent || "").toLowerCase()}`;
            const isMatch = tokens.length === 0 || tokens.every((tok) => text.includes(tok));
            card.style.display = isMatch ? "" : "none";
            if (isMatch) mobileMatchCount++;
        });

        lastLocalMatchCount = Math.max(matchCount, mobileMatchCount);

        if (countBadge) {
            countBadge.style.display = "inline-block";
            countBadge.textContent = `${lastLocalMatchCount} of ${totalItems}`;
        }
    }

    searchInput.addEventListener("focus", () => {
        const q = searchInput.value.trim();
        if (q) {
            fetchRemoteTeamAutocomplete(q);
        }
    });

    searchInput.addEventListener("input", () => {
        const q = searchInput.value.trim();
        filterLocalDomRows(q);
        clearTimeout(debounceTimeout);
        if (!q) {
            hideAutocomplete();
            return;
        }
        debounceTimeout = setTimeout(() => {
            fetchRemoteTeamAutocomplete(q);
        }, 75);
    });

    searchInput.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" && currentMatches.length > 0) {
            e.preventDefault();
            activeIdx = (activeIdx + 1) % currentMatches.length;
            updateActiveHighlight();
        } else if (e.key === "ArrowUp" && currentMatches.length > 0) {
            e.preventDefault();
            activeIdx = (activeIdx - 1 + currentMatches.length) % currentMatches.length;
            updateActiveHighlight();
        } else if (e.key === "Enter") {
            e.preventDefault();
            if (activeIdx >= 0 && currentMatches[activeIdx]) {
                selectAutocompleteItem(currentMatches[activeIdx]);
            } else if (searchInput.value.trim()) {
                submitFullWeekSearch(searchInput.value.trim());
            }
        } else if (e.key === "Escape") {
            if (dropdown && dropdown.style.display === "block") {
                hideAutocomplete();
            } else {
                searchInput.value = "";
                filterLocalDomRows("");
                searchInput.blur();
            }
        }
    });

    document.addEventListener("click", (e) => {
        if (!e.target.closest("#board-team-search")) {
            hideAutocomplete();
        }
    });

    document.addEventListener("keydown", (e) => {
        if (e.key === "/" && document.activeElement !== searchInput && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
            e.preventDefault();
            searchInput.focus();
            searchInput.select();
        }
    });

    if (searchInput.value && clearBtn) {
        clearBtn.style.display = "flex";
    }
}

// Mouseover Question Tooltip & Click-During-Mouseover -> Glossary Navigation
function initHoverGlossaryLinks() {
    const cfg = document.getElementById("board-glossary-config");
    const glossaryUrl = (cfg && cfg.dataset.glossaryUrl) ? cfg.dataset.glossaryUrl : "/glossary/#board-legend";

    document.querySelectorAll(".betsy-q-help").forEach((qEl) => {
        const tip = qEl.getAttribute("data-tip") || qEl.getAttribute("title") || "";
        const parent = qEl.parentElement;
        if (!parent) return;
        if (tip) {
            const existingTitle = parent.getAttribute("title") || "";
            if (!existingTitle || existingTitle.length < tip.length) {
                parent.setAttribute("title", `${tip} (Click to open Glossary)`);
            }
        }
        const interactiveParent = parent.closest("button, select, input, a[href]");
        if (!interactiveParent) {
            parent.dataset.glossaryClickable = "1";
            parent.style.cursor = "pointer";
        }
    });

    document.addEventListener("click", (e) => {
        if (e.target.closest("button, select, input, a[href]")) return;
        const target = e.target.closest("[data-glossary-clickable='1']");
        if (target) {
            window.location.assign(glossaryUrl);
        }
    });
}

function toggleVsinExpand(btn) {
    if (!btn) return;
    const container = btn.closest('.vsin-collapsible');
    if (!container) return;
    const isExpanded = container.classList.toggle('is-expanded');
    const count = btn.getAttribute('data-vsin-count') || '';
    const textSpan = btn.querySelector('.vsin-toggle-text');
    const iconSpan = btn.querySelector('.vsin-toggle-icon');
    if (isExpanded) {
        if (textSpan) textSpan.textContent = 'See less';
        if (iconSpan) iconSpan.textContent = '▴';
        btn.setAttribute('aria-expanded', 'true');
    } else {
        if (textSpan) textSpan.textContent = count ? `See more (${count})` : 'See more';
        if (iconSpan) iconSpan.textContent = '▾';
        btn.setAttribute('aria-expanded', 'false');
    }
}

function checkVsinCollapsibles() {
    document.querySelectorAll('.vsin-collapsible').forEach(el => {
        const body = el.querySelector('.vsin-collapsible-body');
        const btn = el.querySelector('.vsin-toggle-expand');
        if (!body) return;
        if (body.scrollHeight <= 128) {
            if (btn) btn.style.display = 'none';
            body.classList.add('no-fade');
        } else {
            if (btn) btn.style.display = '';
            body.classList.remove('no-fade');
        }
    });
}

document.addEventListener("DOMContentLoaded", function() {
    updateInMemoryPagination();
    initBoardSearch();
    initHoverGlossaryLinks();
    checkVsinCollapsibles();
});

