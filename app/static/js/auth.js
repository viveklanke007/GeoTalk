// GeoTalk Vanilla JavaScript Authentication, Theme & Profile Helper

function getCookie(name) {
    const value = `; ${document.cookie}`;
    const parts = value.split(`; ${name}=`);
    if (parts.length === 2) return parts.pop().split(';').shift();
    return null;
}

function getCsrfToken() {
    return getCookie("zonetalk_csrf") || "";
}

function showAlert(elementId, message, type = "danger") {
    const alertEl = document.getElementById(elementId);
    if (!alertEl) return;
    alertEl.className = `alert alert-${type}`;
    alertEl.textContent = message;
    alertEl.style.display = "block";
}

function hideAlert(elementId) {
    const alertEl = document.getElementById(elementId);
    if (alertEl) alertEl.style.display = "none";
}

function escapeHtml(str) {
    if (!str) return "";
    return String(str).replace(/[&<>"']/g, function(m) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' }[m];
    });
}

async function apiRequest(url, options = {}) {
    options.headers = options.headers || {};
    
    // Auto-attach CSRF header on state-changing methods
    const method = (options.method || "GET").toUpperCase();
    if (["POST", "PATCH", "PUT", "DELETE"].includes(method)) {
        const csrf = getCsrfToken();
        if (csrf) {
            options.headers["X-CSRF-Token"] = csrf;
        }
    }
    
    options.credentials = "same-origin"; // Ensure session cookie is sent
    return fetch(url, options);
}

// Utility to prevent duplicate submissions on forms
async function withButtonLoading(btn, loadingText, asyncFn) {
    if (!btn || btn.disabled) return;
    const originalText = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = loadingText || "Processing...";
    try {
        await asyncFn();
    } finally {
        btn.disabled = false;
        btn.innerHTML = originalText;
    }
}

function renderAvatarHtml(avatar, sizeClass = "avatar-chat") {
    if (!avatar) return `<div class="${sizeClass}">🚀</div>`;
    if (avatar.startsWith("custom_avatar_")) {
        return `<div class="${sizeClass}"><img src="/api/profiles/avatars/${encodeURIComponent(avatar)}" alt="Avatar" loading="lazy"></div>`;
    }
    const emojiMap = {
        "preset_1.png": "🚀",
        "preset_2.png": "🦊",
        "preset_3.png": "⚡",
        "preset_4.png": "☕",
        "preset_5.png": "🎓",
        "preset_6.png": "🌌"
    };
    return `<div class="${sizeClass}">${emojiMap[avatar] || "🚀"}</div>`;
}

function formatFileSize(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const k = 1024;
    const sizes = ["B", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
}

/* =====================================================================
   GEOTALK THEME ENGINE (Light & Dark Mode)
   ===================================================================== */
function getSavedTheme() {
    const saved = localStorage.getItem('geotalk_theme');
    if (saved === 'dark' || saved === 'light') return saved;
    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
        return 'dark';
    }
    return 'light';
}

function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('geotalk_theme', theme);
    updateThemeToggleUI(theme);
}

function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme') || getSavedTheme();
    const nextTheme = current === 'dark' ? 'light' : 'dark';
    applyTheme(nextTheme);
}

function updateThemeToggleUI(theme) {
    const toggleBtns = document.querySelectorAll('.gt-theme-toggle-btn');
    toggleBtns.forEach(btn => {
        if (theme === 'dark') {
            btn.innerHTML = `
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <circle cx="12" cy="12" r="5"></circle>
                    <line x1="12" y1="1" x2="12" y2="3"></line>
                    <line x1="12" y1="21" x2="12" y2="23"></line>
                    <line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line>
                    <line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line>
                    <line x1="1" y1="12" x2="3" y2="12"></line>
                    <line x1="21" y1="12" x2="23" y2="12"></line>
                    <line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line>
                    <line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>
                </svg>
            `;
            btn.setAttribute('title', 'Switch to Light Mode');
            btn.setAttribute('aria-label', 'Switch to Light Mode');
        } else {
            btn.innerHTML = `
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>
                </svg>
            `;
            btn.setAttribute('title', 'Switch to Dark Mode');
            btn.setAttribute('aria-label', 'Switch to Dark Mode');
        }
    });
}

