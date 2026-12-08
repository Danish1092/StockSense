/**
 * StockSense Dual-Theme Engine (Dark + Light)
 * Persists preference under localStorage key 'ss-theme' (defaults to 'dark').
 * Exposes window.getStockSenseTheme(), window.setStockSenseTheme(theme),
 * and window.toggleStockSenseTheme(), firing CustomEvent('ss-theme-change').
 */
(function () {
    'use strict';

    var STORAGE_KEY = 'ss-theme';
    var DEFAULT_THEME = 'dark';

    function normalizeTheme(value) {
        return value === 'light' || value === 'dark' ? value : null;
    }

    function readStoredTheme() {
        try {
            return normalizeTheme(localStorage.getItem(STORAGE_KEY));
        } catch (e) {
            return null;
        }
    }

    function getStockSenseTheme() {
        var root = document.documentElement;
        var attr = normalizeTheme(root.getAttribute('data-theme'));
        if (attr) {
            return attr;
        }
        if (root.classList.contains('dark')) {
            return 'dark';
        }
        return readStoredTheme() || DEFAULT_THEME;
    }

    function updateToggleControls(theme) {
        var isDark = theme === 'dark';
        var nextLabel = isDark ? 'Switch to light mode' : 'Switch to dark mode';
        var statusText = isDark ? 'Dark' : 'Light';

        var buttons = document.querySelectorAll('[data-ss-theme-toggle]');
        for (var i = 0; i < buttons.length; i++) {
            var btn = buttons[i];
            btn.setAttribute('aria-label', nextLabel);
            btn.setAttribute('title', nextLabel);
            btn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
            btn.setAttribute('data-theme-state', theme);
        }

        var labels = document.querySelectorAll('[data-ss-theme-label]');
        for (var j = 0; j < labels.length; j++) {
            labels[j].textContent = statusText;
        }
    }

    function applyTheme(theme, options) {
        var opts = options || {};
        var resolved = normalizeTheme(theme) || DEFAULT_THEME;
        var root = document.documentElement;

        if (resolved === 'dark') {
            root.classList.add('dark');
        } else {
            root.classList.remove('dark');
        }
        root.setAttribute('data-theme', resolved);
        root.style.colorScheme = resolved;

        if (opts.persist !== false) {
            try {
                localStorage.setItem(STORAGE_KEY, resolved);
            } catch (e) {}
        }

        updateToggleControls(resolved);

        if (opts.emit !== false) {
            try {
                var evt = new CustomEvent('ss-theme-change', {
                    bubbles: true,
                    detail: { theme: resolved }
                });
                document.dispatchEvent(evt);
            } catch (e) {}
        }

        return resolved;
    }

    function toggleStockSenseTheme() {
        var current = getStockSenseTheme();
        var next = current === 'dark' ? 'light' : 'dark';
        return applyTheme(next, { persist: true, emit: true });
    }

    function setStockSenseTheme(theme) {
        return applyTheme(theme, { persist: true, emit: true });
    }

    // Expose public contract on window immediately
    window.getStockSenseTheme = getStockSenseTheme;
    window.toggleStockSenseTheme = toggleStockSenseTheme;
    window.setStockSenseTheme = setStockSenseTheme;

    // Event delegation so any [data-ss-theme-toggle] button works immediately
    document.addEventListener('click', function (e) {
        var toggleBtn = e.target && e.target.closest ? e.target.closest('[data-ss-theme-toggle]') : null;
        if (!toggleBtn) {
            return;
        }
        e.preventDefault();
        toggleStockSenseTheme();
    });

    // Sync across browser tabs
    window.addEventListener('storage', function (e) {
        if (e.key === STORAGE_KEY) {
            var incoming = normalizeTheme(e.newValue);
            if (incoming && incoming !== getStockSenseTheme()) {
                applyTheme(incoming, { persist: false, emit: true });
            }
        }
    });

    // Ensure toggle ARIA attributes & labels match initial theme once DOM is parsed
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () {
            updateToggleControls(getStockSenseTheme());
        });
    } else {
        updateToggleControls(getStockSenseTheme());
    }
})();
