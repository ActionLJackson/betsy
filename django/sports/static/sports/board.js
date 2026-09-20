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

// Real-Time Client-Side Board Search & Live Filtering
function initBoardSearch() {
    const searchInput = document.getElementById("board-search-input");
    const clearBtn = document.getElementById("board-search-clear");
    const countBadge = document.getElementById("board-search-count");
    if (!searchInput) return;

    let debounceTimeout = null;

    function performSearch() {
        const query = searchInput.value.trim().toLowerCase();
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
            if (typeof updateInMemoryPagination === "function") {
                updateInMemoryPagination();
            }
            return;
        }

        let matchCount = 0;

        desktopRows.forEach((row) => {
            const text = (row.textContent || "").toLowerCase();
            const isMatch = text.includes(query);
            row.style.display = isMatch ? "" : "none";
            if (isMatch) matchCount++;
        });

        mobileCards.forEach((card) => {
            const text = (card.textContent || "").toLowerCase();
            const isMatch = text.includes(query);
            card.style.display = isMatch ? "" : "none";
        });

        if (countBadge) {
            countBadge.style.display = "inline-block";
            countBadge.textContent = `${matchCount} of ${totalItems}`;
        }
    }

    searchInput.addEventListener("input", () => {
        clearTimeout(debounceTimeout);
        debounceTimeout = setTimeout(performSearch, 80);
    });

    searchInput.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
            searchInput.value = "";
            performSearch();
            searchInput.blur();
        }
    });

    document.addEventListener("keydown", (e) => {
        if (e.key === "/" && document.activeElement !== searchInput && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
            e.preventDefault();
            searchInput.focus();
            searchInput.select();
        }
    });

    if (searchInput.value) {
        performSearch();
    }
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
    checkVsinCollapsibles();
});

