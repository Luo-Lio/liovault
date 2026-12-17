import { groupTasks, isActiveTask, scopeSummary } from "./core/task-groups.js";
import { phaseText } from "./core/task-phases.js";
import { loadRegistry } from "./core/games.js";
import { cardModel, catalogMap, defaultCatalog } from "./core/game-catalog.js";
import {
  createInstaller, fetchApps, formatBytes, installErrorText,
  isInstalled, isOpenable, statusText
} from "./core/app-list.js";
import { createUpdateCenter } from "./update-center.js";
import { createConnectionSettings } from "./settings-connection.js";
import { createPluginSettings } from "./settings-plugins.js";
import { createResourceImport } from "./core/resource-import.js";
import { R18_KEY, applyR18Mask, readR18Masked, writeR18Masked } from "./core/content-mask.js";
import {
  DISCLAIMER_POINTS, DISCLAIMER_SHORT, DISCLAIMER_TITLE,
  hasAcceptedDisclaimer, markDisclaimerAccepted
} from "./core/disclaimer.js";
import { showLaunchNoticeOnce } from "./core/notice.js";
import { downloadDiagnostics, formatBytes as formatCleanupBytes } from "./core/panel.js";

(function () {
  "use strict";

  /* 反馈地址与程序更新源共用同一个仓库；改这里时同步 core/identity.py。 */
  var REPOSITORY = "Luo-Lio/liovault";
  var ISSUES_URL = "https://github.com/" + REPOSITORY + "/issues";
  var THEME_KEY = "cg-theme";
  var MOTION_KEY = "cg-motion";
  var VIEW_KEY = "cg-view";
  var THEME_ANIM_MS = 260;

  var catalogById = {};
  var registryById = Object.create(null);
  var IMPORT_GAMES = Object.create(null);

  /* 游戏 id → /stats.json 条目；卡片与游戏页共用同一份快照。 */
  var statsById = {};
  var statsLoaded = false;
  var statsLoadFailed = false;

  var TASK_STATES = {
    pending: "等待中",
    running: "下载中",
    done: "已完成",
    failed: "失败",
    cancelled: "已取消"
  };
  var TASK_POLL_MS = 2000;
  var TASK_COUNT_FORMAT = new Intl.NumberFormat("zh-CN");

  var root = document.documentElement;
  var body = document.body;
  var sessionIsLocal = false;
  var sessionLocalPromise = null;

  function $(sel, scope) { return (scope || document).querySelector(sel); }
  function $$(sel, scope) { return Array.prototype.slice.call((scope || document).querySelectorAll(sel)); }

  $$("[data-issues]").forEach(function (a) { a.href = ISSUES_URL; });

  /* ---------- storage helpers ---------- */
  function readStore(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }
  function writeStore(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* 隐私模式下静默失败 */ }
  }

  /* 错误响应是纯文本「状态码 原因」；去掉状态码前缀再给人看。 */
  function responseError(response) {
    return response.text().then(function (text) {
      var message = String(text || "").replace(/^\s*\d{3}\s+/u, "").trim();
      return message || "请求失败（" + response.status + "）";
    });
  }

  function fetchJson(url, options) {
    return fetch(url, options).then(function (response) {
      if (!response.ok) {
        return responseError(response).then(function (message) {
          throw new Error(message);
        });
      }
      return response.json();
    });
  }

  function lockBody(lock) { body.classList.toggle("is-locked", lock); }

  function trapFocus(container, event) {
    if (event.key !== "Tab") return;
    var items = $$("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])", container)
      .filter(function (el) {
        return !el.disabled && !el.hidden && !el.closest("[hidden]");
      });
    if (!items.length) return;
    var first = items[0];
    var last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  /* ---------- help tooltip ---------- */
  var helpTip = $("#helpTip");
  var helpAnchor = null;

  function placeHelpTip(anchor) {
    if (!helpTip) return;
    var rect = anchor.getBoundingClientRect();
    var tip = helpTip.getBoundingClientRect();
    var left = rect.left + rect.width / 2 - tip.width / 2;
    left = Math.max(12, Math.min(left, window.innerWidth - tip.width - 12));
    var top = rect.top - tip.height - 8;
    if (top < 8) top = rect.bottom + 8;
    helpTip.style.left = left + "px";
    helpTip.style.top = top + "px";
  }

  function showHelpTip(anchor) {
    var text = anchor.getAttribute("data-tip");
    if (!text || !helpTip) return;
    helpAnchor = anchor;
    helpTip.textContent = text;
    helpTip.hidden = false;
    placeHelpTip(anchor);
  }

  function hideHelpTip(anchor) {
    if (anchor && helpAnchor && anchor !== helpAnchor) return;
    helpAnchor = null;
    if (helpTip) helpTip.hidden = true;
  }

  $$(".help").forEach(function (help) {
    help.setAttribute("aria-describedby", "helpTip");
    help.addEventListener("mouseenter", function () { showHelpTip(help); });
    help.addEventListener("mouseleave", function () { hideHelpTip(help); });
    help.addEventListener("focus", function () { showHelpTip(help); });
    help.addEventListener("blur", function () { hideHelpTip(help); });
  });

  window.addEventListener("scroll", function () { hideHelpTip(null); }, true);
  window.addEventListener("resize", function () { hideHelpTip(null); });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && helpAnchor) hideHelpTip(null);
  });

  /* ---------- theme ---------- */
  var themeButtons = $$("[data-theme-choice]");
  var themeTimer = null;

  function applyTheme(theme) {
    var isLight = theme === "light";
    root.setAttribute("data-theme", isLight ? "light" : "dark");
    themeButtons.forEach(function (btn) {
      btn.setAttribute("aria-pressed", String(btn.dataset.themeChoice === theme));
    });
    var meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.setAttribute("content", "dark light");
    var themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) themeMeta.setAttribute("content", isLight ? "#f2f2ef" : "#0b0b0c");
  }

  function setTheme(theme, animate) {
    var reduce = root.getAttribute("data-motion") === "off" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (animate && !reduce) {
      root.classList.add("theme-anim");
      window.clearTimeout(themeTimer);
      themeTimer = window.setTimeout(function () {
        root.classList.remove("theme-anim");
      }, THEME_ANIM_MS);
    }
    applyTheme(theme);
    writeStore(THEME_KEY, theme);
  }

  /* 首次加载直接上色，不加过渡。 */
  applyTheme(readStore(THEME_KEY) === "light" ? "light" : "dark");
  themeButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      setTheme(btn.dataset.themeChoice === "light" ? "light" : "dark", true);
    });
  });

  /* ---------- motion + R18 switches ---------- */
  var motionSwitch = $("#motionSwitch");
  var r18Switch = $("#r18Switch");

  function applyMotion(off) {
    root.setAttribute("data-motion", off ? "off" : "on");
    motionSwitch.setAttribute("aria-checked", String(off));
  }
  applyMotion(readStore(MOTION_KEY) === "off");

  motionSwitch.addEventListener("click", function () {
    var off = motionSwitch.getAttribute("aria-checked") !== "true";
    applyMotion(off);
    writeStore(MOTION_KEY, off ? "off" : "on");
  });

  function applyR18(masked) {
    applyR18Mask(root, masked);
    r18Switch.setAttribute("aria-checked", String(masked));
  }

  /* 默认遮罩；只有本机明确选过 shown 才放开 */
  applyR18(readR18Masked());

  r18Switch.addEventListener("click", function () {
    var masked = r18Switch.getAttribute("aria-checked") !== "true";
    applyR18(masked);
    writeR18Masked(masked);
  });

  /* 另一个标签页改了开关时，主页按钮也跟着变。 */
  window.addEventListener("storage", function (event) {
    if (event.key !== R18_KEY && event.key !== null) return;
    applyR18(readR18Masked());
  });

  /* ---------- toast ---------- */
  var toastEl = $("#toast");
  var toastTimer = null;
  var toastHide = null;

  function toast(message) {
    window.clearTimeout(toastTimer);
    window.clearTimeout(toastHide);
    toastEl.textContent = message;
    toastEl.hidden = false;
    window.requestAnimationFrame(function () { toastEl.classList.add("is-on"); });
    toastTimer = window.setTimeout(function () {
      toastEl.classList.remove("is-on");
      toastHide = window.setTimeout(function () { toastEl.hidden = true; }, 220);
    }, 2800);
  }

  /* ---------- 首次免责声明 + 每次启动的短提示 ---------- */
  var disclaimerScrim = $("#disclaimerScrim");
  var disclaimerDialog = $("#disclaimerDialog");
  var disclaimerAccept = $("#disclaimerAccept");
  var disclaimerLastFocus = null;
  var disclaimerOpen = false;

  if (disclaimerDialog) {
    var disclaimerTitle = $("#disclaimerTitle");
    var disclaimerPoints = $("#disclaimerPoints");
    if (disclaimerTitle) disclaimerTitle.textContent = DISCLAIMER_TITLE;
    if (disclaimerPoints) {
      disclaimerPoints.textContent = "";
      DISCLAIMER_POINTS.forEach(function (text) {
        var item = document.createElement("li");
        item.textContent = text;
        disclaimerPoints.appendChild(item);
      });
    }
  }

  function anyScrimVisible() {
    return Boolean(document.querySelector(".scrim:not([hidden])"));
  }

  function openDisclaimer(opener) {
    if (!disclaimerDialog || !disclaimerDialog.hidden) return;
    disclaimerLastFocus = opener || document.activeElement;
    disclaimerScrim.hidden = false;
    disclaimerDialog.hidden = false;
    disclaimerOpen = true;
    lockBody(true);
    window.setTimeout(function () {
      if (disclaimerAccept && disclaimerAccept.focus) disclaimerAccept.focus();
    }, 30);
  }

  function closeDisclaimer() {
    if (!disclaimerDialog || disclaimerDialog.hidden) return;
    disclaimerDialog.hidden = true;
    disclaimerScrim.hidden = true;
    disclaimerOpen = false;
    /* 只看过一次就不再弹；点关闭、按 Esc 都算已经看过。 */
    markDisclaimerAccepted();
    lockBody(anyScrimVisible());
    var target = disclaimerLastFocus;
    disclaimerLastFocus = null;
    if (target && target.focus) target.focus();
  }

  if (disclaimerAccept) disclaimerAccept.addEventListener("click", closeDisclaimer);
  if (disclaimerScrim) disclaimerScrim.addEventListener("click", closeDisclaimer);
  if (disclaimerDialog) {
    disclaimerDialog.addEventListener("keydown", function (event) { trapFocus(disclaimerDialog, event); });
  }

  if (hasAcceptedDisclaimer()) {
    /* 之后每次启动只在右下角留一条短提示；同一进程刷新不再重复。 */
    window.setTimeout(function () {
      void showLaunchNoticeOnce("home", {
        title: "使用提示",
        message: DISCLAIMER_SHORT,
        tone: "info",
        timeout: 9000,
        action: {
          label: "查看免责声明",
          onClick: function () { openDisclaimer(null); }
        }
      });
    }, 700);
  } else {
    window.setTimeout(function () { openDisclaimer(document.activeElement); }, 160);
  }

  /* ---------- storage: 悬停/聚焦高亮 ---------- */
  var storageStrip = $(".storage-strip");
  var segBar = $("#segBar");
  var legend = $("#legend");
  var storageFreeBytes = null;

  function focusStorage(gameId) {
    if (!segBar || !legend) return;
    segBar.classList.toggle("has-focus", !!gameId);
    legend.classList.toggle("has-focus", !!gameId);
    $$(".seg[data-game], .legend-item[data-game]", storageStrip).forEach(function (item) {
      item.classList.toggle("is-active", !!gameId && item.dataset.game === gameId);
    });
  }

  function bindStorageItems() {
    $$(".seg[data-game], .legend-item[data-game]", storageStrip).forEach(function (item) {
      var gameId = item.dataset.game;
      item.addEventListener("mouseenter", function () { focusStorage(gameId); });
      item.addEventListener("mouseleave", function () { focusStorage(null); });
      item.addEventListener("focus", function () { focusStorage(gameId); });
      item.addEventListener("blur", function () { focusStorage(null); });
    });
  }

  /* ---------- nav ---------- */
  var navItems = $$(".nav-item[data-nav]");
  navItems.forEach(function (item) {
    item.addEventListener("click", function () {
      if (item.id === "navSettings") { openSettings(item); return; }
      navItems.forEach(function (other) { other.classList.toggle("is-active", other === item); });
      scrollToSection(item.dataset.target);
    });
  });

  /* ---------- library: filter, sort, view ---------- */
  var gameGrid = $("#gameGrid");
  var libraryCount = $("#libraryCount");
  var searchInput = $("#searchInput");
  var sortBtn = $("#sortBtn");
  var sortMenu = $("#sortMenu");
  var sortValue = $("#sortValue");
  var sortOpts = $$(".sort-opt", sortMenu);
  var sortMode = "updated";
  var libraryEmpty = $("#libraryEmpty");
  var browsePlugins = $("#browsePlugins");
  var gridEmpty = $("#gridEmpty");
  var viewBtns = $$(".view-btn");

  function gameCards() { return $$(".game", gameGrid); }

  function createStat(label) {
    var stat = document.createElement("span");
    stat.className = "stat";
    var number = document.createElement("span");
    number.className = "stat-num";
    number.textContent = "—";
    var caption = document.createElement("span");
    caption.className = "stat-cap";
    caption.textContent = label;
    stat.appendChild(number);
    stat.appendChild(caption);
    return stat;
  }

  function buildCatalogCard(model) {
    var card = document.createElement("a");
    card.className = "game";
    card.href = model.href;
    card.dataset.game = model.title;
    card.dataset.gameId = model.id;
    card.dataset.slug = model.id;
    card.setAttribute("aria-label", "进入" + model.title);

    var cover = document.createElement("span");
    cover.className = "cover " + model.cover;
    var coverTag = document.createElement("span");
    coverTag.className = "cover-tag";
    coverTag.textContent = model.tagline || model.title;
    cover.appendChild(coverTag);

    if (model.tag) {
      var tagWrap = document.createElement("span");
      tagWrap.className = "cover-tag-inline";
      var tag = document.createElement("span");
      tag.className = "tag tag-info";
      tag.textContent = model.tag;
      tagWrap.appendChild(tag);
      cover.appendChild(tagWrap);
    }

    var icon = document.createElement("img");
    icon.className = "cover-icon";
    icon.src = model.icon;
    icon.alt = "";
    icon.width = 64;
    icon.height = 64;
    icon.loading = "lazy";
    cover.appendChild(icon);

    var coverFoot = document.createElement("span");
    coverFoot.className = "cover-foot";
    var coverName = document.createElement("span");
    coverName.className = "cover-name";
    coverName.textContent = model.title;
    var coverRule = document.createElement("span");
    coverRule.className = "cover-rule";
    coverRule.setAttribute("aria-hidden", "true");
    coverFoot.appendChild(coverName);
    coverFoot.appendChild(coverRule);
    cover.appendChild(coverFoot);

    var body = document.createElement("span");
    body.className = "game-body";
    var inlineName = document.createElement("span");
    inlineName.className = "game-name-inline";
    inlineName.textContent = model.title;
    var stats = document.createElement("span");
    stats.className = "game-stats";
    model.stats.forEach(function (label) { stats.appendChild(createStat(label)); });
    var size = document.createElement("span");
    size.className = "game-size";
    size.textContent = "—";
    stats.appendChild(size);

    var foot = document.createElement("span");
    foot.className = "game-foot";
    var meta = document.createElement("span");
    meta.className = "game-meta";
    meta.textContent = "更新于 —";
    var actions = document.createElement("span");
    actions.className = "game-actions";
    var flag = document.createElement("span");
    flag.className = "game-flag";
    flag.hidden = true;
    var uninstall = document.createElement("button");
    uninstall.className = "game-more";
    uninstall.type = "button";
    uninstall.hidden = true;
    uninstall.textContent = "卸载";
    var go = document.createElement("span");
    go.className = "game-go";
    go.setAttribute("aria-hidden", "true");
    var arrow = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    arrow.setAttribute("width", "13");
    arrow.setAttribute("height", "13");
    arrow.setAttribute("viewBox", "0 0 20 20");
    arrow.setAttribute("fill", "none");
    arrow.setAttribute("stroke", "currentColor");
    arrow.setAttribute("stroke-width", "1.6");
    arrow.setAttribute("stroke-linecap", "round");
    arrow.setAttribute("stroke-linejoin", "round");
    arrow.setAttribute("aria-hidden", "true");
    var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M4.5 10h10.5M11 5.8 15.2 10 11 14.2");
    arrow.appendChild(path);
    go.appendChild(arrow);
    actions.appendChild(flag);
    actions.appendChild(uninstall);
    actions.appendChild(go);
    foot.appendChild(meta);
    foot.appendChild(actions);

    body.appendChild(inlineName);
    body.appendChild(stats);
    body.appendChild(foot);
    card.appendChild(cover);
    card.appendChild(body);
    return card;
  }

  function ensureCards(games) {
    if (!Array.isArray(games)) return;
    games.forEach(function (game) {
      if (!game || game.gameError) return;
      var model = cardModel(game);
      if (!model || !catalogById[model.id]) return;
      var exists = gameCards().some(function (card) { return card.dataset.gameId === model.id; });
      if (!exists) gameGrid.appendChild(buildCatalogCard(model));
    });
  }

  function syncCards(games) {
    var registered = Object.create(null);
    (games || []).forEach(function (game) {
      if (game && game.id) registered[game.id] = true;
    });
    gameCards().forEach(function (card) {
      if (!registered[card.dataset.gameId]) card.remove();
      else card.hidden = false;
    });
  }

  function fallbackCatalogForGame(id, name) {
    var catalog = defaultCatalog({ id: id, name: name });
    if (!catalog) return null;
    var card = gameCards().filter(function (item) { return item.dataset.gameId === id; })[0];
    if (card) {
      var cover = $(".cover", card);
      var icon = $(".cover-icon", card);
      var tag = $(".cover-tag-inline .tag", card);
      var statLabels = $$(".stat-cap", card).map(function (item) { return item.textContent; });
      catalog.href = card.getAttribute("href") || catalog.href;
      catalog.cover = cover && Array.prototype.slice.call(cover.classList).filter(function (value) {
        return value.indexOf("cover-") === 0;
      })[0] || catalog.cover;
      catalog.tagline = $(".cover-tag", card).textContent || "";
      catalog.stats = statLabels.length === 2 ? statLabels : catalog.stats;
      catalog.import = card.dataset.import === "true";
      if (tag) catalog.tag = tag.textContent;
      if (icon) catalog.icon = icon.getAttribute("src") || catalog.icon;
    }
    return catalog;
  }

  function refreshImportGames() {
    IMPORT_GAMES = Object.create(null);
    gameCards().forEach(function (card) {
      var id = card.dataset.gameId;
      if (registryById[id] && registryById[id].gameError) return;
      var catalog = catalogById[id];
      var enabled = catalog ? catalog.import : card.dataset.import === "true";
      if (enabled) IMPORT_GAMES[id] = true;
    });
    Object.keys(catalogById).forEach(function (id) {
      if (catalogById[id].import && !(registryById[id] && registryById[id].gameError)) {
        IMPORT_GAMES[id] = true;
      }
    });
  }

  function gameHref(id) {
    var catalog = catalogById[id];
    if (catalog && catalog.href) return catalog.href;
    var card = gameCards().filter(function (item) { return item.dataset.gameId === id; })[0];
    if (card && card.getAttribute("href")) return card.getAttribute("href");
    var fallback = defaultCatalog({ id: id, name: id });
    return fallback ? fallback.href : "#/";
  }

  function applyFilter() {
    var q = searchInput.value.trim().toLowerCase();
    var shown = 0;

    gameCards().forEach(function (card) {
      var hit = !q || card.dataset.game.toLowerCase().indexOf(q) !== -1;
      card.hidden = !hit;
      if (hit) shown++;
    });

    var total = gameCards().length;
    var hasGames = total > 0;
    if (libraryEmpty) libraryEmpty.hidden = hasGames;
    gridEmpty.hidden = !hasGames || !(q && shown === 0);
    libraryCount.textContent = !hasGames
      ? "暂无游戏"
      : q
      ? "显示 " + shown + " / " + total + " 个游戏"
      : total + " 个游戏";
  }

  function sortCards() {
    var mode = sortMode;
    var cards = gameCards();

    cards.sort(function (a, b) {
      if (mode === "name") return a.dataset.game.localeCompare(b.dataset.game, "zh-Hans-CN");
      if (mode === "size") return parseFloat(b.dataset.size || "0") - parseFloat(a.dataset.size || "0");
      return String(b.dataset.updated || "").localeCompare(String(a.dataset.updated || ""));
    });

    cards.forEach(function (card) { gameGrid.appendChild(card); });
  }

  searchInput.addEventListener("input", applyFilter);

  /* 排序用自绘下拉：移动端原生 select 的市场弹层无法改样式（蓝底高亮、字号失控） */
  function sortOptByValue(mode) {
    for (var i = 0; i < sortOpts.length; i++) {
      if (sortOpts[i].dataset.value === mode) return sortOpts[i];
    }
    return null;
  }

  function setSortMode(mode) {
    var opt = sortOptByValue(mode);
    if (!opt) return;
    sortMode = mode;
    sortValue.textContent = opt.dataset.label;
    sortBtn.setAttribute("aria-label", "排序方式：" + opt.dataset.label);
    sortOpts.forEach(function (item) {
      item.setAttribute("aria-selected", item === opt ? "true" : "false");
      item.classList.remove("is-active");
    });
    sortCards();
    applyFilter();
  }

  function openSortMenu() {
    if (!sortMenu.hidden) return;
    sortMenu.hidden = false;
    sortBtn.setAttribute("aria-expanded", "true");
    (sortOptByValue(sortMode) || sortOpts[0]).focus();
  }

  function closeSortMenu(returnFocus) {
    if (sortMenu.hidden) return;
    sortMenu.hidden = true;
    sortBtn.setAttribute("aria-expanded", "false");
    sortOpts.forEach(function (item) { item.classList.remove("is-active"); });
    if (returnFocus) sortBtn.focus();
  }

  sortBtn.addEventListener("click", function () {
    if (sortMenu.hidden) openSortMenu();
    else closeSortMenu(false);
  });

  sortBtn.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      openSortMenu();
    }
  });

  sortOpts.forEach(function (opt) {
    opt.addEventListener("click", function () {
      setSortMode(opt.dataset.value);
      closeSortMenu(true);
    });
    opt.addEventListener("mouseenter", function () {
      sortOpts.forEach(function (item) {
        item.classList.toggle("is-active", item === opt);
      });
    });
  });

  sortMenu.addEventListener("keydown", function (event) {
    var index = sortOpts.indexOf(document.activeElement);

    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      var step = event.key === "ArrowDown" ? 1 : -1;
      var next = (index + step + sortOpts.length) % sortOpts.length;
      sortOpts[next].focus();
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      closeSortMenu(true);
      return;
    }
    if (event.key === "Tab") closeSortMenu(false);
  });

  document.addEventListener("click", function (event) {
    if (sortMenu.hidden) return;
    if (event.target.closest && event.target.closest(".sort")) return;
    closeSortMenu(false);
  });

  $("#clearSearch").addEventListener("click", function () {
    searchInput.value = "";
    applyFilter();
    searchInput.focus();
  });

  if (browsePlugins) {
    browsePlugins.addEventListener("click", function () {
      if (!sessionIsLocal) return;
      openSettings(browsePlugins);
      selectSettingsTab("plugins");
    });
  }

  function setView(view, persist) {
    gameGrid.classList.toggle("is-list", view === "list");
    viewBtns.forEach(function (btn) {
      var on = btn.dataset.view === view;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
    if (persist) writeStore(VIEW_KEY, view);
  }

  viewBtns.forEach(function (btn) {
    btn.addEventListener("click", function () { setView(btn.dataset.view, true); });
  });

  setView(readStore(VIEW_KEY) === "list" ? "list" : "grid", false);

  /* ---------- routes: 放映厅 / 游戏页 ---------- */
  var viewHome = $("#viewHome");
  var viewGame = $("#viewGame");
  var legacyGame = $("#legacyGame");
  var sideHeadGame = $("#sideHeadGame");
  var sideGamesList = $("#sideGamesList");
  var sideGamesCount = $("#sideGamesCount");
  var sideHeadGameName = $("#sideHeadGameName");
  var gameTitle = $("#gameTitle");
  var gameMark = $("#gameMark");
  var gameCrumbName = $("#gameCrumbName");
  var gameSub = $("#gameSub");
  var factVideos = $("#factVideos");
  var factIllust = $("#factIllust");
  var factSize = $("#factSize");
  var factUpdated = $("#factUpdated");
  var sheet = $("#gameSheet");
  var sheetScrim = $("#sheetScrim");
  var sheetList = $("#sheetList");
  var sheetSearch = $("#sheetSearch");
  var sheetEmpty = $("#sheetEmpty");
  var homeScrollY = 0;
  var pendingSection = null;
  var sheetLastFocus = null;

  var TICK_SVG = '<svg class="od-icon od-icon-15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4.8 10.4 8.2 13.8 15.2 6.4"/></svg>';

  function shortDate(value) {
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    return match ? match[2] + "-" + match[3] : "";
  }

  function gameEntries() {
    return gameCards().map(function (card) {
      return {
        id: card.dataset.gameId,
        name: card.dataset.game,
        slug: card.dataset.slug,
        size: parseFloat(card.dataset.size || "0"),
        videos: card.dataset.videos || "0",
        illust: card.dataset.illust || "0",
        updated: shortDate(card.dataset.updated),
        error: card.dataset.gameError || ""
      };
    }).filter(function (entry) { return !!entry.id && !!entry.slug && !entry.error; });
  }

  function entryBySlug(slug) {
    var list = gameEntries();
    for (var i = 0; i < list.length; i++) {
      if (list[i].slug === slug) return list[i];
    }
    return null;
  }

  function parseHash() {
    var raw = window.location.hash.replace(/^#\/?/, "");
    if (!raw) return { name: "home" };
    var parts = raw.split("/");
    if (parts[0] === "g" && parts[1]) {
      return {
        name: "game",
        slug: parts[1],
        module: parts[2] || null,
        id: parts[3] || null
      };
    }
    return { name: "home" };
  }

  function markCurrent(slug) {
    $$(".side-game", sideGamesList).forEach(function (btn) {
      var on = !!slug && btn.dataset.slug === slug;
      btn.classList.toggle("is-current", on);
      if (on) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    $$(".sheet-game", sheetList).forEach(function (btn) {
      var on = !!slug && btn.dataset.slug === slug;
      btn.classList.toggle("is-current", on);
      if (on) btn.setAttribute("aria-current", "true");
      else btn.removeAttribute("aria-current");
    });
  }

  function renderGameNavs() {
    var entries = gameEntries();
    var current = parseHash();
    sideGamesCount.textContent = String(entries.length);
    sideGamesList.textContent = "";
    sheetList.textContent = "";

    entries.forEach(function (entry) {
      var catalog = catalogById[entry.id] || fallbackCatalogForGame(entry.id, entry.name);
      var iconClass = catalog && catalog.cover
        ? "is-" + catalog.cover.replace(/^cover-/u, "")
        : "";
      var row = document.createElement("li");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "side-game";
      btn.dataset.slug = entry.slug;
      btn.setAttribute("aria-label", "进入" + entry.name);

      var icon = document.createElement("img");
      icon.className = "side-game-icon" + (iconClass ? " " + iconClass : "");
      icon.src = catalog ? catalog.icon : "";
      icon.alt = "";
      icon.width = 30;
      icon.height = 30;
      icon.loading = "lazy";

      var name = document.createElement("span");
      name.className = "side-game-name od-truncate";
      name.textContent = entry.name;

      var size = document.createElement("span");
      size.className = "side-game-size";
      size.textContent = entry.size > 0 ? formatGbValue(entry.size) + " GB" : "—";

      btn.appendChild(icon);
      btn.appendChild(name);
      btn.appendChild(size);
      btn.addEventListener("click", function () { enterGame(entry.id); });
      row.appendChild(btn);
      sideGamesList.appendChild(row);

      var sheetRow = document.createElement("li");
      var sheetBtn = document.createElement("button");
      sheetBtn.type = "button";
      sheetBtn.className = "sheet-game";
      sheetBtn.dataset.slug = entry.slug;
      sheetBtn.dataset.name = entry.name;

      var sheetIcon = document.createElement("span");
      sheetIcon.className = "sheet-game-icon" + (iconClass ? " " + iconClass : "");
      sheetIcon.setAttribute("aria-hidden", "true");
      sheetBtn.appendChild(sheetIcon);

      var sheetName = document.createElement("span");
      sheetName.className = "sheet-game-name od-truncate";
      sheetName.textContent = entry.name;

      var sheetMeta = document.createElement("span");
      sheetMeta.className = "sheet-game-meta";
      sheetMeta.textContent = (entry.size > 0 ? formatGbValue(entry.size) + " GB" : "未扫描") +
        (entry.updated ? " · " + entry.updated : "");

      var tick = document.createElement("span");
      tick.className = "sheet-game-tick";
      tick.setAttribute("aria-hidden", "true");
      tick.innerHTML = TICK_SVG;

      sheetBtn.appendChild(sheetName);
      sheetBtn.appendChild(sheetMeta);
      sheetBtn.appendChild(tick);
      sheetBtn.addEventListener("click", function () {
        closeSheet(false);
        enterGame(entry.id);
      });
      sheetRow.appendChild(sheetBtn);
      sheetList.appendChild(sheetRow);
    });

    markCurrent(current.name === "game" ? current.slug : null);
  }

  function enterGame(id) {
    if (!id) return;
    window.location.href = gameHref(id);
  }

  function scrollToSection(id) {
    if (!id) return;
    if (parseHash().name === "game") {
      pendingSection = id;
      window.location.hash = "#/";
      return;
    }
    var target = document.getElementById(id);
    if (!target) return;
    var reduce = root.getAttribute("data-motion") === "off" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
  }

  function applyRoute() {
    var route = parseHash();
    var entry = route.name === "game" ? entryBySlug(route.slug) : null;

    if (route.name === "game" && !entry) {
      window.location.replace("#/");
      return;
    }

    if (entry) {
      var catalog = catalogById[entry.id];
      if (catalog && catalog.href) {
        var target = catalog.href;
        if (route.module) target += "#/" + route.module + (route.id ? "/" + route.id : "");
        window.location.replace(target);
        return;
      }
    }

    if (entry) {
      root.setAttribute("data-route", "game");
      viewHome.hidden = true;
      viewGame.hidden = false;
      legacyGame.hidden = false;
      sideHeadGame.hidden = false;
      sideHeadGameName.textContent = entry.name;

      gameTitle.textContent = entry.name;
      gameMark.textContent = entry.name.slice(0, 1);
      gameCrumbName.textContent = entry.name;
      // 概况行由 renderGameSummary 统一写入，避免两处拼串。
      renderGameSummary();
      factVideos.textContent = entry.videos;
      factIllust.textContent = entry.illust;
      factSize.textContent = entry.size > 0 ? formatGbValue(entry.size) : "0";
      factUpdated.textContent = entry.updated || "待扫描";

      document.title = entry.name + " · LioVault";
      markCurrent(entry.slug);
      window.scrollTo({ top: 0, behavior: "auto" });
      window.requestAnimationFrame(function () { gameTitle.focus({ preventScroll: true }); });
      return;
    }

    root.setAttribute("data-route", "home");
    viewGame.hidden = true;
    viewHome.hidden = false;
    sideHeadGame.hidden = true;
    document.title = "LioVault";
    markCurrent(null);

    var section = pendingSection;
    pendingSection = null;
    window.requestAnimationFrame(function () {
      if (section) {
        var el = document.getElementById(section);
        if (el) { el.scrollIntoView({ block: "start" }); return; }
      }
      window.scrollTo({ top: homeScrollY, behavior: "auto" });
    });
  }

  /* ---------- game switcher sheet (mobile) ---------- */
  function filterSheet(query) {
    var q = (query || "").trim().toLowerCase();
    var shown = 0;
    $$(".sheet-game", sheetList).forEach(function (btn) {
      var hit = !q || btn.dataset.name.toLowerCase().indexOf(q) !== -1;
      btn.parentNode.hidden = !hit;
      if (hit) shown++;
    });
    sheetEmpty.hidden = shown > 0;
  }

  function openSheet() {
    sheetLastFocus = document.activeElement;
    sheet.hidden = false;
    sheetScrim.hidden = false;
    lockBody(true);
    sheetSearch.value = "";
    filterSheet("");
    var route = parseHash();
    markCurrent(route.name === "game" ? route.slug : null);
    window.setTimeout(function () { sheetSearch.focus(); }, 30);
  }

  function closeSheet(returnFocus) {
    if (sheet.hidden) return;
    sheet.hidden = true;
    sheetScrim.hidden = true;
    lockBody(false);
    if (returnFocus && sheetLastFocus && sheetLastFocus.focus) sheetLastFocus.focus();
  }

  $("#switchGamesBtn").addEventListener("click", openSheet);
  $("#backHomeBtn").addEventListener("click", function () { window.location.hash = "#/"; });
  $("#brandLink").addEventListener("click", function (event) {
    event.preventDefault();
    homeScrollY = 0;
    if (parseHash().name === "game") { window.location.hash = "#/"; return; }
    var reduce = root.getAttribute("data-motion") === "off" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollTo({ top: 0, behavior: reduce ? "auto" : "smooth" });
  });
  $("#sheetClose").addEventListener("click", function () { closeSheet(true); });
  sheetScrim.addEventListener("click", function () { closeSheet(true); });
  sheetSearch.addEventListener("input", function () { filterSheet(sheetSearch.value); });
  window.addEventListener("hashchange", applyRoute);

  /* ---------- 添加游戏弹窗 ---------- */
  var appsBtn = $("#addBtn");
  var appsDrawer = $("#appsDrawer");
  var appsScrim = $("#appsScrim");
  var appsDrawerClose = $("#appsDrawerClose");
  var appsNote = $("#appsNote");
  var appsLoading = $("#appsLoading");
  var appsError = $("#appsError");
  var appsRetry = $("#appsRetry");
  var appsList = $("#appsList");
  var appsEmpty = $("#appsEmpty");
  var appsManagePlugins = $("#appsManagePlugins");
  var appsLastFocus = null;
  var appsOpener = null;
  var appsState = { apps: [], freeBytes: null, libraryRoot: "" };
  var appsLoadToken = 0;
  var homepageRegistryReady = Promise.resolve();
  var installer = createInstaller({ fetchImpl: window.fetch.bind(window) });

  function appHref(id) {
    return gameHref(id);
  }

  function renderAppsNote() {
    var bits = [];
    bits.push(appsState.apps.length + " 款游戏");
    if (appsState.freeBytes !== null) bits.push("可用空间 " + formatBytes(appsState.freeBytes));
    appsNote.textContent = bits.join(" · ");
    appsNote.hidden = bits.length === 0;
  }

  function setAppsStatus(kind, message) {
    appsLoading.hidden = kind !== "loading";
    appsError.hidden = kind !== "error";
    appsRetry.hidden = kind !== "error";
    if (kind === "loading") appsLoading.textContent = message || "正在读取应用列表…";
    if (kind === "error") appsError.textContent = message || "应用列表读取失败。";
  }

  function appMetaText(app) {
    var bits = [statusText(app)];
    if (typeof app.estimateBytes === "number" && app.estimateBytes > 0) {
      bits.push((isInstalled(app) ? "" : (app.metadata ? "完整资源约 " : "体积约 ")) + formatBytes(app.estimateBytes));
    }
    if (!isInstalled(app) && !app.metadata) {
      bits.push(app.installable ? "可添加" : (app.installableReason || "暂不可添加"));
    } else if (!isInstalled(app) && !app.installable) {
      bits.push(app.installableReason || "暂时无法下载");
    } else if (isInstalled(app) && app.complete === false) {
      bits.push("素材未下全");
    }
    return bits.join(" · ");
  }

  /**
   * 按需下载入口：打开游戏页并自动拉开批量下载弹层。目录快照已经能显示
   * 角色与剧情，用户不必先整包下载才能挑第一章或第一个角色。
   * @param {string} id - 游戏 id。
   * @returns {string} 游戏页地址。
   */
  function appBatchHref(id) {
    var href = appHref(id);
    var hash = "";
    var hashAt = href.indexOf("#");
    if (hashAt !== -1) {
      hash = href.slice(hashAt);
      href = href.slice(0, hashAt);
    }
    return href + (href.indexOf("?") === -1 ? "?" : "&") + "batch=1" + hash;
  }

  /**
   * 整包下载按钮的文案。目录快照与已安装但素材不全都写「下载全部资源」；
   * 未安装的普通条目仍写「添加」，避免把安装插件与补素材混为一谈。
   * @param {object} app - 应用条目。
   * @returns {string} 按钮文案。
   */
  function downloadAllLabel(app) {
    if (!isOpenable(app)) return app.installable ? "添加" : "暂不可添加";
    return app.installable ? "下载全部资源" : "暂不可下载";
  }

  function buildAppItem(app, index) {
    var li = document.createElement("li");
    li.className = "app-row";
    li.dataset.appId = app.id;

    var iconWrap = document.createElement("span");
    iconWrap.className = "app-icon";
    var catalog = catalogById[app.id] || fallbackCatalogForGame(app.id, app.name);
    var iconSrc = catalog && catalog.icon;
    if (iconSrc) {
      var img = document.createElement("img");
      img.src = iconSrc;
      img.alt = "";
      img.width = 46;
      img.height = 46;
      img.loading = "lazy";
      iconWrap.appendChild(img);
    } else {
      iconWrap.classList.add("is-placeholder");
      iconWrap.textContent = (app.name || app.id).slice(0, 1);
    }

    var main = document.createElement("span");
    main.className = "app-main";

    var title = document.createElement("span");
    title.className = "app-title";

    var name = document.createElement("span");
    name.className = "app-name";
    name.textContent = app.name;

    var tag = document.createElement("span");
    var special = isInstalled(app) && catalog && catalog.tag
      ? { text: catalog.tag, className: "tag-info" }
      : null;
    if (special) {
      tag.className = "tag " + special.className;
      tag.textContent = special.text;
    } else {
      tag.className = "tag " + (!isInstalled(app) && !app.installable ? "tag-warning" : "tag-success");
      tag.textContent = !isInstalled(app) && !app.installable ? "暂不可添加" : "已上架";
    }

    title.appendChild(name);
    title.appendChild(tag);

    var meta = document.createElement("span");
    meta.className = "app-meta";
    meta.textContent = appMetaText(app);

    main.appendChild(title);
    main.appendChild(meta);

    var action = document.createElement("span");
    action.className = "app-action";

    if (isOpenable(app)) {
      var open = document.createElement("a");
      open.className = "btn btn-quiet";
      open.href = appHref(app.id);
      open.textContent = "打开";
      open.setAttribute("aria-label", "打开" + app.name);
      action.appendChild(open);

      var needsResources = app.complete !== true;
      if (sessionIsLocal && needsResources) {
        var onDemand = document.createElement("a");
        onDemand.className = "btn btn-primary";
        onDemand.href = appBatchHref(app.id);
        onDemand.textContent = "按需下载";
        onDemand.setAttribute("aria-label", "为「" + app.name + "」按需下载剧情或角色资源");
        action.appendChild(onDemand);
      }
      if (needsResources && app.installable) {
        var download = document.createElement("button");
        download.type = "button";
        download.className = "btn btn-quiet";
        download.textContent = downloadAllLabel(app);
        download.setAttribute("aria-label", "下载「" + app.name + "」的全部资源");
        download.addEventListener("click", function () { startInstall(app, download); });
        action.appendChild(download);
      }
      if (sessionIsLocal && IMPORT_GAMES[app.id]) {
        var importButton = document.createElement("button");
        importButton.type = "button";
        importButton.className = "btn btn-quiet";
        importButton.textContent = "导入资源包";
        importButton.setAttribute("aria-label", "为「" + app.name + "」导入资源包");
        importButton.addEventListener("click", function () {
          closeApps(false);
          openResourceImport(app.id);
        });
        action.appendChild(importButton);
      }
    } else {
      var add = document.createElement("button");
      add.type = "button";
      add.className = app.installable ? "btn btn-primary" : "btn btn-quiet";
      add.setAttribute("aria-label", "添加" + app.name);
      if (app.installable) {
        add.textContent = "添加";
        add.addEventListener("click", function () { startInstall(app, add); });
      } else {
        add.textContent = "暂不可添加";
        add.disabled = true;
      }
      action.appendChild(add);
    }

    var error = document.createElement("p");
    error.className = "app-error";
    error.setAttribute("role", "alert");
    error.hidden = true;

    li.appendChild(iconWrap);
    li.appendChild(main);
    li.appendChild(action);
    li.appendChild(error);
    return li;
  }

  function showAppError(item, message) {
    var error = item ? $(".app-error", item) : null;
    if (!error) { toast(message); return; }
    /* 先露出活区再写文本，读屏才会把新增的错误念出来。 */
    error.hidden = false;
    error.textContent = message;
  }

  function startInstall(app, button) {
    if (!sessionIsLocal || button.disabled) return;
    var item = button.closest(".app-row");
    var error = item ? $(".app-error", item) : null;
    if (error) {
      error.textContent = "";
      error.hidden = true;
    }
    button.disabled = true;
    button.textContent = isOpenable(app) ? "下载中…" : "添加中…";

    installer.install(app.id).then(function (result) {
      if (result.ok) {
        closeApps(false);
        /* 焦点交给可见的「添加游戏」：任务弹窗关掉后回到这里，
           而不是落到已经隐藏的列表按钮上。 */
        appsBtn.focus();
        openTasks();
        loadTasks();
        toast("已开始下载「" + app.name + "」");
        return;
      }
      button.disabled = false;
      button.textContent = downloadAllLabel(app);
      showAppError(item, installErrorText(result, {
        freeBytes: appsState.freeBytes,
        estimateBytes: app.estimateBytes
      }));
    }).catch(function () {
      button.disabled = false;
      button.textContent = downloadAllLabel(app);
      showAppError(item, "开始下载失败，请稍后再试。");
    });
  }

  function renderApps(doc) {
    appsState = doc;
    refreshImportGames();
    renderAppsNote();
    appsList.textContent = "";
    doc.apps.forEach(function (app, index) { appsList.appendChild(buildAppItem(app, index)); });
    appsList.hidden = doc.apps.length === 0;
    appsEmpty.hidden = doc.apps.length > 0;
  }

  function loadApps() {
    var token = ++appsLoadToken;
    appsNote.textContent = "";
    appsNote.hidden = true;
    appsList.textContent = "";
    appsList.hidden = false;
    appsEmpty.hidden = true;
    setAppsStatus("loading");

    fetchApps(window.fetch.bind(window))
      .then(function (doc) {
        if (token !== appsLoadToken) return;
        setAppsStatus("ready");
        renderApps(doc);
      })
      .catch(function (err) {
        if (token !== appsLoadToken) return;
        appsList.textContent = "";
        appsList.hidden = true;
        appsEmpty.hidden = true;
        setAppsStatus("error", err && err.message ? err.message : "应用列表读取失败。");
      });
  }

  function openApps(opener) {
    if (!sessionIsLocal) return;
    if (!appsDrawer.hidden) return;
    if (!settingsDialog.hidden) closeSettings(false);
    if (!tasksDrawer.hidden) closeTasks(false);
    appsLastFocus = document.activeElement;
    appsOpener = opener || appsLastFocus;
    if (appsOpener && appsOpener.setAttribute) {
      appsOpener.setAttribute("aria-expanded", "true");
    }
    appsScrim.hidden = false;
    appsDrawer.hidden = false;
    lockBody(true);
    setAppsStatus("loading");
    homepageRegistryReady.then(function () {
      if (!appsDrawer.hidden) loadApps();
    });
    window.setTimeout(function () { appsDrawerClose.focus(); }, 30);
  }

  function closeApps(returnFocus) {
    if (appsDrawer.hidden) return;
    appsDrawer.hidden = true;
    appsScrim.hidden = true;
    if (appsOpener && appsOpener.setAttribute) {
      appsOpener.setAttribute("aria-expanded", "false");
    }
    appsOpener = null;
    lockBody(false);
    if (returnFocus && appsLastFocus && appsLastFocus.focus) appsLastFocus.focus();
  }

  appsBtn.addEventListener("click", function () { openApps(appsBtn); });
  appsDrawerClose.addEventListener("click", function () { closeApps(true); });
  appsScrim.addEventListener("click", function () { closeApps(true); });
  appsRetry.addEventListener("click", loadApps);
  if (appsManagePlugins) {
    appsManagePlugins.addEventListener("click", function () {
      if (!sessionIsLocal) return;
      closeApps(false);
      openSettings(appsBtn);
      selectSettingsTab("plugins");
    });
  }
  appsDrawer.addEventListener("keydown", function (event) { trapFocus(appsDrawer, event); });

  /* ---------- 下载任务弹窗 ---------- */
  var tasksBtn = $("#tasksBtn");
  var tasksBadge = $("#tasksBadge");
  var tasksDrawer = $("#tasksDrawer");
  var tasksScrim = $("#tasksScrim");
  var tasksDrawerClose = $("#tasksDrawerClose");
  var taskList = $("#taskList");
  var tasksEmpty = $("#tasksEmpty");
  var tasksSummary = $("#tasksSummary");
  var tasksRetentionNote = $("#tasksRetentionNote");
  var tasksRetention = $("#tasksRetention");
  var tasksWorkers = $("#tasksWorkers");
  var tasksWorkersSave = $("#tasksWorkersSave");
  var tasksLastFocus = null;
  var tasksTimer = null;
  var tasksLoading = false;
  var tasksQueued = false;
  var tasksKey = "";
  var tasksRetentionDays = 7;

  function taskGameName(id) {
    var cards = gameCards();
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].dataset.gameId === id) return cards[i].dataset.game;
    }
    return id || "未知游戏";
  }

  function cancelTask(id, button) {
    if (!sessionIsLocal) return;
    var hadFocus = document.activeElement === button;
    button.disabled = true;
    button.textContent = "取消中";
    if (hadFocus) tasksDrawerClose.focus();
    fetch("/api/tasks/" + encodeURIComponent(id) + "/cancel", { method: "POST" })
      .then(function (response) {
        if (!response.ok) throw new Error("cancel " + response.status);
        return loadTasks();
      })
      .catch(function () {
        button.disabled = false;
        button.textContent = "取消";
        toast("取消失败");
      });
  }

  function pad2(value) { return value < 10 ? "0" + value : String(value); }

  function parseTime(value) {
    if (typeof value !== "string" || !value) return null;
    var date = new Date(value);
    return isNaN(date.getTime()) ? null : date;
  }

  function stampText(value) {
    var date = parseTime(value);
    if (!date) return "";
    return pad2(date.getMonth() + 1) + "-" + pad2(date.getDate()) +
      " " + pad2(date.getHours()) + ":" + pad2(date.getMinutes());
  }

  function clockText(value) {
    var date = parseTime(value);
    if (!date) return "";
    return pad2(date.getHours()) + ":" + pad2(date.getMinutes());
  }

  function durationText(startValue, endValue) {
    var start = parseTime(startValue);
    var end = endValue ? parseTime(endValue) : new Date();
    if (!start || !end) return "";
    var seconds = Math.max(0, Math.round((end.getTime() - start.getTime()) / 1000));
    if (seconds < 60) return seconds + " 秒";
    var minutes = Math.floor(seconds / 60);
    if (minutes < 60) return minutes + " 分 " + pad2(seconds % 60) + " 秒";
    var hours = Math.floor(minutes / 60);
    return hours + " 小时 " + pad2(minutes % 60) + " 分";
  }

  function taskActionLabel(task) {
    var scope = task && task.scope ? task.scope : {};
    if (scope.action === "update") {
      return scope.update_mode === "light" ? "基础资料更新" : "完整资源更新";
    }
    if (scope.action === "import") return "导入资源包";
    if (scope.action === "refresh_index") return "更新下载清单";
    return "采集资源";
  }

  function taskTag(task) {
    if (task.state === "failed") return { className: "tag-danger", text: "失败" };
    if (task.state === "done") return { className: "tag-success", text: "已完成" };
    if (task.state === "cancelled") return { className: "tag-neutral", text: "已取消" };
    return { className: "tag-warning", text: "进行中" };
  }

  function taskPhase(task) {
    if (!isActiveTask(task)) return "";
    var progress = task.progress;
    return (progress && phaseText(progress.phase)) || TASK_STATES[task.state] || "进行中";
  }

  function taskStateClass(state) {
    if (state === "running") return " is-running";
    if (state === "failed") return " is-failed";
    if (state === "done") return " is-done";
    return "";
  }

  function buildTaskRow(task) {
    var active = isActiveTask(task);
    var li = document.createElement("li");
    li.className = "task" +
      (active ? " is-active" : " is-terminal") +
      (task.state === "failed" ? " is-failed" : "");

    var top = document.createElement("div");
    top.className = "task-top";

    var head = document.createElement("div");
    var title = document.createElement("div");
    title.className = "task-title";

    var titleText = document.createElement("span");
    titleText.className = "od-truncate";
    titleText.textContent = taskActionLabel(task);
    title.appendChild(titleText);

    var tag = taskTag(task);
    var tagEl = document.createElement("span");
    tagEl.className = "tag " + tag.className;
    tagEl.textContent = tag.text;
    title.appendChild(tagEl);

    var time = document.createElement("div");
    time.className = "task-time";
    var started = stampText(task.started_at);
    if (active) {
      var running = durationText(task.started_at, null);
      time.textContent = (started ? "开始 " + started : "刚创建") +
        (running ? " · 已运行 " + running : "");
    } else {
      time.textContent = (started ? started : "—") +
        (task.ended_at ? " → " + clockText(task.ended_at) : "") +
        (durationText(task.started_at, task.ended_at)
          ? " · 用时 " + durationText(task.started_at, task.ended_at)
          : "");
    }

    head.appendChild(title);
    head.appendChild(time);

    var state = document.createElement("span");
    state.className = "task-state" + taskStateClass(task.state);
    state.textContent = taskPhase(task);

    top.appendChild(head);
    top.appendChild(state);
    li.appendChild(top);

    var progress = task.progress;
    var done = progress && typeof progress.done === "number" ? progress.done : null;
    var total = progress && typeof progress.total === "number" ? progress.total : 0;
    var pct = progress && typeof progress.percent === "number"
      ? Math.round(progress.percent)
      : (done !== null && total > 0 ? Math.round((done / total) * 100) : null);
    var bytesDone = progress && typeof progress.bytesDone === "number" ? progress.bytesDone : null;
    var bytesTotal = progress && typeof progress.bytesTotal === "number" ? progress.bytesTotal : null;

    if (progress) {
      var line = document.createElement("div");
      line.className = "task-progress";

      var bar = document.createElement("progress");
      bar.className = "task-bar";
      bar.max = 100;
      if (pct === null) bar.removeAttribute("value");
      else bar.value = pct;
      bar.setAttribute("aria-hidden", "true");
      line.appendChild(bar);

      var pctEl = document.createElement("span");
      pctEl.className = "task-pct";
      pctEl.textContent = pct === null ? "" : pct + "%";
      line.appendChild(pctEl);
      li.appendChild(line);
    }

    /* 失败任务把服务端的 error 原样摊开：弹窗里能读到原因，不用去翻日志。 */
    if (task.state === "failed") {
      var error = document.createElement("div");
      error.className = "task-error";
      error.textContent = typeof task.error === "string" && task.error.trim()
        ? task.error.trim()
        : "任务没有给出具体原因。";
      li.appendChild(error);
    }

    var foot = document.createElement("div");
    foot.className = "task-foot";

    var scopeEl = document.createElement("span");
    scopeEl.className = "task-scope";
    if (bytesDone !== null) {
      var copied = task.scope && task.scope.action === "import";
      scopeEl.textContent = (copied ? "已复制 " : "已下载 ") + formatBytes(bytesDone) +
        (bytesTotal !== null ? " / " + formatBytes(bytesTotal) : "");
    } else if (done !== null && total > 0) {
      scopeEl.textContent = TASK_COUNT_FORMAT.format(done) + " / " + TASK_COUNT_FORMAT.format(total);
    } else {
      scopeEl.textContent = scopeSummary(task.scope) || "";
    }
    foot.appendChild(scopeEl);

    if (active) {
      var actions = document.createElement("span");
      actions.className = "task-actions";
      var cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "task-cancel";
      cancel.dataset.taskId = task.id;
      cancel.textContent = "取消";
      cancel.setAttribute("aria-label", "取消" + taskGameName(task.game) + "的下载任务");
      cancel.addEventListener("click", function () { cancelTask(task.id, cancel); });
      actions.appendChild(cancel);
      foot.appendChild(actions);
    }

    li.appendChild(foot);
    return li;
  }

  function buildTaskGroup(group) {
    var section = document.createElement("section");
    section.className = "task-group" + (group.active.length ? " has-active" : "");

    var head = document.createElement("div");
    head.className = "task-group-head";

    var name = document.createElement("h3");
    name.className = "task-group-name";
    name.textContent = group.name;

    var meta = document.createElement("span");
    meta.className = "task-group-meta";
    var bits = [];
    if (group.active.length) bits.push("进行中 " + group.active.length);
    if (group.terminal.length) bits.push("最近 " + group.terminal.length + " 条");
    meta.textContent = bits.join(" · ");

    head.appendChild(name);
    head.appendChild(meta);

    var list = document.createElement("ul");
    list.className = "task-list";
    group.active.concat(group.terminal).forEach(function (task) {
      list.appendChild(buildTaskRow(task));
    });

    section.appendChild(head);
    section.appendChild(list);
    return section;
  }

  function taskRenderKey(task) {
    return JSON.stringify([
      task.id,
      task.state,
      task.progress ? task.progress.phase : null,
      task.progress ? task.progress.done : null,
      task.progress ? task.progress.total : null,
      task.progress ? task.progress.percent : null,
      task.progress ? task.progress.bytesDone : null,
      task.progress ? task.progress.bytesTotal : null,
      task.error || "",
      task.ended_at || "",
      task.started_at || ""
    ]);
  }

  function renderTasks(tasks) {
    var all = Array.isArray(tasks) ? tasks : [];
    var activeCount = all.filter(isActiveTask).length;
    tasksBadge.hidden = activeCount === 0;
    tasksBadge.textContent = activeCount > 99 ? "99+" : String(activeCount);
    tasksBtn.setAttribute("aria-label", activeCount ? "下载任务，" + activeCount + " 个进行中" : "下载任务");

    var groups = groupTasks(all, { nameOf: taskGameName });
    tasksEmpty.hidden = groups.length > 0;
    var finishedCount = all.length - activeCount;
    tasksSummary.textContent = activeCount + " 个进行中 · " + finishedCount + " 个已结束";

    var focusTaskId = "";
    var focused = document.activeElement;
    if (focused && focused.classList && focused.classList.contains("task-cancel") && taskList.contains(focused)) {
      focusTaskId = focused.dataset.taskId || "";
    }

    var key = groups.map(function (group) {
      return group.game + ":" +
        group.active.map(taskRenderKey).join(",") + ":" +
        group.terminal.map(taskRenderKey).join(",");
    }).join("|");

    if (key === tasksKey) return;
    tasksKey = key;

    taskList.textContent = "";
    groups.forEach(function (group) {
      taskList.appendChild(buildTaskGroup(group));
    });

    if (focusTaskId) {
      var restored = null;
      $$(".task-actions button", taskList).forEach(function (btn) {
        if (btn.dataset.taskId === focusTaskId) restored = btn;
      });
      if (restored) restored.focus();
      else tasksDrawerClose.focus();
    }
  }

  function loadTasks() {
    if (!sessionIsLocal) return Promise.resolve();
    if (tasksLoading) {
      tasksQueued = true;
      return Promise.resolve();
    }
    tasksLoading = true;

    return fetch("/api/tasks", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) return { tasks: [] };
        return response.json();
      })
      .then(function (doc) {
        var tasks = doc && Array.isArray(doc.tasks) ? doc.tasks : [];
        renderTasks(tasks);
      })
      .catch(function () {
        // 404 与网络错误都按空态处理，不抛 JS 异常；浏览器仍会记录 404 响应本身
        renderTasks([]);
      })
      .then(function () {
        tasksLoading = false;
        if (tasksQueued) {
          tasksQueued = false;
          loadTasks();
        }
      });
  }

  function openTasks(opener) {
    if (!sessionIsLocal) return;
    if (!tasksDrawer.hidden) return;
    if (!settingsDialog.hidden) closeSettings(false);
    if (!appsDrawer.hidden) closeApps(false);
    tasksLastFocus = opener || document.activeElement;
    tasksDrawer.hidden = false;
    tasksScrim.hidden = false;
    tasksBtn.setAttribute("aria-expanded", "true");
    lockBody(true);
    loadTasks();
    loadSettingsForms();
    window.clearInterval(tasksTimer);
    tasksTimer = window.setInterval(loadTasks, TASK_POLL_MS);
    window.setTimeout(function () { tasksDrawerClose.focus(); }, 30);
  }

  function closeTasks(returnFocus) {
    if (tasksDrawer.hidden) return;
    tasksDrawer.hidden = true;
    tasksScrim.hidden = true;
    tasksBtn.setAttribute("aria-expanded", "false");
    window.clearInterval(tasksTimer);
    tasksTimer = null;
    lockBody(false);
    if (returnFocus && tasksLastFocus && tasksLastFocus.focus) tasksLastFocus.focus();
  }

  tasksBtn.addEventListener("click", function () { openTasks(tasksBtn); });
  tasksDrawerClose.addEventListener("click", function () { closeTasks(true); });
  tasksScrim.addEventListener("click", function () { closeTasks(true); });
  tasksDrawer.addEventListener("keydown", function (event) { trapFocus(tasksDrawer, event); });

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) loadTasks();
  });

  /* ---------- 设置弹窗 ---------- */
  var settingsDialog = $("#drawer");
  var settingsScrim = $("#drawerScrim");
  var settingsClose = $("#drawerClose");
  var settingsNav = $(".settings-nav", settingsDialog);
  var settingsPanels = $$("[data-panel]", settingsDialog);
  var settingsWorkers = $("#settingsWorkers");
  var settingsWorkersSave = $("#settingsWorkersSave");
  var settingsRetention = $("#settingsRetention");
  var settingsDownloadHint = $("#settingsDownloadHint");
  var settingsVersion = $("#settingsVersion");
  var settingsAboutVersion = $("#settingsAboutVersion");
  var settingsUpdateOpen = $("#settingsUpdateOpen");
  var storagePath = $("#storagePath");
  var storageRootPath = $("#storageRootPath");
  var storageRootMeta = $("#storageRootMeta");
  var storageMeta = $("#storageMeta");
  var storageJobNote = $("#storageJobNote");
  var storageMigrateBtn = $("#storageMigrateBtn");
  var storageRootMigrateBtn = $("#storageRootMigrateBtn");
  var storageAdoptBtn = $("#storageAdoptBtn");
  var storageOpenBtn = $("#storageOpenBtn");
  var storageUninstallRow = $("#storageUninstallRow");
  var storageUninstallSelect = $("#storageUninstallGame");
  var storageUninstallButton = $("#storageUninstallButton");
  var storageUninstallNote = $("#storageUninstallNote");
  var repairSection = $("#repairSection");
  var repairCheckBtn = $("#repairCheckBtn");
  var repairRunBtn = $("#repairRunBtn");
  var repairLocalNote = $("#repairLocalNote");
  var repairStatus = $("#repairStatus");
  var repairError = $("#repairError");
  var repairDiagnostic = $("#repairDiagnostic");
  var repairProblemList = $("#repairProblemList");
  var repairOutput = $("#repairOutput");
  var repairActionList = $("#repairActionList");
  var repairRemainingWrap = $("#repairRemainingWrap");
  var repairRemainingList = $("#repairRemainingList");
  var repairRestartHint = $("#repairRestartHint");
  var repairBusy = false;
  var repairCanRun = false;
  var cleanupSection = $("#cleanupSection");
  var cleanupScanBtn = $("#cleanupScanBtn");
  var cleanupRunBtn = $("#cleanupRunBtn");
  var cleanupLocalNote = $("#cleanupLocalNote");
  var cleanupStatus = $("#cleanupStatus");
  var cleanupProgress = $("#cleanupProgress");
  var cleanupError = $("#cleanupError");
  var cleanupOverview = $("#cleanupOverview");
  var cleanupOverviewFiles = $("#cleanupOverviewFiles");
  var cleanupOverviewBytes = $("#cleanupOverviewBytes");
  var cleanupResults = $("#cleanupResults");
  var cleanupResultsTitle = $("#cleanupResultsTitle");
  var cleanupGameList = $("#cleanupGameList");
  var cleanupConfirm = $("#cleanupConfirm");
  var cleanupConfirmBtn = $("#cleanupConfirmBtn");
  var cleanupCancelBtn = $("#cleanupCancelBtn");
  var cleanupBusy = false;
  var cleanupCanRun = false;
  var cleanupConfirming = false;
  var cleanupJob = null;
  var cleanupPollTimer = 0;
  var cleanupPollToken = 0;
  var cleanupCompletionNotified = false;
  var settingsLastFocus = null;
  var libraryLocation = null;
  var locationJob = null;
  var locationTimer = 0;
  var storageBusy = false;
  var updateCenter = null;
  var connectionSettings = createConnectionSettings({ toast: toast });
  var pluginSettings = createPluginSettings({ toast: toast });

  function openSettings(opener) {
    if (!sessionIsLocal) return;
    if (!settingsDialog.hidden) return;
    setRepairAvailability(true);
    setCleanupAvailability(true);
    if (!tasksDrawer.hidden) closeTasks(false);
    if (!appsDrawer.hidden) closeApps(false);
    settingsLastFocus = opener || document.activeElement;
    settingsScrim.classList.add("is-blur");
    settingsScrim.hidden = false;
    settingsDialog.hidden = false;
    lockBody(true);
    loadPanelInfo();
    loadSettingsForms();
    connectionSettings.refresh();
    selectSettingsTab("general");
    loadCleanupJob();
    window.setTimeout(function () { settingsClose.focus(); }, 30);
  }

  function closeSettings(returnFocus) {
    if (settingsDialog.hidden) return;
    settingsDialog.hidden = true;
    settingsScrim.hidden = true;
    settingsScrim.classList.remove("is-blur");
    lockBody(false);
    if (returnFocus && settingsLastFocus && settingsLastFocus.focus) settingsLastFocus.focus();
    settingsLastFocus = null;
  }

  function selectSettingsTab(tab) {
    $$("button[data-tab]", settingsNav).forEach(function (btn) {
      btn.classList.toggle("is-active", btn.dataset.tab === tab);
    });
    settingsPanels.forEach(function (panel) {
      panel.hidden = panel.dataset.panel !== tab;
    });
    if (tab === "storage") {
      loadLocation();
      loadCleanupJob();
    }
    if (tab === "update" && updateCenter) updateCenter.refresh();
    if (tab === "connection") connectionSettings.refresh();
    if (tab === "plugins") pluginSettings.refresh();
  }

  settingsNav.addEventListener("click", function (event) {
    if (!sessionIsLocal) return;
    var btn = event.target.closest("button[data-tab]");
    if (!btn) return;
    selectSettingsTab(btn.dataset.tab);
  });

  settingsClose.addEventListener("click", function () { closeSettings(true); });
  settingsScrim.addEventListener("click", function () { closeSettings(true); });
  settingsDialog.addEventListener("keydown", function (event) { trapFocus(settingsDialog, event); });

  var settingsDisclaimer = $("#settingsDisclaimer");
  if (settingsDisclaimer) {
    settingsDisclaimer.addEventListener("click", function () { openDisclaimer(settingsDisclaimer); });
  }

  var settingsDiagnostics = $("#settingsDiagnostics");
  if (settingsDiagnostics) {
    settingsDiagnostics.addEventListener("click", function () {
      if (settingsDiagnostics.disabled) return;
      var label = settingsDiagnostics.textContent;
      settingsDiagnostics.disabled = true;
      settingsDiagnostics.textContent = "正在打包…";
      downloadDiagnostics().then(function (result) {
        var safeName = String(result.filename || "").replace(/[\\/:*?"<>|]/g, "_") || "liovault-diagnostics.zip";
        var url = URL.createObjectURL(result.blob);
        var link = document.createElement("a");
        link.href = url;
        link.download = safeName;
        link.hidden = true;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
        toast("诊断包已开始下载");
      }).catch(function (error) {
        toast(error && error.message ? error.message : "诊断包导出失败");
      }).then(function () {
        settingsDiagnostics.disabled = false;
        settingsDiagnostics.textContent = label;
      });
    });
  }

  settingsUpdateOpen.addEventListener("click", function () {
    if (!updateCenter) return;
    /* 设置关掉后把焦点还给打开设置的那个按钮，抽屉关闭时才能落回可见位置。 */
    var opener = settingsLastFocus;
    closeSettings(false);
    updateCenter.open(opener || settingsUpdateOpen);
  });

  $$("[data-open-tasks]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      closeSettings(false);
      openTasks(btn);
    });
  });

  function workersText(doc) {
    var value = doc && doc.downloadWorkers;
    return typeof value === "number" && isFinite(value) && value > 0 ? String(value) : "";
  }

  function retentionText(doc) {
    var value = doc && doc.taskRetentionDays;
    return typeof value === "number" && isFinite(value) && value > 0 ? String(Math.round(value)) : "";
  }

  function applySettingsDoc(doc) {
    if (!doc) return;
    if (storageRootPath) storageRootPath.textContent = doc.storageRoot ? doc.storageRoot : "未设置（旧版布局）";
    var workers = workersText(doc);
    if (workers) {
      if (settingsWorkers) settingsWorkers.value = workers;
      if (tasksWorkers) tasksWorkers.value = workers;
    }
    var retention = retentionText(doc);
    if (retention) {
      tasksRetentionDays = Number(retention);
      if (settingsRetention) settingsRetention.value = retention;
      if (tasksRetention) tasksRetention.value = retention;
    }
    if (tasksRetentionNote) tasksRetentionNote.textContent = "自动清理：" + tasksRetentionDays + " 天";
  }

  function loadSettingsForms() {
    if (!sessionIsLocal) return Promise.resolve();
    return fetch("/api/settings", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) throw new Error("settings " + response.status);
        return response.json();
      })
      .then(applySettingsDoc)
      .catch(function () {});
  }

  function saveSettings(patch, onDone, onFail) {
    if (!sessionIsLocal) return Promise.resolve();
    return fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(patch)
    }).then(function (response) {
      if (!response.ok) {
        return responseError(response).then(function (message) {
          throw new Error(message);
        });
      }
      return response.json();
    }).then(function (doc) {
      applySettingsDoc(doc);
      if (onDone) onDone(doc);
      return doc;
    }).catch(function (error) {
      if (onFail) onFail(error);
      else toast(error && error.message ? error.message : "保存失败，请稍后再试。");
    });
  }

  function saveWorkers(value, button, hint) {
    var workers = Number(value);
    if (!Number.isInteger(workers) || workers < 1 || workers > 32) {
      if (hint) {
        hint.textContent = "并发数必须是 1-32 的整数。";
        hint.classList.add("is-bad");
      } else {
        toast("并发数必须是 1-32 的整数。");
      }
      return;
    }
    if (hint) {
      hint.textContent = "正在保存…";
      hint.classList.remove("is-bad");
    }
    if (button) button.disabled = true;
    saveSettings({ downloadWorkers: workers }, function () {
      if (hint) {
        hint.textContent = "已保存，对之后开始的下载生效。";
        hint.classList.remove("is-bad");
      }
      settingsWorkers.value = String(workers);
      tasksWorkers.value = String(workers);
    }, function (error) {
      var message = error && error.message ? error.message : "保存失败，请稍后重试。";
      if (hint) {
        hint.textContent = message;
        hint.classList.add("is-bad");
      } else {
        toast(message);
      }
    }).then(function () {
      if (button) button.disabled = false;
    });
  }

  settingsWorkersSave.addEventListener("click", function () {
    saveWorkers(settingsWorkers.value, settingsWorkersSave, settingsDownloadHint);
  });
  tasksWorkersSave.addEventListener("click", function () {
    saveWorkers(tasksWorkers.value, tasksWorkersSave, null);
  });

  function saveRetention(value) {
    var days = Number(value);
    if (!Number.isInteger(days) || days < 3 || days > 365) {
      toast("任务保留天数必须是 3-365 的整数。");
      loadSettingsForms();
      return;
    }
    saveSettings({ taskRetentionDays: days }, function () {
      tasksRetentionDays = days;
      if (tasksRetentionNote) tasksRetentionNote.textContent = "自动清理：" + days + " 天";
      toast("任务记录保留 " + days + " 天");
    }, function (error) {
      toast(error && error.message ? error.message : "保存失败，请稍后再试。");
      loadSettingsForms();
    });
  }

  settingsRetention.addEventListener("change", function () { saveRetention(settingsRetention.value); });
  tasksRetention.addEventListener("change", function () { saveRetention(tasksRetention.value); });

  /* ---------- 存储位置 ---------- */
  function setStorageBusy(busy) {
    storageBusy = busy;
    [storageMigrateBtn, storageRootMigrateBtn, storageAdoptBtn].forEach(function (btn) {
      btn.disabled = busy;
    });
  }

  function locationMeta(loc) {
    if (!loc) return "—";
    var bits = [];
    bits.push(formatBytes(loc.libraryBytes) + " 已用");
    bits.push(formatBytes(loc.freeBytes) + " 可用");
    bits.push(loc.writable ? "可写" : "只读");
    if (loc.isLibrary === false) bits.push("缺少库标记");
    return bits.join(" · ");
  }

  function renderLocation(doc) {
    libraryLocation = doc || null;
    if (doc && typeof doc.storageRoot === "string" && doc.storageRoot && storageRootPath) {
      storageRootPath.textContent = doc.storageRoot;
    }
    if (storageRootMeta) {
      var storageBytes = doc && doc.storageBytes;
      storageRootMeta.textContent = "资源、清单、缓存、插件与更新" +
        (typeof storageBytes === "number" && isFinite(storageBytes) ? " · " + formatBytes(storageBytes) + " 已用" : "");
    }
    if (doc && typeof doc.freeBytes === "number") {
      storageFreeBytes = doc.freeBytes;
      var cap = $("#storageCap");
      if (cap) cap.textContent = "可用 " + formatBytes(doc.freeBytes) + " 空间";
    }
    if (!storagePath) return;
    storagePath.textContent = doc && doc.path ? doc.path : "—";
    storageMeta.textContent = locationMeta(doc);
  }

  function loadLocation() {
    if (!sessionIsLocal) return Promise.resolve(null);
    return fetch("/api/library/location", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          return responseError(response).then(function (message) {
            throw new Error(message);
          });
        }
        return response.json();
      })
      .then(function (doc) {
        renderLocation(doc);
        if (storageJobNote && !locationJob) {
          storageJobNote.classList.remove("is-error");
          storageJobNote.textContent = "迁移期间不要关闭程序；移动大库可能需要几分钟。迁移和导入都只处理资源，不动设置与任务记录。";
        }
        return doc;
      })
      .catch(function (error) {
        if (storagePath) storagePath.textContent = "—";
        if (storageMeta) storageMeta.textContent = "—";
        if (storageJobNote) {
          storageJobNote.classList.add("is-error");
          storageJobNote.textContent = error && /403|本机/.test(error.message)
            ? "存储位置只允许在本机修改；在手机上只能查看资源。"
            : (error && error.message ? error.message : "存储位置读取失败。");
        }
        [storageMigrateBtn, storageRootMigrateBtn, storageAdoptBtn, storageOpenBtn].forEach(function (btn) {
          if (btn) btn.disabled = true;
        });
        return null;
      });
  }

  function renderJob(job) {
    if (!job) return;
    locationJob = job;
    var note = storageJobNote;
    if (!note) return;
    var state = job.state;
    note.classList.toggle("is-error", state === "failed");
    var restartRequired = state === "done" && job.kind === "storage-migrate" && job.restartRequired === true;
    note.classList.toggle("is-ok", restartRequired);

    if (state === "running" || state === "verifying") {
      var total = typeof job.totalBytes === "number" ? job.totalBytes : 0;
      var copied = typeof job.copiedBytes === "number" ? job.copiedBytes : 0;
      var pct = total > 0 ? Math.min(100, Math.round((copied / total) * 100)) : null;
      var verb = state === "verifying" ? "正在校验" : "正在复制";
      note.textContent = verb + "… " +
        (pct === null ? "" : pct + "% · ") +
        formatBytes(copied) + (total > 0 ? " / " + formatBytes(total) : "") +
        (job.copiedFiles ? " · " + TASK_COUNT_FORMAT.format(job.copiedFiles) + " 个文件" : "");
      setStorageBusy(true);
      return;
    }

    setStorageBusy(false);
    if (state === "done") {
      if (restartRequired) {
        if (storageRootMigrateBtn) storageRootMigrateBtn.disabled = true;
        note.textContent = "已迁移完成，请关闭并重新打开程序后生效";
        return;
      }
      note.textContent = "已切换到新位置。旧目录仍保留，确认无误后可手动删除。";
      return;
    }
    if (state === "failed") {
      var failure = job.error;
      if (!failure && job.kind === "storage-migrate") {
        failure = job.message || (typeof job.detail === "string" ? job.detail : "");
      }
      note.textContent = failure ? "迁移失败：" + failure : "迁移失败；旧库仍在原位置继续服务。";
      return;
    }
    note.textContent = "迁移期间不要关闭程序；移动大库可能需要几分钟。迁移和导入都只处理资源，不动设置与任务记录。";
  }

  function stopJobPoll() {
    window.clearTimeout(locationTimer);
    locationTimer = 0;
  }

  function pollJob() {
    stopJobPoll();
    fetch("/api/library/job", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) throw new Error("job " + response.status);
        return response.json();
      })
      .then(function (job) {
        renderJob(job);
        var active = job && (job.state === "running" || job.state === "verifying");
        if (active) {
          locationTimer = window.setTimeout(pollJob, 700);
          return;
        }
        if (job && job.state === "done") {
          if (job.kind === "storage-migrate" && job.restartRequired === true) {
            toast("已迁移完成，请关闭并重新打开程序后生效");
          } else {
            toast("存储位置已切换");
            loadLocation();
            loadStats();
            loadTasks();
          }
        }
      })
      .catch(function () {
        stopJobPoll();
        setStorageBusy(false);
      });
  }

  function startStorageJob(kind, path) {
    var url = kind === "adopt" ? "/api/library/adopt" : "/api/library/migrate";
    var payload = kind === "adopt" ? { path: path } : { target: path };
    setStorageBusy(true);
    if (storageJobNote) storageJobNote.textContent = "正在登记任务…";
    fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload)
    }).then(function (response) {
      if (!response.ok) {
        return responseError(response).then(function (message) {
          throw new Error(message);
        });
      }
      return response.json();
    }).then(function (job) {
      renderJob(job);
      pollJob();
    }).catch(function (error) {
      setStorageBusy(false);
      if (storageJobNote) storageJobNote.textContent = error && error.message ? error.message : "无法开始迁移。";
    });
  }

  function pickDirectory() {
    return fetch("/api/import/pick", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ kind: "directory" })
    }).then(function (response) {
      if (!response.ok) {
        return responseError(response).then(function (message) {
          throw new Error(message);
        });
      }
      return response.json();
    }).then(function (doc) {
      return doc && typeof doc.path === "string" ? doc.path : "";
    });
  }

  function storageResponseError(response) {
    return response.text().then(function (text) {
      var message = String(text || "").trim();
      if (message) {
        try {
          var doc = JSON.parse(message);
          if (doc && typeof doc.message === "string") message = doc.message;
          else if (typeof doc.detail === "string") message = doc.detail;
          else if (doc.detail && typeof doc.detail.message === "string") message = doc.detail.message;
        } catch (e) {}
      }
      message = message.replace(/^\s*\d{3}\s+/u, "").trim();
      return message || "请求失败（" + response.status + "）";
    });
  }

  function startStorageRootMigration(path) {
    if (!sessionIsLocal || storageBusy) return Promise.resolve();
    setStorageBusy(true);
    if (storageJobNote) {
      storageJobNote.classList.remove("is-error");
      storageJobNote.textContent = "正在登记存储根迁移任务…";
    }
    return fetch("/api/library/storage-migrate", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ target: path })
    }).then(function (response) {
      if (!response.ok) {
        return storageResponseError(response).then(function (message) {
          throw new Error(message);
        });
      }
      return response.json();
    }).then(function (job) {
      renderJob(job);
      pollJob();
      return job;
    }).catch(function (error) {
      setStorageBusy(false);
      if (storageJobNote) {
        storageJobNote.classList.add("is-error");
        storageJobNote.textContent = error && error.message ? error.message : "无法开始存储根迁移。";
      }
    });
  }

  function requestStorageRootMigration() {
    if (!sessionIsLocal || storageBusy) return Promise.resolve();
    return pickDirectory().then(function (path) {
      if (!path) return;
      var message = "将把当前存储根中的资源库、data、plugins 和 updates 复制到所选位置。" +
        "完成后需要关闭并重新打开程序才会生效；旧目录不会删除。确定迁移吗？";
      if (!window.confirm(message)) return;
      return startStorageRootMigration(path);
    }).catch(function (error) {
      if (storageJobNote) {
        storageJobNote.classList.add("is-error");
        storageJobNote.textContent = error && error.message ? error.message : "无法打开路径选择器。";
      }
    });
  }

  if (storageRootMigrateBtn) {
    storageRootMigrateBtn.addEventListener("click", requestStorageRootMigration);
  }

  /* ---------- 安全修复 ---------- */
  function setRepairAvailability(isLocal) {
    if (!repairSection) return;
    repairSection.setAttribute("aria-disabled", String(!isLocal));
    repairSection.classList.toggle("is-disabled", !isLocal);
    if (repairLocalNote) repairLocalNote.hidden = isLocal;
    if (repairCheckBtn) repairCheckBtn.disabled = !isLocal || repairBusy;
    if (repairRunBtn) repairRunBtn.disabled = !isLocal || repairBusy || !repairCanRun;
  }

  function setRepairBusy(busy, action) {
    repairBusy = busy;
    if (repairSection) repairSection.setAttribute("aria-busy", String(busy));
    if (repairCheckBtn) repairCheckBtn.textContent = busy && action === "check" ? "检查中…" : "检查";
    if (repairRunBtn) repairRunBtn.textContent = busy && action === "run" ? "正在修复…" : "执行安全修复";
    setRepairAvailability(sessionIsLocal);
  }

  function repairPluginName(pluginId) {
    var catalog = catalogById[pluginId];
    if (catalog && catalog.title) return catalog.title;
    var definition = registryById[pluginId];
    return definition && definition.name ? definition.name : pluginId || "未知插件";
  }

  function repairProblemEntries(doc) {
    var issues = [];
    var pluginMessages = Object.create(null);
    var plugins = doc && Array.isArray(doc.plugins) ? doc.plugins : [];
    plugins.forEach(function (plugin) {
      if (!plugin || !Array.isArray(plugin.problems)) return;
      var pluginName = repairPluginName(plugin.id);
      plugin.problems.forEach(function (message) {
        if (typeof message !== "string" || !message.trim()) return;
        pluginMessages[message] = true;
        issues.push({ plugin: pluginName, message: message });
      });
    });
    var problems = doc && Array.isArray(doc.problems) ? doc.problems : [];
    problems.forEach(function (message) {
      if (typeof message !== "string" || !message.trim() || pluginMessages[message]) return;
      issues.push({ plugin: "", message: message });
    });
    return issues;
  }

  function renderRepairIssues(issues, list) {
    list.textContent = "";
    issues.forEach(function (issue) {
      var item = document.createElement("li");
      item.textContent = issue.plugin ? issue.plugin + "：" + issue.message : issue.message;
      list.appendChild(item);
    });
  }

  function renderRepairStrings(values, list, emptyMessage) {
    list.textContent = "";
    var items = Array.isArray(values) ? values.filter(function (value) {
      return typeof value === "string" && value.trim();
    }) : [];
    if (!items.length && emptyMessage) items = [emptyMessage];
    items.forEach(function (value) {
      var item = document.createElement("li");
      item.textContent = value;
      list.appendChild(item);
    });
    return items;
  }

  function repairResponseError(response) {
    return response.text().then(function (text) {
      var message = String(text || "").trim();
      if (message) {
        try {
          var doc = JSON.parse(message);
          var detail = doc && doc.detail;
          if (doc && typeof doc.message === "string") message = doc.message;
          else if (typeof detail === "string") message = detail;
          else if (detail && typeof detail.message === "string") message = detail.message;
          else if (detail && typeof detail === "object") message = JSON.stringify(detail);
          else if (doc === null) message = "";
        } catch (e) {}
      }
      message = message.replace(/^\s*\d{3}\s+/u, "").trim();
      return message || "请求失败（" + response.status + "）";
    });
  }

  function checkRepair() {
    if (!sessionIsLocal || repairBusy) return Promise.resolve(null);
    repairCanRun = false;
    repairError.hidden = true;
    repairError.textContent = "";
    repairDiagnostic.hidden = true;
    repairOutput.hidden = true;
    repairStatus.dataset.state = "checking";
    repairStatus.textContent = "正在检查…";
    setRepairBusy(true, "check");
    return fetch("/api/repair/status", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          return repairResponseError(response).then(function (message) { throw new Error(message); });
        }
        return response.json();
      })
      .then(function (doc) {
        if (!doc || typeof doc !== "object" || Array.isArray(doc) || !Array.isArray(doc.problems)) {
          throw new Error("检查结果格式无效，请重试或查看程序日志。");
        }
        var issues = repairProblemEntries(doc);
        renderRepairIssues(issues, repairProblemList);
        repairCanRun = issues.length > 0;
        repairDiagnostic.hidden = !repairCanRun;
        repairStatus.dataset.state = repairCanRun ? "issue" : "ok";
        repairStatus.textContent = repairCanRun
          ? "检查完成，发现 " + issues.length + " 项问题。"
          : "未发现问题，程序当前状态正常。";
        return doc;
      })
      .catch(function (error) {
        repairCanRun = false;
        repairStatus.dataset.state = "error";
        repairStatus.textContent = "检查失败。";
        repairError.textContent = error && error.message ? error.message : "无法检查程序状态。";
        repairError.hidden = false;
        return null;
      })
      .then(function (doc) {
        setRepairBusy(false, "check");
        return doc;
      });
  }

  function renderRepairResult(doc) {
    if (!doc || !Array.isArray(doc.actions) || !Array.isArray(doc.problems)) {
      throw new Error("修复结果格式无效，请查看程序日志。");
    }
    repairOutput.hidden = false;
    renderRepairStrings(doc && doc.actions, repairActionList, "没有需要执行的修改。");
    var remaining = renderRepairStrings(doc && doc.problems, repairRemainingList, "");
    repairRemainingWrap.hidden = remaining.length === 0;
    repairCanRun = remaining.length > 0;
    repairRestartHint.hidden = !(doc && doc.restartRequired === true);
    repairStatus.dataset.state = remaining.length ? "issue" : "ok";
    repairStatus.textContent = remaining.length
      ? "修复已执行，但仍有 " + remaining.length + " 项问题。"
      : "已恢复正常。";
  }

  function runRepair() {
    if (!sessionIsLocal || repairBusy || !repairCanRun) return Promise.resolve(null);
    var message = "将执行安全修复：修复配置、目录结构与损坏插件。" +
      "资源库和已下载文件不会删除；损坏插件会隔离改名。确定继续吗？";
    if (!window.confirm(message)) return Promise.resolve(null);
    repairError.hidden = true;
    repairError.textContent = "";
    repairDiagnostic.hidden = true;
    repairOutput.hidden = true;
    repairStatus.dataset.state = "running";
    repairStatus.textContent = "正在执行安全修复…";
    setRepairBusy(true, "run");
    return fetch("/api/repair/run", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ confirm: "repair" })
    }).then(function (response) {
      if (!response.ok) {
        return repairResponseError(response).then(function (reason) { throw new Error(reason); });
      }
      return response.json();
    }).then(function (doc) {
      if (!doc || doc.ok !== true) {
        throw new Error(doc && (doc.message || doc.detail) || "修复服务未确认完成。");
      }
      renderRepairResult(doc);
      return doc;
    }).catch(function (error) {
      repairStatus.dataset.state = "error";
      repairStatus.textContent = "修复失败。";
      repairError.textContent = error && error.message ? error.message : "无法执行安全修复。";
      repairError.hidden = false;
      return null;
    }).then(function (doc) {
      setRepairBusy(false, "run");
      return doc;
    });
  }

  if (repairCheckBtn) repairCheckBtn.addEventListener("click", checkRepair);
  if (repairRunBtn) repairRunBtn.addEventListener("click", runRepair);

  /* ---------- 清理残留资源 ---------- */
  function cleanupCount(value) {
    return typeof value === "number" && isFinite(value) ? TASK_COUNT_FORMAT.format(value) : "—";
  }

  function cleanupGameName(gameId) {
    var catalog = catalogById[gameId];
    if (catalog && catalog.title) return catalog.title;
    var definition = registryById[gameId];
    return definition && definition.name ? definition.name : gameId || "未知游戏";
  }

  function cleanupCategoryText(counts) {
    if (!counts || typeof counts !== "object") return "";
    return [
      ["旧索引", counts.indexes],
      ["资源", counts.assets],
      ["暂存", counts.staging],
      ["临时", counts.temp],
      ["目录", counts.dirs]
    ].filter(function (item) {
      return typeof item[1] === "number" && item[1] > 0;
    }).map(function (item) {
      return item[0] + " " + cleanupCount(item[1]);
    }).join(" · ");
  }

  function cleanupItemStatus(item, mode) {
    if (!item) return "";
    if (mode === "scan") {
      if (item.status === "busy") return item.reason || "有下载任务，已跳过";
      if (item.status === "error") return item.reason || "扫描失败";
      if (item.hasWork) return "可清理";
      return "没有待清理项";
    }
    if (item.status === "skipped") return item.reason || "已跳过";
    if (item.status === "error") return item.reason || "清理失败";
    return "已清理";
  }

  function renderCleanupRows(scanOrResult, mode) {
    if (!cleanupGameList) return;
    cleanupGameList.textContent = "";
    var games = scanOrResult && Array.isArray(scanOrResult.games) ? scanOrResult.games.slice() : [];
    var library = scanOrResult && scanOrResult.library;
    if (library) {
      games.push({
        game: "__library__",
        kind: "library",
        status: library.status,
        reason: library.reason,
        files: library.files,
        bytes: library.bytes,
        dirs: library.dirs,
        hasWork: library.hasWork,
        removedFiles: library.removedFiles,
        removedDirs: library.removedDirs,
        freedBytes: library.freedBytes,
        plannedFiles: library.plannedFiles
      });
    }
    if (!games.length) {
      var empty = document.createElement("li");
      empty.className = "cleanup-empty";
      empty.textContent = mode === "result" ? "没有可展示的清理明细。" : "没有发现游戏或库级残留。";
      cleanupGameList.appendChild(empty);
      return;
    }
    games.forEach(function (item) {
      if (!item) return;
      var row = document.createElement("li");
      row.className = "cleanup-item";
      var main = document.createElement("div");
      main.className = "cleanup-item-main";
      var title = document.createElement("strong");
      title.className = "cleanup-item-title";
      title.textContent = item.kind === "library" ? "库级暂存" : cleanupGameName(item.game);
      if (item.kind === "orphan") title.textContent += "（孤儿索引）";
      main.appendChild(title);

      var meta = document.createElement("div");
      meta.className = "cleanup-item-meta";
      var files = mode === "result" ? item.removedFiles : item.files;
      var bytes = mode === "result" ? item.freedBytes : item.bytes;
      var bits = [];
      if (typeof files === "number") bits.push((mode === "result" ? "已移除 " : "待清理 ") + cleanupCount(files) + " 个文件");
      if (typeof bytes === "number") bits.push((mode === "result" ? "释放 " : "预计释放 ") + formatCleanupBytes(bytes));
      if (mode === "scan") {
        var categoryText = cleanupCategoryText(item.counts);
        if (categoryText) bits.push(categoryText);
        if (item.recoverStaging === true) bits.push("含可恢复暂存");
      } else if (typeof item.plannedFiles === "number" && item.plannedFiles !== item.removedFiles) {
        bits.push("计划 " + cleanupCount(item.plannedFiles) + " 个文件");
      }
      meta.textContent = bits.join(" · ") || "—";
      main.appendChild(meta);
      row.appendChild(main);

      var state = document.createElement("span");
      state.className = "cleanup-item-state";
      state.dataset.state = item.status || "idle";
      state.textContent = cleanupItemStatus(item, mode);
      row.appendChild(state);
      cleanupGameList.appendChild(row);
    });
  }

  function renderCleanupOverview(files, bytes, mode) {
    if (!cleanupOverview) return;
    cleanupOverview.hidden = false;
    cleanupOverviewFiles.textContent = (mode === "result" ? "已移除 " : "待清理 ") + cleanupCount(files) + " 个文件";
    cleanupOverviewBytes.textContent = (mode === "result" ? "已释放 " : "预计释放 ") + formatCleanupBytes(bytes);
  }

  function setCleanupAvailability(isLocal) {
    if (!cleanupSection) return;
    cleanupSection.setAttribute("aria-disabled", String(!isLocal));
    cleanupSection.classList.toggle("is-disabled", !isLocal);
    if (cleanupLocalNote) cleanupLocalNote.hidden = isLocal;
    if (cleanupScanBtn) cleanupScanBtn.disabled = !isLocal || cleanupBusy;
    if (cleanupRunBtn) cleanupRunBtn.disabled = !isLocal || cleanupBusy || !cleanupCanRun || cleanupConfirming;
    if (cleanupConfirmBtn) cleanupConfirmBtn.disabled = !isLocal || cleanupBusy || !cleanupCanRun;
  }

  function setCleanupBusy(busy, action) {
    cleanupBusy = busy;
    if (cleanupSection) cleanupSection.setAttribute("aria-busy", String(busy));
    if (cleanupScanBtn) cleanupScanBtn.textContent = busy && action === "scan" ? "扫描中…" : "扫描残留资源";
    if (cleanupRunBtn) cleanupRunBtn.textContent = busy && action === "run" ? "清理中…" : "清理残留文件";
    setCleanupAvailability(sessionIsLocal);
  }

  function stopCleanupPoll() {
    window.clearTimeout(cleanupPollTimer);
    cleanupPollTimer = 0;
    cleanupPollToken += 1;
  }

  function cleanupResponseError(response) {
    return response.text().then(function (text) {
      var message = String(text || "").trim();
      try {
        var doc = JSON.parse(message);
        if (doc && typeof doc.detail === "string") message = doc.detail;
        else if (doc && typeof doc.message === "string") message = doc.message;
      } catch (e) {}
      message = message.replace(/^\s*\d{3}\s+/u, "").trim();
      return message || "请求失败（" + response.status + "）";
    });
  }

  function cleanupProgressText(job) {
    var progress = job && job.progress;
    if (!progress) return "";
    var message = typeof progress.message === "string" ? progress.message.trim() : "";
    var done = typeof progress.done === "number" ? cleanupCount(progress.done) : "—";
    var total = typeof progress.total === "number" ? cleanupCount(progress.total) : "—";
    return (message || "正在处理…") + "（" + done + " / " + total + "）";
  }

  function cleanupCompletionSummary(result) {
    if (!result) return "清理完成";
    var message = "清理完成，释放 " + formatCleanupBytes(result.freedBytes || 0);
    var skipped = typeof result.skippedGames === "number" ? result.skippedGames : 0;
    var failed = typeof result.failedGames === "number" ? result.failedGames : 0;
    if (skipped || failed) {
      var extras = [];
      if (skipped) extras.push(skipped + " 个游戏已跳过");
      if (failed) extras.push(failed + " 个游戏清理失败");
      message += "；" + extras.join("，");
    }
    return message;
  }

  function renderCleanupJob(job) {
    if (!job || typeof job !== "object") throw new Error("清理任务状态格式无效。");
    var previous = cleanupJob;
    cleanupJob = job;
    if (cleanupStatus) cleanupStatus.classList.remove("is-error");
    if (cleanupError) {
      cleanupError.hidden = true;
      cleanupError.textContent = "";
    }
    if (cleanupProgress) {
      cleanupProgress.hidden = job.state !== "running";
      cleanupProgress.textContent = job.state === "running" ? cleanupProgressText(job) : "";
    }

    if (job.state === "running") {
      cleanupCanRun = false;
      cleanupConfirming = false;
      if (cleanupConfirm) cleanupConfirm.hidden = true;
      if (cleanupStatus) {
        cleanupStatus.dataset.state = "running";
        cleanupStatus.textContent = job.kind === "cleanup" ? "正在清理残留文件…" : "正在扫描残留资源…";
      }
      setCleanupBusy(true, job.kind === "cleanup" ? "run" : "scan");
      return;
    }

    setCleanupBusy(false, "");
    if (job.state === "failed") {
      cleanupCanRun = false;
      cleanupConfirming = false;
      if (cleanupConfirm) cleanupConfirm.hidden = true;
      if (cleanupStatus) {
        cleanupStatus.dataset.state = "error";
        cleanupStatus.textContent = "清理任务失败。";
      }
      if (cleanupError) {
        cleanupError.textContent = job.error || "清理任务失败，请重试或查看程序日志。";
        cleanupError.hidden = false;
      }
      setCleanupAvailability(sessionIsLocal);
      return;
    }

    if (job.state === "done" && job.kind === "scan" && job.scan) {
      var scan = job.scan;
      var scanHasWork = scan.hasWork === true;
      cleanupCanRun = scanHasWork;
      cleanupConfirming = false;
      if (cleanupConfirm) cleanupConfirm.hidden = true;
      if (cleanupResultsTitle) cleanupResultsTitle.textContent = "扫描结果";
      if (cleanupResults) cleanupResults.hidden = false;
      renderCleanupRows(scan, "scan");
      renderCleanupOverview(scan.totalFiles || 0, scan.totalBytes || 0, "scan");
      if (cleanupStatus) {
        cleanupStatus.dataset.state = scanHasWork ? "issue" : "ok";
        cleanupStatus.textContent = scanHasWork
          ? "扫描完成，发现 " + cleanupCount(scan.totalFiles || 0) + " 个文件可清理，预计释放 " + formatCleanupBytes(scan.totalBytes || 0) + "。"
          : "扫描完成，未发现可清理的残留资源。";
      }
      setCleanupAvailability(sessionIsLocal);
      return;
    }

    if (job.state === "done" && job.kind === "cleanup" && job.result) {
      var result = job.result;
      cleanupCanRun = false;
      cleanupConfirming = false;
      if (cleanupConfirm) cleanupConfirm.hidden = true;
      if (cleanupResultsTitle) cleanupResultsTitle.textContent = "清理结果";
      if (cleanupResults) cleanupResults.hidden = false;
      renderCleanupRows(result, "result");
      renderCleanupOverview(result.removedFiles || 0, result.freedBytes || 0, "result");
      var hasIssues = (result.failedGames || 0) > 0 || (result.skippedGames || 0) > 0;
      if (cleanupStatus) {
        cleanupStatus.dataset.state = hasIssues ? "issue" : "ok";
        cleanupStatus.textContent = hasIssues
          ? cleanupCompletionSummary(result) + "。请查看下方明细。"
          : cleanupCompletionSummary(result) + "。需要再次清理时请重新扫描。";
      }
      if (previous && previous.state === "running" && !cleanupCompletionNotified) {
        cleanupCompletionNotified = true;
        toast(cleanupCompletionSummary(result));
        loadLocation();
        loadStats();
      }
      setCleanupAvailability(sessionIsLocal);
      return;
    }

    cleanupCanRun = false;
    if (cleanupConfirm) cleanupConfirm.hidden = true;
    if (cleanupStatus) {
      cleanupStatus.dataset.state = "idle";
      cleanupStatus.textContent = "尚未扫描残留资源。";
    }
    setCleanupAvailability(sessionIsLocal);
  }

  function pollCleanupJob() {
    stopCleanupPoll();
    var pollToken = cleanupPollToken;
    if (!sessionIsLocal) return Promise.resolve(null);
    return fetch("/api/library/cleanup/job", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) return cleanupResponseError(response).then(function (message) { throw new Error(message); });
        return response.json();
      })
      .then(function (job) {
        if (pollToken !== cleanupPollToken) return null;
        renderCleanupJob(job);
        if (job && job.state === "running") {
          cleanupPollTimer = window.setTimeout(function () {
            if (pollToken === cleanupPollToken) pollCleanupJob();
          }, 700);
        }
        return job;
      })
      .catch(function (error) {
        if (pollToken !== cleanupPollToken) return null;
        stopCleanupPoll();
        setCleanupBusy(false, "");
        if (cleanupStatus) {
          cleanupStatus.dataset.state = "error";
          cleanupStatus.textContent = "清理任务状态读取失败。";
        }
        if (cleanupError) {
          cleanupError.textContent = error && error.message ? error.message : "无法读取清理任务状态。";
          cleanupError.hidden = false;
        }
        return null;
      });
  }

  function loadCleanupJob() {
    if (!sessionIsLocal) return Promise.resolve(null);
    stopCleanupPoll();
    var requestToken = cleanupPollToken;
    return fetch("/api/library/cleanup/job", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) return cleanupResponseError(response).then(function (message) { throw new Error(message); });
        return response.json();
      })
      .then(function (job) {
        if (requestToken !== cleanupPollToken) return null;
        renderCleanupJob(job);
        if (job && job.state === "running") pollCleanupJob();
        return job;
      })
      .catch(function (error) {
        if (requestToken !== cleanupPollToken) return null;
        if (cleanupStatus) {
          cleanupStatus.dataset.state = "error";
          cleanupStatus.textContent = "清理状态读取失败。";
        }
        if (cleanupError) {
          cleanupError.textContent = error && error.message ? error.message : "无法读取清理状态。";
          cleanupError.hidden = false;
        }
        return null;
      });
  }

  function startCleanupScan() {
    if (!sessionIsLocal || cleanupBusy) return Promise.resolve(null);
    stopCleanupPoll();
    var requestToken = cleanupPollToken;
    cleanupCanRun = false;
    cleanupConfirming = false;
    cleanupCompletionNotified = false;
    if (cleanupConfirm) cleanupConfirm.hidden = true;
    if (cleanupResults) cleanupResults.hidden = true;
    if (cleanupOverview) cleanupOverview.hidden = true;
    if (cleanupError) { cleanupError.hidden = true; cleanupError.textContent = ""; }
    cleanupJob = { state: "running", kind: "scan" };
    if (cleanupStatus) {
      cleanupStatus.dataset.state = "running";
      cleanupStatus.textContent = "正在扫描残留资源…";
    }
    setCleanupBusy(true, "scan");
    return fetch("/api/library/cleanup/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({})
    }).then(function (response) {
      if (!response.ok) return cleanupResponseError(response).then(function (message) { throw new Error(message); });
      return response.json();
    }).then(function (job) {
      if (requestToken !== cleanupPollToken) return null;
      renderCleanupJob(job);
      if (job && job.state === "running") pollCleanupJob();
      return job;
    }).catch(function (error) {
      setCleanupBusy(false, "");
      if (cleanupStatus) {
        cleanupStatus.dataset.state = "error";
        cleanupStatus.textContent = "扫描残留资源失败。";
      }
      if (cleanupError) {
        cleanupError.textContent = error && error.message ? error.message : "无法开始扫描残留资源。";
        cleanupError.hidden = false;
      }
      return null;
    });
  }

  function requestCleanupConfirmation() {
    if (!sessionIsLocal || cleanupBusy || !cleanupCanRun) return;
    cleanupConfirming = true;
    if (cleanupConfirm) cleanupConfirm.hidden = false;
    setCleanupAvailability(sessionIsLocal);
    if (cleanupCancelBtn) cleanupCancelBtn.focus();
  }

  function cancelCleanupConfirmation() {
    cleanupConfirming = false;
    if (cleanupConfirm) cleanupConfirm.hidden = true;
    setCleanupAvailability(sessionIsLocal);
  }

  function runCleanup() {
    if (!sessionIsLocal || cleanupBusy || !cleanupCanRun || !cleanupConfirming) return Promise.resolve(null);
    stopCleanupPoll();
    var requestToken = cleanupPollToken;
    cleanupConfirming = false;
    cleanupCompletionNotified = false;
    if (cleanupConfirm) cleanupConfirm.hidden = true;
    if (cleanupError) { cleanupError.hidden = true; cleanupError.textContent = ""; }
    cleanupJob = { state: "running", kind: "cleanup" };
    if (cleanupStatus) {
      cleanupStatus.dataset.state = "running";
      cleanupStatus.textContent = "正在清理残留文件…";
    }
    setCleanupBusy(true, "run");
    return fetch("/api/library/cleanup/run", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ confirm: "cleanup" })
    }).then(function (response) {
      if (!response.ok) return cleanupResponseError(response).then(function (message) { throw new Error(message); });
      return response.json();
    }).then(function (job) {
      if (requestToken !== cleanupPollToken) return null;
      renderCleanupJob(job);
      if (job && job.state === "running") pollCleanupJob();
      return job;
    }).catch(function (error) {
      setCleanupBusy(false, "");
      if (cleanupStatus) {
        cleanupStatus.dataset.state = "error";
        cleanupStatus.textContent = "清理残留文件失败。";
      }
      if (cleanupError) {
        cleanupError.textContent = error && error.message ? error.message : "无法开始清理残留文件。";
        cleanupError.hidden = false;
      }
      return null;
    });
  }

  if (cleanupScanBtn) cleanupScanBtn.addEventListener("click", startCleanupScan);
  if (cleanupRunBtn) cleanupRunBtn.addEventListener("click", requestCleanupConfirmation);
  if (cleanupCancelBtn) cleanupCancelBtn.addEventListener("click", cancelCleanupConfirmation);
  if (cleanupConfirmBtn) cleanupConfirmBtn.addEventListener("click", runCleanup);
  window.addEventListener("beforeunload", stopCleanupPoll);

  storageMigrateBtn.addEventListener("click", function () {
    if (storageBusy) return;
    pickDirectory().then(function (path) {
      if (!path) return;
      startStorageJob("migrate", path);
    }).catch(function (error) {
      if (storageJobNote) storageJobNote.textContent = error && error.message ? error.message : "无法打开路径选择器。";
    });
  });

  storageAdoptBtn.addEventListener("click", function () {
    if (storageBusy) return;
    pickDirectory().then(function (path) {
      if (!path) return;
      startStorageJob("adopt", path);
    }).catch(function (error) {
      if (storageJobNote) storageJobNote.textContent = error && error.message ? error.message : "无法打开路径选择器。";
    });
  });

  storageOpenBtn.addEventListener("click", function () {
    fetch("/api/library/open", { method: "POST" })
      .then(function (response) {
        if (!response.ok) throw new Error("无法打开目录");
      })
      .catch(function () { toast("无法打开库目录"); });
  });

  /* ---------- 版本与连接信息 ---------- */
  function loadPanelInfo() {
    if (!sessionIsLocal) return Promise.resolve();
    return fetch("/api/panel/info", { cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) throw new Error("info " + response.status);
        return response.json();
      })
      .then(function (info) {
        // appVersion 是程序本体版本；manifest 的 version（tool_version）是资源格式版本，会显示成 0.0.1。
        var appVersion = info && (info.appVersion || info.version);
        var version = appVersion ? "v" + appVersion : "LioVault";
        var sideVersion = $("#sideVersion");
        if (sideVersion) sideVersion.textContent = version;
        if (settingsVersion) settingsVersion.textContent = version;
        if (settingsAboutVersion) settingsAboutVersion.textContent = version;
      })
      .catch(function () {
        var sideVersion = $("#sideVersion");
        if (sideVersion) sideVersion.textContent = "LioVault";
      });
  }

  /* ---------- 卸载 ---------- */
  var uninstallScrim = $("#uninstallScrim");
  var uninstallDialog = $("#uninstallDialog");
  var uninstallLede = $("#uninstallLede");
  var uninstallNote = $("#uninstallNote");
  var uninstallConfirm = $("#uninstallConfirm");
  var uninstallCancel = $("#uninstallCancel");
  var uninstallTarget = "";
  var uninstallFocus = null;

  function cardGameId(card) {
    return (card && card.dataset.gameId) || "";
  }

  function isUninstallEligible(card, stats) {
    return sessionIsLocal && !!card && !card.dataset.gameError && !!cardGameId(card) &&
      !!stats && stats.available === true;
  }

  function syncUninstallEntry(card, stats) {
    var entry = $(".game-more", card);
    if (!entry) return;
    /* 没有激活代际的卡片不提供卸载：没装的东西没有可删的，误点也只会得到 409。 */
    var show = isUninstallEligible(card, stats);
    entry.hidden = !show;
    entry.setAttribute("aria-label", "卸载" + (card.dataset.game || cardGameId(card)));
  }

  function syncStorageUninstallButton() {
    if (!storageUninstallButton) return;
    storageUninstallButton.disabled = !sessionIsLocal || !storageUninstallSelect ||
      storageUninstallSelect.disabled || !storageUninstallSelect.value;
  }

  function syncStorageUninstallEntry() {
    if (!storageUninstallRow || !storageUninstallSelect || !storageUninstallButton || !storageUninstallNote) return;
    var selected = storageUninstallSelect.value;
    storageUninstallRow.hidden = !sessionIsLocal;
    storageUninstallSelect.disabled = true;
    storageUninstallButton.disabled = true;
    storageUninstallSelect.textContent = "";

    var placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "选择游戏";
    storageUninstallSelect.appendChild(placeholder);

    if (!sessionIsLocal) {
      storageUninstallNote.textContent = "删除游戏资源仅允许在本机操作。";
      return;
    }
    if (!statsLoaded) {
      placeholder.textContent = "正在读取游戏…";
      storageUninstallNote.textContent = "正在读取本机游戏资源…";
      return;
    }
    if (statsLoadFailed) {
      placeholder.textContent = "无法读取游戏资源";
      storageUninstallNote.textContent = "游戏资源状态读取失败，请刷新主页后重试。";
      return;
    }

    var candidates = gameCards().filter(function (card) {
      return isUninstallEligible(card, statsById[cardGameId(card)]);
    });
    if (!candidates.length) {
      placeholder.textContent = "没有可删除资源的游戏";
      storageUninstallNote.textContent = "当前没有已安装且存在激活代际的游戏资源可删除。";
      return;
    }

    candidates.forEach(function (card) {
      var option = document.createElement("option");
      option.value = cardGameId(card);
      option.textContent = card.dataset.game || cardGameId(card);
      storageUninstallSelect.appendChild(option);
    });
    storageUninstallSelect.disabled = false;
    storageUninstallSelect.value = candidates.some(function (card) {
      return cardGameId(card) === selected;
    }) ? selected : "";
    storageUninstallNote.textContent = "会删除该游戏在资源库中的全部条目与派生文档；此操作不可撤销。";
    syncStorageUninstallButton();
  }

  /* 卸载提示带单位：小库按 MB 显示，否则 GB 下会一律写成 0.00。 */
  function freedText(bytes) {
    var mb = bytes / 1024 / 1024;
    return mb >= 1024 ? formatGb(bytes) + " GB" : Math.max(1, Math.round(mb)) + " MB";
  }

  function closeUninstall(returnFocus) {
    uninstallDialog.hidden = true;
    uninstallScrim.hidden = true;
    lockBody(false);
    uninstallNote.classList.remove("is-error");
    uninstallNote.textContent = "";
    uninstallConfirm.disabled = false;
    uninstallConfirm.textContent = "确认卸载";
    uninstallTarget = "";
    if (returnFocus && uninstallFocus && uninstallFocus.focus) uninstallFocus.focus();
    uninstallFocus = null;
  }

  function openUninstallFor(gameId, options) {
    if (!sessionIsLocal) return;
    if (!gameId) return;
    var card = gameCards().filter(function (item) { return cardGameId(item) === gameId; })[0];
    var name = card && card.dataset.game || gameId;
    var stats = statsById[gameId] || null;
    var freedBytes = options && typeof options.freedBytes === "number" ? options.freedBytes :
      (stats && stats.bytes);
    uninstallTarget = gameId;
    uninstallFocus = document.activeElement;
    if (options && options.fromStorage) {
      uninstallLede.textContent = "「" + name + "」在资源库中的全部条目与派生文档将被删除。";
      uninstallNote.textContent =
        (typeof freedBytes === "number" && freedBytes > 0 ? "可回收约 " + freedText(freedBytes) + "。" : "") +
        "此操作不可撤销；重装需要重新采集。游戏模块目录与原始素材不会删除。";
    } else {
      uninstallLede.textContent = "「" + name + "」已下载的资料与安装记录会被删除。";
      uninstallNote.textContent =
        (freedBytes ? "可回收约 " + freedText(freedBytes) + "。" : "") +
        "模块目录与原始素材不动；卸载不可撤销，重装需要重新采集。";
    }
    uninstallScrim.hidden = false;
    uninstallDialog.hidden = false;
    lockBody(true);
    uninstallCancel.focus();
  }

  function openUninstall(card) {
    if (!sessionIsLocal || !card) return;
    var gameId = cardGameId(card);
    if (!gameId) return;
    var stats = statsById[gameId] || null;
    openUninstallFor(gameId, { freedBytes: stats && stats.bytes });
  }

  function openStorageUninstall() {
    if (!sessionIsLocal || !storageUninstallSelect || !storageUninstallSelect.value ||
        !storageUninstallButton || storageUninstallButton.disabled) return;
    var gameId = storageUninstallSelect.value;
    var stats = statsById[gameId] || null;
    openUninstallFor(gameId, { freedBytes: stats && stats.bytes, fromStorage: true });
  }

  function submitUninstall() {
    var gameId = uninstallTarget;
    if (!sessionIsLocal || !gameId) return;
    var name = "";
    gameCards().forEach(function (card) {
      if (cardGameId(card) === gameId) name = card.dataset.game || gameId;
    });
    uninstallConfirm.disabled = true;
    uninstallConfirm.textContent = "正在卸载…";
    return fetch("/api/games/" + encodeURIComponent(gameId) + "/uninstall", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: gameId })
    })
      .then(function (response) {
        return response.text().then(function (text) {
          if (response.ok) {
            try { return JSON.parse(text); } catch (e) { return {}; }
          }
          /* 错误响应是纯文本「状态码 原因」，去掉状态码前缀再给人看。 */
          throw new Error(text.replace(/^\d{3}\s+/, "").trim() || "卸载失败（" + response.status + "）");
        });
      })
      .then(function (doc) {
        closeUninstall(false);
        toast("已卸载「" + name + "」" + (doc.removed && doc.removed.length ? "" : "（没有目录可删）"));
        if (doc.failed && doc.failed.length) {
          toast("有目录没删掉：" + doc.failed.join("、") + "，可重跑或交给 prune");
        }
        /* 复用主页统计与设置位置读取，让卡片和存储页同步反映卸载结果。 */
        return Promise.all([loadStats(), loadSettingsForms(), loadLocation()]);
      })
      .catch(function (err) {
        uninstallConfirm.disabled = false;
        uninstallConfirm.textContent = "确认卸载";
        uninstallNote.classList.add("is-error");
        uninstallNote.textContent = err && err.message ? err.message : "卸载失败";
      });
  }

  uninstallConfirm.addEventListener("click", submitUninstall);
  uninstallCancel.addEventListener("click", function () { closeUninstall(true); });
  uninstallScrim.addEventListener("click", function () { closeUninstall(true); });
  uninstallDialog.addEventListener("keydown", function (event) { trapFocus(uninstallDialog, event); });
  storageUninstallSelect.addEventListener("change", syncStorageUninstallButton);
  storageUninstallButton.addEventListener("click", openStorageUninstall);

  /* 卡片是 <a>，卸载入口在它内部：用捕获阶段先拦住，别让浏览器顺手导航走。 */
  gameGrid.addEventListener("click", function (event) {
    var entry = event.target.closest(".game-more");
    if (!entry) return;
    event.preventDefault();
    event.stopPropagation();
    var card = entry.closest(".game");
    if (card) openUninstall(card);
  }, true);
  gameGrid.addEventListener("keydown", function (event) {
    var entry = event.target.closest(".game-more");
    if (!entry) return;
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    event.stopPropagation();
    var card = entry.closest(".game");
    if (card) openUninstall(card);
  }, true);

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    if (!disclaimerDialog.hidden) { event.stopPropagation(); closeDisclaimer(); return; }
    if (!uninstallDialog.hidden) { event.stopPropagation(); closeUninstall(true); return; }
    if (!appsDrawer.hidden) { closeApps(true); return; }
    if (!tasksDrawer.hidden) { closeTasks(true); return; }
    if (!settingsDialog.hidden) { closeSettings(true); return; }
    if (!sheet.hidden) closeSheet(true);
  });

  /* ---------- 键盘：/ 聚焦搜索，方向键在卡片之间移动 ---------- */
  function isTypingTarget(node) {
    if (!node || !node.tagName) return false;
    var tag = node.tagName.toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || node.isContentEditable === true;
  }

  function anyOverlayOpen() {
    var updateDrawer = $("#updateDrawer");
    return disclaimerOpen || !uninstallDialog.hidden || !appsDrawer.hidden || !tasksDrawer.hidden ||
      !settingsDialog.hidden || !sheet.hidden || Boolean(updateDrawer && !updateDrawer.hidden);
  }

  document.addEventListener("keydown", function (event) {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
    if (isTypingTarget(event.target) || anyOverlayOpen()) return;
    event.preventDefault();
    searchInput.focus();
    searchInput.select();
  });

  gameGrid.addEventListener("keydown", function (event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft" &&
        event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    var active = document.activeElement;
    var current = active && active.closest ? active.closest(".game") : null;
    if (!current || !gameGrid.contains(current)) return;
    var cards = gameCards().filter(function (card) { return !card.hidden; });
    var index = cards.indexOf(current);
    if (index === -1) return;

    var target = null;
    if (event.key === "ArrowRight") target = cards[index + 1];
    else if (event.key === "ArrowLeft") target = cards[index - 1];
    else {
      /* 上下按实际排版找相邻行，列数变化时不用同步改这里。 */
      var down = event.key === "ArrowDown";
      var top = current.offsetTop;
      var step = down ? 1 : -1;
      for (var i = index + step; i >= 0 && i < cards.length; i += step) {
        var moved = down ? cards[i].offsetTop > top : cards[i].offsetTop < top;
        if (moved) { target = cards[i]; break; }
      }
    }
    if (!target) return;
    event.preventDefault();
    target.focus();
  });

  /* 卡片数字统一口径：剧情条目数 + 角色数，都取自游戏自己的派生文档。
     闪耀星骑士剧情 = story.json counts.episodes，角色 = coverage.json 里
     去重后的 characterId 数（单位是卡面，角色才是可比口径）；アオハル与
     像素深渊都在各自代际的 catalog.json 里。取不到保留 —，不拿素材条目数凑。 */
  function fetchContentJson(url) {
    return fetch(url, { cache: "no-store" }).then(function (response) {
      if (!response.ok) throw new Error(url + " " + response.status);
      return response.json();
    });
  }

  function loadContent(card, stats) {
    var slug = card.dataset.slug;
    var request;

    if (slug === "shining-knight") {
      request = Promise.all([
        fetchContentJson("/lib/derived/tskx/story.json"),
        fetchContentJson("/lib/derived/tskx/coverage.json")
      ]).then(function (docs) {
        var counts = docs[0] && docs[0].counts;
        var units = (docs[1] && docs[1].units) || [];
        var characters = {};
        units.forEach(function (unit) {
          if (unit && unit.characterId !== undefined && unit.characterId !== null) {
            characters[String(unit.characterId)] = true;
          }
        });
        if (!counts) return null;
        return {
          story: counts.episodes,
          chara: Object.keys(characters).length || null
        };
      });
    } else if (slug === "aoharu" || slug === "dotabyss") {
      request = fetchContentJson(
        "/lib/derived/" + card.dataset.gameId + "/catalog.json"
      ).then(function (doc) {
        if (!doc) return null;
        if (slug === "aoharu") {
          var totals = doc.totals;
          if (!totals || typeof totals.scenes !== "number") return null;
          return { story: totals.scenes, chara: totals.characters };
        }
        var stories = doc.stories || [];
        var characters = doc.characters || [];
        if (!stories.length) return null;
        return { story: stories.length, chara: characters.length || null };
      });
    } else {
      return;
    }

    request
      .then(function (pair) {
        if (!pair) return;
        renderCard(card, pair, stats.bytes || 0, stats.updatedAt || "");
      })
      .catch(function () { /* 派生文档拿不到：卡片保留 — */ });
  }

  /* ---------- 资源包导入（DOTABYSS / TSKX / Aoharu） ---------- */

  /* 每个游戏一份弹窗：分类与剧情分组不同，不能共用同一份实例。 */
  var resourceImportDialogs = {};

  /**
   * 打开某个游戏的「导入资源包」弹窗；弹窗按游戏缓存，首次打开才创建。
   * @param {string} gameId - 游戏 id。
   * @returns {void}
   */
  function openResourceImport(gameId) {
    if (!sessionIsLocal || !gameId) return;
    var dialog = resourceImportDialogs[gameId];
    if (!dialog) {
      dialog = createResourceImport({
        game: gameId,
        onStarted: function () {
          openTasks();
          loadTasks();
        }
      });
      if (dialog) resourceImportDialogs[gameId] = dialog;
    }
    if (dialog) dialog.open();
  }

  /* ---------- 程序更新 ---------- */
  /* 管理入口依赖本机判定；网络失败时按非本机处理。 */
  function readSessionLocal() {
    if (sessionLocalPromise) return sessionLocalPromise;
    sessionLocalPromise = Promise.resolve().then(function () {
      return fetch("/api/session", {
        cache: "no-store",
        credentials: "same-origin",
        headers: { Accept: "application/json" }
      });
    }).then(function (response) {
      if (!response.ok) return false;
      return response.json().then(function (doc) {
        return !!(doc && doc.local === true);
      });
    }).catch(function () { return false; }).then(function (isLocal) {
      sessionIsLocal = isLocal === true;
      /* 资源导入弹窗也读取这份判定，无需再次请求会话。 */
      root.dataset.remote = sessionIsLocal ? "0" : "1";
      var navSettings = $("#navSettings");
      var navLogout = $("#navLogout");
      var addButton = $("#addBtn");
      var taskButton = $("#tasksBtn");
      var browsePluginsButton = $("#browsePlugins");
      if (browsePluginsButton) browsePluginsButton.hidden = !sessionIsLocal;
      if (navSettings) navSettings.hidden = !sessionIsLocal;
      if (navLogout) navLogout.hidden = sessionIsLocal;
      if (addButton) addButton.hidden = !sessionIsLocal;
      if (taskButton) taskButton.hidden = !sessionIsLocal;
      gameCards().forEach(function (card) {
        syncUninstallEntry(card, statsById[card.dataset.gameId]);
      });
      syncStorageUninstallEntry();
      return sessionIsLocal;
    });
    return sessionLocalPromise;
  }

  function logout(event) {
    var button = event.currentTarget;
    if (button.hidden || button.disabled) return;
    button.disabled = true;

    function goToLogin() { window.location.assign("/login"); }

    // 服务离线时也进入登录页。
    fetch("/api/auth/logout", {
      method: "POST",
      credentials: "same-origin"
    }).then(goToLogin, goToLogin);
  }

  $("#navLogout").addEventListener("click", logout);

  function formatGbValue(gb) {
    return gb >= 100 ? gb.toFixed(0) : gb >= 10 ? gb.toFixed(1) : gb.toFixed(2);
  }

  function formatGb(bytes) {
    return formatGbValue(bytes / 1024 / 1024 / 1024);
  }

  var COUNT_FORMAT = new Intl.NumberFormat("zh-CN");

  function formatCount(value) {
    return typeof value === "number" && isFinite(value)
      ? COUNT_FORMAT.format(value)
      : "—";
  }

  /* 卡片角标只标「未安装」：资源按需下载，不再按完整性或缺口打标。 */

  function renderGapFlag(card, stats) {
    var flag = $(".game-flag", card);
    if (!flag) return;
    if (card.dataset.gameError) {
      flag.hidden = true;
      flag.textContent = "";
      return;
    }
    if (stats && stats.installed === false) {
      // 卸载后卡片仍在（来自注册表），显式标"未安装"，而不是让数字留白让人猜。
      flag.hidden = false;
      flag.textContent = "未安装";
    } else {
      flag.hidden = true;
      flag.textContent = "";
    }
  }

  /* 游戏页（legacyGame）的概况行：与首页同一份 statsById 快照。 */
  function renderGameSummary() {
    var route = parseHash();
    if (route.name !== "game") return;
    var entry = entryBySlug(route.slug);
    if (!entry) return;

    var stats = statsById[entry.id];
    var sub = (entry.size > 0 ? formatGbValue(entry.size) + " GB" : "占用待扫描") +
      (entry.updated ? " · 最近更新 " + entry.updated : " · 等待扫描");
    if (stats && stats.installed === false) sub += " · 未安装";
    gameSub.textContent = sub;
  }

  function renderCard(card, pair, bytes, updatedAt) {
    var gameId = card.dataset.gameId || "";
    var definition = registryById[gameId];
    var definitionError = definition && (definition.gameError ||
      (!catalogById[gameId] && (definition.catalogError || "首页卡片定义无效")));
    if (definitionError) {
      card.dataset.gameError = definitionError;
      card.classList.add("is-error");
      card.removeAttribute("href");
      card.setAttribute("aria-disabled", "true");
      card.setAttribute("title", definitionError);
      var errorMeta = $(".game-meta", card);
      if (errorMeta) errorMeta.textContent = "游戏定义不可用";
      card.setAttribute("aria-label", card.dataset.game + "，游戏定义不可用");
      return;
    }

    var catalog = catalogById[gameId];
    var model = definition ? cardModel(definition) : (catalog
      ? cardModel({ id: gameId, name: card.dataset.game, catalog: catalog })
      : null);
    if (model) {
      card.classList.remove("is-error");
      card.removeAttribute("aria-disabled");
      card.removeAttribute("title");
      delete card.dataset.gameError;
      card.dataset.game = model.title;
      card.setAttribute("href", model.href);

      var cover = $(".cover", card);
      if (cover) {
        Array.prototype.slice.call(cover.classList).forEach(function (className) {
          if (className.indexOf("cover-") === 0) cover.classList.remove(className);
        });
        cover.classList.add(model.cover);
        var icon = $(".cover-icon", cover);
        if (icon) icon.src = model.icon;
        var coverTag = $(".cover-tag", cover);
        if (coverTag && model.tagline) coverTag.textContent = model.tagline;
        var coverName = $(".cover-name", cover);
        if (coverName) coverName.textContent = model.title;

        var tagWrap = $(".cover-tag-inline", cover);
        if (model.tag) {
          if (!tagWrap) {
            tagWrap = document.createElement("span");
            tagWrap.className = "cover-tag-inline";
            cover.insertBefore(tagWrap, icon || cover.firstChild);
          }
          var coverBadge = $(".tag", tagWrap);
          if (!coverBadge) {
            coverBadge = document.createElement("span");
            tagWrap.appendChild(coverBadge);
          }
          coverBadge.className = "tag tag-info";
          coverBadge.textContent = model.tag;
        } else if (tagWrap) {
          tagWrap.remove();
        }
      }

      var inlineName = $(".game-name-inline", card);
      if (inlineName) inlineName.textContent = model.title;
    }

    var captions = model ? model.stats : ["剧情", "角色"];
    var story = pair ? pair.story : undefined;
    var chara = pair ? pair.chara : undefined;
    var nums = $$(".stat-num", card);
    var caps = $$(".stat-cap", card);

    if (nums[0]) nums[0].textContent = formatCount(story);
    if (nums[1]) nums[1].textContent = formatCount(chara);
    if (caps[0]) caps[0].textContent = captions[0];
    if (caps[1]) caps[1].textContent = captions[1];

    var size = $(".game-size", card);
    if (size) {
      size.innerHTML = bytes > 0
        ? formatGb(bytes) + '<span class="size-unit">GB</span>'
        : "—";
    }

    var meta = $(".game-meta", card);
    if (meta) {
      meta.textContent = updatedAt ? "更新于 " + shortDate(updatedAt) : "更新于 —";
    }

    card.dataset.videos = story != null ? String(story) : "";
    card.dataset.illust = chara != null ? String(chara) : "";
    card.dataset.size = bytes > 0 ? formatGb(bytes) : "";
    card.dataset.updated = updatedAt || "";

    var label = ["进入" + card.dataset.game];
    if (bytes > 0) label.push(formatGb(bytes) + " GB");
    if (story != null) label.push(formatCount(story) + " " + captions[0]);
    if (chara != null) label.push(formatCount(chara) + " " + captions[1]);
    card.setAttribute("aria-label", label.join("，"));
  }

  function renderStorage(games) {
    var cards = gameCards();
    var byId = {};
    (games || []).forEach(function (game) {
      if (game && game.id) byId[game.id] = game;
    });

    var rows = cards.map(function (card) {
      var stats = byId[card.dataset.gameId];
      var available = !!(stats && stats.available);
      var bytes = available && typeof stats.bytes === "number" ? stats.bytes : 0;
      return {
        card: card,
        gameId: card.dataset.gameId,
        name: card.dataset.game,
        bytes: bytes,
        available: available
      };
    });

    var total = 0;
    rows.forEach(function (row) { total += row.bytes; });

    var totalEl = $("#storageTotal");
    var unitEl = $("#storageUnit");
    totalEl.textContent = total > 0 ? formatGb(total) : "—";
    unitEl.hidden = total <= 0;

    var cap = $("#storageCap");
    if (cap) {
      cap.textContent = storageFreeBytes !== null
        ? "可用 " + formatBytes(storageFreeBytes) + " 空间"
        : "—";
    }

    segBar.textContent = "";
    legend.textContent = "";

    /* 存储条按体积降序；图例同样降序，颜色跟游戏绑定。 */
    var segments = rows.filter(function (row) { return row.bytes > 0; })
      .sort(function (a, b) { return b.bytes - a.bytes; });
    segments.forEach(function (row) {
      var pct = total > 0 ? (row.bytes / total) * 100 : 0;
      var seg = document.createElement("button");
      seg.type = "button";
      seg.className = "seg";
      seg.dataset.game = row.gameId;
      seg.setAttribute("aria-label",
        row.name + " 存储占用，" + formatGb(row.bytes) + " GB，" + pct.toFixed(1) + "%");
      seg.style.setProperty("--w", pct.toFixed(3) + "%");
      segBar.appendChild(seg);
    });

    rows.slice().sort(function (a, b) { return b.bytes - a.bytes; }).forEach(function (row) {
      var pct = total > 0 && row.bytes > 0 ? (row.bytes / total) * 100 : null;
      var item = document.createElement("li");
      item.className = "legend-item";
      item.dataset.game = row.gameId;
      item.tabIndex = 0;
      item.setAttribute("aria-label",
        row.name + (row.bytes > 0 ? "，" + formatGb(row.bytes) + " GB，" + pct.toFixed(1) + "%" : "，无占用"));

      var dot = document.createElement("span");
      dot.className = "dot";
      dot.dataset.game = row.gameId;
      dot.setAttribute("aria-hidden", "true");

      var name = document.createElement("span");
      name.className = "legend-name";
      name.textContent = row.name;

      var size = document.createElement("span");
      size.className = "legend-size od-nowrap";
      size.textContent = row.bytes > 0 ? formatGb(row.bytes) + " GB" : "—";

      var percent = document.createElement("span");
      percent.className = "legend-pct od-nowrap";
      percent.textContent = pct === null ? "—" : pct.toFixed(1) + "%";

      item.appendChild(dot);
      item.appendChild(name);
      item.appendChild(size);
      item.appendChild(percent);
      legend.appendChild(item);
    });

    bindStorageItems();
  }

  function renderSummary(games) {
    var summary = $("#librarySummary");
    var available = (games || []).filter(function (game) { return game && game.available; });
    var totalCards = gameCards().length;
    if (!totalCards) {
      summary.textContent = "还没有安装游戏插件";
      return;
    }
    if (!available.length) {
      summary.textContent = totalCards + " 款游戏";
      return;
    }

    var total = 0;
    var latest = "";
    available.forEach(function (game) {
      if (typeof game.bytes === "number") total += game.bytes;
      if (game.updatedAt && game.updatedAt > latest) latest = game.updatedAt;
    });

    summary.textContent = totalCards + " 款游戏 · " + formatGb(total) + " GB" +
      (latest ? " · 最近更新 " + shortDate(latest) : "");
  }

  function loadStats() {
    statsLoaded = false;
    statsLoadFailed = false;
    syncStorageUninstallEntry();
    return fetch("/stats.json", { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) throw new Error("stats " + response.status);
        return response.json();
      })
      .then(function (doc) {
        var games = doc && Array.isArray(doc.games) ? doc.games : [];
        var byId = {};
        games.forEach(function (game) {
          if (game && game.id) byId[game.id] = game;
        });
        statsById = byId;
        statsLoaded = true;
        statsLoadFailed = false;
        syncStorageUninstallEntry();

        gameCards().forEach(function (card) {
          var stats = byId[card.dataset.gameId];
          if (card.dataset.gameError) {
            renderGapFlag(card, stats);
            syncUninstallEntry(card, null);
            return;
          }
          if (!stats || !stats.available) {
            renderCard(card, null, 0, "");
            // 不可用也要把 stats 传下去：未安装（installed=false）要在卡片上显式标出来。
            renderGapFlag(card, stats);
            syncUninstallEntry(card, null);
            return;
          }
          renderCard(card, null, stats.bytes || 0, stats.updatedAt || "");
          renderGapFlag(card, stats);
          syncUninstallEntry(card, stats);
          loadContent(card, stats);
        });

        renderStorage(games);
        renderSummary(games);
        renderGameSummary();
        renderGameNavs();
      })
      .catch(function () {
        statsById = {};
        statsLoaded = true;
        statsLoadFailed = true;
        syncStorageUninstallEntry();
        gameCards().forEach(function (card) {
          renderCard(card, null, 0, "");
          renderGapFlag(card, null);
          syncUninstallEntry(card, null);
        });
        renderStorage([]);
        renderSummary([]);
        renderGameSummary();
      });
  }

  renderStorage([]);
  readSessionLocal().then(function (isLocal) {
    if (!isLocal) return;
    updateCenter = createUpdateCenter({
      fetchImpl: window.fetch.bind(window),
      isLocal: readSessionLocal,
      toast: toast,
      lockBody: lockBody
    });
    loadPanelInfo();
    loadLocation();
    loadTasks();
  });
  readSessionLocal().then(function (isLocal) {
    if (isLocal) loadCleanupJob();
  });

  homepageRegistryReady = loadRegistry().then(function (registry) {
    catalogById = catalogMap(registry);
    registryById = Object.create(null);
    registry.games.forEach(function (game) { registryById[game.id] = game; });
    syncCards(registry.games);
    ensureCards(registry.games);
    gameCards().forEach(function (card) { renderCard(card, null, 0, ""); });
    refreshImportGames();
    sortCards();
    applyFilter();
    renderGameNavs();
    applyRoute();
    loadStats().then(function () {
      sortCards();
      applyFilter();
    });
  }).catch(function () {
    refreshImportGames();
    renderGameNavs();
    applyRoute();
    loadStats().then(function () {
      sortCards();
      applyFilter();
    });
  });
})();
