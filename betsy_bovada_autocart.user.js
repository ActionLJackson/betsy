// ==UserScript==
// @name         Betsy -> Bovada $250 Auto-Cart & Betslip Pre-Loader
// @namespace    http://tampermonkey.net/
// @version      1.1
// @description  Automatically clicks the target Bovada outcome and fills $250 into the betslip when opened from a Betsy Live Edge alert.
// @match        https://www.bovada.lv/sports/*
// @match        https://bovada.lv/sports/*
// @grant        none
// ==/UserScript==

(function () {
    'use strict';

    const rawHash = window.location.hash.substring(1);
    if (!rawHash || !rawHash.includes('betsy_')) return;

    const params = new URLSearchParams(rawHash);
    const outcomeId = params.get('betsy_outcome');
    const targetName = (params.get('betsy_target') || '').toLowerCase();
    const marketType = (params.get('betsy_market') || 'moneyline').toLowerCase();
    const stakeAmount = params.get('betsy_stake') || '250';
    const winAmount = params.get('betsy_win') || '';

    console.log(`[Betsy Auto-Cart] Initialized: target=${targetName}, market=${marketType}, outcomeId=${outcomeId}, stake=$${stakeAmount}`);

    // React / Angular native value setter so Bovada's state machine registers the $250 input
    function setNativeInputValue(inputEl, value) {
        const valueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        valueSetter.call(inputEl, value);
        inputEl.dispatchEvent(new Event('input', { bubbles: true }));
        inputEl.dispatchEvent(new Event('change', { bubbles: true }));
        inputEl.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
    }

    let outcomeClicked = false;
    let stakeFilled = false;
    let attempts = 0;

    const interval = setInterval(() => {
        attempts++;
        if (attempts > 60 || (outcomeClicked && stakeFilled)) {
            clearInterval(interval);
            return;
        }

        // Step 1: Click the exact betting button to add the selection to the cart
        if (!outcomeClicked) {
            let btn = null;

            // Try matching by exact Bovada outcome ID first (new ol-container data-testid + legacy selectors)
            if (outcomeId) {
                btn = document.querySelector(`[data-testid="outcome-container-${outcomeId}"], [data-outcome-id="${outcomeId}"], [id*="${outcomeId}"], button[data-id="${outcomeId}"]`);
            }

            // Fallback: Find the participant row matching targetName and click the appropriate column
            if (!btn && targetName) {
                const containers = document.querySelectorAll('sp-coupon, sp-multi-markets, .market-type, section');
                for (const c of containers) {
                    if (c.innerText && c.innerText.toLowerCase().includes(targetName)) {
                        const buttons = Array.from(c.querySelectorAll('button.bet-btn, sp-outcome button'));
                        if (buttons.length > 0) {
                            // Column order on Bovada: [0,1] = Spread, [2,3] = Win/Moneyline, [4,5] = Total
                            const colOffset = marketType === 'spread' ? 0 : 2;
                            // Determine if our target is Competitor 1 (top) or Competitor 2 (bottom)
                            const names = Array.from(c.querySelectorAll('.competitor-name, .name')).map(el => el.innerText.toLowerCase());
                            const isSecond = names.length >= 2 && names[1].includes(targetName);
                            const targetIdx = Math.min(buttons.length - 1, colOffset + (isSecond ? 1 : 0));
                            btn = buttons[targetIdx] || buttons[0];
                            break;
                        }
                    }
                }
            }

            if (btn) {
                console.log('[Betsy Auto-Cart] Clicking outcome button:', btn);
                btn.click();
                outcomeClicked = true;
            }
        }

        // Step 2: Fill either To-Win (betsy_win) or Risk/Stake (betsy_stake) in the Bovada betslip
        if (outcomeClicked && !stakeFilled) {
            if (winAmount) {
                const winInputs = document.querySelectorAll('input[name="winSelectionFields"], input[name*="win"]');
                if (winInputs.length > 0) {
                    const input = winInputs[winInputs.length - 1];
                    input.focus();
                    setNativeInputValue(input, winAmount);
                    console.log(`[Betsy Auto-Cart] Pre-filled $${winAmount} TO WIN into Bovada betslip!`);
                    stakeFilled = true;
                }
            } else {
                const stakeInputs = document.querySelectorAll(
                    'input[name="riskSelectionFields"], sp-betslip input[type="number"], sp-betslip input[type="tel"], sp-betslip input[placeholder*="Risk"], .betslip-stake input, input[name*="risk"], input[id*="risk"]'
                );
                if (stakeInputs.length > 0) {
                    const input = stakeInputs[stakeInputs.length - 1];
                    input.focus();
                    setNativeInputValue(input, stakeAmount);
                    console.log(`[Betsy Auto-Cart] Pre-filled $${stakeAmount} Stake into Bovada betslip!`);
                    stakeFilled = true;
                }
            }
        }
    }, 350);
})();
