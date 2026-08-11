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
                "Content-Type": "application/json",
                "X-CSRFToken": getCookie("csrftoken"),
            },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok || !data.ok) {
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
    if (type === "ai") {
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

document.addEventListener("DOMContentLoaded", function() {
    updateInMemoryPagination();
});

