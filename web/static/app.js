// 내 주식 MVP 화면 (1단계: 관심종목 가격, 2단계: 조건 신호)
"use strict";

const $ = (sel) => document.querySelector(sel);

async function api(path, options = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (res.status === 401 && path !== "/api/login") {
    showLogin();
    throw new Error("로그인이 필요합니다.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `요청 실패 (${res.status})`);
  return data;
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---- 로그인 ----
function showLogin() {
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
  $("#pin").focus();
}
function showApp() {
  $("#login").classList.add("hidden");
  $("#app").classList.remove("hidden");
  route();
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#login-error").textContent = "";
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ pin: $("#pin").value }) });
    $("#pin").value = "";
    showApp();
  } catch (err) {
    $("#login-error").textContent = err.message;
  }
});

// ---- 숫자 표시 ----
function fmtPrice(v, cur) {
  if (v == null) return "-";
  return cur === "KRW"
    ? `${Math.round(v).toLocaleString("ko-KR")}원`
    : `$${Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
function fmtPct(v) {
  if (v == null) return "-";
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}
function dirClass(v) { return v > 0 ? "up" : v < 0 ? "down" : ""; }
function hhmm(iso) { return iso ? iso.slice(11, 16) : "-"; }
function mdate(iso) { return iso ? iso.slice(5, 10).replace("-", "/") : "-"; }

// 가격 아래 작은 글씨: 출처·기준
function sourceLine(it) {
  if (!it.ok) return `<span class="error">가격 못 가져옴: ${esc(it.error || "")}</span>`;
  const stale = it.stale ? `<span class="warn">이전 값 (새로 받기 실패)</span> · ` : "";
  return `${stale}${esc(it.source)} · ${mdate(it.quote.bar_date)} 봉 · ${hhmm(it.fetched_at)} 조회`;
}

let refreshTimer = null;
function scheduleRefresh(minutes, fn) {
  clearInterval(refreshTimer);
  refreshTimer = setInterval(() => { if (!document.hidden) fn(); }, minutes * 60_000);
}

const TABS = {
  watchlist: {
    title: "관심종목",
    render: () => `
      <div id="sessions" class="sessions"></div>
      <details class="card" id="add-card">
        <summary>종목 추가</summary>
        <form id="add-form" class="add-form">
          <input id="add-ticker" placeholder="종목코드 (예: 005930, AAPL)" autocomplete="off" autocapitalize="characters" required>
          <div class="two">
            <select id="add-market">
              <option value="AUTO">시장 자동</option><option value="KR">국내</option><option value="US">미국</option>
            </select>
            <input id="add-name" placeholder="이름 (비우면 자동)" maxlength="40">
          </div>
          <button type="submit" id="add-btn">추가</button>
          <p id="add-msg" class="error small" role="alert"></p>
        </form>
      </details>
      <div id="wl" class="card list"><p class="muted">불러오는 중…</p></div>
      <div class="toolbar">
        <span id="wl-note" class="muted small"></span>
        <button class="secondary small-btn" id="wl-refresh">지금 새로고침</button>
      </div>
      <p class="muted small">무료 공개 데이터라 실시간이 아니며 지연될 수 있어요. 장 상태는 공휴일을 반영하지 않아요.</p>`,
    after: async () => {
      const load = async (force = false) => {
        try {
          const d = await api(`/api/watchlist${force ? "?force=true" : ""}`);
          renderWatchlist(d);
          scheduleRefresh(d.refresh_minutes, () => load(false));
        } catch (err) {
          $("#wl").innerHTML = `<p class="error">${esc(err.message)}</p>`;
        }
      };
      $("#wl-refresh").addEventListener("click", async (e) => {
        e.target.disabled = true; await load(true); e.target.disabled = false;
      });
      $("#add-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        $("#add-msg").textContent = "";
        $("#add-btn").disabled = true;
        $("#add-btn").textContent = "가격 확인 중…";
        try {
          await api("/api/watchlist", { method: "POST", body: JSON.stringify({
            ticker: $("#add-ticker").value, market: $("#add-market").value, name: $("#add-name").value }) });
          $("#add-form").reset();
          await load(false);
        } catch (err) {
          $("#add-msg").textContent = err.message;
        } finally {
          $("#add-btn").disabled = false;
          $("#add-btn").textContent = "추가";
        }
      });
      await load(false);
    },
  },
  signals: {
    title: "신호",
    render: () => `
      <details class="card" id="rule-card">
        <summary>조건 추가</summary>
        <form id="rule-form" class="add-form">
          <select id="r-stock" required></select>
          <select id="r-type"></select>
          <div class="two">
            <input id="r-value" type="number" step="any" inputmode="decimal" placeholder="값">
            <input id="r-n" type="number" step="1" inputmode="numeric" placeholder="기간 N일">
          </div>
          <p id="r-hint" class="muted small"></p>
          <button type="submit" id="r-btn">조건 추가</button>
          <p id="r-msg" class="error small" role="alert"></p>
        </form>
      </details>
      <div class="card"><h2>내 조건</h2><div id="rules"><p class="muted">불러오는 중…</p></div></div>
      <div class="card"><h2>신호 기록</h2><div id="events"></div></div>
      <p class="muted small">신호는 내가 정한 조건이 맞았다는 표시일 뿐 매수·매도 추천이 아니에요.
        앱(검은 창)이 켜져 있는 동안 새로고침 주기마다 확인하고, 같은 조건은 하루(같은 날짜 봉)에 한 번만 기록해요.
        장중에는 오늘 값이 계속 바뀌어서 충족 여부가 바뀔 수 있어요.</p>`,
    after: async () => {
      const load = async () => {
        try {
          const d = await api("/api/signals");
          renderSignals(d);
          return d;
        } catch (err) {
          $("#rules").innerHTML = `<p class="error">${esc(err.message)}</p>`;
        }
      };
      const d = await load();
      if (!d) return;
      const sel = $("#r-stock");
      sel.innerHTML = d.stocks.length
        ? d.stocks.map((s) => `<option value="${s.market}/${esc(s.ticker)}">${esc(s.name)} (${esc(s.ticker)})</option>`).join("")
        : `<option value="">관심종목을 먼저 추가하세요</option>`;
      const pre = sessionStorage.getItem("rulePreset");
      if (pre) { sel.value = pre; sessionStorage.removeItem("rulePreset"); $("#rule-card").open = true; }
      $("#r-type").innerHTML = Object.entries(d.types).map(([k, t]) => `<option value="${k}">${esc(t.label)}</option>`).join("");
      const syncType = () => {
        const t = d.types[$("#r-type").value];
        $("#r-value").classList.toggle("hidden", !t.value);
        $("#r-value").placeholder = t.value || "";
        $("#r-n").classList.toggle("hidden", !t.n);
        if (t.n) { $("#r-n").placeholder = `기간 N일 (기본 ${t.n[0]})`; $("#r-n").min = t.n[1]; $("#r-n").max = t.n[2]; }
        $("#r-hint").textContent = t.n && t.value ? "" : t.n ? `N일 이동평균 (${t.n[1]}~${t.n[2]}일)` : "";
      };
      $("#r-type").addEventListener("change", syncType);
      syncType();
      $("#rule-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        $("#r-msg").textContent = "";
        const [market, ticker] = sel.value.split("/");
        if (!ticker) { $("#r-msg").textContent = "관심종목을 먼저 추가하세요."; return; }
        const num = (el) => (el.classList.contains("hidden") || el.value === "" ? null : Number(el.value));
        $("#r-btn").disabled = true;
        try {
          await api("/api/signals/rules", { method: "POST", body: JSON.stringify({
            ticker, market, type: $("#r-type").value, value: num($("#r-value")), n: num($("#r-n")) }) });
          $("#r-value").value = ""; $("#r-n").value = "";
          await load();
        } catch (err) { $("#r-msg").textContent = err.message; }
        finally { $("#r-btn").disabled = false; }
      });
      $("#rules").addEventListener("click", async (e) => {
        const btn = e.target.closest("button[data-act]");
        if (!btn) return;
        const id = btn.dataset.id;
        try {
          if (btn.dataset.act === "toggle") {
            await api(`/api/signals/rules/${id}`, { method: "PATCH", body: JSON.stringify({ enabled: btn.dataset.on !== "1" }) });
          } else if (btn.dataset.act === "del") {
            if (btn.dataset.confirm !== "1") { btn.dataset.confirm = "1"; btn.textContent = "한 번 더"; return; }
            await api(`/api/signals/rules/${id}`, { method: "DELETE" });
          }
          await load();
        } catch (err) { alertInline(err.message); }
      });
      api("/api/settings").then((s) => scheduleRefresh(s.refresh_minutes, load)).catch(() => {});
    },
  },
  orders: {
    title: "모의 주문",
    render: () => `
      <div class="card">
        <h2>모의 주문 기록</h2>
        <p class="muted">3단계에서 추가됩니다. 실제 주문 없이 기록만 남기고,
        현재가 기준 평가손익을 보여줍니다.</p>
      </div>`,
  },
  settings: {
    title: "설정",
    render: () => `
      <div class="card" id="server-card">
        <h2>연결 상태</h2>
        <div class="row"><span>서버</span><span id="s-health" class="muted">확인 중…</span></div>
        <div class="row"><span>서버 시각 (한국)</span><span id="s-time" class="muted">-</span></div>
        <div class="row"><span>앱 버전</span><span id="s-ver" class="muted">-</span></div>
      </div>
      <div class="card">
        <h2>기본값</h2>
        <div class="row"><span>가격 새로고침 주기</span>
          <select id="s-refresh" class="inline-select">
            ${[1, 2, 3, 5, 10].map((m) => `<option value="${m}">${m}분</option>`).join("")}
          </select></div>
        <div class="row"><span>모의 시작 자금</span><span id="s-capital" class="muted">-</span></div>
        <p class="muted small">주기가 짧을수록 최신 값에 가깝지만 데이터 출처에 요청이 많아져요. 모의 자금 변경은 3단계에서 추가됩니다.</p>
        <p id="s-msg" class="muted small"></p>
      </div>
      <button class="secondary" id="logout">로그아웃</button>`,
    after: async () => {
      $("#logout").addEventListener("click", async () => {
        await api("/api/logout", { method: "POST" });
        showLogin();
      });
      $("#s-refresh").addEventListener("change", async (e) => {
        try {
          await api(`/api/settings/refresh?minutes=${e.target.value}`, { method: "PUT" });
          $("#s-msg").textContent = "저장했어요.";
        } catch (err) { $("#s-msg").textContent = err.message; }
      });
      try {
        const h = await api("/api/health");
        $("#s-health").textContent = "정상";
        $("#s-time").textContent = h.time.replace("T", " ").slice(0, 19);
        $("#s-ver").textContent = h.version;
        const s = await api("/api/settings");
        $("#s-refresh").value = String(s.refresh_minutes);
        $("#s-capital").textContent = `${Number(s.mock_capital_krw).toLocaleString("ko-KR")}원`;
      } catch (err) {
        $("#s-health").textContent = err.message;
      }
    },
  },
};

// ---- 신호 표시 ----
const STATUS = { met: ["충족", "on"], not_met: ["미충족", ""], no_data: ["데이터 부족", "warnpill"], off: ["꺼짐", "offpill"] };
function ruleRow(r, withName = true) {
  const [label, cls] = STATUS[r.status] || ["-", ""];
  const src = r.fetched_at ? ` · ${hhmm(r.fetched_at)} 조회${r.stale ? " (이전 값)" : ""}` : "";
  return `
    <div class="rule">
      <div class="rule-top">
        <div>${withName ? `<b>${esc(r.name)}</b> ` : ""}<span class="muted small">${esc(r.ticker)}</span></div>
        <span class="pill ${cls}">${label}</span>
      </div>
      <div>${esc(r.text)}</div>
      <div class="muted small">${esc(r.detail || "")}${r.bar_date ? ` · ${mdate(r.bar_date)} 봉` : ""}${src}</div>
      ${withName ? `<div class="rule-actions">
        <button class="secondary small-btn" data-act="toggle" data-id="${r.id}" data-on="${r.enabled ? 1 : 0}">${r.enabled ? "끄기" : "켜기"}</button>
        <button class="secondary small-btn danger" data-act="del" data-id="${r.id}">삭제</button></div>` : ""}
    </div>`;
}
function renderSignals(d) {
  $("#rules").innerHTML = d.rules.length ? d.rules.map((r) => ruleRow(r)).join("")
    : `<p class="muted">아직 조건이 없어요. 위의 <b>조건 추가</b>에서 만들어 보세요.</p>`;
  if (!d.rules.length && d.stocks.length) $("#rule-card").open = true;
  $("#events").innerHTML = d.events.length ? d.events.map((e) => `
      <div class="row small"><div><b>${esc(e.name)}</b> ${esc(e.rule)}<div class="muted">${esc(e.detail)}</div></div>
        <span class="muted nowrap">${e.at.slice(5, 16).replace("T", " ")}</span></div>`).join("")
    : `<p class="muted small">아직 기록된 신호가 없어요.</p>`;
}
function alertInline(msg) {
  const el = document.createElement("p");
  el.className = "error small"; el.textContent = msg;
  $("#view").prepend(el);
  setTimeout(() => el.remove(), 4000);
}

function renderWatchlist(d) {
  $("#sessions").innerHTML = Object.values(d.sessions).map((s) =>
    `<span class="pill ${s.state === "open" ? "on" : ""}">${s.market === "KR" ? "국내" : "미국"} ${esc(s.label)}</span>`).join("");
  $("#wl-note").textContent = `${d.refresh_minutes}분마다 자동 새로고침`;
  if (!d.items.length) {
    $("#wl").innerHTML = `<p class="muted">관심종목이 없어요. 위의 <b>종목 추가</b>를 눌러 넣어 보세요.</p>`;
    $("#add-card").open = true;
    return;
  }
  $("#wl").innerHTML = d.items.map((it) => {
    const q = it.ok ? it.quote : null;
    return `
      <a class="item" href="#stock/${it.market}/${encodeURIComponent(it.ticker)}">
        <div class="item-main">
          <div><b>${esc(it.name)}</b> <span class="muted small">${esc(it.ticker)} · ${it.market === "KR" ? "국내" : "미국"}</span>
            ${it.signals_met ? `<span class="badge">신호 ${it.signals_met}</span>` : ""}</div>
          <div class="price-col">
            <b>${q ? fmtPrice(q.price, it.currency) : "-"}</b>
            <span class="${q ? dirClass(q.change) : ""}">${q ? fmtPct(q.change_pct) : ""}</span>
          </div>
        </div>
        <div class="muted small src">${sourceLine(it)}</div>
      </a>`;
  }).join("");
}

// ---- 종목 상세 ----
function chartSvg(bars, cur) {
  if (bars.length < 2) return `<p class="muted">차트를 그릴 데이터가 부족해요.</p>`;
  const W = 320, H = 140, P = 4;
  const closes = bars.map((b) => b.close);
  const min = Math.min(...closes), max = Math.max(...closes), span = max - min || 1;
  const pts = closes.map((c, i) =>
    `${(P + (i / (closes.length - 1)) * (W - 2 * P)).toFixed(1)},${(H - P - ((c - min) / span) * (H - 2 * P)).toFixed(1)}`).join(" ");
  const up = closes[closes.length - 1] >= closes[0];
  return `
    <svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="종가 차트">
      <polyline points="${pts}" fill="none" stroke="var(${up ? "--up" : "--down"})" stroke-width="2" stroke-linejoin="round"/>
    </svg>
    <div class="row small muted"><span>${mdate(bars[0].date)} ~ ${mdate(bars[bars.length - 1].date)} 종가</span>
      <span>최저 ${fmtPrice(min, cur)} · 최고 ${fmtPrice(max, cur)}</span></div>`;
}

async function renderStock(market, ticker) {
  $("#title").textContent = "종목 상세";
  $("#view").innerHTML = `<p class="muted">불러오는 중…</p>`;
  try {
    const d = await api(`/api/stocks/${market}/${encodeURIComponent(ticker)}`);
    const q = d.ok ? d.quote : null;
    const recent = d.bars.slice(-5).reverse();
    $("#title").textContent = d.name;
    $("#view").innerHTML = `
      <a href="#watchlist" class="back">‹ 관심종목</a>
      <div class="card">
        <div class="muted small">${esc(d.ticker)} · ${market === "KR" ? "국내" : "미국"} · ${esc(d.session.label)}</div>
        <div class="big">${q ? fmtPrice(q.price, d.currency) : "-"}
          <span class="${q ? dirClass(q.change) : ""}">${q ? `${fmtPct(q.change_pct)}` : ""}</span></div>
        <div class="muted small">${sourceLine(d)}</div>
      </div>
      <div class="card">${chartSvg(d.bars, d.currency)}</div>
      <div class="card">
        <h2>최근 5일</h2>
        ${recent.map((b) => `<div class="row small"><span>${b.date}</span>
          <span>${fmtPrice(b.close, d.currency)} · 거래량 ${b.volume == null ? "-" : Math.round(b.volume).toLocaleString("ko-KR")}</span></div>`).join("")}
      </div>
      <div class="card">
        <h2>이 종목의 조건</h2>
        ${d.rules.length ? d.rules.map((r) => ruleRow(r, false)).join("") : `<p class="muted small">걸어 둔 조건이 없어요.</p>`}
        <button class="secondary small-btn" id="add-rule">조건 추가하러 가기</button>
      </div>
      <div class="card muted small">모의 주문 버튼은 3단계에서 추가됩니다.</div>
      <button class="secondary danger" id="del">관심종목에서 삭제 (이 종목의 조건도 삭제)</button>`;
    $("#add-rule").addEventListener("click", () => {
      sessionStorage.setItem("rulePreset", `${market}/${ticker}`);
      location.hash = "#signals";
    });
    $("#del").addEventListener("click", async () => {
      if ($("#del").dataset.confirm !== "1") {
        $("#del").dataset.confirm = "1";
        $("#del").textContent = "한 번 더 누르면 삭제돼요";
        return;
      }
      await api(`/api/watchlist/${market}/${encodeURIComponent(ticker)}`, { method: "DELETE" });
      location.hash = "#watchlist";
    });
  } catch (err) {
    $("#view").innerHTML = `<a href="#watchlist" class="back">‹ 관심종목</a><p class="error">${esc(err.message)}</p>`;
  }
}

function route() {
  clearInterval(refreshTimer);
  const hash = (location.hash || "#watchlist").slice(1);
  if (hash.startsWith("stock/")) {
    const [, market, ticker] = hash.split("/");
    document.querySelectorAll(".tabbar a").forEach((a) => a.classList.toggle("active", a.dataset.tab === "watchlist"));
    renderStock(market, decodeURIComponent(ticker || ""));
    return;
  }
  const key = hash;
  const tab = TABS[key] || TABS.watchlist;
  $("#title").textContent = tab.title;
  $("#view").innerHTML = tab.render();
  document.querySelectorAll(".tabbar a").forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === (TABS[key] ? key : "watchlist")));
  if (tab.after) tab.after();
}
window.addEventListener("hashchange", () => {
  if (!$("#app").classList.contains("hidden")) route();
});

function tick() {
  const now = new Date().toLocaleTimeString("ko-KR", { timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit" });
  $("#clock").textContent = `한국 ${now}`;
}
setInterval(tick, 30_000);
tick();

// ---- 시작 ----
(async () => {
  try {
    const s = await api("/api/session");
    s.logged_in ? showApp() : showLogin();
  } catch {
    showLogin();
  }
})();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
