document.addEventListener("DOMContentLoaded", function () {
    const sidebar = document.getElementById("appSidebar");
    const backdrop = document.getElementById("sidebarBackdrop");
    const mobileToggle = document.getElementById("sidebarToggle");
    const desktopCollapseBtn = document.getElementById("sidebarCollapseBtn");

    // Initialize Bootstrap tooltips for collapsed sidebar items
    let tooltipInstances = [];
    function refreshTooltips() {
        tooltipInstances.forEach((t) => t.dispose());
        tooltipInstances = [];
        if (sidebar && sidebar.classList.contains("collapsed") && window.innerWidth >= 992) {
            sidebar.querySelectorAll("[data-bs-toggle='tooltip']").forEach((el) => {
                tooltipInstances.push(new bootstrap.Tooltip(el, { placement: "right", trigger: "hover" }));
            });
        }
    }

    // Restore collapsed state from localStorage on desktop
    if (sidebar && window.innerWidth >= 992) {
        if (localStorage.getItem("pos_sidebar_collapsed") === "1") {
            sidebar.classList.add("collapsed");
        }
        refreshTooltips();
    }

    if (desktopCollapseBtn && sidebar) {
        desktopCollapseBtn.addEventListener("click", function () {
            sidebar.classList.toggle("collapsed");
            localStorage.setItem(
                "pos_sidebar_collapsed",
                sidebar.classList.contains("collapsed") ? "1" : "0"
            );
            refreshTooltips();
        });
    }

    // Mobile drawer toggle with body scroll lock & auto-close on navigation
    const mobileCloseBtn = document.getElementById("sidebarCloseBtn");

    function openMobileSidebar() {
        if (sidebar) sidebar.classList.add("show");
        if (backdrop) backdrop.classList.add("show");
        document.body.classList.add("drawer-open");
    }

    function closeMobileSidebar() {
        if (sidebar) sidebar.classList.remove("show");
        if (backdrop) backdrop.classList.remove("show");
        document.body.classList.remove("drawer-open");
    }

    if (mobileToggle && sidebar) {
        mobileToggle.addEventListener("click", function () {
            if (sidebar.classList.contains("show")) {
                closeMobileSidebar();
            } else {
                openMobileSidebar();
            }
        });
    }

    if (mobileCloseBtn) {
        mobileCloseBtn.addEventListener("click", closeMobileSidebar);
    }

    if (backdrop) {
        backdrop.addEventListener("click", closeMobileSidebar);
    }

    if (sidebar) {
        sidebar.querySelectorAll(".sidebar-link").forEach((link) => {
            link.addEventListener("click", function () {
                if (window.innerWidth < 992) {
                    closeMobileSidebar();
                }
            });
        });
    }

    // Hide sticky mobile POS bar while virtual keyboard is open
    const stickyPosBar = document.getElementById("posMobileStickyBar");
    if (stickyPosBar) {
        document.addEventListener("focusin", function (e) {
            if (window.innerWidth < 992 && e.target.matches("input, select, textarea")) {
                stickyPosBar.classList.add("keyboard-hidden");
            }
        });
        document.addEventListener("focusout", function () {
            setTimeout(() => {
                if (!document.activeElement || !document.activeElement.matches("input, select, textarea")) {
                    stickyPosBar.classList.remove("keyboard-hidden");
                }
            }, 150);
        });
    }

    // Live POS counter clock
    const clockEl = document.getElementById("posLiveClock");
    if (clockEl) {
        function updateClock() {
            const now = new Date();
            clockEl.textContent = now.toLocaleString(undefined, {
                weekday: "short",
                month: "short",
                day: "numeric",
                hour: "2-digit",
                minute: "2-digit",
            });
        }
        updateClock();
        setInterval(updateClock, 30000);
    }

    // Auto-show Bootstrap toasts rendered from Flask flash messages
    document.querySelectorAll(".pos-auto-toast").forEach((toastEl) => {
        const t = new bootstrap.Toast(toastEl, { delay: 4500 });
        t.show();
    });
});

// Global Toast Helper for JS interactions
window.showToast = function (message, type = "success") {
    const container = document.getElementById("posToastContainer");
    if (!container) return;
    const bgMap = {
        success: "text-bg-success",
        danger: "text-bg-danger",
        warning: "text-bg-warning",
        info: "text-bg-dark",
    };
    const cls = bgMap[type] || "text-bg-dark";
    const el = document.createElement("div");
    el.className = `toast align-items-center ${cls} border-0`;
    el.setAttribute("role", "alert");
    el.innerHTML = `
        <div class="d-flex">
            <div class="toast-body small fw-semibold">${message}</div>
            <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
        </div>
    `;
    container.appendChild(el);
    const toast = new bootstrap.Toast(el, { delay: 4000 });
    toast.show();
    el.addEventListener("hidden.bs.toast", () => el.remove());
};
