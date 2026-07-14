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
    if (!button) return;
    event.preventDefault();
    updateConsensus(button);
});
