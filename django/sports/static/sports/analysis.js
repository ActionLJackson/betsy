function analysisCookie(name) {
    const cookies = document.cookie ? document.cookie.split(";") : [];
    for (const cookie of cookies) {
        const trimmed = cookie.trim();
        if (trimmed.startsWith(`${name}=`)) {
            return decodeURIComponent(trimmed.slice(name.length + 1));
        }
    }
    return "";
}

function formatAnalysisTime(value) {
    if (!value) return "";
    return `Completed ${new Date(value).toLocaleString()}`;
}

function showPageMessage(message, isError = false) {
    const node = document.querySelector("[data-page-message]");
    if (!node) return;
    node.hidden = !message;
    node.textContent = message || "";
    node.classList.toggle("is-error", isError);
}

function setProviderState(provider, data) {
    const card = document.querySelector(`[data-provider-card="${provider}"]`);
    if (!card) return;
    const active = data.status === "pending" || data.status === "running";
    card.dataset.status = data.status;
    card.className = `model-analysis-card status-${data.status}`;
    card.querySelector("[data-provider-status]").textContent = data.status_label;
    card.querySelector("[data-provider-score]").textContent = data.score == null ? "-" : `${data.score}/10`;

    const spinner = card.querySelector("[data-provider-spinner]");
    spinner.hidden = !active;
    const error = card.querySelector("[data-provider-error]");
    error.hidden = !data.error_message;
    error.textContent = data.error_message || "";
    const text = card.querySelector("[data-provider-text]");
    text.textContent = data.analysis_text || (active ? "Waiting for model output..." : "No completed analysis for this snapshot.");
    card.querySelector("[data-provider-time]").textContent = formatAnalysisTime(data.completed_at);
    const retry = card.querySelector("[data-retry-provider]");
    if (retry) {
        retry.disabled = active || !retry.dataset.retryUrl;
        retry.textContent = data.status === "failed" || data.status === "timed_out" ? "Retry" : "Refresh";
    }
}

async function postAnalysisAction(url) {
    if (!url) {
        throw new Error("Action URL unavailable.");
    }
    const response = await fetch(url, {
        method: "POST",
        headers: {
            "Accept": "application/json",
            "X-CSRFToken": analysisCookie("csrftoken")
        },
    });
    const contentType = response.headers.get("content-type") || "";
    if (!contentType.includes("application/json")) {
        if (response.redirected || response.status === 401 || response.status === 403) {
            window.location.reload();
            return { ok: false };
        }
        throw new Error(`Server error (${response.status})`);
    }
    const data = await response.json();
    if (!response.ok || !data.ok) {
        throw new Error(data.error || "Request failed");
    }
    return data;
}

