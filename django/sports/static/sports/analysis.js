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
    retry.disabled = active;
    retry.textContent = data.status === "failed" || data.status === "timed_out" ? "Retry" : "Refresh";
}

async function postAnalysisAction(url) {
    const response = await fetch(url, {
        method: "POST",
        headers: {"X-CSRFToken": analysisCookie("csrftoken")},
    });
    const data = await response.json();
    if (!response.ok || !data.ok) {
        throw new Error(data.error || "Request failed");
    }
    return data;
}

async function pollAnalysis() {
    const root = document.querySelector("[data-analysis-detail]");
    if (!root) return;
    try {
        const response = await fetch(root.dataset.statusUrl, {headers: {"Accept": "application/json"}});
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error(data.error || "Status request failed");

        if (root.dataset.followLatest === "true" && data.latest_snapshot_id !== root.dataset.snapshotId) {
            window.location.reload();
            return;
        }
        Object.entries(data.providers).forEach(([provider, state]) => setProviderState(provider, state));
        const average = document.querySelector("[data-average-score]");
        if (average) average.textContent = data.average_score == null ? "-" : `${data.average_score}/10`;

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
    } catch (error) {
        showPageMessage(error.message, true);
    }
}

document.addEventListener("click", async (event) => {
    const root = document.querySelector("[data-analysis-detail]");
    if (!root) return;
    const retry = event.target.closest("[data-retry-provider]");
    const runAll = event.target.closest("[data-run-all]");
    const refresh = event.target.closest("[data-refresh-data]");
    const button = retry || runAll || refresh;
    if (!button) return;

    event.preventDefault();
    button.disabled = true;
    showPageMessage("");
    try {
        const url = retry ? retry.dataset.retryUrl : (runAll ? root.dataset.runAllUrl : root.dataset.refreshUrl);
        await postAnalysisAction(url);
        await pollAnalysis();
    } catch (error) {
        button.disabled = false;
        showPageMessage(error.message, true);
    }
});

pollAnalysis();
window.setInterval(pollAnalysis, 3000);
