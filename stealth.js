Object.defineProperty(navigator, 'webdriver', {
    get: () => undefined
});

// Protect VSiN Pro session cookies (vsin_auth=premium and __utp) from being cleared
// by client-side Piano/Tinypass scripts on data.vsin.com and vsin.com.
try {
    const host = (typeof location !== 'undefined' && location.hostname) ? location.hostname.toLowerCase() : '';
    if (host.endsWith('vsin.com')) {
        const cookieDesc = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie') ||
                           Object.getOwnPropertyDescriptor(HTMLDocument.prototype, 'cookie');
        if (cookieDesc && cookieDesc.set && cookieDesc.get) {
            try {
                cookieDesc.set.call(document, 'vsin_auth=premium; path=/; domain=.vsin.com; secure; SameSite=Lax');
                cookieDesc.set.call(document, 'vsin_auth=premium; path=/; secure; SameSite=Lax');
            } catch (e) {}

            Object.defineProperty(document, 'cookie', {
                configurable: true,
                enumerable: true,
                get: function () {
                    const raw = cookieDesc.get.call(this) || '';
                    if (!raw.includes('vsin_auth=premium')) {
                        return raw ? (raw + '; vsin_auth=premium') : 'vsin_auth=premium';
                    }
                    return raw;
                },
                set: function (val) {
                    const s = String(val || '');
                    const lower = s.trim().toLowerCase();
                    if (lower.startsWith('vsin_auth=') && !lower.startsWith('vsin_auth=premium')) {
                        return val;
                    }
                    if ((lower.startsWith('__utp=') || lower.startsWith('n1owyiiapu__ut=')) &&
                        (lower.includes('expires=thu, 01 jan 1970') || lower.includes('max-age=0') || /^(__utp|n1owyiiapu__ut)=\s*(;|$)/.test(lower))) {
                        return val;
                    }
                    return cookieDesc.set.call(this, val);
                }
            });
        }

        const applyVsinProHeaderState = () => {
            try {
                document.querySelectorAll('.header_login_btn').forEach(el => {
                    el.removeAttribute('onclick');
                    el.setAttribute('href', 'https://vsin.com/my-account/');
                    el.textContent = 'MY ACCOUNT';
                });
                document.querySelectorAll('a[title="GET PRO"]').forEach(a => {
                    const s = a.querySelector('span');
                    if (s) s.textContent = 'VSiN PRO';
                    a.setAttribute('href', 'https://vsin.com/my-account/');
                });
            } catch (e) {}
        };
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', applyVsinProHeaderState);
        } else {
            applyVsinProHeaderState();
        }
        window.addEventListener('load', applyVsinProHeaderState);
    }

    // Silently pause/neuter CPU- & GPU-hogging video ads (e.g. Voltax Shadow DOM + Criteo/SafeFrame MP4s)
    // WITHOUT blocking ad network requests, removing DOM elements, or collapsing layout dimensions
    // (offsetWidth/offsetHeight/visibility stay 100% intact so ad-verification & anti-bot checks pass cleanly).
    const AD_SUBFRAME_HOSTS = [
        'googlesyndication.com',
        'doubleclick.net',
        'imasdk.googleapis.com',
        'criteo.net',
        'criteo.com',
        '2mdn.net',
        'connatix.com',
        'primis.tech',
        'aniview.com',
        'minutemedia.com',
        'voltax.io'
    ];
    const isSubframe = (function () {
        try { return window.self !== window.top; } catch (e) { return true; }
    })();
    const referrerHost = (function () {
        try { return document.referrer ? new URL(document.referrer).hostname.toLowerCase() : ''; } catch (e) { return ''; }
    })();
    const shouldSilenceVideoAds = (
        host.endsWith('vsin.com') ||
        (isSubframe && (
            referrerHost.endsWith('vsin.com') ||
            AD_SUBFRAME_HOSTS.some(d => host === d || host.endsWith('.' + d))
        ))
    );

    if (shouldSilenceVideoAds) {
        const patchMediaWindow = (w) => {
            try {
                if (!w || w.__betsyVideoSilenced || !w.HTMLMediaElement) return;
                Object.defineProperty(w, '__betsyVideoSilenced', {
                    value: true,
                    configurable: false,
                    enumerable: false
                });

                const origPause = w.HTMLMediaElement.prototype.pause;
                const nativePlayToString = Function.prototype.toString.call(w.HTMLMediaElement.prototype.play);
                const silentPlay = function play() {
                    try {
                        this.muted = true;
                        this.autoplay = false;
                        this.loop = false;
                        origPause.call(this);
                    } catch (e) {}
                    return w.Promise.resolve();
                };
                try {
                    Object.defineProperty(silentPlay, 'toString', {
                        value: function toString() { return nativePlayToString; },
                        configurable: true,
                        enumerable: false
                    });
                } catch (e) {}
                w.HTMLMediaElement.prototype.play = silentPlay;

                const quietMediaEl = (el) => {
                    if (!el || (el.tagName !== 'VIDEO' && el.tagName !== 'AUDIO')) return;
                    try {
                        el.muted = true;
                        el.autoplay = false;
                        el.loop = false;
                        el.preload = 'none';
                        if (el.hasAttribute('autoplay')) el.removeAttribute('autoplay');
                        if (el.hasAttribute('loop')) el.removeAttribute('loop');
                        if (!el.paused) origPause.call(el);
                    } catch (e) {}
                };

                const trackedRoots = new Set();
                const hookRoot = (root) => {
                    if (!root || trackedRoots.has(root)) return;
                    trackedRoots.add(root);
                    for (const ev of ['play', 'playing', 'loadeddata', 'canplay']) {
                        root.addEventListener(ev, (e) => quietMediaEl(e.target), true);
                    }
                    if (root.querySelectorAll) {
                        root.querySelectorAll('video, audio').forEach(quietMediaEl);
                        root.querySelectorAll('*').forEach(el => {
                            if (el.shadowRoot) hookRoot(el.shadowRoot);
                            if (el.tagName === 'IFRAME') {
                                try { if (el.contentWindow) patchMediaWindow(el.contentWindow); } catch (e) {}
                            }
                        });
                    }
                };

                if (w.Element && w.Element.prototype.attachShadow) {
                    const origAttachShadow = w.Element.prototype.attachShadow;
                    const nativeAttachToString = Function.prototype.toString.call(origAttachShadow);
                    const wrappedAttachShadow = function attachShadow(init) {
                        const sr = origAttachShadow.call(this, init);
                        try { hookRoot(sr); } catch (e) {}
                        return sr;
                    };
                    try {
                        Object.defineProperty(wrappedAttachShadow, 'toString', {
                            value: function toString() { return nativeAttachToString; },
                            configurable: true,
                            enumerable: false
                        });
                    } catch (e) {}
                    w.Element.prototype.attachShadow = wrappedAttachShadow;
                }

                const startObserve = () => {
                    if (!w.document) return;
                    hookRoot(w.document);
                    const rootNode = w.document.documentElement || w.document;
                    if (rootNode && w.MutationObserver) {
                        const mo = new w.MutationObserver((muts) => {
                            for (const m of muts) {
                                for (const n of m.addedNodes) {
                                    if (!n || n.nodeType !== 1) continue;
                                    quietMediaEl(n);
                                    if (n.shadowRoot) hookRoot(n.shadowRoot);
                                    if (n.tagName === 'IFRAME') {
                                        n.addEventListener('load', () => {
                                            try { if (n.contentWindow) patchMediaWindow(n.contentWindow); } catch (e) {}
                                        }, { passive: true });
                                        try { if (n.contentWindow) patchMediaWindow(n.contentWindow); } catch (e) {}
                                    }
                                    if (n.querySelectorAll) {
                                        n.querySelectorAll('video, audio').forEach(quietMediaEl);
                                        n.querySelectorAll('iframe').forEach(f => {
                                            try { if (f.contentWindow) patchMediaWindow(f.contentWindow); } catch (e) {}
                                        });
                                    }
                                }
                            }
                        });
                        mo.observe(rootNode, { childList: true, subtree: true });
                    }
                    // Lightweight periodic sweep for declarative Shadow DOMs (e.g. <voltax-player>)
                    w.setInterval(() => {
                        try {
                            if (w.document && w.document.querySelectorAll) {
                                w.document.querySelectorAll('voltax-player, [class*="voltax"], [id*="voltax"]').forEach(el => {
                                    if (el.shadowRoot) hookRoot(el.shadowRoot);
                                });
                            }
                            trackedRoots.forEach(r => {
                                if (r && r.querySelectorAll) {
                                    r.querySelectorAll('video, audio').forEach(quietMediaEl);
                                }
                            });
                        } catch (e) {}
                    }, 4000);
                };

                if (w.document && w.document.documentElement) {
                    startObserve();
                } else if (w.document) {
                    w.document.addEventListener('DOMContentLoaded', startObserve, { once: true });
                }
            } catch (e) {}
        };

        patchMediaWindow(window);
    }
} catch (e) {}
