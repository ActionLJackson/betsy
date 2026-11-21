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

        if (data.snapshot_id) {
            document.querySelectorAll("[data-redo-summary]").forEach((btn) => {
                btn.hidden = false;
                if (!btn.dataset.redoUrl || btn.dataset.redoUrl.includes("undefined")) {
                    btn.dataset.redoUrl = `/betsy/api/analysis/${data.snapshot_id}/regenerate-summary/`;
                }
            });
        }

        Object.entries(data.providers).forEach(([provider, state]) => setProviderState(provider, state));
        const average = document.querySelector("[data-average-score]");
        if (average) average.textContent = data.average_score == null ? "-" : `${data.average_score}/10`;

        const publicScore = document.querySelector("[data-public-moe-score]");
        if (publicScore) publicScore.textContent = data.average_score == null ? "-" : `${data.average_score}/10`;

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

            const publicMoeText = document.querySelector("[data-public-moe-text]");
            const publicMoeContent = document.querySelector("[data-public-moe-content]");
            const publicMoeProgress = document.querySelector("[data-public-moe-progress]");
            const publicMoeUnstarted = document.querySelector("[data-public-moe-unstarted]");
            if (publicMoeText) {
                publicMoeText.textContent = data.ai_summary;
                if (publicMoeContent) publicMoeContent.style.display = "block";
                if (publicMoeProgress) publicMoeProgress.style.display = "none";
                if (publicMoeUnstarted) publicMoeUnstarted.style.display = "none";
            }

            const postSlackBtn = document.querySelector("[data-post-slack-trigger]");
            if (postSlackBtn) {
                postSlackBtn.disabled = false;
                if (root.dataset.snapshotId) {
                    postSlackBtn.dataset.postSlackUrl = `/betsy/api/analysis/${root.dataset.snapshotId}/post-slack/`;
                }
            }
        } else {
            const isAnyRunning = Object.values(data.providers || {}).some(p => p.status === 'running' || p.status === 'pending');
            if (isAnyRunning) {
                const publicMoeProgress = document.querySelector("[data-public-moe-progress]");
                const publicMoeContent = document.querySelector("[data-public-moe-content]");
                const publicMoeUnstarted = document.querySelector("[data-public-moe-unstarted]");
                if (publicMoeProgress) publicMoeProgress.style.display = "flex";
                if (publicMoeContent) publicMoeContent.style.display = "none";
                if (publicMoeUnstarted) publicMoeUnstarted.style.display = "none";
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

        if (data.live_telemetry && typeof window.applyGameLiveTelemetry === "function") {
            window.applyGameLiveTelemetry(data.live_telemetry);
        }

        if (data.final_result) {
            const banner = document.querySelector("[data-final-score-banner]");
            if (banner) {
                banner.style.display = "flex";
                const statusPill = banner.querySelector("[data-final-status-pill]");
                if (statusPill) {
                    statusPill.textContent = data.final_result.is_final ? "FINAL" : "IN PROGRESS";
                    statusPill.style.background = data.final_result.is_final ? "rgba(59, 130, 246, 0.2)" : "rgba(245, 158, 11, 0.2)";
                    statusPill.style.color = data.final_result.is_final ? "#60a5fa" : "#fbbf24";
                    statusPill.style.borderColor = data.final_result.is_final ? "rgba(59, 130, 246, 0.4)" : "rgba(245, 158, 11, 0.4)";
                }
                const scoreText = banner.querySelector("[data-final-score-text]");
                if (scoreText && data.final_result.score_display) scoreText.textContent = data.final_result.score_display;
                const badge = banner.querySelector("[data-final-result-badge]");
                if (badge && data.final_result.result_label && data.final_result.result_label !== "PENDING") {
                    badge.textContent = data.final_result.result_label;
                    badge.className = `vsin-badge vsin-badge-${data.final_result.result_class}`;
                    badge.style.display = "inline-block";
                }
            }
        }

        if (data.is_in_progress !== undefined) {
            const inPlayControls = document.getElementById("live-in-play-controls");
            if (inPlayControls) {
                inPlayControls.style.display = data.is_in_progress ? "inline-flex" : "none";
            }
        }

        if (data.deep_think_in_progress !== undefined) {
            const btn = document.getElementById("btn-run-in-play");
            const select = document.getElementById("in-play-model-select");
            let badge = document.getElementById("deep-think-shared-badge");
            const controls = document.getElementById("live-in-play-controls");

            if (data.deep_think_in_progress) {
                if (btn) {
                    btn.disabled = true;
                    btn.textContent = "🧠 Deep Think in progress (Shared system)";
                    btn.style.background = "#334155";
                    btn.style.borderColor = "#475569";
                    btn.style.color = "#94a3b8";
                    btn.style.cursor = "not-allowed";
                    btn.style.opacity = "0.85";
                    btn.style.boxShadow = "none";
                    btn.title = "Deep Think is currently in progress by the Shared system";
                }
                if (select) {
                    select.disabled = true;
                    select.style.color = "#94a3b8";
                    select.style.borderColor = "#475569";
                    select.style.cursor = "not-allowed";
                }
                if (!badge && controls) {
                    badge = document.createElement("span");
                    badge.id = "deep-think-shared-badge";
                    badge.className = "deep-think-shared-badge";
                    badge.style.cssText = "font-size: 0.75rem; color: #cbd5e1; font-weight: 600; display: inline-flex; align-items: center; gap: 0.35rem; background: rgba(51, 65, 85, 0.6); border: 1px solid rgba(148, 163, 184, 0.3); padding: 0.25rem 0.5rem; border-radius: 4px;";
                    badge.innerHTML = '<span class="spinner" style="width: 10px; height: 10px; border-width: 2px;" aria-hidden="true"></span> Deep Think in progress by <strong>Shared system</strong>';
                    controls.appendChild(badge);
                } else if (badge) {
                    badge.style.display = "inline-flex";
                }
            } else {
                if (btn && btn.textContent.includes("Shared system")) {
                    btn.disabled = false;
                    btn.textContent = "⚡ Run with live in-play context";
                    btn.style.background = "linear-gradient(135deg, #9333ea, #6366f1)";
                    btn.style.borderColor = "#a855f7";
                    btn.style.color = "#ffffff";
                    btn.style.cursor = "pointer";
                    btn.style.opacity = "1";
                    btn.style.boxShadow = "0 0 12px rgba(147, 51, 234, 0.35)";
                    btn.title = "";
                }
                if (select) {
                    select.disabled = false;
                    select.style.color = "#f8fafc";
                    select.style.borderColor = "rgba(168, 85, 247, 0.5)";
                    select.style.cursor = "pointer";
                }
                if (badge) {
                    badge.style.display = "none";
                }
            }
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
        section.style.display = "none";
        container.innerHTML = "";
        const deleteBtn = document.getElementById("btn-delete-live-in-play");
        if (deleteBtn) deleteBtn.style.display = "none";
        return;
    }

    section.style.display = "block";
    if (countNode) {
        countNode.textContent = `${analyses.length} in-play run(s)`;
    }

    const root = document.querySelector("[data-analysis-detail]");
    const isAdmin = root && root.dataset.isAdmin === "true";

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

        const actionsHtml = (item.status === "complete" && item.analysis_text) ? `
            <div style="margin-top: 0.75rem; display: flex; align-items: center; gap: 0.6rem; flex-wrap: wrap;">
                <button
                    type="button"
                    class="slack-post-button"
                    data-post-live-slack-trigger
                    data-live-analysis-id="${item.id}"
                    data-post-live-slack-url="/betsy/api/live-in-play/${item.id}/post-slack/"
                    data-provider-label="${item.provider_label || item.provider}"
                    data-live-score="${item.live_score || ''}"
                    style="background: rgba(147, 51, 234, 0.2); border: 1px solid rgba(168, 85, 247, 0.5); color: #d8b4fe; font-size: 0.78rem; font-weight: 700; padding: 0.35rem 0.75rem; border-radius: 6px; cursor: pointer; display: inline-flex; align-items: center; gap: 0.4rem;"
                >📢 Post to #betsy-live</button>
                ${item.chat_url ? `<a class="link-button" href="${item.chat_url}" target="_blank" rel="noopener">Open Gemini conversation</a>` : ''}
            </div>
        ` : (item.chat_url ? `
            <div style="margin-top: 0.75rem;">
                <a class="link-button" href="${item.chat_url}" target="_blank" rel="noopener">Open Gemini conversation</a>
            </div>
        ` : '');

        const deleteItemHtml = isAdmin ? `
            <button
                type="button"
                data-delete-live-item
                data-delete-item-url="/betsy/api/live-in-play/${item.id}/delete/"
                style="background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.4); color: #fca5a5; font-size: 0.72rem; padding: 2px 7px; border-radius: 4px; cursor: pointer; margin-left: 0.2rem;"
                title="Admin: Delete this in-play run"
            >🗑️</button>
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
                        ${deleteItemHtml}
                    </div>
                </div>
                ${progressHtml}
                ${textHtml}
                ${actionsHtml}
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
    const redoSummary = event.target.closest("[data-redo-summary]");
    const button = retry || runAll || refresh || cancelAll || refreshStatus || redoSummary;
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
        if (redoSummary) {
            const originalText = redoSummary.textContent;
            document.querySelectorAll("[data-redo-summary]").forEach(btn => {
                btn.disabled = true;
                btn.textContent = "⏳ Regenerating...";
            });
            try {
                const url = redoSummary.dataset.redoUrl || (root.dataset.snapshotId ? `/betsy/api/analysis/${root.dataset.snapshotId}/regenerate-summary/` : "");
                if (!url) {
                    throw new Error("No active analysis snapshot found to regenerate summaries for.");
                }
                const data = await postAnalysisAction(url);
                if (data && data.ok) {
                    showPageMessage("✓ AI Summaries successfully regenerated!");
                    await pollAnalysis();
                } else {
                    showPageMessage((data && data.error) || "Failed to regenerate summaries.", true);
                }
            } catch (err) {
                showPageMessage(err.message, true);
            } finally {
                document.querySelectorAll("[data-redo-summary]").forEach(btn => {
                    btn.disabled = false;
                    btn.textContent = originalText;
                });
            }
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

            document.querySelectorAll("[data-redo-summary]").forEach((btn) => {
                btn.hidden = false;
                btn.dataset.redoUrl = `/betsy/api/analysis/${data.new_snapshot_id}/regenerate-summary/`;
            });

            const publicMoeProgress = document.querySelector("[data-public-moe-progress]");
            const publicMoeContent = document.querySelector("[data-public-moe-content]");
            const publicMoeUnstarted = document.querySelector("[data-public-moe-unstarted]");
            const publicScore = document.querySelector("[data-public-moe-score]");
            if (publicMoeProgress) publicMoeProgress.style.display = "flex";
            if (publicMoeContent) publicMoeContent.style.display = "none";
            if (publicMoeUnstarted) publicMoeUnstarted.style.display = "none";
            if (publicScore) publicScore.textContent = "-";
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

let currentLivePostUrl = "";

function openLiveSlackModal(triggerBtn) {
    const modal = document.getElementById("live-slack-post-modal");
    if (!modal) return;
    currentLivePostUrl = triggerBtn.dataset.postLiveSlackUrl || "";
    const modelSpan = document.getElementById("live-modal-model");
    if (modelSpan) modelSpan.textContent = triggerBtn.dataset.providerLabel || "AI Model";
    const scoreSpan = document.getElementById("live-modal-score");
    const scoreWrap = document.getElementById("live-modal-score-wrap");
    if (scoreSpan && triggerBtn.dataset.liveScore) {
        scoreSpan.textContent = triggerBtn.dataset.liveScore;
        if (scoreWrap) scoreWrap.style.display = "inline";
    } else if (scoreWrap) {
        scoreWrap.style.display = "none";
    }
    const textarea = document.getElementById("live-slack-modal-comments");
    if (textarea) textarea.value = "";
    const errorBox = modal.querySelector("[data-live-modal-error]");
    if (errorBox) {
        errorBox.hidden = true;
        errorBox.textContent = "";
    }
    const submitBtn = modal.querySelector("[data-live-modal-submit]");
    if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Post to #betsy-live";
    }
    modal.hidden = false;
    if (textarea) textarea.focus();
}

function closeLiveSlackModal() {
    const modal = document.getElementById("live-slack-post-modal");
    if (!modal) return;
    modal.hidden = true;
    currentLivePostUrl = "";
}

document.addEventListener("click", async (event) => {
    const runInPlayBtn = event.target.closest("[data-run-in-play]");
    if (runInPlayBtn) {
        event.preventDefault();
        const select = document.getElementById("in-play-model-select");
        const model = select ? select.value : "claude_fable";
        const root = document.querySelector("[data-analysis-detail]");
        const market = runInPlayBtn.dataset.market || (root ? root.dataset.market : "") || "moneyline";
        const pick = runInPlayBtn.dataset.pick || (root ? root.dataset.pick : "") || "away";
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
                body: JSON.stringify({ model: model, market: market, pick: pick }),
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

    const deleteSnapshotBtn = event.target.closest("[data-delete-snapshot]");
    if (deleteSnapshotBtn) {
        event.preventDefault();
        const url = deleteSnapshotBtn.dataset.deleteUrl;
        if (!url) {
            showPageMessage("Delete URL unavailable.", true);
            return;
        }
        if (!confirm("Are you sure you want to permanently delete this snapshot? All model analyses, AI summaries, and scores will be removed.")) {
            return;
        }
        deleteSnapshotBtn.disabled = true;
        const originalText = deleteSnapshotBtn.textContent;
        deleteSnapshotBtn.textContent = "Deleting...";
        try {
            const response = await fetch(url, {
                method: "POST",
                headers: {
                    "Accept": "application/json",
                    "X-CSRFToken": analysisCookie("csrftoken"),
                },
            });
            const data = await response.json();
            if (!response.ok || !data.ok) {
                throw new Error(data.error || "Failed to delete snapshot.");
            }
            window.location.href = data.redirect_url || window.location.pathname;
        } catch (err) {
            deleteSnapshotBtn.disabled = false;
            deleteSnapshotBtn.textContent = originalText;
            showPageMessage(err.message, true);
        }
        return;
    }

    const deleteAllInPlayBtn = event.target.closest("[data-delete-all-in-play]");
    if (deleteAllInPlayBtn) {
        event.preventDefault();
        const url = deleteAllInPlayBtn.dataset.deleteAllInPlayUrl;
        if (!url) {
            showPageMessage("Delete in-play URL unavailable.", true);
            return;
        }
        if (!confirm("Are you sure you want to delete all live in-play analyses for this game?")) {
            return;
        }
        deleteAllInPlayBtn.disabled = true;
        const originalText = deleteAllInPlayBtn.textContent;
        deleteAllInPlayBtn.textContent = "Deleting...";
        try {
            const response = await fetch(url, {
                method: "POST",
                headers: {
                    "Accept": "application/json",
                    "X-CSRFToken": analysisCookie("csrftoken"),
                },
            });
            const data = await response.json();
            if (!response.ok || !data.ok) {
                throw new Error(data.error || "Failed to delete live in-play analyses.");
            }
            const section = document.getElementById("live-in-play-section");
            if (section) section.style.display = "none";
            const container = document.getElementById("live-in-play-container");
            if (container) container.innerHTML = "";
            const topBtn = document.getElementById("btn-delete-live-in-play");
            if (topBtn) topBtn.style.display = "none";
            showPageMessage("🗑️ All live in-play analyses deleted.");
        } catch (err) {
            deleteAllInPlayBtn.disabled = false;
            deleteAllInPlayBtn.textContent = originalText;
            showPageMessage(err.message, true);
        }
        return;
    }

    const deleteItemBtn = event.target.closest("[data-delete-live-item]");
    if (deleteItemBtn) {
        event.preventDefault();
        const url = deleteItemBtn.dataset.deleteItemUrl;
        if (!url) return;
        if (!confirm("Delete this in-play analysis run?")) return;
        deleteItemBtn.disabled = true;
        try {
            const response = await fetch(url, {
                method: "POST",
                headers: {
                    "Accept": "application/json",
                    "X-CSRFToken": analysisCookie("csrftoken"),
                },
            });
            const data = await response.json();
            if (!response.ok || !data.ok) {
                throw new Error(data.error || "Failed to delete item.");
            }
            const card = deleteItemBtn.closest(".live-in-play-card");
            if (card) card.remove();
            const container = document.getElementById("live-in-play-container");
            const count = container ? container.querySelectorAll(".live-in-play-card").length : 0;
            const countNode = document.getElementById("live-in-play-count");
            if (countNode) countNode.textContent = `${count} in-play run(s)`;
            if (count === 0) {
                const section = document.getElementById("live-in-play-section");
                if (section) section.style.display = "none";
                const topBtn = document.getElementById("btn-delete-live-in-play");
                if (topBtn) topBtn.style.display = "none";
            }
            showPageMessage("🗑️ In-play analysis run deleted.");
        } catch (err) {
            deleteItemBtn.disabled = false;
            showPageMessage(err.message, true);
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
            let data = {};
            const contentType = response.headers.get("content-type") || "";
            if (contentType.includes("application/json")) {
                data = await response.json();
            } else {
                const text = await response.text();
                throw new Error(text ? text.slice(0, 200) : `Server error (${response.status})`);
            }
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
        return;
    }

    const liveTrigger = event.target.closest("[data-post-live-slack-trigger]");
    if (liveTrigger) {
        event.preventDefault();
        if (liveTrigger.disabled) return;
        openLiveSlackModal(liveTrigger);
        return;
    }

    const liveModalClose = event.target.closest("[data-live-modal-close], [data-live-modal-cancel]");
    if (liveModalClose) {
        event.preventDefault();
        closeLiveSlackModal();
        return;
    }

    const liveModal = document.getElementById("live-slack-post-modal");
    if (liveModal && event.target === liveModal) {
        closeLiveSlackModal();
        return;
    }

    const liveSubmitBtn = event.target.closest("[data-live-modal-submit]");
    if (liveSubmitBtn) {
        event.preventDefault();
        const postUrl = currentLivePostUrl;
        if (!postUrl) {
            const errorBox = liveModal ? liveModal.querySelector("[data-live-modal-error]") : null;
            if (errorBox) {
                errorBox.textContent = "Live post URL unavailable.";
                errorBox.hidden = false;
            }
            return;
        }

        const textarea = document.getElementById("live-slack-modal-comments");
        const comments = textarea ? textarea.value.trim() : "";
        const errorBox = liveModal ? liveModal.querySelector("[data-live-modal-error]") : null;
        if (errorBox) {
            errorBox.hidden = true;
            errorBox.textContent = "";
        }

        liveSubmitBtn.disabled = true;
        liveSubmitBtn.textContent = "Posting to #betsy-live...";

        try {
            const response = await fetch(postUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-CSRFToken": analysisCookie("csrftoken")
                },
                body: JSON.stringify({ comments: comments, channel: "betsy-live" })
            });
            let data = {};
            const contentType = response.headers.get("content-type") || "";
            if (contentType.includes("application/json")) {
                data = await response.json();
            } else {
                const text = await response.text();
                throw new Error(text ? text.slice(0, 200) : `Server error (${response.status})`);
            }
            if (!response.ok || !data.ok) {
                throw new Error(data.error || "Failed to post to #betsy-live.");
            }
            closeLiveSlackModal();
            showPageMessage(data.message || "📢 Successfully posted live in-play analysis to #betsy-live!");
        } catch (err) {
            liveSubmitBtn.disabled = false;
            liveSubmitBtn.textContent = "Post to #betsy-live";
            if (errorBox) {
                errorBox.textContent = err.message || "An unexpected error occurred.";
                errorBox.hidden = false;
            }
        }
        return;
    }
});

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        closeSlackModal();
        closeLiveSlackModal();
    }
});

if (document.querySelector("[data-analysis-detail]")) {
    pollAnalysis();
    startPolling();
}