async function pollAnalysis() {
    const root = document.querySelector("[data-analysis-detail]");
    if (!root || !root.dataset.statusUrl) return;
    try {
        const response = await fetch(root.dataset.statusUrl, {headers: {"Accept": "application/json"}});
        const contentType = response.headers.get("content-type") || "";
        if (!contentType.includes("application/json")) {
            if (response.redirected || response.status === 401 || response.status === 403) {
                stopPolling();
                window.location.reload();
                return;
            }
            throw new Error(`Server error (${response.status})`);
        }
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error(data.error || "Status request failed");

        if (data.latest_snapshot_id && root.dataset.snapshotId && data.latest_snapshot_id !== root.dataset.snapshotId) {
            root.dataset.snapshotId = data.latest_snapshot_id;
        }

        Object.entries(data.providers).forEach(([provider, state]) => setProviderState(provider, state));
        const average = document.querySelector("[data-average-score]");
        if (average) average.textContent = data.average_score == null ? "-" : `${data.average_score}/10`;

        const superScoreContainer = document.querySelector("[data-super-grok-fable-score-container]");
        const superScoreNode = document.querySelector("[data-super-grok-fable-score]");
        if (superScoreContainer && superScoreNode) {
            if (data.super_grok_fable_avg_score != null) {
                superScoreNode.textContent = `${data.super_grok_fable_avg_score}/10`;
                superScoreContainer.hidden = false;
            }
        }

        const summaryContainer = document.querySelector("[data-ai-summary-container]");

        if (data.ai_summary) {
            const summaryNode = document.querySelector("[data-ai-summary]");
            if (summaryNode) {
                summaryNode.textContent = data.ai_summary;
                const box = document.querySelector("[data-main-summary-box]");
                if (box) box.hidden = false;
                if (summaryContainer) summaryContainer.hidden = false;
            }
            const postSlackBtn = document.querySelector("[data-post-slack-trigger]");
            if (postSlackBtn) {
                postSlackBtn.disabled = false;
                if (root.dataset.snapshotId) {
                    postSlackBtn.dataset.postSlackUrl = `/betsy/api/analysis/${root.dataset.snapshotId}/post-slack/`;
                }
            }
        }

        if (data.super_grok_fable_summary_text) {
            const superSummaryNode = document.querySelector("[data-super-grok-fable-summary]");
            if (superSummaryNode) {
                superSummaryNode.textContent = data.super_grok_fable_summary_text;
                const box = document.querySelector("[data-super-grok-fable-summary-box]");
                if (box) box.hidden = false;
                if (summaryContainer) summaryContainer.hidden = false;
            }
        }

        if (data.full_summary_text) {
            const fullSummaryNode = document.querySelector("[data-full-summary]");
            if (fullSummaryNode) {
                fullSummaryNode.textContent = data.full_summary_text;
                const box = document.querySelector("[data-full-summary-box]");
                if (box) box.hidden = false;
                if (summaryContainer) summaryContainer.hidden = false;
            }
        }

        if (data.live_in_play_analyses) {
            renderLiveInPlayAnalyses(data.live_in_play_analyses);
        }

        const hasActiveModel = Object.values(data.providers).some(
            (p) => p.status === "pending" || p.status === "running"
        );
        const hasActiveLiveInPlay = (data.live_in_play_analyses || []).some(
            (p) => p.status === "pending" || p.status === "running"
        );
        const cancelButton = document.querySelector("[data-cancel-all]");
        if (cancelButton) {
            cancelButton.hidden = !hasActiveModel;
            cancelButton.disabled = false;
        }

        const refreshState = document.querySelector("[data-refresh-state]");
        const refreshButton = document.querySelector("[data-refresh-data]");
        if (data.refresh) {
            refreshState.textContent = `Refresh: ${data.refresh.status_label}`;
            refreshButton.disabled = data.refresh.status === "pending" || data.refresh.status === "running";
            if (data.refresh.status === "failed" && data.refresh.error_message) {
                showPageMessage(data.refresh.error_message, true);
            }
        } else {
            refreshState.textContent = "Market data ready";
            refreshButton.disabled = false;
        }

        if (!hasActiveModel && !hasActiveLiveInPlay) {
            stopPolling();
        }
    } catch (error) {
        showPageMessage(error.message, true);
    }
}

function renderLiveInPlayAnalyses(analyses) {
    const section = document.getElementById("live-in-play-section");
    const container = document.getElementById("live-in-play-container");
    const countNode = document.getElementById("live-in-play-count");
    if (!section || !container) return;

    if (!analyses || analyses.length === 0) {
        return;
    }

    section.style.display = "block";
    if (countNode) {
        countNode.textContent = `${analyses.length} in-play run(s)`;
    }

    container.innerHTML = analyses.map(item => {
        const isActive = item.status === "pending" || item.status === "running";
        let progressHtml = "";
        if (isActive) {
            progressHtml = `
                <div class="model-progress" style="margin: 1rem 0;">
                    <span class="spinner" aria-hidden="true"></span>
                    <span>Generating live in-play handicap with refreshed score and context...</span>
                </div>
            `;
        } else if (item.error_message) {
            progressHtml = `<div class="model-error" style="margin-top: 0.5rem;">${item.error_message}</div>`;
        }

        const textHtml = item.analysis_text ? `
            <pre class="model-analysis-text" style="white-space: pre-wrap; font-family: inherit; font-size: 0.85rem; line-height: 1.5; color: #f1f5f9; background: rgba(0, 0, 0, 0.25); padding: 0.85rem; border-radius: 6px; margin: 0.5rem 0 0;">${item.analysis_text}</pre>
        ` : '';

        const chatUrlHtml = item.chat_url ? `
            <div style="margin-top: 0.75rem;">
                <a class="link-button" href="${item.chat_url}" target="_blank" rel="noopener">Open Gemini conversation</a>
            </div>
        ` : '';

        return `
            <article class="live-in-play-card" data-live-analysis-id="${item.id}" style="background: rgba(15, 23, 42, 0.7); border: 1px solid rgba(168, 85, 247, 0.35); border-radius: 8px; padding: 1rem; box-shadow: 0 4px 16px rgba(0, 0, 0, 0.25);">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.65rem; border-bottom: 1px solid rgba(255, 255, 255, 0.08); padding-bottom: 0.5rem;">
                    <div style="display: flex; align-items: center; gap: 0.6rem;">
                        <span class="pill" style="background: rgba(147, 51, 234, 0.25); color: #d8b4fe; border: 1px solid rgba(168, 85, 247, 0.4); font-weight: 800;">
                            ${item.provider_label || item.provider}
                        </span>
                        <span style="font-size: 0.82rem; font-weight: 700; color: #ffd074;">
                            ${item.live_score || "Live in-play"}
                        </span>
                    </div>
                    <div style="display: flex; align-items: center; gap: 0.6rem;">
                        <span class="model-status" style="text-transform: capitalize; font-size: 0.75rem;">
                            ${item.status}
                        </span>
                        <span style="font-size: 0.75rem; color: var(--muted);">
                            ${item.created_at || ""}
                        </span>
                    </div>
                </div>
                ${progressHtml}
                ${textHtml}
                ${chatUrlHtml}
            </article>
        `;
    }).join("");
}

