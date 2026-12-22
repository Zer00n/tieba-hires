/* hires 吧本地音乐库 · 前端逻辑（零依赖，原生 JS） */
"use strict";

const $ = (s) => document.querySelector(s);
const grid = $("#grid"), skeletons = $("#skeletons"), empty = $("#empty");
const pager = $("#pager"), resultInfo = $("#resultInfo"), exportBtn = $("#exportBtn");

const state = { q: "", artist: "", singer_type: "", region: "", period: "", fav: false, read: "", sort: "new", page: 1 };
const TYPE_CHIPS  = ["", "男歌手", "女歌手", "组合", "未知"];
const REGION_CHIPS = ["", "内地", "港澳台", "日韩", "欧美", "其他", "未知"];
const PERIOD_CHIPS = [["", "全部"], ["7", "7天"], ["30", "30天"], ["90", "90天"], ["180", "180天"]];
const BADGE_CLASS = { "男歌手": "t-m", "女歌手": "t-f", "组合": "t-g", "未知": "t-n" };

/* ---------- 工具 ---------- */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hueOf = (tid) => (Number(tid) * 137) % 360;

function params(extra = {}) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries({ ...state, ...extra }))
    if (v !== "" && v !== false && v != null) p.set(k, v === true ? "1" : v);
  return p;
}

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

/* ---------- 主题 ---------- */
const themeBtn = $("#themeBtn");
function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  themeBtn.textContent = t === "dark" ? "🌙" : "☀️";
  localStorage.setItem("hires-theme", t);
}
applyTheme(localStorage.getItem("hires-theme") || "dark");
themeBtn.addEventListener("click", () =>
  applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));

/* ---------- 筛选 chips ---------- */
function buildChips(el, items, key, labels) {
  el.innerHTML = items.map((v) => {
    const label = labels ? labels.get(v) : v || "全部";
    return `<button class="chip${state[key] === v ? " active" : ""}"
      data-v="${esc(v)}">${esc(label)}</button>`;
  }).join("");
  el.addEventListener("click", (e) => {
    const btn = e.target.closest(".chip");
    if (!btn) return;
    state[key] = btn.dataset.v;
    state.page = 1;
    el.querySelectorAll(".chip").forEach((c) =>
      c.classList.toggle("active", c.dataset.v === btn.dataset.v));
    load();
  });
}
buildChips($("#chipsType"), TYPE_CHIPS, "singer_type");
buildChips($("#chipsRegion"), REGION_CHIPS, "region");
buildChips($("#chipsPeriod"), PERIOD_CHIPS.map((x) => x[0]), "period",
  new Map(PERIOD_CHIPS));

const favToggle = $("#favToggle");
favToggle.addEventListener("click", () => {
  state.fav = !state.fav;
  state.page = 1;
  favToggle.classList.toggle("active", state.fav);
  load();
});

/* 只看未读（已读状态存数据库，刷新、换浏览器都保留） */
const unreadToggle = $("#unreadToggle");
unreadToggle.addEventListener("click", () => {
  const on = state.read !== "0";
  state.read = on ? "0" : "";
  state.page = 1;
  unreadToggle.classList.toggle("active", on);
  load();
});

/* 按艺人筛选：点卡片、详情或排行里的艺人名都会触发 */
const artistClear = $("#artistClear"), stArtists = $("#stArtists");
function setArtist(name) {
  state.artist = name;
  state.page = 1;
  artistClear.hidden = !name;
  artistClear.textContent = name ? `艺人：${name} ✕` : "";
  paintArtists();
  load();
}
function paintArtists() {
  stArtists.querySelectorAll(".chip").forEach((c) =>
    c.classList.toggle("active", c.dataset.artist === state.artist));
}
artistClear.addEventListener("click", () => setArtist(""));
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-artist]");
  if (!btn) return;
  closeDrawer();
  setArtist(btn.dataset.artist === state.artist ? "" : btn.dataset.artist);
});

/* 排序（导出 CSV 用同样的顺序） */
const sortSel = $("#sortSel");
sortSel.value = state.sort;  // 浏览器刷新时可能保留上次的选项，这里对齐
sortSel.addEventListener("change", () => {
  state.sort = sortSel.value;
  state.page = 1;
  load();
});