// Check auth state on page load and update nav
async function checkAuthState() {
    try {
        const res = await apiRequest("/api/auth/me");
        const navAuth = document.getElementById("nav-auth");
        const mobileNavProfile = document.getElementById("mobile-nav-profile-slot");

        if (res.ok) {
            const data = await res.json();
            const username = data.profile ? data.profile.username : data.email;
            const avatar = data.profile ? data.profile.avatar : "preset_1.png";

            if (navAuth) {
                navAuth.innerHTML = `
                    <div class="user-nav-chip">
                        <a href="/profile" class="user-profile-link" title="My Profile">
                            ${renderAvatarHtml(avatar, 'avatar-nav')}
                            <span class="user-nav-name">@${escapeHtml(username)}</span>
                        </a>
                        <button class="nav-logout-btn" onclick="handleLogout()" title="Log out">Logout</button>
                    </div>
                `;
            }

            if (mobileNavProfile) {
                mobileNavProfile.innerHTML = `
                    <a href="/profile" id="mobile-nav-profile" class="gt-mobile-nav-item" title="Profile">
                        <div class="mobile-nav-avatar-slot">
                            ${renderAvatarHtml(avatar, 'avatar-nav-mobile')}
                        </div>
                        <span>Profile</span>
                    </a>
                `;
            }

            // Highlight active link
            highlightActiveNavLinks();
        } else {
            if (navAuth) {
                navAuth.innerHTML = `
                    <a href="/login" class="gt-nav-link">Login</a>
                    <a href="/register" class="btn gt-btn-nav-primary">Register</a>
                `;
            }

            if (mobileNavProfile) {
                mobileNavProfile.innerHTML = `
                    <a href="/login" id="mobile-nav-login" class="gt-mobile-nav-item" title="Login">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path>
                            <circle cx="12" cy="7" r="4"></circle>
                        </svg>
                        <span>Login</span>
                    </a>
                `;
            }
            highlightActiveNavLinks();
        }
    } catch (e) {
        console.error("Auth check error:", e);
    }
}

function highlightActiveNavLinks() {
    const path = window.location.pathname;
    
    // Desktop
    const createDesktop = document.getElementById('nav-link-create');
    const roomsDesktop = document.getElementById('nav-link-rooms');
    if (createDesktop && path === '/rooms/create') {
        createDesktop.classList.add('active');
    } else if (roomsDesktop && path.startsWith('/rooms')) {
        roomsDesktop.classList.add('active');
    }

    // Mobile
    const mobileRooms = document.getElementById('mobile-nav-rooms');
    const mobileCreate = document.getElementById('mobile-nav-create');
    const mobileProfile = document.getElementById('mobile-nav-profile');

    if (mobileCreate && path === '/rooms/create') {
        mobileCreate.classList.add('active');
    } else if (mobileRooms && path.startsWith('/rooms')) {
        mobileRooms.classList.add('active');
    } else if (mobileProfile && (path.startsWith('/profile') || path === '/login')) {
        mobileProfile.classList.add('active');
    }
}

async function handleLogout() {
    try {
        const res = await apiRequest("/api/auth/logout", { method: "POST" });
        if (res.ok) {
            window.location.href = "/login";
        } else {
            const data = await res.json();
            alert(data.detail || "Logout failed");
        }
    } catch (e) {
        console.error("Logout error:", e);
    }
}

document.addEventListener("DOMContentLoaded", () => {
    updateThemeToggleUI(document.documentElement.getAttribute('data-theme') || getSavedTheme());
    checkAuthState();
});