function getPollInterval() {
    const root = document.querySelector("[data-analysis-detail]");
    if (root && root.dataset.pollInterval) {
        const val = parseInt(root.dataset.pollInterval, 10);
        if (!isNaN(val) && val > 0) return val;
    }
    return 2500;
}

let pollTimer = null;

function startPolling() {
    stopPolling();
    const intervalMs = getPollInterval();
    pollTimer = window.setInterval(handlePollTick, intervalMs);
}

function stopPolling() {
    if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
    }
}

async function handlePollTick() {
    await pollAnalysis();
}

document.addEventListener("click", async (event) => {
    const root = document.querySelector("[data-analysis-detail]");
    if (!root) return;
    const retry = event.target.closest("[data-retry-provider]");
    const runAll = event.target.closest("[data-run-all]");
    const refresh = event.target.closest("[data-refresh-data]");
    const cancelAll = event.target.closest("[data-cancel-all]");
    const refreshStatus = event.target.closest("[data-refresh-status]");
    const button = retry || runAll || refresh || cancelAll || refreshStatus;
    if (!button) return;

    event.preventDefault();
    button.disabled = true;
    showPageMessage("");
    try {
        if (refreshStatus) {
            await pollAnalysis();
            startPolling();
            button.disabled = false;
            return;
        }
        const url = retry
            ? retry.dataset.retryUrl
            : runAll
            ? root.dataset.runAllUrl
            : refresh
            ? root.dataset.refreshUrl
            : cancelAll.dataset.cancelUrl;
        const data = await postAnalysisAction(url);
        
        if (runAll && data && data.status_url) {
            root.dataset.snapshotId = data.new_snapshot_id;
            root.dataset.statusUrl = data.status_url;
            if (data.run_all_url) root.dataset.runAllUrl = data.run_all_url;
            if (data.refresh_url) root.dataset.refreshUrl = data.refresh_url;
            if (data.cancel_url) {
                const cancelBtn = document.querySelector("[data-cancel-all]");
                if (cancelBtn) cancelBtn.dataset.cancelUrl = data.cancel_url;
            }

            document.querySelectorAll("[data-provider-card]").forEach((card) => {
                const provider = card.dataset.providerCard;
                const retryBtn = card.querySelector("[data-retry-provider]");
                if (retryBtn && provider && data.new_snapshot_id) {
                    retryBtn.dataset.retryUrl = `/betsy/api/analysis/${data.new_snapshot_id}/providers/${provider}/retry/`;
                }
            });
            
            const statusBtn = document.querySelector("[data-refresh-status]");
            if (statusBtn) statusBtn.hidden = false;
            const refreshDataBtn = document.querySelector("[data-refresh-data]");
            if (refreshDataBtn) refreshDataBtn.hidden = false;
            const postSlackBtn = document.querySelector("[data-post-slack-trigger]");
            if (postSlackBtn) {
                postSlackBtn.disabled = true;
                postSlackBtn.dataset.postSlackUrl = `/betsy/api/analysis/${data.new_snapshot_id}/post-slack/`;
            }
        }

        await pollAnalysis();
        startPolling();
        button.disabled = false;
    } catch (error) {
        button.disabled = false;
        showPageMessage(error.message, true);
    }
});

