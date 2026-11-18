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
} catch (e) {}
