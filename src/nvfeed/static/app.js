(function () {
  const body = document.body;
  const configuredBase = body.dataset.baseUrl || "";
  const origin = (window.location && window.location.origin && window.location.origin !== "null")
    ? window.location.origin
    : configuredBase;
  const lang = body.dataset.lang === "zh" ? "zh" : "en";
  const locale = body.dataset.locale || (lang === "zh" ? "zh-CN" : "en-US");
  const themeToDark = body.dataset.themeToDark || "Switch to dark mode";
  const themeToLight = body.dataset.themeToLight || "Switch to light mode";
  const copiedLabel = body.dataset.copied || "Copied!";
  const copyPrompt = body.dataset.copyPrompt || "Copy URL:";
  const tagJsonTitle = body.dataset.tagJsonTitle || "Tag JSON subscription";
  const tagFeedTitle = body.dataset.tagFeedTitle || "Tag Atom feed";
  const copyEndpointJson = body.dataset.copyEndpointJson || "Copy JSON URL";
  const copyEndpointRss = body.dataset.copyEndpointRss || "Copy RSS URL";
  const recentCollapseLabel = body.dataset.recentCollapse || "Collapse recent updates";
  const recentExpandLabel = body.dataset.recentExpand || "Expand recent updates";

  function formatSelectedCount(n) {
    if (lang === "zh") return "已选 " + n + " 项";
    return n + " selected";
  }

  const docsToggle = document.getElementById("docs-toggle");
  const docsModal = document.getElementById("docs-modal");
  const docsClose = document.getElementById("docs-close");
  const themeToggle = document.getElementById("theme-toggle");
  const searchInput = document.getElementById("search-input");
  const searchClear = document.getElementById("search-clear");
  const formatTabs = Array.from(document.querySelectorAll("#format-tabs .format-tab"));
  const statusFilter = document.getElementById("status-filter");
  let activeFormat = "json";
  const rows = Array.from(document.querySelectorAll(".pkg-row"));
  const tagLinks = Array.from(document.querySelectorAll(".tag-pill"));
  const copyButtons = Array.from(document.querySelectorAll(".copy-btn"));
  const noMatchEl = document.getElementById("no-match-msg");
  const checkboxes = Array.from(document.querySelectorAll(".pkg-select"));
  const selectAll = document.getElementById("select-all-visible");
  const subBuilder = document.getElementById("sub-builder");
  const subCountEl = document.getElementById("sub-selected-count");
  const subFormatLabel = document.getElementById("sub-format-label");
  const subUrlCode = document.getElementById("sub-url");
  const copySubUrl = document.getElementById("copy-sub-url");
  const clearSelection = document.getElementById("clear-selection");
  const recentPanel = document.getElementById("recent-releases");
  const recentBody = document.getElementById("recent-body");
  const recentCollapseToggle = document.getElementById("recent-collapse-toggle");
  const recentTabs = Array.from(document.querySelectorAll("#recent-range-tabs .range-tab"));
  const recentRangeSelect = document.getElementById("recent-range-select");
  const recentTable = document.getElementById("recent-table");
  const recentRows = Array.from(document.querySelectorAll(".recent-row"));
  const recentEmptyMsg = document.getElementById("recent-empty-msg");
  let activeRecentRange = "since_yesterday";

  function getCurrentTheme() {
    if (document.documentElement.dataset.theme === "dark") return "dark";
    if (document.documentElement.dataset.theme === "light") return "light";
    return (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
  }

  function updateThemeButton() {
    if (!themeToggle) return;
    const label = getCurrentTheme() === "dark" ? themeToLight : themeToDark;
    themeToggle.setAttribute("title", label);
    themeToggle.setAttribute("aria-label", label);
  }

  function formatTimestamps() {
    document.querySelectorAll(".js-timestamp").forEach(function (el) {
      const ts = el.getAttribute("data-ts");
      if (!ts) return;
      const date = new Date(ts);
      if (Number.isNaN(date.getTime())) return;
      el.textContent = date.toLocaleString(locale);
    });
  }

  function openDocsModal() {
    if (!docsModal) return;
    docsModal.hidden = false;
    if (docsClose) docsClose.focus();
  }

  function closeDocsModal() {
    if (!docsModal || docsModal.hidden) return;
    docsModal.hidden = true;
    if (docsToggle) docsToggle.focus();
  }

  if (docsToggle) {
    docsToggle.addEventListener("click", openDocsModal);
  }
  if (docsClose) {
    docsClose.addEventListener("click", closeDocsModal);
  }
  if (docsModal) {
    docsModal.addEventListener("click", function (event) {
      if (event.target === docsModal) closeDocsModal();
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") closeDocsModal();
  });

  if (themeToggle) {
    themeToggle.addEventListener("click", function () {
      const next = getCurrentTheme() === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("nvfeed-theme", next); } catch (_e) {}
      updateThemeButton();
    });
  }

  async function copyText(text, btn) {
    const isIconBtn = btn.classList.contains("copy-icon-btn");
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      if (btn._copyTimer) {
        clearTimeout(btn._copyTimer);
        btn._copyTimer = null;
      }
      if (isIconBtn) {
        if (!btn.dataset.defaultTitle) {
          btn.dataset.defaultTitle = btn.getAttribute("title") || "";
        }
        btn.classList.add("copied");
        btn.setAttribute("title", copiedLabel);
        btn.setAttribute("aria-label", copiedLabel);
        btn._copyTimer = setTimeout(function () {
          btn.classList.remove("copied");
          const restore = btn.dataset.defaultTitle || "";
          btn.setAttribute("title", restore);
          btn.setAttribute("aria-label", restore);
          btn._copyTimer = null;
        }, 1400);
      } else {
        const original = btn.dataset.originalLabel || btn.textContent;
        btn.dataset.originalLabel = original;
        btn.textContent = copiedLabel;
        btn.classList.add("copied");
        btn._copyTimer = setTimeout(function () {
          btn.textContent = original;
          btn.classList.remove("copied");
          btn._copyTimer = null;
        }, 1400);
      }
    } catch (_err) {
      window.prompt(copyPrompt, text);
    }
  }

  function getSubscriptionFormat() {
    return activeFormat === "rss" ? "rss" : "json";
  }

  function applySubscriptionFormat(fmt) {
    if (fmt === "json" || fmt === "rss") {
      activeFormat = fmt;
    }
    const isRss = getSubscriptionFormat() === "rss";
    formatTabs.forEach(function (tab) {
      const isActive = tab.dataset.format === (isRss ? "rss" : "json");
      tab.classList.toggle("active", isActive);
      tab.setAttribute("aria-pressed", isActive ? "true" : "false");
    });
    const tagTitle = isRss ? tagFeedTitle : tagJsonTitle;
    const copyTitle = isRss ? copyEndpointRss : copyEndpointJson;

    tagLinks.forEach(function (link) {
      const path = isRss
        ? (link.getAttribute("data-rss-path") || link.getAttribute("href") || "")
        : (link.getAttribute("data-json-path") || link.getAttribute("href") || "");
      if (path) link.setAttribute("href", path);
      link.setAttribute("title", tagTitle);
    });

    copyButtons.forEach(function (btn) {
      const path = isRss
        ? (btn.getAttribute("data-rss-path") || "")
        : (btn.getAttribute("data-json-path") || "");
      if (path) btn.setAttribute("data-path", path);
      btn.dataset.defaultTitle = copyTitle;
      if (!btn.classList.contains("copied")) {
        btn.setAttribute("title", copyTitle);
        btn.setAttribute("aria-label", copyTitle);
      }
    });

    if (copySubUrl) {
      copySubUrl.dataset.defaultTitle = copyTitle;
      if (!copySubUrl.classList.contains("copied")) {
        copySubUrl.setAttribute("title", copyTitle);
        copySubUrl.setAttribute("aria-label", copyTitle);
      }
    }

    updateSubBuilder();
  }

  function updateSearchClear() {
    if (!searchClear) return;
    searchClear.hidden = !(searchInput && searchInput.value);
  }

  function applyFilters() {
    updateSearchClear();
    const q = (searchInput ? searchInput.value : "").trim().toLowerCase();
    const st = statusFilter ? statusFilter.value : "";
    let visible = 0;

    rows.forEach(function (row) {
      const matchSearch = !q || (row.dataset.search || "").includes(q);
      const matchStatus = !st || row.dataset.status === st;
      const show = matchSearch && matchStatus;
      row.style.display = show ? "" : "none";
      if (show) visible += 1;
    });

    if (noMatchEl) {
      noMatchEl.style.display = (rows.length > 0 && visible === 0) ? "block" : "none";
    }
  }

  if (searchInput) searchInput.addEventListener("input", applyFilters);
  if (searchClear) {
    searchClear.addEventListener("click", function () {
      if (searchInput) {
        searchInput.value = "";
        applyFilters();
        searchInput.focus();
      }
    });
  }
  formatTabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      applySubscriptionFormat(tab.dataset.format || "json");
    });
  });
  if (statusFilter) statusFilter.addEventListener("change", applyFilters);

  copyButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      const path = btn.getAttribute("data-path") || "";
      copyText(origin + path, btn);
    });
  });

  function updateSubBuilder() {
    const selected = checkboxes.filter(function (cb) { return cb.checked; }).map(function (cb) { return cb.value; });
    if (!subBuilder) return;
    if (selected.length === 0) {
      subBuilder.classList.remove("active");
      return;
    }
    const isRss = getSubscriptionFormat() === "rss";
    const joined = encodeURIComponent(selected.join(",")).replace(/%2C/g, ",");
    const url = isRss
      ? (origin + "/feeds/sub.xml?ids=" + joined)
      : (origin + "/v1/sub.json?ids=" + joined);
    if (subCountEl) subCountEl.textContent = formatSelectedCount(selected.length);
    if (subFormatLabel) subFormatLabel.textContent = isRss ? "RSS:" : "JSON:";
    if (subUrlCode) subUrlCode.textContent = url;
    subBuilder.classList.add("active");
  }

  checkboxes.forEach(function (cb) {
    cb.addEventListener("change", updateSubBuilder);
  });

  if (selectAll) {
    selectAll.addEventListener("change", function () {
      checkboxes.forEach(function (cb) {
        const row = cb.closest(".pkg-row");
        if (!row || row.style.display !== "none") {
          cb.checked = selectAll.checked;
        }
      });
      updateSubBuilder();
    });
  }

  if (copySubUrl) {
    copySubUrl.addEventListener("click", function () {
      copyText((subUrlCode && subUrlCode.textContent) || "", copySubUrl);
    });
  }
  if (clearSelection) {
    clearSelection.addEventListener("click", function () {
      checkboxes.forEach(function (cb) { cb.checked = false; });
      if (selectAll) selectAll.checked = false;
      updateSubBuilder();
    });
  }

  function getRecentRangeBounds(rangeKey, now) {
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const startOfYesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1).getTime();
    switch (rangeKey) {
      case "today":
        return { start: startOfToday, end: Infinity };
      case "yesterday":
        return { start: startOfYesterday, end: startOfToday };
      case "3d":
        return {
          start: new Date(now.getFullYear(), now.getMonth(), now.getDate() - 2).getTime(),
          end: Infinity,
        };
      case "7d":
        return {
          start: new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6).getTime(),
          end: Infinity,
        };
      case "30d":
        return {
          start: new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29).getTime(),
          end: Infinity,
        };
      case "since_yesterday":
      default:
        return { start: startOfYesterday, end: Infinity };
    }
  }

  function applyRecentRange(rangeKey) {
    activeRecentRange = rangeKey || "since_yesterday";
    recentTabs.forEach(function (tab) {
      const isActive = tab.dataset.range === activeRecentRange;
      tab.classList.toggle("active", isActive);
      tab.setAttribute("aria-selected", isActive ? "true" : "false");
    });
    if (recentRangeSelect && recentRangeSelect.value !== activeRecentRange) {
      recentRangeSelect.value = activeRecentRange;
    }

    const bounds = getRecentRangeBounds(activeRecentRange, new Date());
    let visible = 0;

    recentRows.forEach(function (row) {
      const tsRaw = row.dataset.ts || "";
      const ts = tsRaw ? Date.parse(tsRaw) : NaN;
      const show = !Number.isNaN(ts) && ts >= bounds.start && ts < bounds.end;
      row.style.display = show ? "" : "none";
      if (show) visible += 1;
    });

    if (recentTable) {
      recentTable.style.display = visible > 0 ? "" : "none";
    }
    if (recentEmptyMsg) {
      recentEmptyMsg.style.display = visible === 0 ? "block" : "none";
    }
  }

  function setRecentCollapsed(collapsed, persist) {
    if (!recentPanel || !recentBody || !recentCollapseToggle) return;
    recentPanel.classList.toggle("is-collapsed", collapsed);
    recentBody.hidden = collapsed;
    recentCollapseToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    const label = collapsed ? recentExpandLabel : recentCollapseLabel;
    recentCollapseToggle.setAttribute("title", label);
    recentCollapseToggle.setAttribute("aria-label", label);
    if (persist) {
      try { localStorage.setItem("nvfeed-recent-collapsed", collapsed ? "1" : "0"); } catch (_e) {}
    }
  }

  recentTabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      applyRecentRange(tab.dataset.range || "since_yesterday");
      if (recentPanel && recentPanel.classList.contains("is-collapsed")) {
        setRecentCollapsed(false, true);
      }
    });
  });

  if (recentRangeSelect) {
    recentRangeSelect.addEventListener("change", function () {
      applyRecentRange(recentRangeSelect.value || "since_yesterday");
      if (recentPanel && recentPanel.classList.contains("is-collapsed")) {
        setRecentCollapsed(false, true);
      }
    });
  }

  if (recentCollapseToggle) {
    recentCollapseToggle.addEventListener("click", function () {
      const nextCollapsed = !(recentPanel && recentPanel.classList.contains("is-collapsed"));
      setRecentCollapsed(nextCollapsed, true);
    });
  }

  let initialCollapsed = false;
  try {
    initialCollapsed = localStorage.getItem("nvfeed-recent-collapsed") === "1";
  } catch (_e) {}
  setRecentCollapsed(initialCollapsed, false);
  applyRecentRange(activeRecentRange);

  updateSearchClear();
  applySubscriptionFormat(activeFormat);
  updateThemeButton();
  formatTimestamps();
})();
