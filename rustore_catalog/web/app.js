const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString("ru-RU"));
const fmtShort = (n) => {
  if (n === null || n === undefined) return "—";
  n = Number(n);
  if (n >= 1e9) return (n / 1e9).toFixed(1).replace(".0", "") + " млрд";
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(".0", "") + " млн";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(".0", "") + " тыс";
  return String(n);
};
const fmtDate = (s) => (s ? new Date(s).toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" }) : "—");
const api = async (path) => {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
};

const state = { categories: [], catNames: {}, offset: 0, limit: 50 };

// ---------- вкладки ----------
function showTab(name) {
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${name}`));
  if (location.hash.slice(1).split("?")[0] !== name) history.replaceState(null, "", `#${name}`);
  ({ overview: loadOverview, games: loadGames, categories: loadCategories, tags: loadTags, runs: loadRuns })[name]?.();
}
document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------- столбики ----------
function bars(el, rows, { label, value, display = fmt, onClick } = {}) {
  if (!rows.length) { el.innerHTML = `<div class="empty">Нет данных</div>`; return; }
  const max = Math.max(...rows.map((r) => Number(value(r)) || 0), 1);
  el.innerHTML = rows.map((r, i) => `
    <div class="bar-row ${onClick ? "click" : ""}" data-i="${i}" title="${esc(label(r))}: ${esc(fmt(value(r)))}">
      <div class="bar-label">${esc(label(r))}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${(100 * (Number(value(r)) || 0)) / max}%"></div></div>
      <div class="bar-val">${esc(display(value(r)))}</div>
    </div>`).join("");
  if (onClick) el.querySelectorAll(".bar-row").forEach((row) => row.addEventListener("click", () => onClick(rows[row.dataset.i])));
}

// ---------- справочники ----------
async function loadDictionaries() {
  state.categories = await api("/api/categories");
  state.catNames = Object.fromEntries(state.categories.map((c) => [c.id, c.name || c.id]));
  const opts = state.categories.filter((c) => c.games > 0).sort((a, b) => (a.name || a.id).localeCompare(b.name || b.id, "ru"))
    .map((c) => `<option value="${esc(c.id)}">${esc(c.name || c.id)} (${c.games})</option>`).join("");
  $("#filters [name=category]").innerHTML = `<option value="">Все жанры</option>` + opts;
  $("#tags-cat").innerHTML = `<option value="">Все жанры</option>` + opts;
  const tags = await api("/api/tags?limit=5000");
  $("#filters [name=tag]").innerHTML = `<option value="">Все тематики</option>` +
    tags.sort((a, b) => a.label.localeCompare(b.label, "ru")).map((t) => `<option value="${t.id}">${esc(t.label)} (${t.games})</option>`).join("");
}

// ---------- обзор ----------
async function loadOverview() {
  const [s, cats, tags] = await Promise.all([api("/api/stats"), api("/api/categories"), api("/api/tags?limit=40")]);
  const t = s.totals;
  $("#kpis").innerHTML = [
    [fmt(t.games), "игр в базе"],
    [fmt(t.categories), "жанров"],
    [fmt(t.tags), "тематик"],
    [fmt(t.companies), "разработчиков"],
    [fmtShort(t.monthly_downloads), "скачиваний за месяц"],
    [fmtDate(t.last_update), "последнее обновление"],
  ].map(([v, l]) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
  const used = cats.filter((c) => c.games > 0);
  const toGames = (patch) => { setFilters(patch); showTab("games"); };
  bars($("#chart-cats"), [...used].sort((a, b) => b.games - a.games), { label: (r) => r.name || r.id, value: (r) => r.games, onClick: (r) => toGames({ category: r.id }) });
  bars($("#chart-cats-dl"), [...used].sort((a, b) => b.monthly_downloads - a.monthly_downloads), { label: (r) => r.name || r.id, value: (r) => r.monthly_downloads, display: fmtShort, onClick: (r) => toGames({ category: r.id }) });
  bars($("#chart-buckets"), s.downloads_buckets, { label: (r) => r.downloads_text, value: (r) => r.games });
  bars($("#chart-ratings"), s.rating_bins, { label: (r) => (Number(r.bin) >= 5 ? "5.0" : `${Number(r.bin).toFixed(1)}–${(Number(r.bin) + 0.5).toFixed(1)}`), value: (r) => r.games });
  bars($("#chart-tags"), tags, { label: (r) => r.label, value: (r) => r.games, onClick: (r) => toGames({ tag: r.id }) });
}

// ---------- игры ----------
const form = $("#filters");
function filterParams() {
  const p = new URLSearchParams();
  new FormData(form).forEach((v, k) => { if (v !== "") p.append(k, v); });
  return p;
}
function setFilters(patch) {
  form.reset();
  for (const [k, v] of Object.entries(patch)) if (form.elements[k]) form.elements[k].value = v;
  state.offset = 0;
}
let debounce;
form.addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(() => { state.offset = 0; loadGames(); }, 250); });
form.addEventListener("submit", (e) => e.preventDefault());
$("#reset").addEventListener("click", () => { setFilters({}); loadGames(); });