/* ---------- 搜索 ---------- */
const qInput = $("#q"), clearBtn = $("#clearBtn");
let timer;
qInput.addEventListener("input", () => {
  clearBtn.hidden = !qInput.value;
  clearTimeout(timer);
  timer = setTimeout(() => { state.q = qInput.value.trim(); state.page = 1; load(); }, 320);
});
clearBtn.addEventListener("click", () => {
  qInput.value = ""; state.q = ""; state.page = 1;
  clearBtn.hidden = true; qInput.focus(); load();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "/" && document.activeElement !== qInput) { e.preventDefault(); qInput.focus(); }
  if (e.key === "Escape") { closeDrawer(); togglePanel(false); }
  if (e.key.toLowerCase() === "t" && !e.metaKey && !e.ctrlKey &&
      !["INPUT", "SELECT"].includes(document.activeElement.tagName))
    themeBtn.click();
});

/* ---------- 统计 ---------- */
async function loadStats() {
  try {
    const s = await getJSON("/api/stats");
    $("#emptyTitle").textContent = s.total ? "没有找到匹配的帖子" : "还没有数据";
    $("#emptyHint").textContent = s.total
      ? "换个关键词，或放宽筛选条件试试" : "点右上角的“更新”开始第一次抓取";
    $("#stTotal").textContent = s.total;
    $("#stFav").textContent = s.fav;
    $("#stRead").textContent = s.read ?? 0;
    $("#stImgs").textContent = s.with_images;
    $("#stUnknown").textContent = s.unknown;
    const regions = s.by_region || {};
    const max = Math.max(1, ...Object.values(regions));
    $("#stDist").innerHTML = Object.entries(regions).slice(0, 6).map(([name, n]) => `
      <div class="dist-row">
        <span class="dist-name">${esc(name)}</span>
        <div class="dist-bar"><div class="dist-fill" style="width:${(n / max * 100).toFixed(1)}%"></div></div>
        <span class="dist-val">${n}</span>
      </div>`).join("");
    const artists = s.top_artists || [];
    $("#artistCard").hidden = !artists.length;
    stArtists.innerHTML = artists.map(([name, n]) =>
      `<button class="chip" data-artist="${esc(name)}">${esc(name)}<span class="n">${n}</span></button>`
    ).join("");
    paintArtists();
  } catch (e) { console.error("stats", e); }
}

/* ---------- 列表 ---------- */
let loadSeq = 0;
async function load() {
  const seq = ++loadSeq;
  skeletons.style.display = "grid";
  grid.innerHTML = ""; empty.hidden = true; pager.innerHTML = "";
  exportBtn.href = "/export?" + params().toString();
  try {
    const data = await getJSON("/api/posts?" + params().toString());
    if (seq !== loadSeq) return;  // 过期响应丢弃
    skeletons.style.display = "none";
    render(data);
  } catch (e) {
    skeletons.style.display = "none";
    resultInfo.textContent = "加载失败：" + e.message;
  }
}

const placeholder = (tid, title) => `<div class="ph" style="background:linear-gradient(135deg,
  hsl(${hueOf(tid)} 60% 42%), hsl(${(hueOf(tid) + 60) % 360} 60% 30%))">
  ${esc((title || "?").trim().charAt(0))}</div>`;
const artistBadge = (name) => name
  ? `<button class="badge" data-artist="${esc(name)}" title="只看 ${esc(name)}">${esc(name)}</button>` : "";

/* 封面加载失败：小图失败先换原图，原图也失败再换渐变占位 */
grid.addEventListener("error", (e) => {
  const img = e.target;
  if (img.tagName !== "IMG") return;
  if (img.dataset.full) {
    img.src = img.dataset.full;
    delete img.dataset.full;
  } else {
    const card = img.closest(".card");
    img.outerHTML = placeholder(card.dataset.tid, card.querySelector(".card-title").textContent);
  }
}, true);