function openSlackModal() {
    const modal = document.getElementById("slack-post-modal");
    if (!modal) return;
    const textarea = document.getElementById("slack-modal-comments");
    if (textarea) textarea.value = "";
    const errorBox = modal.querySelector("[data-modal-error]");
    if (errorBox) {
        errorBox.hidden = true;
        errorBox.textContent = "";
    }
    const submitBtn = modal.querySelector("[data-modal-submit]");
    if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Post";
    }
    modal.hidden = false;
    if (textarea) textarea.focus();
}

function closeSlackModal() {
    const modal = document.getElementById("slack-post-modal");
    if (!modal) return;
    modal.hidden = true;
}

document.addEventListener("click", async (event) => {
    const runInPlayBtn = event.target.closest("[data-run-in-play]");
    if (runInPlayBtn) {
        event.preventDefault();
        const select = document.getElementById("in-play-model-select");
        const model = select ? select.value : "deep_think";
        const root = document.querySelector("[data-analysis-detail]");
        let url = runInPlayBtn.dataset.runInPlayUrl;
        if (!url && root && root.dataset.snapshotId) {
            url = `/betsy/api/analysis/${root.dataset.snapshotId}/run-live-in-play/`;
        }
        if (!url) {
            showPageMessage("In-play run URL is unavailable.", true);
            return;
        }

        runInPlayBtn.disabled = true;
        const originalText = runInPlayBtn.textContent;
        runInPlayBtn.textContent = "Initiating...";

        try {
            const response = await fetch(url, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-CSRFToken": analysisCookie("csrftoken"),
                },
                body: JSON.stringify({ model: model }),
            });
            const data = await response.json();
            if (!response.ok || !data.ok) {
                throw new Error(data.error || "Failed to start live in-play analysis.");
            }

            const section = document.getElementById("live-in-play-section");
            if (section) section.style.display = "block";
            showPageMessage(`⚡ Initiated live in-play analysis (${data.provider_label || model}). Refreshing score...`);
            startPolling();
            pollAnalysis();
        } catch (err) {
            showPageMessage(err.message, true);
        } finally {
            runInPlayBtn.disabled = false;
            runInPlayBtn.textContent = originalText;
        }
        return;
    }

    const trigger = event.target.closest("[data-post-slack-trigger]");
    if (trigger) {
        event.preventDefault();
        if (trigger.disabled) return;
        openSlackModal();
        return;
    }

    const modalClose = event.target.closest("[data-modal-close], [data-modal-cancel]");
    if (modalClose) {
        event.preventDefault();
        closeSlackModal();
        return;
    }

    const modal = document.getElementById("slack-post-modal");
    if (modal && event.target === modal) {
        closeSlackModal();
        return;
    }

    const submitBtn = event.target.closest("[data-modal-submit]");
    if (submitBtn) {
        event.preventDefault();
        const triggerBtn = document.querySelector("[data-post-slack-trigger]");
        const root = document.querySelector("[data-analysis-detail]");
        const postUrl = (triggerBtn && triggerBtn.dataset.postSlackUrl) ||
            (root && root.dataset.snapshotId ? `/betsy/api/analysis/${root.dataset.snapshotId}/post-slack/` : "");

        if (!postUrl) {
            const errorBox = modal.querySelector("[data-modal-error]");
            if (errorBox) {
                errorBox.textContent = "Post URL unavailable.";
                errorBox.hidden = false;
            }
            return;
        }

        const textarea = document.getElementById("slack-modal-comments");
        const comments = textarea ? textarea.value.trim() : "";
        const errorBox = modal.querySelector("[data-modal-error]");
        if (errorBox) {
            errorBox.hidden = true;
            errorBox.textContent = "";
        }

        submitBtn.disabled = true;
        submitBtn.textContent = "Posting...";

        try {
            const response = await fetch(postUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-CSRFToken": analysisCookie("csrftoken")
                },
                body: JSON.stringify({ comments: comments })
            });
            const data = await response.json();
            if (!response.ok || !data.ok) {
                throw new Error(data.error || "Failed to post to Slack.");
            }
            closeSlackModal();
            showPageMessage(data.message || "📢 Successfully posted manual analysis to Slack!");
        } catch (err) {
            submitBtn.disabled = false;
            submitBtn.textContent = "Post";
            if (errorBox) {
                errorBox.textContent = err.message || "An unexpected error occurred.";
                errorBox.hidden = false;
            }
        }
    }
});

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        closeSlackModal();
    }
});

if (document.querySelector("[data-analysis-detail]")) {
    pollAnalysis();
    startPolling();
}