async function loadGames() {
  const p = filterParams();
  $("#export").href = `/api/games.csv?${p}`;
  p.set("limit", state.limit); p.set("offset", state.offset);
  const data = await api(`/api/games?${p}`);
  $("#games-total").textContent = `Найдено: ${fmt(data.total)}`;
  const page = Math.floor(state.offset / state.limit) + 1, pages = Math.max(1, Math.ceil(data.total / state.limit));
  $("#pager").innerHTML = `<button id="prev" ${page <= 1 ? "disabled" : ""}>‹</button> ${page} / ${pages} <button id="next" ${page >= pages ? "disabled" : ""}>›</button>`;
  $("#prev").onclick = () => { state.offset -= state.limit; loadGames(); };
  $("#next").onclick = () => { state.offset += state.limit; loadGames(); };
  const tbody = $("#games-table tbody");
  if (!data.items.length) { tbody.innerHTML = `<tr><td colspan="9" class="empty">Ничего не найдено</td></tr>`; return; }
  tbody.innerHTML = data.items.map((g) => `
    <tr class="click" data-pkg="${esc(g.package_name)}">
      <td class="icon">${g.icon_url ? `<img loading="lazy" src="${esc(g.icon_url)}" alt="">` : ""}</td>
      <td><div class="game-name">${esc(g.name)}</div><div class="sub">${esc(g.company_name || "")} · ${esc(g.package_name)}</div></td>
      <td>${(g.categories || []).map((c) => `<span class="chip cat">${esc(state.catNames[c] || c)}</span>`).join("")}</td>
      <td>${(g.tags || []).map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</td>
      <td class="num">${g.rating_avg ?? "—"}</td>
      <td class="num">${fmt(g.rating_votes)}</td>
      <td class="num">${esc(g.downloads_text || "—")}</td>
      <td class="num">${fmt(g.monthly_downloads)}</td>
      <td class="num">${fmt(g.weekly_downloads)}</td>
    </tr>`).join("");
  tbody.querySelectorAll("tr.click").forEach((tr) => tr.addEventListener("click", () => openGame(tr.dataset.pkg)));
}