function render(data) {
  resultInfo.textContent =
    `共 ${data.total} 条结果 · 第 ${data.page} / ${Math.max(data.pages, 1)} 页`;
  if (!data.rows.length) { empty.hidden = false; return; }

  grid.innerHTML = data.rows.map((r, i) => `
    <article class="card${r.is_read ? " read" : ""}" data-tid="${r.tid}" style="animation-delay:${Math.min(i * 35, 350)}ms">
      <button class="fav-star${r.fav ? " on" : ""}" data-fav="${r.tid}"
        title="收藏">★</button>
      <div class="cover">
        ${r.thumb
          ? `<img loading="lazy" src="/img?src=${encodeURIComponent(r.thumb)}" alt=""
             ${r.first_img && r.first_img !== r.thumb
               ? `data-full="/img?src=${encodeURIComponent(r.first_img)}"` : ""}>`
          : placeholder(r.tid, r.title)}
        <div class="badges">
          <span class="badge ${BADGE_CLASS[r.singer_type] || "t-n"}">${esc(r.singer_type)}</span>
          <span class="badge">${esc(r.region)}</span>
          ${artistBadge(r.artist)}
        </div>
        ${r.is_read ? `<span class="read-flag">✓ 已读</span>` : ""}
      </div>
      <div class="card-body">
        <div class="card-title"><a href="${esc(r.url)}" target="_blank"
          rel="noopener">${esc(r.title)}</a></div>
        <div class="card-snippet">${esc(r.snippet) || "（无正文摘要）"}</div>
        <div class="card-meta">
          <span class="author">${esc(r.author || "匿名")}</span>
          <span>${state.sort === "reply" && r.last_time
            ? "回复于 " + esc(r.last_time_str) : esc(r.time_str)}</span>
          <span class="counts">${r.reply_num != null ? `💬 ${r.reply_num}` : ""}
            ${r.img_count ? `🖼 ${r.img_count}` : ""}</span>
        </div>
      </div>
    </article>`).join("");

  renderPager(data);
}

function renderPager(data) {
  const { page, pages } = data;
  if (pages <= 1) return;
  const btn = (label, p, cls = "", disabled = false) =>
    `<button class="${cls}" data-p="${p}" ${disabled ? "disabled" : ""}>${label}</button>`;
  let html = btn("‹", page - 1, "", page === 1);
  const win = 2;
  for (let p = 1; p <= pages; p++) {
    if (p === 1 || p === pages || Math.abs(p - page) <= win)
      html += btn(p, p, p === page ? "cur" : "");
    else if (Math.abs(p - page) === win + 1) html += `<span class="dots">…</span>`;
  }
  html += btn("›", page + 1, "", page === pages);
  pager.innerHTML = html;
}
pager.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-p]");
  if (!b || b.disabled) return;
  state.page = Number(b.dataset.p);
  load();
  window.scrollTo({ top: 0, behavior: "smooth" });
});

/* ---------- 收藏 ---------- */
grid.addEventListener("click", async (e) => {
  const star = e.target.closest(".fav-star");
  if (!star) return;
  e.stopPropagation();
  const tid = star.dataset.fav;
  try {
    const r = await fetch(`/api/fav/${tid}`, { method: "POST" });
    const d = await r.json();
    star.classList.toggle("on", d.fav);
    loadStats();
  } catch (err) { console.error(err); }
});

/* ---------- 已读标记（存数据库，跨刷新/浏览器保留） ---------- */
function paintRead(tid) {
  const card = grid.querySelector(`.card[data-tid="${tid}"]`);
  if (!card || card.classList.contains("read")) return;
  card.classList.add("read");
  const cover = card.querySelector(".cover");
  if (cover && !cover.querySelector(".read-flag")) {
    const flag = document.createElement("span");
    flag.className = "read-flag";
    flag.textContent = "✓ 已读";
    cover.appendChild(flag);
  }
}
async function markRead(tid) {
  if (!tid) return;
  try {
    const d = await (await fetch(`/api/read/${tid}`, { method: "POST" })).json();
    if (d.read) { paintRead(tid); loadStats(); }
  } catch (e) { console.error("read", e); }
}

