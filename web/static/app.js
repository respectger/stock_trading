// 내 주식 MVP 화면 (0단계: 로그인 + 탭 뼈대)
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

// ---- 탭 ----
const TABS = {
  watchlist: {
    title: "관심종목",
    render: () => `
      <div class="card">
        <h2>관심종목 가격</h2>
        <p class="muted">1단계에서 추가됩니다. 국내·미국 종목을 넣으면 현재가, 등락률,
        가격 출처와 기준 시각이 이곳에 표시됩니다.</p>
      </div>`,
  },
  signals: {
    title: "신호",
    render: () => `
      <div class="card">
        <h2>내 조건 신호</h2>
        <p class="muted">2단계에서 추가됩니다. 직접 정한 조건(가격, 등락률, 이동평균,
        거래량, RSI)이 맞으면 이곳에 기록됩니다. 종목 추천은 하지 않습니다.</p>
      </div>`,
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
        <div class="row"><span>새로고침 주기</span><span id="s-refresh" class="muted">-</span></div>
        <div class="row"><span>모의 시작 자금</span><span id="s-capital" class="muted">-</span></div>
        <p class="muted small">값 변경 기능은 1~3단계에서 추가됩니다.</p>
      </div>
      <button class="secondary" id="logout">로그아웃</button>`,
    after: async () => {
      $("#logout").addEventListener("click", async () => {
        await api("/api/logout", { method: "POST" });
        showLogin();
      });
      try {
        const h = await api("/api/health");
        $("#s-health").textContent = "정상";
        $("#s-time").textContent = h.time.replace("T", " ").slice(0, 19);
        $("#s-ver").textContent = h.version;
        const s = await api("/api/settings");
        $("#s-refresh").textContent = `${s.refresh_minutes}분`;
        $("#s-capital").textContent = `${Number(s.mock_capital_krw).toLocaleString("ko-KR")}원`;
      } catch (err) {
        $("#s-health").textContent = esc(err.message);
      }
    },
  },
};

function route() {
  const key = (location.hash || "#watchlist").slice(1);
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
