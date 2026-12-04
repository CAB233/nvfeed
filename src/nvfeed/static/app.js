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

  function formatPkgCount(n) {
    if (lang === "zh") return "共 " + n + " 个软件包";
    return n + " package" + (n === 1 ? "" : "s");
  }

  function formatSelectedCount(n) {
    if (lang === "zh") return "已选 " + n + " 项";
    return n + " selected";
  }

  const docsToggle = document.getElementById("docs-toggle");
  const docsModal = document.getElementById("docs-modal");
  const docsClose = document.getElementById("docs-close");
  const themeToggle = document.getElementById("theme-toggle");
  const searchInput = document.getElementById("search-input");
  const categoryFilter = document.getElementById("category-filter");
  const statusFilter = document.getElementById("status-filter");
  const rows = Array.from(document.querySelectorAll(".pkg-row"));
  const visibleCountEl = document.getElementById("visible-count");
  const noMatchEl = document.getElementById("no-match-msg");
  const checkboxes = Array.from(document.querySelectorAll(".pkg-select"));
  const selectAll = document.getElementById("select-all-visible");
  const subBuilder = document.getElementById("sub-builder");
  const subCountEl = document.getElementById("sub-selected-count");
  const subRssCode = document.getElementById("sub-rss-url");
  const subJsonCode = document.getElementById("sub-json-url");
  const copySubRss = document.getElementById("copy-sub-rss");
  const copySubJson = document.getElementById("copy-sub-json");
  const clearSelection = document.getElementById("clear-selection");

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
    const original = btn.dataset.originalLabel || btn.textContent;
    btn.dataset.originalLabel = original;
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
      btn.textContent = copiedLabel;
      btn.classList.add("copied");
      setTimeout(function () {
        btn.textContent = original;
        btn.classList.remove("copied");
      }, 1400);
    } catch (_err) {
      window.prompt(copyPrompt, text);
    }
  }

  function applyFilters() {
    const q = (searchInput ? searchInput.value : "").trim().toLowerCase();
    const cat = categoryFilter ? categoryFilter.value : "";
    const st = statusFilter ? statusFilter.value : "";
    let visible = 0;

    rows.forEach(function (row) {
      const matchSearch = !q || (row.dataset.search || "").includes(q);
      const matchCat = !cat || row.dataset.category === cat;
      const matchStatus = !st || row.dataset.status === st;
      const show = matchSearch && matchCat && matchStatus;
      row.style.display = show ? "" : "none";
      if (show) visible += 1;
    });

    if (visibleCountEl) {
      visibleCountEl.textContent = formatPkgCount(visible);
    }
    if (noMatchEl) {
      noMatchEl.style.display = (rows.length > 0 && visible === 0) ? "block" : "none";
    }
  }

  if (searchInput) searchInput.addEventListener("input", applyFilters);
  if (categoryFilter) categoryFilter.addEventListener("change", applyFilters);
  if (statusFilter) statusFilter.addEventListener("change", applyFilters);

  document.querySelectorAll(".copy-btn").forEach(function (btn) {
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
    const joined = encodeURIComponent(selected.join(",")).replace(/%2C/g, ",");
    const rssUrl = origin + "/feeds/sub.xml?ids=" + joined;
    const jsonUrl = origin + "/v1/sub.json?ids=" + joined;
    subCountEl.textContent = formatSelectedCount(selected.length);
    subRssCode.textContent = rssUrl;
    subJsonCode.textContent = jsonUrl;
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

  if (copySubRss) {
    copySubRss.addEventListener("click", function () {
      copyText(subRssCode.textContent || "", copySubRss);
    });
  }
  if (copySubJson) {
    copySubJson.addEventListener("click", function () {
      copyText(subJsonCode.textContent || "", copySubJson);
    });
  }
  if (clearSelection) {
    clearSelection.addEventListener("click", function () {
      checkboxes.forEach(function (cb) { cb.checked = false; });
      if (selectAll) selectAll.checked = false;
      updateSubBuilder();
    });
  }

  updateThemeButton();
  formatTimestamps();
})();