/* ---------- 详情抽屉 ---------- */
const drawer = $("#drawer"), overlay = $("#overlay"), drawerBody = $("#drawerBody");
let closeTimer;
function closeDrawer() {
  drawer.classList.remove("show");
  overlay.classList.remove("show");
  clearTimeout(closeTimer);
  closeTimer = setTimeout(() => { drawer.hidden = true; overlay.hidden = true; }, 380);
}
async function openDrawer(tid) {
  clearTimeout(closeTimer); // 上一张还在收起时又打开，取消它的隐藏动作
  markRead(tid);            // 打开详情即视为已读
  overlay.hidden = false; drawer.hidden = false;
  requestAnimationFrame(() => {
    drawer.classList.add("show"); overlay.classList.add("show");
  });
  drawerBody.innerHTML = `<div class="content">加载中…</div>`;
  try {
    const r = await getJSON(`/api/post/${tid}`);
    drawerBody.innerHTML = `
      <h2><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)}</a></h2>
      <div class="meta">
        <span class="badge ${BADGE_CLASS[r.singer_type] || "t-n"}">${esc(r.singer_type)}</span>
        <span class="badge">${esc(r.region)}</span>
        ${artistBadge(r.artist)}
      </div>
      <div class="meta-line">${esc(r.author || "匿名")} · ${esc(r.time_str)} ·
        ${r.img_count} 张图片</div>
      <div class="content">${esc(r.content) || "（无正文）"}</div>
      ${r.has_detail ? "" : `<div class="section-title">以上来自帖子列表，${
        r.detail_fails >= 3 ? "原帖可能已被删除" : "完整内容将在下次抓取时补全"}</div>`}
      ${r.lz_replies ? `<div class="section-title">楼主后续回复（前 30 楼内）</div>
        <div class="content">${esc(r.lz_replies)}</div>` : ""}
      ${r.images.length ? `<div class="gallery">` + r.images.map((src) =>
        `<img loading="lazy" src="/img?src=${encodeURIComponent(src)}" alt="">`).join("")
        + `</div>` : ""}
      <div class="actions">
        <a class="primary" href="${esc(r.url)}" target="_blank" rel="noopener">
          ↗ 在贴吧打开原帖</a>
        <button class="secondary${r.fav ? " faved" : ""}" id="drawerFav">
          ${r.fav ? "★ 已收藏" : "☆ 收藏"}</button>
      </div>`;
    const favBtn = $("#drawerFav");  // 先存引用：await 之后 ev.currentTarget 会变成 null
    favBtn.addEventListener("click", async () => {
      try {
        const d = await (await fetch(`/api/fav/${tid}`, { method: "POST" })).json();
        favBtn.classList.toggle("faved", d.fav);
        favBtn.textContent = d.fav ? "★ 已收藏" : "☆ 收藏";
        const star = grid.querySelector(`.fav-star[data-fav="${tid}"]`);
        if (star) star.classList.toggle("on", d.fav);
        loadStats();
      } catch (err) { console.error("fav", err); }
    });
  } catch (e) {
    drawerBody.innerHTML = `<div class="content">加载失败：${esc(e.message)}</div>`;
  }
}
grid.addEventListener("click", (e) => {
  const card = e.target.closest(".card");
  if (e.target.closest(".fav-star, [data-artist]")) return;
  if (e.target.closest("a")) {          // 直接点标题跳原帖也算打开过
    if (card) markRead(card.dataset.tid);
    return;
  }
  if (card) openDrawer(card.dataset.tid);
});
$("#drawerClose").addEventListener("click", closeDrawer);
overlay.addEventListener("click", closeDrawer);

/* ---------- 更新：在后台抓取，页面只显示进度 ---------- */
const updateBtn = $("#updateBtn"), updatePanel = $("#updatePanel"), newPosts = $("#newPosts");
let updateTimer, lastUpdate = {}, seenRun = null, seenNew = 0;

function togglePanel(open) {
  updatePanel.hidden = !open;
  updateBtn.setAttribute("aria-expanded", String(open));
}
updateBtn.addEventListener("click", () => {
  togglePanel(updatePanel.hidden);
  if (!updatePanel.hidden) pollUpdate();
});
document.addEventListener("click", (e) => {
  // 面板内容会重绘，被点的按钮可能已不在页面上，所以用事件路径判断
  if (!e.composedPath().includes($("#updateWrap"))) togglePanel(false);
});

function whenText(ts) {
  const d = new Date(ts * 1000), two = (n) => String(n).padStart(2, "0");
  const time = `${two(d.getHours())}:${two(d.getMinutes())}`;
  return d.toDateString() === new Date().toDateString()
    ? `今天 ${time}` : `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${time}`;
}