// ---------- карточка ----------
async function openGame(pkg) {
  const g = await api(`/api/games/${encodeURIComponent(pkg)}`);
  const kpi = (v, l) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`;
  $("#drawer-body").innerHTML = `
    <div class="d-head">
      ${g.icon_url ? `<img src="${esc(g.icon_url)}" alt="">` : ""}
      <div><h1>${esc(g.name)}</h1>
        <div class="sub">${esc(g.company_name || "")}</div>
        <div><a href="${esc(g.url)}" target="_blank" rel="noopener">Открыть в RuStore</a></div></div>
    </div>
    <div>${(g.categories || []).map((c) => `<span class="chip cat">${esc(state.catNames[c] || c)}</span>`).join("")}
      ${(g.tags || []).map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</div>
    <div class="d-grid">
      ${kpi(g.rating_avg ?? "—", "рейтинг")}
      ${kpi(fmt(g.rating_votes), "оценок")}
      ${kpi(g.downloads_text || "—", "скачиваний")}
      ${kpi(fmt(g.monthly_downloads), "за месяц")}
      ${kpi(fmt(g.weekly_downloads), "за неделю")}
      ${(() => { const best = [...g.rankings].sort((a, b) => a.position - b.position)[0];
        return kpi(best ? `№ ${best.position}` : "—", best ? `в популярных: ${best.category_name || best.category_id}` : "место в популярных"); })()}
    </div>
    ${g.screenshots?.length ? `<div class="shots">${g.screenshots.map((s) => `<img loading="lazy" src="${esc(s.url)}" alt="">`).join("")}</div>` : ""}
    <h3>Кратко</h3><div>${esc(g.short_description || "—")}</div>
    <h3>Описание</h3><div class="desc">${esc(g.full_description || "—")}</div>
    ${g.whats_new ? `<h3>Что нового</h3><div class="desc">${esc(g.whats_new)}</div>` : ""}
    <h3>Параметры</h3>
    <dl class="props">
      <dt>Пакет</dt><dd>${esc(g.package_name)}</dd>
      <dt>Версия</dt><dd>${esc(g.version_name || "—")}</dd>
      <dt>Обновлено</dt><dd>${fmtDate(g.app_updated_at)}</dd>
      <dt>Цена</dt><dd>${Number(g.price) ? fmt(g.price) + " ₽" : "Бесплатно"}</dd>
      <dt>Возраст</dt><dd>${esc(g.age_rating || "—")}</dd>
      <dt>Размер</dt><dd>${g.file_size ? (g.file_size / 1048576).toFixed(0) + " МБ" : "—"}</dd>
      <dt>Android от</dt><dd>${esc(g.min_android || "—")}</dd>
      <dt>Видео</dt><dd>${g.video_url ? `<a href="${esc(g.video_url)}" target="_blank" rel="noopener">${esc(g.video_url)}</a>` : "—"}</dd>
      <dt>Метки RuStore</dt><dd>${(g.labels || []).map((l) => esc(l.name)).join(", ") || "—"}</dd>
      <dt>Места в жанрах</dt><dd>${g.rankings.map((r) => `${esc(r.category_name || r.category_id)}: ${r.position}`).join("; ") || "—"}</dd>
      <dt>Впервые в базе</dt><dd>${fmtDate(g.first_seen_at)}</dd>
      <dt>Карточка собрана</dt><dd>${fmtDate(g.detail_fetched_at)}</dd>
    </dl>
    <h3>История метрик</h3>
    <table class="data"><thead><tr><th>Дата</th><th class="num">Рейтинг</th><th class="num">Оценок</th><th class="num">Скачиваний</th><th class="num">За месяц</th><th class="num">За неделю</th></tr></thead>
    <tbody>${g.history.map((h) => `<tr><td>${fmtDate(h.captured_at)}</td><td class="num">${h.rating_avg ?? "—"}</td><td class="num">${fmt(h.rating_votes)}</td><td class="num">${esc(h.downloads_text || "—")}</td><td class="num">${fmt(h.monthly_downloads)}</td><td class="num">${fmt(h.weekly_downloads)}</td></tr>`).join("")}</tbody></table>`;
  $("#drawer").hidden = false; $("#backdrop").hidden = false;
  $("#drawer").scrollTop = 0;
}
const closeDrawer = () => { $("#drawer").hidden = true; $("#backdrop").hidden = true; };
$("#drawer-close").addEventListener("click", closeDrawer);
$("#backdrop").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

// ---------- жанры ----------
async function loadCategories() {
  const rows = await api("/api/categories");
  $("#cats-table tbody").innerHTML = rows.map((c) => `
    <tr class="click" data-id="${esc(c.id)}"><td>${esc(c.name || c.id)}</td><td class="sub">${esc(c.id)}</td>
    <td class="num">${fmt(c.games)}</td><td class="num">${fmt(c.as_main)}</td><td class="num">${fmt(c.total_on_rustore)}</td>
    <td class="num">${c.avg_rating ?? "—"}</td><td class="num">${fmt(c.votes)}</td><td class="num">${fmt(c.monthly_downloads)}</td></tr>`).join("");
  $("#cats-table tbody").querySelectorAll("tr").forEach((tr) => tr.addEventListener("click", () => { setFilters({ category: tr.dataset.id }); showTab("games"); }));
}

// ---------- тематики ----------
$("#tags-cat").addEventListener("change", loadTags);
async function loadTags() {
  const cat = $("#tags-cat").value;
  const rows = await api(`/api/tags?limit=5000${cat ? `&category=${encodeURIComponent(cat)}` : ""}`);
  $("#tags-count").textContent = `Тематик: ${rows.length}`;
  $("#tags-table tbody").innerHTML = rows.map((t) => `
    <tr class="click" data-id="${t.id}"><td>${esc(t.label)}</td><td class="num">${fmt(t.games)}</td>
    <td class="num">${t.avg_rating ?? "—"}</td><td class="num">${fmt(t.monthly_downloads)}</td></tr>`).join("");
  $("#tags-table tbody").querySelectorAll("tr").forEach((tr) => tr.addEventListener("click", () => { setFilters({ tag: tr.dataset.id, category: cat }); showTab("games"); }));
}

// ---------- запуски ----------
async function loadRuns() {
  const rows = await api("/api/runs");
  const prog = (p) => Object.entries(p).map(([k, v]) => `<b>${esc(k)}</b>: ${Object.entries(v).map(([s, n]) => `${esc(s)} ${fmt(n)}`).join(", ")}`).join("<br>");
  $("#runs-table tbody").innerHTML = rows.map((r) => `
    <tr><td>${r.id}</td><td>${esc(r.status)}</td><td>${fmtDate(r.started_at)}</td><td>${fmtDate(r.finished_at)}</td>
    <td>${r.max_pages === 0 ? "все" : esc(r.max_pages)}</td><td>${prog(r.progress)}</td></tr>`).join("");
}

// ---------- старт ----------
(async () => {
  await loadDictionaries();
  const tab = location.hash.slice(1) || "overview";
  showTab(["overview", "games", "categories", "tags", "runs"].includes(tab) ? tab : "overview");
})();