/* 运行中只更新文字和进度条，不重建按钮，免得正要点"停止"时按钮被换掉 */
function paintRunning(s) {
  if (!updatePanel.querySelector("[data-stop]"))
    updatePanel.innerHTML = `<p class="status"></p><div class="progress"><i></i></div><p class="hint"></p>
      <button class="choice" data-stop>停止<small>已抓到的内容会保留，下次接着抓</small></button>`;
  const detail = s.phase === "detail";
  let text = s.page ? `正在抓取帖子列表：第 ${s.page} 页，新增 ${s.new} 帖` : "正在连接贴吧…";
  let hint = "";
  if (detail) {
    text = `正在逐帖抓取：${s.done} / ${s.total}${s.fail ? `，失败 ${s.fail}` : ""}`;
    hint = `列表已抓完，新增 ${s.new} 帖，现在就能搜索。`;
    if (s.done >= 3) {
      const left = (s.now - s.phase_started_at) / s.done * (s.total - s.done);
      hint += left < 60 ? "剩余不到 1 分钟。" : `约剩 ${Math.round(left / 60)} 分钟。`;
    }
  }
  updatePanel.querySelector(".status").textContent = text;
  updatePanel.querySelector(".hint").textContent = hint + "可以继续浏览，关闭页面不影响抓取。";
  const bar = updatePanel.querySelector(".progress");
  bar.classList.toggle("unknown", !detail);
  bar.firstElementChild.style.width = detail && s.total ? `${(s.done / s.total * 100).toFixed(1)}%` : "";
}

function idleHtml(s) {
  let result = "";
  if (s.state === "done")
    result = `<p class="status">更新完成，${s.new ? `新增 ${s.new} 帖` : "没有新帖"}${
      s.fail ? `，${s.fail} 帖抓取失败，下次会重试` : ""}</p>`;
  if (s.state === "done" && s.limited)
    result += `<p class="bad">已达到单次新增上限，再更新一次可继续</p>`;
  if (s.state === "stopped") result = `<p class="status">已停止，新增 ${s.new || 0} 帖</p>`;
  if (s.state === "error")
    result = `<p class="bad">${esc(s.error || "更新失败")}</p>${
      s.new ? `<p class="status">已新增 ${s.new} 帖</p>` : ""}`;
  return `${result}<p>${s.last_update ? `上次更新列表：${whenText(s.last_update)}` : "还没有更新过"}</p>
    <button class="choice" data-mode="fast">快速更新<small>只抓帖子列表，通常几分钟内完成</small></button>
    <button class="choice" data-mode="full">完整更新<small>再逐帖抓取正文和楼主回复，每帖约 3 秒</small></button>`;
}

function applyUpdate(s) {
  const before = lastUpdate;
  lastUpdate = s;
  const running = s.state === "running";
  updateBtn.classList.toggle("running", running);
  updateBtn.textContent = !running ? "更新"
    : s.phase === "detail" && s.total ? `更新中 ${Math.floor(s.done / s.total * 100)}%` : "更新中…";
  if (running) paintRunning(s);
  else updatePanel.innerHTML = idleHtml(s);

  // 列表抓完后提示新帖，由用户决定何时刷新，不打断正在看的内容
  if (seenRun === null) seenNew = s.new || 0;       // 刚打开页面，列表里已包含这些帖子
  else if (seenRun !== s.started_at) seenNew = 0;   // 新的一次更新
  seenRun = s.started_at || 0;
  const listed = !running || s.phase === "detail";
  const fresh = listed ? (s.new || 0) - seenNew : 0;
  newPosts.hidden = fresh <= 0;
  newPosts.textContent = `新增 ${fresh} 帖，点击刷新`;
  if (fresh > 0 && !grid.children.length) showNewPosts();  // 列表是空的就直接显示

  const wasRunning = before.state === "running";
  if (wasRunning && (!running || before.phase !== s.phase)) loadStats();
  clearTimeout(updateTimer);
  if (running) updateTimer = setTimeout(pollUpdate, 1500);
}

async function pollUpdate() {
  try {
    applyUpdate(await getJSON("/api/update"));
  } catch (e) {
    clearTimeout(updateTimer);
    updatePanel.innerHTML =
      `<p class="bad">连不上本地服务，请确认 app.py 的窗口还开着</p>`;
    if (lastUpdate.state === "running") updateTimer = setTimeout(pollUpdate, 5000);
  }
}

updatePanel.addEventListener("click", async (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  btn.disabled = true;
  try {
    const stop = "stop" in btn.dataset;
    const r = await fetch(stop ? "/api/update/stop" : "/api/update", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: stop ? "{}" : JSON.stringify({ mode: btn.dataset.mode }),
    });
    applyUpdate(await r.json());
    if (stop) setTimeout(pollUpdate, 300);
  } catch (err) { pollUpdate(); }
});
function showNewPosts() {
  seenNew = lastUpdate.new || 0;
  newPosts.hidden = true;
  state.page = 1;
  load();
  loadStats();
}
newPosts.addEventListener("click", showNewPosts);

/* ---------- 启动 ---------- */
loadStats();
load();
pollUpdate();
