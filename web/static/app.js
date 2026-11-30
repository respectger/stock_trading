// 내 주식 MVP 화면 (1단계: 관심종목 가격, 2단계: 조건 신호, 3단계: 모의 주문 기록)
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
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail
    : res.status === 422 ? "입력값을 확인하세요 (범위를 벗어났거나 비어 있어요)." : `요청 실패 (${res.status})`);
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
  if (it.price_source) {
    return `${stale}현재가 ${esc(it.price_source)} ${hhmm(it.price_fetched_at || it.fetched_at)} · 등락 기준 ${esc(it.source)} ${mdate(it.quote.bar_date)} 봉`;
  }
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
      <a class="btnlink" href="#screen">시장에서 후보 찾기 (스크리닝) ›</a>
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
      <p class="muted small">무료 공개 데이터라 실시간이 아니며 지연될 수 있어요. 장 상태는 거래소 휴장일·조기 마감을 반영해요 (exchange_calendars 기준, 갑자기 정해진 임시 휴장은 늦을 수 있어요).</p>`,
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
  screen: {
    title: "시장 스크리닝",
    nav: "watchlist",
    render: () => `
      <div id="sc-root"><a href="#watchlist" class="back">‹ 관심종목</a>
      <div class="card"><h2>관심종목 밖에서 후보 찾기</h2>
        <p class="muted small">전체 종목 목록에서 거래대금·주가 하한과 관리종목·스팩·우선주 제외를 거친 뒤, 거래대금 상위 종목의 일봉으로
          <b>스윙</b>(종가 &gt; 20일선 &gt; 60일선, 지수보다 강함, RSI 50~75)과 <b>단기</b>(거래량 2배 이상 + 하루 +2% 이상)를 골라요. 1~3분 걸릴 수 있어요.</p>
        <div class="two"><select id="sc-market"><option value="KR">국내 (KRX 전체)</option><option value="US">미국 (S&amp;P 500)</option></select>
          <select id="sc-n"><option value="40">상위 40개 훑기</option><option value="80" selected>상위 80개 훑기</option><option value="150">상위 150개 훑기</option></select></div>
        <button id="sc-run" class="small-btn">스크리닝</button><p id="sc-msg" class="muted small" role="alert"></p></div>
      <div id="sc-out"></div></div>`,
    after: async () => {
      const show = async () => {
        try { $("#sc-out").innerHTML = renderScreen(await api(`/api/screen/${$("#sc-market").value}`)); }
        catch (err) { $("#sc-out").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
      };
      $("#sc-market").addEventListener("change", show);
      $("#sc-run").addEventListener("click", async () => {
        $("#sc-run").disabled = true; $("#sc-msg").textContent = "종목 목록과 일봉을 받는 중… (화면을 닫지 마세요)";
        try {
          const d = await api("/api/screen", { method: "POST", body: JSON.stringify({ market: $("#sc-market").value, scan_n: Number($("#sc-n").value) }) });
          $("#sc-out").innerHTML = renderScreen(d); $("#sc-msg").textContent = "";
        } catch (err) { $("#sc-msg").textContent = err.message; }
        $("#sc-run").disabled = false;
      });
      $("#sc-out").addEventListener("click", async (e) => {
        const b = e.target.closest("button[data-add]");
        if (!b) return;
        const c = JSON.parse(b.dataset.add);
        b.disabled = true; b.textContent = "추가 중…";
        try {
          await api("/api/watchlist", { method: "POST", body: JSON.stringify({ ticker: c.ticker, market: c.market, name: c.name }) });
          b.textContent = "관심종목에 추가됨";
        } catch (err) { b.disabled = false; b.textContent = "관심종목 추가"; b.insertAdjacentHTML("afterend", `<span class="error small"> ${esc(err.message)}</span>`); }
      });
      await show();
    },
  },
  signals: {
    title: "신호",
    render: () => `
      <details class="card" id="rule-card">
        <summary>조건 추가</summary>
        <form id="rule-form" class="add-form">
          <select id="r-stock" required></select>
          <select id="r-style"><option value="swing">스윙 (1~8주, 손절 2×ATR)</option><option value="short">단기 (1~5일, 손절 1.5×ATR)</option></select>
          <div id="r-group"></div>
          <select id="r-type"></select>
          <div class="two">
            <input id="r-value" type="number" step="any" inputmode="decimal" placeholder="값">
            <input id="r-n" type="number" step="1" inputmode="numeric" placeholder="기간 N일">
          </div>
          <p id="r-hint" class="muted small"></p>
          <button type="button" class="secondary small-btn" id="r-more">+ 이 조건을 묶음에 넣고 하나 더 (모두 맞아야 충족)</button>
          <button type="submit" id="r-btn">조건 추가</button>
          <p id="r-msg" class="error small" role="alert"></p>
        </form>
      </details>
      <div class="card"><h2>내 조건</h2><div id="rules"><p class="muted">불러오는 중…</p></div></div>
      <a class="btnlink" href="#backtest">조건 백테스트 · 지난 리포트 ›</a>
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
      let d = await load();
      if (!d) return;
      const sel = $("#r-stock");
      const kr = d.stocks.filter((s) => s.market === "KR").length, us = d.stocks.length - kr;
      const groups = d.stocks.length > 1 ? `<optgroup label="여러 종목 한 번에">
          <option value="ALL/">관심종목 전체 (${d.stocks.length}개)</option>
          ${kr > 1 && us ? `<option value="ALL/KR">국내 전체 (${kr}개)</option>` : ""}
          ${us > 1 && kr ? `<option value="ALL/US">미국 전체 (${us}개)</option>` : ""}</optgroup><optgroup label="한 종목">` : "";
      sel.innerHTML = d.stocks.length
        ? groups + d.stocks.map((s) => `<option value="${s.market}/${esc(s.ticker)}">${esc(s.name)} (${esc(s.ticker)})</option>`).join("") + (groups ? "</optgroup>" : "")
        : `<option value="">관심종목을 먼저 추가하세요</option>`;
      if (d.stocks.length > 1) sel.value = `${d.stocks[0].market}/${d.stocks[0].ticker}`;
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
      const num = (el) => (el.classList.contains("hidden") || el.value === "" ? null : Number(el.value));
      let group = [];
      const cur = () => ({ type: $("#r-type").value, value: num($("#r-value")), n: num($("#r-n")) });
      const showGroup = () => {
        $("#r-group").innerHTML = group.length ? `<p class="small">묶음 (모두 맞아야 충족): ${group.map((g, i) =>
          `<span class="pill">${esc(d.types[g.type].label)}${g.value != null ? ` ${g.value}` : ""}${g.n != null ? ` (${g.n}일)` : ""} <a href="#" data-drop="${i}">×</a></span>`).join(" ")}
          <br><span class="muted">아래 조건까지 함께 저장돼요.</span></p>` : "";
        $("#r-btn").textContent = group.length ? `묶음 조건 추가 (${group.length + 1}개)` : "조건 추가";
        $("#r-more").disabled = group.length >= 3;
      };
      $("#r-group").addEventListener("click", (e) => {
        const a = e.target.closest("a[data-drop]");
        if (!a) return;
        e.preventDefault(); group.splice(Number(a.dataset.drop), 1); showGroup();
      });
      $("#r-more").addEventListener("click", () => {
        group.push(cur()); $("#r-value").value = ""; $("#r-n").value = ""; showGroup();
      });
      $("#rule-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        $("#r-msg").textContent = "";
        const [market, ticker] = sel.value.split("/");
        const targets = market === "ALL" ? d.stocks.filter((s) => !ticker || s.market === ticker)
          : ticker ? [{ market, ticker }] : [];
        if (!targets.length) { $("#r-msg").textContent = "관심종목을 먼저 추가하세요."; return; }
        const body = group.length ? { type: "all", conds: [...group, cur()] } : cur();
        $("#r-btn").disabled = true;
        try {
          for (const t of targets) {
            await api("/api/signals/rules", { method: "POST", body: JSON.stringify({
              ticker: t.ticker, market: t.market, style: $("#r-style").value, ...body }) });
          }
          $("#r-value").value = ""; $("#r-n").value = ""; group = []; showGroup();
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
          } else if (btn.dataset.act === "bt") {
            const r = (d.rules || []).find((x) => x.id === id) || {};
            sessionStorage.setItem("btPreset", JSON.stringify({ stock: `${r.market}/${r.ticker}`, type: r.type, value: r.value, n: r.n }));
            location.hash = "#backtest";
            return;
          } else if (btn.dataset.act === "del") {
            if (btn.dataset.confirm !== "1") { btn.dataset.confirm = "1"; btn.textContent = "한 번 더"; return; }
            await api(`/api/signals/rules/${id}`, { method: "DELETE" });
          }
          d = (await load()) || d;
        } catch (err) { alertInline(err.message); }
      });
      api("/api/settings").then((s) => scheduleRefresh(s.refresh_minutes, load)).catch(() => {});
    },
  },
  brief: {
    title: "장 전 브리핑",
    render: () => `
      <div class="card">
        <div class="seg" id="br-seg">
          <label><input type="radio" name="br-m" value="KR" checked><span>국내</span></label>
          <label><input type="radio" name="br-m" value="US"><span>미국</span></label>
        </div>
        <p class="muted small" id="br-times"></p>
        <button type="button" id="br-new" class="secondary">지금 새로 만들기</button>
        <label class="check small"><input type="checkbox" id="br-push"> 브리핑이 만들어지면 휴대폰 알림 받기</label>
        <p id="br-msg" class="error small" role="alert"></p>
      </div>
      <div id="br-body"><p class="muted">불러오는 중…</p></div>
      <div class="card"><h2>지난 브리핑</h2><div id="br-list"></div></div>`,
    after: async () => {
      let list = [];
      const market = () => document.querySelector("input[name=br-m]:checked").value;
      const show = async (id) => {
        if (!id) {
          $("#br-body").innerHTML = `<div class="card"><p class="muted">아직 ${market() === "KR" ? "국내" : "미국"} 브리핑이 없어요. <b>지금 새로 만들기</b>를 눌러 보세요.</p></div>`;
          return;
        }
        try { renderBrief(await api(`/api/briefs/${encodeURIComponent(id)}`)); }
        catch (err) { $("#br-body").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
      };
      const refresh = async (pick) => {
        const d = await api("/api/briefs");
        list = d.briefs;
        $("#br-times").textContent = `자동 작성: 국내 ${d.times.KR}, 미국 ${d.times.US}. PC 앱이 켜져 있을 때만 만들어져요.`;
        $("#br-push").checked = d.push;
        $("#br-list").innerHTML = list.length ? list.map((b) => `
          <a class="item" href="#" data-id="${esc(b.id)}"><div class="row small"><div><b>${esc(b.title)}</b> ${esc(b.date)}
            <div class="muted">${esc(b.summary)}</div></div><span class="muted nowrap">${b.created_at.slice(11, 16)}</span></div></a>`).join("")
          : `<p class="muted small">아직 없어요.</p>`;
        await show(pick || (list.find((b) => b.market === market()) || {}).id);
      };
      $("#br-seg").addEventListener("change", () => show((list.find((b) => b.market === market()) || {}).id));
      $("#br-list").addEventListener("click", (e) => {
        const a = e.target.closest("a[data-id]");
        if (!a) return;
        e.preventDefault();
        show(a.dataset.id);
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
      $("#br-new").addEventListener("click", async () => {
        $("#br-msg").textContent = "";
        $("#br-new").disabled = true; $("#br-new").textContent = "만드는 중…";
        try { const b = await api(`/api/briefs/${market()}`, { method: "POST" }); await refresh(b.id); }
        catch (err) { $("#br-msg").textContent = err.message; }
        finally { $("#br-new").disabled = false; $("#br-new").textContent = "지금 새로 만들기"; }
      });
      $("#br-push").addEventListener("change", async (e) => {
        try { await api(`/api/settings/brief?push_on=${e.target.checked}`, { method: "PUT" }); }
        catch (err) { $("#br-msg").textContent = err.message; }
      });
      try {
        const d = await api("/api/briefs");
        if (d.briefs.length) document.querySelector(`input[name=br-m][value=${d.briefs[0].market}]`).checked = true;
        await refresh();
      } catch (err) { $("#br-body").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
    },
  },
  holdings: {
    title: "내 실제 보유",
    nav: "orders",
    render: () => `
      <a href="#orders" class="back">‹ 모의 주문</a>
      <div class="mockbar">토스증권 계좌 읽기 전용 · 이 화면에서 주문은 나가지 않아요</div>
      <div id="hd-body"><p class="muted">불러오는 중…</p></div>
      <button class="secondary" id="hd-refresh">새로 고침</button>`,
    after: async () => {
      const money = (v, cur) => v == null ? "확인 불가" : fmtPrice(v, cur);
      const load = async (force) => {
        try {
          const d = await api(`/api/toss/holdings${force ? "?force=true" : ""}`);
          if (!d.ok) {
            $("#hd-body").innerHTML = `<div class="card"><p>${d.configured === false ? "토스 조회 전용 키가 없어 연결되지 않았어요." : "토스에 연결하지 못했어요."}</p>
              <p class="error small">${esc(d.error || "")}</p>
              <p class="muted small">설정 탭 → 토스증권 연결에서 상태를 볼 수 있어요. 키는 PC의 <code>.env</code>에만 넣고, 토스 WTS에서 이 PC의 IP를 허용해야 해요.</p></div>`;
            return;
          }
          const tot = Object.entries(d.totals || {}).map(([cur, t]) => `
            <div class="row"><span>${cur === "KRW" ? "국내 (원)" : "미국 (달러)"}</span>
              <span class="right">${t.cost ? `평가 ${money(t.value, cur)}<br><span class="${dirClass(t.pnl)}">${fmtPrice(t.pnl, cur)} (${fmtPct(t.pnl / t.cost * 100)})</span>` : "확인 불가"}
              ${t.missing ? `<br><span class="muted small">${t.missing}종목은 값이 없어 합계에서 빠짐</span>` : ""}</span></div>`).join("");
          const pct = (v) => v == null ? "확인 불가" : fmtPct(v);
          const sums = (d.summaries || []).map((m) => `
            <div class="card"><h2>계좌 합계 <span class="muted small">${esc(m.account)} · 토스 계산 · 원화</span></h2>
              <div class="row"><span>평가금액</span><span class="right">${money(m.value, "KRW")}</span></div>
              <div class="row"><span>매입금액</span><span class="right">${money(m.cost, "KRW")}</span></div>
              <div class="row"><span>평가손익</span><span class="right ${dirClass(m.pnl)}">${money(m.pnl, "KRW")} (${pct(m.pnl_pct)})</span></div>
              <div class="row"><span>비용 뺀 손익</span><span class="right ${dirClass(m.pnl_after_cost)}">${money(m.pnl_after_cost, "KRW")} (${pct(m.pnl_after_cost_pct)})</span></div>
              <div class="row"><span>오늘 손익</span><span class="right ${dirClass(m.daily_pnl)}">${money(m.daily_pnl, "KRW")}</span></div>
            </div>`).join("");
          $("#hd-body").innerHTML = `${sums}
            ${d.items.length ? `<div class="card"><h2>종목 합계 <span class="muted small">통화별</span></h2>${tot}</div>` : ""}
            <div class="card"><h2>보유 종목 <span class="muted small">${d.items.length}개 · 계좌 ${d.accounts.map((a) => esc(a.label)).join(", ")}</span></h2>
              ${d.items.length ? "" : `<p class="muted small">지금 보유한 종목이 없어요.</p>`}
              ${d.items.map((h) => { const cur = h.currency || (h.market === "KR" ? "KRW" : "USD"); return `
                <div class="row small"><div><b>${esc(h.name || h.symbol)}</b> <span class="muted">${esc(h.symbol)}</span>
                  <div class="muted">${h.quantity == null ? "수량 확인 불가" : `${h.quantity}주`} · 평균 ${money(h.avg_price, cur)} · 현재 ${money(h.price, cur)}</div></div>
                  <span class="right nowrap">${money(h.value, cur)}<br><span class="${dirClass(h.pnl)}">${h.pnl_pct == null ? "확인 불가" : fmtPct(h.pnl_pct)}</span></span></div>`; }).join("")}
            </div>
            <p class="muted small">출처 ${esc(d.source)} · ${hhmm(d.fetched_at)} 조회. 본인 확인용이며 외부에 공유하지 마세요.
              모의 계좌·모의 주문과는 따로예요.</p>`;
        } catch (err) { $("#hd-body").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
      };
      $("#hd-refresh").addEventListener("click", () => load(true));
      load(false);
    },
  },
  journal: {
    title: "매매 일지",
    nav: "orders",
    render: () => `
      <div id="jr-root"><a href="#orders" class="back">‹ 모의 주문</a>
      <div id="jr-top"><p class="muted">불러오는 중…</p></div>
      <div class="card"><h2>주간 복기</h2><div id="jr-weeks"></div></div>
      <div class="card"><h2>거래</h2><div id="jr-trades"></div></div>
      <div id="jr-compare"></div>
      <a class="btnlink" href="/api/export/trades.csv">거래 일지 CSV 내려받기</a>
      <p class="muted small">모의 주문을 '처음 산 날부터 다 판 날까지' 한 거래로 묶어요. 손익은 수수료·세금을 뺀 원화 기준이에요.
        R은 손익을 계획한 손절폭(1R)으로 나눈 값이에요. 모의 기록이며 미래 성과를 보장하지 않아요.</p></div>`,
    after: async () => {
      const load = async () => {
        try { renderJournal(await api("/api/journal")); }
        catch (err) { $("#jr-top").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
      };
      $("#jr-root").addEventListener("submit", async (e) => {
        const f = e.target;
        if (f.dataset.trade) {
          e.preventDefault();
          try {
            await api(`/api/journal/trades/${encodeURIComponent(f.dataset.trade)}/note`, { method: "PUT", body: JSON.stringify({
              exit_reason: f.exit_reason.value, followed: f.followed.value, lesson: f.lesson.value }) });
            f.querySelector(".msg").textContent = "저장했어요.";
            await load();
          } catch (err) { f.querySelector(".msg").textContent = err.message; }
        } else if (f.dataset.week) {
          e.preventDefault();
          try {
            const r = await api(`/api/journal/weeks/${encodeURIComponent(f.dataset.week)}/memo`, { method: "PUT", body: JSON.stringify({ text: f.memo.value }) });
            f.querySelector(".msg").textContent = `저장했어요 (${r.file}).`;
          } catch (err) { f.querySelector(".msg").textContent = err.message; }
        }
      });
      await load();
    },
  },
  auto: {
    title: "자동매매 (모의)",
    nav: "orders",
    render: () => `
      <div id="au-root"><a href="#orders" class="back">‹ 모의 주문</a>
      <div class="card"><div class="rule-top"><h2>자동 모드</h2><span id="au-pill" class="pill">…</span></div>
        <p class="muted small">켜 두면 앱이 켜져 있는 동안 1분마다 전략을 확인하고, 승인 없이 <b>모의 체결</b>까지 해요. 실제 주문은 나가지 않아요.</p>
        <div id="au-warn"></div>
        <div class="two"><input id="au-pin" type="password" inputmode="numeric" placeholder="켤 때 PIN">
          <button id="au-toggle" class="small-btn">…</button></div>
        <button id="au-run" class="secondary small-btn">지금 한 번 확인</button>
        <p id="au-msg" class="error small" role="alert"></p></div>
      <div class="card"><h2>실계좌 전 검증 게이트 (12절)</h2><div id="au-gate"></div></div>
      <div class="card"><h2>주간 성과 <span class="muted small">모의 vs 백테스트</span></h2><div id="au-weekly"></div>
        <div class="rule-actions"><button id="au-weekly-save" class="secondary small-btn">리포트 파일로 저장</button></div>
        <p id="au-weekly-msg" class="muted small"></p></div>
      <div class="card"><h2>보유 중 (자동)</h2><div id="au-open"></div></div>
      <div class="card"><h2>검증된 전략 묶음</h2>
        <p class="muted small">PC에서 <code>scripts/validate_swing.py</code> 로 만든 최신 검증 리포트에서 0단계 게이트를 통과한 후보를,
          검증한 종목 전체를 대상으로 하나의 전략으로 등록해요. 하루 한 번 어제 종가 신호를 훑고, 대상 종목은 화이트리스트에 들어가요.</p>
        <div id="bk-out"></div>
        <div class="two"><input id="bk-pin" type="password" inputmode="numeric" placeholder="등록할 때 PIN">
          <button id="bk-add" class="small-btn" disabled>등록</button></div>
        <p id="bk-msg" class="error small" role="alert"></p></div>
      <div class="card"><h2>게이트 통과 전략 찾기</h2>
        <p class="muted small">관심종목(최대 20개) × 기본 전략 8개를 최근 5년으로 백테스트해, 검증·확인 구간이 모두 플러스인 후보만 보여줘요. 1~2분 걸릴 수 있어요.</p>
        <button id="fd-run" class="small-btn">후보 찾기</button><p id="fd-msg" class="muted small"></p>
        <div id="fd-out"></div></div>
      <div class="card"><h2>전략</h2><div id="au-strats"></div>
        <details><summary>전략 추가 (백테스트 통과해야 등록)</summary>
        <form id="au-form" class="add-form">
          <label class="field"><span>종목</span><select id="a-stock" required></select></label>
          <label class="field"><span>조건</span><select id="a-type"></select></label>
          <div class="two"><input id="a-value" type="number" step="any" inputmode="decimal" placeholder="값">
            <input id="a-n" type="number" step="1" inputmode="numeric" placeholder="기간 N일"></div>
          <div class="two">
            <label class="field"><span>손절 (%)</span><input id="a-stop" type="number" min="0.1" max="50" step="any" value="5" inputmode="decimal"></label>
            <label class="field"><span>목표 (%)</span><input id="a-target" type="number" min="0.1" max="200" step="any" value="10" inputmode="decimal"></label></div>
          <label class="field"><span>최대 보유일</span><input id="a-days" type="number" min="1" max="250" step="1" value="20" inputmode="numeric"></label>
          <p class="muted small">최근 5년 백테스트(슬리피지 0.1%, 설정 탭 수수료·세금)에서 검증 구간과 확인 구간 수익이 둘 다 플러스여야 등록돼요.
            종목은 설정의 화이트리스트에도 있어야 주문돼요.</p>
          <button type="submit" id="a-btn">백테스트하고 등록</button>
          <p id="a-msg" class="error small" role="alert"></p>
        </form></details></div>
      <div class="card"><h2>기록</h2><div id="au-events"></div></div>
      <details class="card"><summary>자동 모드 설정</summary>
        <form id="au-set" class="add-form">
          <label class="field"><span>자동 매수 하루 최대 (회)</span><input id="s-buys" type="number" min="1" max="20" step="1" inputmode="numeric"></label>
          <label class="field"><span>진입 허용: 장 시작 후 (분)</span><input id="s-win" type="number" min="5" max="390" step="1" inputmode="numeric"></label>
          <label class="field"><span>가격 이상치 기준 (전일 대비 %)</span><input id="s-gap" type="number" min="1" max="30" step="any" inputmode="decimal"></label>
          <button type="submit" class="small-btn">저장</button><p id="s-msg" class="error small"></p>
        </form></details>
      <div class="card"><h2>규칙</h2><p class="muted small">
        진입: 어제 종가에 조건이 새로 충족되면, 오늘 장 시작 후 허용 시간 안에 현재가로 모의 매수. 수량은 리스크 점검(계좌의 1%) 기준.<br>
        청산: 손절가·목표가·최대 보유일 중 먼저 닿는 것. 청산은 하루 횟수 제한에 걸리지 않아요.<br>
        멈춤: kill switch, 일일 손실 2%(신규 매수만), 월간 손실 6%·3회 연속 오류(자동 모드 꺼짐 + 알림), 가격 지연·이상치(그 주기 건너뜀).<br>
        모의 기록이며 미래 수익을 보장하지 않아요. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있어요.</p></div></div>`,
    after: async () => {
      const load = async () => {
        try { renderAuto(await api("/api/auto")); }
        catch (err) { $("#au-msg").textContent = err.message; }
        try { $("#au-weekly").innerHTML = renderWeekly(await api("/api/auto/weekly")); }
        catch (err) { $("#au-weekly").textContent = err.message; }
      };
      $("#au-weekly-save").addEventListener("click", async () => {
        try { const r = await api("/api/auto/weekly/save", { method: "POST" }); $("#au-weekly-msg").textContent = `${r.file} 에 저장했어요.`; }
        catch (err) { $("#au-weekly-msg").textContent = err.message; }
      });
      $("#au-toggle").addEventListener("click", async () => {
        const on = $("#au-toggle").dataset.on !== "1";
        $("#au-msg").textContent = "";
        try { renderAuto(await api("/api/auto/enabled", { method: "PUT", body: JSON.stringify({ on, pin: $("#au-pin").value }) })); $("#au-pin").value = ""; }
        catch (err) { $("#au-msg").textContent = err.message; }
      });
      $("#au-run").addEventListener("click", async () => {
        try {
          const r = await api("/api/auto/run", { method: "POST" });
          $("#au-msg").textContent = r.ran ? `확인했어요 (${r.results.map((x) => x.detail).join(" / ") || "전략 없음"})` : r.reason;
          await load();
        } catch (err) { $("#au-msg").textContent = err.message; }
      });
      $("#au-strats").addEventListener("click", async (e) => {
        const b = e.target.closest("button[data-sid]");
        if (!b) return;
        try {
          if (b.dataset.act === "del") await api(`/api/auto/strategies/${b.dataset.sid}`, { method: "DELETE" });
          else await api(`/api/auto/strategies/${b.dataset.sid}`, { method: "PATCH", body: JSON.stringify({ enabled: b.dataset.act === "on" }) });
          await load();
        } catch (err) { alertInline(err.message); }
      });
      const showBasket = (b) => {
        const pick = b.report && b.decision.selected ? b.results.find((r) => r.key === b.decision.selected) : null;
        $("#bk-add").disabled = !pick; $("#bk-add").dataset.preset = pick ? pick.key : "";
        $("#bk-out").innerHTML = !b.report ? `<p class="muted small">검증 리포트가 없어요.</p>`
          : `<p class="small"><b>${esc(b.decision.title)}</b> <span class="muted">(${esc(b.created_at.slice(5, 16).replace("T", " "))} 리포트)</span></p>`
            + b.results.map((r) => `<div class="muted small">${r.passed ? "✓" : "✗"} 후보 ${esc(r.key)} ${esc(r.label)} · WF ${fmtPct(r.wf_total_pct)} (${r.wf_trades}건) · OOS ${fmtPct(r.oos_pct)} (${r.oos_trades}건) · ${r.stocks}종목</div>`).join("")
            + `<p class="muted small">과거 성과이며 미래를 보장하지 않아요. 통과 여유가 작으면 모의 기록으로 다시 확인하세요.</p>`;
      };
      try { showBasket(await api("/api/auto/baskets/latest")); } catch (err) { $("#bk-msg").textContent = err.message; }
      $("#bk-add").addEventListener("click", async () => {
        $("#bk-msg").textContent = "";
        try {
          await api("/api/auto/baskets", { method: "POST", body: JSON.stringify({ preset: $("#bk-add").dataset.preset, pin: $("#bk-pin").value }) });
          $("#bk-pin").value = ""; $("#bk-msg").textContent = "등록했어요. 자동 모드를 켜면 모의로 돌아가요."; await load();
        } catch (err) { $("#bk-msg").textContent = err.message; }
      });
      const showFinder = (f) => { $("#fd-out").innerHTML = renderFinder(f); };
      try { showFinder(await api("/api/auto/finder")); } catch { /* 처음엔 없음 */ }
      $("#fd-run").addEventListener("click", async () => {
        $("#fd-run").disabled = true; $("#fd-msg").textContent = "백테스트 중… (화면을 닫지 마세요)";
        try { showFinder(await api("/api/auto/finder", { method: "POST", body: JSON.stringify({ years: 5 }) })); $("#fd-msg").textContent = ""; }
        catch (err) { $("#fd-msg").textContent = err.message; }
        $("#fd-run").disabled = false;
      });
      $("#fd-out").addEventListener("click", async (e) => {
        const b = e.target.closest("button[data-cand]");
        if (!b) return;
        const c = JSON.parse(b.dataset.cand);
        b.disabled = true; b.textContent = "등록 중…";
        try {
          await api("/api/auto/strategies", { method: "POST", body: JSON.stringify({ ticker: c.ticker, market: c.market, ...c.params, years: 5 }) });
          b.textContent = "등록됨"; await load();
        } catch (err) { b.textContent = "등록"; b.disabled = false; alertInline(err.message); }
      });
      $("#au-set").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          renderAuto(await api("/api/auto/settings", { method: "PUT", body: JSON.stringify({
            max_auto_buys_per_day: Number($("#s-buys").value), entry_window_min: Number($("#s-win").value), max_gap_pct: Number($("#s-gap").value) }) }));
          $("#s-msg").textContent = "저장했어요.";
        } catch (err) { $("#s-msg").textContent = err.message; }
      });
      let d;
      try { d = await api("/api/signals"); } catch (err) { $("#a-msg").textContent = err.message; }
      if (d) {
        $("#a-stock").innerHTML = d.stocks.length
          ? d.stocks.map((x) => `<option value="${x.market}/${esc(x.ticker)}">${esc(x.name)} (${esc(x.ticker)})</option>`).join("")
          : `<option value="">관심종목을 먼저 추가하세요</option>`;
        $("#a-type").innerHTML = Object.entries(d.types).map(([k, t]) => `<option value="${k}">${esc(t.label)}</option>`).join("");
        const sync = () => {
          const t = d.types[$("#a-type").value];
          $("#a-value").classList.toggle("hidden", !t.value); $("#a-value").placeholder = t.value || "";
          $("#a-n").classList.toggle("hidden", !t.n); if (t.n) $("#a-n").placeholder = `기간 N일 (기본 ${t.n[0]})`;
        };
        $("#a-type").addEventListener("change", sync);
        $("#a-type").value = "ma_cross_up"; sync();
        $("#au-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const [market, ticker] = $("#a-stock").value.split("/");
          $("#a-btn").disabled = true; $("#a-msg").textContent = "백테스트 중… (몇 초 걸려요)";
          try {
            await api("/api/auto/strategies", { method: "POST", body: JSON.stringify({
              ticker, market, type: $("#a-type").value, value: optNum("#a-value"), n: optNum("#a-n"),
              stop_pct: Number($("#a-stop").value), target_pct: Number($("#a-target").value), max_days: Number($("#a-days").value), years: 5 }) });
            $("#a-msg").textContent = "등록했어요.";
            await load();
          } catch (err) { $("#a-msg").textContent = err.message; }
          $("#a-btn").disabled = false;
        });
      }
      await load();
      scheduleRefresh(1, load);
    },
  },
  backtest: {
    title: "조건 백테스트",
    nav: "signals",
    render: () => `
      <a href="#signals" class="back">‹ 신호</a>
      <form class="card add-form" id="bt-form">
        <h2>조건을 과거 데이터로 시험하기</h2>
        <label class="field"><span>종목</span><select id="b-stock" required></select></label>
        <label class="field"><span>조건</span><select id="b-type"></select></label>
        <div class="two">
          <input id="b-value" type="number" step="any" inputmode="decimal" placeholder="값">
          <input id="b-n" type="number" step="1" inputmode="numeric" placeholder="기간 N일">
        </div>
        <div class="two">
          <label class="field"><span>손절 (%)</span><input id="b-stop" type="number" min="0.1" max="50" step="any" value="5" inputmode="decimal"></label>
          <label class="field"><span>목표 (%)</span><input id="b-target" type="number" min="0.1" max="200" step="any" value="10" inputmode="decimal"></label>
        </div>
        <div class="two">
          <label class="field"><span>최대 보유일</span><input id="b-days" type="number" min="1" max="250" step="1" value="20" inputmode="numeric"></label>
          <label class="field"><span>기간</span><select id="b-years">${[1, 3, 5, 10].map((y) => `<option value="${y}" ${y === 5 ? "selected" : ""}>최근 ${y}년</option>`).join("")}</select></label>
        </div>
        <label class="field"><span>슬리피지 (%)</span><input id="b-slip" type="number" min="0" max="5" step="any" value="0.1" inputmode="decimal"></label>
        <p class="muted small">신호가 난 다음 날 시가에 사고, 손절·목표·최대 보유일 중 먼저 오는 것에 판다고 가정해요.
          수수료·세금은 설정 탭 모의 계좌 값을 써요.</p>
        <button type="submit" id="b-btn">백테스트 실행</button>
        <p id="b-msg" class="error small" role="alert"></p>
      </form>
      <div id="bt-result"></div>
      <div class="card"><h2>지난 리포트</h2><div id="bt-list"><p class="muted small">불러오는 중…</p></div>
        <h3 class="small">여러 종목</h3><div id="bt-batches"><p class="muted small">불러오는 중…</p></div></div>`,
    after: async () => {
      let d;
      try { d = await api("/api/signals"); } catch (err) { $("#b-msg").textContent = err.message; return; }
      const sel = $("#b-stock");
      const kr = d.stocks.filter((s) => s.market === "KR").length, us = d.stocks.length - kr;
      const groups = d.stocks.length > 1 ? `<optgroup label="여러 종목 한 번에">
          <option value="ALL/">관심종목 전체 (${d.stocks.length}개)</option>
          ${kr > 1 && us ? `<option value="ALL/KR">국내 전체 (${kr}개)</option>` : ""}
          ${us > 1 && kr ? `<option value="ALL/US">미국 전체 (${us}개)</option>` : ""}</optgroup><optgroup label="한 종목">` : "";
      sel.innerHTML = d.stocks.length
        ? groups + d.stocks.map((s) => `<option value="${s.market}/${esc(s.ticker)}">${esc(s.name)} (${esc(s.ticker)})</option>`).join("") + (groups ? "</optgroup>" : "")
        : `<option value="">관심종목을 먼저 추가하세요</option>`;
      if (d.stocks.length > 1) sel.value = `${d.stocks[0].market}/${d.stocks[0].ticker}`;
      $("#b-type").innerHTML = Object.entries(d.types).map(([k, t]) => `<option value="${k}">${esc(t.label)}</option>`).join("");
      const syncType = () => {
        const t = d.types[$("#b-type").value];
        $("#b-value").classList.toggle("hidden", !t.value);
        $("#b-value").placeholder = t.value || "";
        $("#b-n").classList.toggle("hidden", !t.n);
        if (t.n) $("#b-n").placeholder = `기간 N일 (기본 ${t.n[0]})`;
      };
      $("#b-type").addEventListener("change", syncType);
      let pre = null;
      try { pre = JSON.parse(sessionStorage.getItem("btPreset") || "null"); } catch { pre = null; }
      sessionStorage.removeItem("btPreset");
      if (pre) {
        sel.value = pre.stock; $("#b-type").value = pre.type;
        if (pre.value != null) $("#b-value").value = pre.value;
        if (pre.n != null) $("#b-n").value = pre.n;
      } else { $("#b-type").value = "rsi_below"; $("#b-value").value = 30; }
      syncType();
      const loadList = async () => {
        try {
          const l = await api("/api/backtests");
          $("#bt-list").innerHTML = l.reports.length ? l.reports.map((r) => `
            <a class="item" href="#" data-id="${esc(r.id)}"><div class="row small"><div><b>${esc(r.name)}</b> ${esc(r.rule_text)}
              <div class="muted">${r.created_at.slice(0, 16).replace("T", " ")} · 거래 ${r.trades ?? 0}건</div></div>
              <span class="${dirClass(r.total_return_pct)} nowrap">${fmtPct(r.total_return_pct)}</span></div></a>`).join("")
            : `<p class="muted small">아직 없어요.</p>`;
        } catch (err) { $("#bt-list").innerHTML = `<p class="error small">${esc(err.message)}</p>`; }
        try {
          const b = await api("/api/backtest/batches");
          $("#bt-batches").innerHTML = b.batches.length ? b.batches.map((r) => `
            <a class="item" href="#" data-batch="${esc(r.id)}"><div class="row small"><div><b>${r.tested}개 종목</b> ${esc(r.rule_text)}
              <div class="muted">${r.created_at.slice(0, 16).replace("T", " ")} · 플러스 ${r.positive_stocks}/${r.tested} · 거래 ${r.trades}건</div></div>
              <span class="${dirClass(r.avg_trade_pct)} nowrap">건당 ${fmtPct(r.avg_trade_pct)}</span></div></a>`).join("")
            : `<p class="muted small">아직 없어요.</p>`;
        } catch (err) { $("#bt-batches").innerHTML = `<p class="error small">${esc(err.message)}</p>`; }
      };
      $("#bt-batches").addEventListener("click", async (e) => {
        const a = e.target.closest("a[data-batch]");
        if (!a) return;
        e.preventDefault();
        try { renderBatch(await api(`/api/backtest/batches/${encodeURIComponent(a.dataset.batch)}`)); } catch (err) { alertInline(err.message); }
      });
      $("#bt-result").addEventListener("click", async (e) => {
        const a = e.target.closest("a[data-member]");
        if (!a) return;
        e.preventDefault();
        try { renderBacktest(await api(`/api/backtests/${encodeURIComponent(a.dataset.member)}`)); } catch (err) { alertInline(err.message); }
      });
      $("#bt-list").addEventListener("click", async (e) => {
        const a = e.target.closest("a[data-id]");
        if (!a) return;
        e.preventDefault();
        try { renderBacktest(await api(`/api/backtests/${encodeURIComponent(a.dataset.id)}`)); } catch (err) { alertInline(err.message); }
      });
      $("#bt-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        $("#b-msg").textContent = "";
        const [market, ticker] = sel.value.split("/");
        if (!ticker && market !== "ALL") { $("#b-msg").textContent = "관심종목을 먼저 추가하세요."; return; }
        const num = (el) => (el.classList.contains("hidden") || el.value === "" ? null : Number(el.value));
        const batch = market === "ALL";
        $("#b-btn").disabled = true;
        $("#b-btn").textContent = batch ? "여러 종목 계산 중… (종목마다 과거 데이터를 받느라 시간이 걸려요)" : "계산 중… (처음엔 과거 데이터를 받느라 조금 걸려요)";
        const common = { type: $("#b-type").value, value: num($("#b-value")), n: num($("#b-n")),
          stop_pct: Number($("#b-stop").value), target_pct: Number($("#b-target").value),
          max_days: Number($("#b-days").value), years: Number($("#b-years").value), slippage_pct: Number($("#b-slip").value || 0) };
        try {
          if (batch) {
            renderBatch(await api("/api/backtest/batch", { method: "POST", body: JSON.stringify({ ...common, markets: ticker ? [ticker] : null }) }));
          } else {
            renderBacktest(await api("/api/backtest", { method: "POST", body: JSON.stringify({ ...common, ticker, market }) }));
          }
          loadList();
        } catch (err) { $("#b-msg").textContent = err.message; }
        finally { $("#b-btn").disabled = false; $("#b-btn").textContent = "백테스트 실행"; }
      });
      loadList();
    },
  },
  orders: {
    title: "모의 주문",
    render: () => `
      <div class="mockbar">모의 주문 · 실제 주문은 나가지 않아요</div>
      <a class="btnlink" href="#auto">자동매매 (모의) ›</a>
      <a class="btnlink" href="#journal">매매 일지 · 주간 복기 ›</a>
      <a class="btnlink" href="#holdings">내 실제 보유 (토스, 읽기 전용) ›</a>
      <div class="card" id="approve-card">
        <div class="rule-top"><h2>승인 주문 (모의 모드)</h2><button class="small-btn" id="kill">-</button></div>
        <div id="reqs"><p class="muted small">불러오는 중…</p></div>
        <p class="muted small">요청 → PIN으로 승인 → 모의 체결. 한도 초과·화이트리스트 밖·하루 횟수 초과는 막혀요. 요청은 5분 뒤 만료돼요.</p>
      </div>
      <div class="card" id="pf"><p class="muted">불러오는 중…</p></div>
      <details class="card" id="order-card">
        <summary>모의 주문 입력</summary>
        <form id="order-form" class="add-form">
          <select id="o-stock" required></select>
          <div class="seg">
            <label><input type="radio" name="side" value="buy" checked><span>매수</span></label>
            <label><input type="radio" name="side" value="sell"><span>매도</span></label>
          </div>
          <div class="two">
            <input id="o-qty" type="number" min="1" step="1" inputmode="numeric" placeholder="수량(주)" required>
            <input id="o-price" type="number" min="0" step="any" inputmode="decimal" placeholder="가격 (비우면 현재가)">
          </div>
          <div class="two">
            <input id="o-stop" type="number" min="0" step="any" inputmode="decimal" placeholder="손절가 (매수 시)">
            <input id="o-target" type="number" min="0" step="any" inputmode="decimal" placeholder="목표가 (매수 시)">
          </div>
          <button type="button" class="secondary" id="o-size">한도 안에서 수량 계산</button>
          <div id="o-sizebox"></div>
          <input id="o-memo" maxlength="100" placeholder="메모 (선택, 예: 20일선 돌파 확인)">
          <button type="submit" id="o-btn">확인</button>
          <p id="o-msg" class="error small" role="alert"></p>
          <div id="o-preview"></div>
        </form>
      </details>
      <div class="card"><h2>주문 기록</h2><div id="olog"></div></div>
      <p class="muted small">수수료·세금은 설정에 넣은 비율로만 계산해요 (기본 0 = 미반영). 미국 주식은 주문 시점 환율로 원화 환산해요.
        종목 10%·보유 8종목·현금 20% 한도는 경고만 하고 막지는 않아요.</p>`,
    after: async () => {
      const load = async () => {
        try {
          const d = await api("/api/orders");
          renderOrders(d);
          return d;
        } catch (err) { $("#pf").innerHTML = `<p class="error">${esc(err.message)}</p>`; }
      };
      const loadReqs = async () => {
        try { renderRequests(await api("/api/order-requests")); }
        catch (err) { $("#reqs").innerHTML = `<p class="error small">${esc(err.message)}</p>`; }
      };
      const d = await load();
      await loadReqs();
      if (!d) return;
      $("#kill").addEventListener("click", async () => {
        const on = $("#kill").dataset.on !== "1";
        let pin = "";
        if (!on) {
          pin = $("#kill-pin") ? $("#kill-pin").value : "";
          if (!pin) {
            $("#reqs").insertAdjacentHTML("afterbegin", `<div class="two" id="kill-box"><input id="kill-pin" type="password" inputmode="numeric" placeholder="끄려면 PIN"><span class="muted small">PIN 입력 후 다시 누르세요</span></div>`);
            $("#kill-pin").focus();
            return;
          }
        }
        try { await api("/api/kill-switch", { method: "POST", body: JSON.stringify({ on, pin }) }); }
        catch (err) { alertInline(err.message); }
        await loadReqs();
      });
      $("#reqs").addEventListener("click", async (e) => {
        const btn = e.target.closest("button[data-req]");
        if (!btn) return;
        const id = btn.dataset.req;
        try {
          if (btn.dataset.act === "approve") {
            const pin = document.querySelector(`#pin-${id}`).value;
            if (!pin) { alertInline("승인하려면 PIN을 입력하세요."); return; }
            await api(`/api/order-requests/${id}/approve`, { method: "POST", body: JSON.stringify({ pin }) });
          } else {
            await api(`/api/order-requests/${id}/reject`, { method: "POST" });
          }
        } catch (err) { alertInline(err.message); }
        await loadReqs(); await load();
      });
      const sel = $("#o-stock");
      const kr = d.stocks.filter((s) => s.market === "KR").length, us = d.stocks.length - kr;
      const groups = d.stocks.length > 1 ? `<optgroup label="여러 종목 한 번에">
          <option value="ALL/">관심종목 전체 (${d.stocks.length}개)</option>
          ${kr > 1 && us ? `<option value="ALL/KR">국내 전체 (${kr}개)</option>` : ""}
          ${us > 1 && kr ? `<option value="ALL/US">미국 전체 (${us}개)</option>` : ""}</optgroup><optgroup label="한 종목">` : "";
      sel.innerHTML = d.stocks.length
        ? groups + d.stocks.map((s) => `<option value="${s.market}/${esc(s.ticker)}">${esc(s.name)} (${esc(s.ticker)})</option>`).join("") + (groups ? "</optgroup>" : "")
        : `<option value="">관심종목을 먼저 추가하세요</option>`;
      if (d.stocks.length > 1) sel.value = `${d.stocks[0].market}/${d.stocks[0].ticker}`;
      const pre = sessionStorage.getItem("orderPreset");
      if (pre) { sel.value = pre; sessionStorage.removeItem("orderPreset"); $("#order-card").open = true; }
      let pending = null;
      const body = () => {
        const [market, ticker] = sel.value.split("/");
        return { ticker, market, side: document.querySelector("input[name=side]:checked").value,
          qty: Number($("#o-qty").value), price: $("#o-price").value === "" ? null : Number($("#o-price").value),
          memo: $("#o-memo").value, stop: optNum("#o-stop"), target: optNum("#o-target") };
      };
      $("#o-size").addEventListener("click", async () => {
        $("#o-msg").textContent = "";
        const b = body();
        if (!b.ticker) { $("#o-msg").textContent = "관심종목을 먼저 추가하세요."; return; }
        if (!b.stop || !b.target) { $("#o-msg").textContent = "손절가와 목표가를 넣어 주세요."; return; }
        try {
          const r = await api("/api/risk/size", { method: "POST", body: JSON.stringify({
            ticker: b.ticker, market: b.market, entry: b.price, stop: b.stop, target: b.target }) });
          $("#o-sizebox").innerHTML = riskBox(r);
          if (r.ok) $("#o-qty").value = r.qty;
        } catch (err) { $("#o-msg").textContent = err.message; }
      });
      $("#order-form").addEventListener("input", () => { pending = null; $("#o-preview").innerHTML = ""; });
      $("#order-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        $("#o-msg").textContent = "";
        const b = body();
        if (!b.ticker) { $("#o-msg").textContent = "관심종목을 먼저 추가하세요."; return; }
        $("#o-btn").disabled = true;
        try {
          const pv = await api("/api/orders/preview", { method: "POST", body: JSON.stringify(b) });
          pending = { ...b, price: pv.order.price };   // 확인한 가격 그대로 기록
          const o = pv.order;
          $("#o-preview").innerHTML = `
            <div class="preview">
              <div class="row"><span>${esc(o.name)} ${o.side === "buy" ? "매수" : "매도"}</span><b>${o.qty.toLocaleString("ko-KR")}주 × ${fmtPrice(o.price, o.currency)}</b></div>
              ${o.market === "US" ? `<div class="row small"><span>환율 (USD/KRW)</span><span>${o.fx.toFixed(2)} · ${esc(o.fx_source || "")} ${hhmm(o.fx_at)}</span></div>` : ""}
              <div class="row small"><span>비용 (수수료·세금)</span><span>${fmtPrice(o.cost_local, o.currency)}</span></div>
              <div class="row"><span>${o.side === "buy" ? "필요 금액" : "받을 금액"} (원화)</span><b>${fmtPrice(pv.total_krw, "KRW")}</b></div>
              <div class="row small"><span>가격 출처</span><span>${esc(o.price_source || "")} ${hhmm(o.price_at)}</span></div>
              ${pv.risk ? `<div class="row small"><span>R:R · 손절 시 예상 손실</span><span>${pv.risk.rr.toFixed(2)} · ${fmtPrice(o.qty * pv.risk.loss_per_share_krw, "KRW")}</span></div>` : ""}
              ${pv.warnings.map((w) => `<p class="warnbox">⚠ ${esc(w)}</p>`).join("")}
              <div class="two"><button type="button" class="secondary" id="o-cancel">취소</button>
                <button type="button" id="o-save">모의 기록하기</button></div>
              <button type="button" class="secondary" id="o-request">승인 주문으로 요청 (PIN 승인 필요)</button>
            </div>`;
          $("#o-cancel").onclick = () => { pending = null; $("#o-preview").innerHTML = ""; };
          $("#o-request").onclick = async () => {
            if (!pending) return;
            try {
              await api("/api/order-requests", { method: "POST", body: JSON.stringify(pending) });
              pending = null; $("#o-preview").innerHTML = ""; $("#o-sizebox").innerHTML = "";
              await loadReqs();
              $("#approve-card").scrollIntoView({ behavior: "smooth" });
            } catch (err) { $("#o-msg").textContent = err.message; }
          };
          $("#o-save").onclick = async () => {
            if (!pending) return;
            $("#o-save").disabled = true;
            try {
              await api("/api/orders", { method: "POST", body: JSON.stringify(pending) });
              pending = null;
              $("#o-preview").innerHTML = "";
              $("#o-qty").value = ""; $("#o-price").value = ""; $("#o-memo").value = "";
              await load();
            } catch (err) { $("#o-msg").textContent = err.message; $("#o-save").disabled = false; }
          };
        } catch (err) { $("#o-msg").textContent = err.message; }
        finally { $("#o-btn").disabled = false; }
      });
      $("#olog").addEventListener("click", async (e) => {
        const btn = e.target.closest("button[data-void]");
        if (!btn) return;
        if (btn.dataset.confirm !== "1") { btn.dataset.confirm = "1"; btn.textContent = "한 번 더"; return; }
        try { await api(`/api/orders/${btn.dataset.void}/void`, { method: "POST" }); await load(); }
        catch (err) { alertInline(err.message); }
      });
    },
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
        <p class="muted small">주기가 짧을수록 최신 값에 가깝지만 데이터 출처에 요청이 많아져요.</p>
        <p id="s-msg" class="muted small"></p>
      </div>
      <form class="card" id="mock-form">
        <h2>모의 계좌</h2>
        <label class="field"><span>시작 자금 (원)</span><input id="m-cap" type="number" min="1" step="1" inputmode="numeric"></label>
        <label class="field"><span>국내 수수료 (%)</span><input id="m-fkr" type="number" min="0" max="5" step="any" inputmode="decimal"></label>
        <label class="field"><span>국내 매도 세금 (%)</span><input id="m-tkr" type="number" min="0" max="5" step="any" inputmode="decimal"></label>
        <label class="field"><span>미국 수수료 (%)</span><input id="m-fus" type="number" min="0" max="5" step="any" inputmode="decimal"></label>
        <p class="muted small">비율은 쓰시는 증권사 앱에서 확인한 값을 넣으세요. 0이면 비용을 반영하지 않아요.
          이미 기록한 주문의 비용은 바뀌지 않아요.</p>
        <button type="submit">저장</button>
        <p id="m-msg" class="muted small"></p>
      </form>
      <form class="card" id="os-form">
        <h2>승인 주문 안전장치</h2>
        <label class="field"><span>화이트리스트</span><input id="os-wl" placeholder="KR:005930, US:AAPL"></label>
        <label class="field"><span>하루 주문 횟수</span><input id="os-n" type="number" min="1" max="20" step="1" inputmode="numeric"></label>
        <p class="muted small">화이트리스트에 있는 종목만 승인 주문을 요청할 수 있어요. 지금은 모의 모드만 있어요.</p>
        <button type="submit">저장</button>
        <p id="os-msg" class="muted small"></p>
      </form>
      <div class="card" id="toss-card">
        <h2>토스증권 연결 (조회 전용)</h2>
        <div class="row"><span>상태</span><span id="t-state" class="muted">확인 중…</span></div>
        <div class="dl"><button type="button" class="secondary" id="t-retry">지금 다시 연결</button></div>
        <p class="muted small">PC의 <code>.env</code>에 토스 <b>조회 전용 키</b>(TOSS_CLIENT_ID, TOSS_CLIENT_SECRET)를 넣고 앱을 다시 켜면
          현재가와 내 실제 보유를 토스에서 읽어요. 토스는 등록한 IP에서만 열려요. 주문은 보내지 않고, 연결이 안 되면 네이버·야후 시세로 동작해요.</p>
        <p id="t-msg" class="muted small"></p>
      </div>
      <div class="card" id="push-card">
        <h2>휴대폰 알림</h2>
        <div class="row"><span>이 기기</span><span id="p-state" class="muted">확인 중…</span></div>
        <div class="dl">
          <button type="button" id="p-on">알림 켜기</button>
          <button type="button" class="secondary" id="p-test">테스트 알림</button>
          <button type="button" class="secondary" id="p-off">이 기기 알림 끄기</button>
        </div>
        <p class="muted small">조건이 새로 충족되면 알려 드려요. PC 앱이 켜져 있어야 와요.
          아이폰은 Safari에서 '홈 화면에 추가'한 앱으로 열어야 켤 수 있어요 (iOS 16.4 이상, Tailscale https 주소).</p>
        <p id="p-msg" class="muted small"></p>
      </div>
      <div class="card">
        <h2>내보내기·백업</h2>
        <div class="dl">
          <a class="btnlink" href="/api/export/signals.csv">신호 기록 CSV</a>
          <a class="btnlink" href="/api/export/orders.csv">모의 주문 CSV</a>
          <a class="btnlink" href="/api/export/requests.csv">승인 주문 요청 CSV</a>
          <a class="btnlink" href="/api/backup.zip">전체 백업 (zip)</a>
        </div>
        <p class="muted small">CSV는 엑셀에서 바로 열려요. 백업에는 관심종목·조건·기록·설정이 들어 있고 PIN·키는 빠져요.
          내 기기 보관용이며 외부에 공유하지 마세요.</p>
      </div>
      <button class="secondary" id="logout">로그아웃</button>`,
    after: async () => {
      $("#logout").addEventListener("click", async () => {
        await api("/api/logout", { method: "POST" });
        showLogin();
      });
      setupPush();
      setupToss();
      api("/api/order-requests").then((d) => {
        $("#os-wl").value = d.settings.whitelist.join(", ");
        $("#os-n").value = d.settings.max_orders_per_day;
      }).catch(() => {});
      $("#os-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api("/api/order-settings", { method: "PUT", body: JSON.stringify({
            whitelist: $("#os-wl").value.split(/[,\s]+/).filter(Boolean), max_orders_per_day: Number($("#os-n").value) }) });
          $("#os-msg").textContent = "저장했어요.";
        } catch (err) { $("#os-msg").textContent = err.message; }
      });
      $("#mock-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api("/api/settings/mock", { method: "PUT", body: JSON.stringify({
            mock_capital_krw: Number($("#m-cap").value), fee_pct_kr: Number($("#m-fkr").value || 0),
            tax_pct_kr_sell: Number($("#m-tkr").value || 0), fee_pct_us: Number($("#m-fus").value || 0) }) });
          $("#m-msg").textContent = "저장했어요.";
        } catch (err) { $("#m-msg").textContent = err.message; }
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
        $("#m-cap").value = s.mock_capital_krw; $("#m-fkr").value = s.fee_pct_kr;
        $("#m-tkr").value = s.tax_pct_kr_sell; $("#m-fus").value = s.fee_pct_us;
      } catch (err) {
        $("#s-health").textContent = err.message;
      }
    },
  },
};

// ---- 토스 조회 연결 ----
function tossStateText(st) {
  if (!st.configured) return `<span class="muted">꺼짐 (키 없음) · 네이버·야후 시세 사용</span>`;
  if (st.ok) return `<b>연결됨</b>${st.last_ok_at ? ` · ${hhmm(st.last_ok_at)} 확인` : ""}`;
  return `<span class="error">연결 안 됨</span> · 공개 시세로 동작${st.retry_in_sec ? ` · ${Math.ceil(st.retry_in_sec / 60)}분 뒤 다시 시도` : ""}`;
}
async function setupToss() {
  const show = async () => {
    try {
      const st = await api("/api/toss/status");
      $("#t-state").innerHTML = tossStateText(st);
      $("#t-msg").textContent = st.error ? `오류: ${st.error}` : "";
    } catch (err) { $("#t-state").textContent = err.message; }
  };
  $("#t-retry").addEventListener("click", async () => {
    $("#t-msg").textContent = "연결해 보는 중…";
    try { await api("/api/toss/retry", { method: "POST" }); } catch (err) { $("#t-msg").textContent = err.message; }
    show();
  });
  show();
}

// ---- 휴대폰 알림 (웹 푸시) ----
function b64ToBytes(s) {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}
function pushSupported() {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}
function pushHint() {
  if (!window.isSecureContext) return "https 주소(Tailscale)로 열어야 알림을 켤 수 있어요.";
  const ios = /iPhone|iPad/.test(navigator.userAgent);
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (ios && !standalone) return "아이폰은 Safari 공유 버튼 → '홈 화면에 추가' 후 그 아이콘으로 열어 주세요.";
  return "이 브라우저는 알림을 지원하지 않아요.";
}
async function currentSub() {
  const reg = await navigator.serviceWorker.ready;
  return reg.pushManager.getSubscription();
}
async function setupPush() {
  const state = $("#p-state"), msg = $("#p-msg");
  const show = async () => {
    if (!pushSupported() || !window.isSecureContext) { state.textContent = "사용 불가"; msg.textContent = pushHint(); return; }
    if (Notification.permission === "denied") { state.textContent = "차단됨"; msg.textContent = "브라우저(또는 휴대폰) 설정에서 이 사이트 알림을 허용해 주세요."; return; }
    const sub = await currentSub().catch(() => null);
    state.textContent = sub ? "켜짐" : "꺼짐";
  };
  $("#p-on").addEventListener("click", async () => {
    msg.textContent = "";
    try {
      if (!pushSupported() || !window.isSecureContext) throw new Error(pushHint());
      if ((await Notification.requestPermission()) !== "granted") throw new Error("알림 권한을 허용해야 켤 수 있어요.");
      const { public_key } = await api("/api/push/key");
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(public_key) });
      const label = /iPhone|iPad/.test(navigator.userAgent) ? "iPhone" : /Android/.test(navigator.userAgent) ? "Android" : "PC";
      await api("/api/push/subscribe", { method: "POST", body: JSON.stringify({ subscription: sub.toJSON(), label }) });
      msg.textContent = "켰어요. '테스트 알림'으로 확인해 보세요.";
    } catch (err) { msg.textContent = err.message; }
    show();
  });
  $("#p-test").addEventListener("click", async () => {
    try {
      const r = await api("/api/push/test", { method: "POST" });
      msg.textContent = r.sent ? `보냈어요 (${r.sent}대). 몇 초 안에 와요.` : "보내지 못했어요. 알림을 껐다 다시 켜 보세요.";
    } catch (err) { msg.textContent = err.message; }
  });
  $("#p-off").addEventListener("click", async () => {
    try {
      const sub = await currentSub().catch(() => null);
      if (sub) {
        await api("/api/push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint: sub.endpoint }) });
        await sub.unsubscribe();
      }
      msg.textContent = "이 기기 알림을 껐어요.";
    } catch (err) { msg.textContent = err.message; }
    show();
  });
  show();
}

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
      ${r.card ? cardBox(r.card, r.currency) : ""}
      ${withName ? `<div class="rule-actions">
        <button class="secondary small-btn" data-act="toggle" data-id="${r.id}" data-on="${r.enabled ? 1 : 0}">${r.enabled ? "끄기" : "켜기"}</button>
        ${r.conds ? "" : `<button class="secondary small-btn" data-act="bt" data-id="${r.id}">백테스트</button>`}
        <button class="secondary small-btn danger" data-act="del" data-id="${r.id}">삭제</button></div>` : ""}
    </div>`;
}
// 신호 카드 (CLAUDE.md 5절)
function cardBox(c, cur, title = "") {
  if (!c) return "";
  if (!c.ok) return `<div class="preview"><div class="row small"><b>${esc(title || "신호 카드")}</b><span>${esc(c.decision || "확인 불가")}</span></div>
    ${(c.reasons || []).map((x) => `<p class="muted small">${esc(x)}</p>`).join("")}</div>`;
  const no = c.decision !== "후보";
  const ind = c.indicators || {};
  return `<div class="preview">
    <div class="row"><span>${esc(title || `신호 카드 · ${c.style_label}`)}</span><b class="${no ? "error" : ""}">${esc(c.decision)}</b></div>
    <div class="row small"><span>진입 구간</span><span>${fmtPrice(c.entry_low, cur)} ~ ${fmtPrice(c.entry_high, cur)}</span></div>
    <div class="row small"><span>손절 · 목표</span><span>${fmtPrice(c.stop, cur)} (-${c.stop_pct.toFixed(1)}%) · ${fmtPrice(c.target, cur)} (+${c.target_pct.toFixed(1)}%)</span></div>
    <div class="row small"><span>R:R (비용 반영)</span><span class="${c.rr >= c.min_rr ? "" : "error"}">${c.rr.toFixed(2)} (최소 ${c.min_rr})</span></div>
    <div class="row small"><span>제안 수량</span><span>${c.size ? (c.size.ok ? `${c.size.qty.toLocaleString("ko-KR")}주 (모의 계좌 기준)` : "0주") : "-"}</span></div>
    ${c.size && c.size.sector ? `<div class="row small"><span>섹터 30%</span><span>${esc(c.size.sector)}</span></div>` : ""}
    <div class="row small"><span>확신도</span><span>${esc(c.confidence)}</span></div>
    <p class="muted small">목표 기준: ${esc(c.target_basis)} · ATR(14) ${fmtPrice(c.atr, cur)} (${c.atr_pct.toFixed(1)}%) · 최대 ${c.max_days}거래일
      ${ind.ma20 != null ? ` · 20일선 ${fmtPrice(ind.ma20, cur)}` : ""}${ind.ma60 != null ? ` · 60일선 ${fmtPrice(ind.ma60, cur)}` : ""}${ind.rsi != null ? ` · RSI ${ind.rsi.toFixed(0)}` : ""}</p>
    <p class="small">반증: ${esc(c.falsify)}</p>
    <p class="muted small">확신도 이유: ${esc(c.confidence_why)}</p>
    ${c.reasons.map((w) => `<p class="warnbox">⛔ ${esc(w)}</p>`).join("")}
    <p class="muted small">데이터 한계: ${c.data_limits.map(esc).join(" · ")} · ${mdate(c.bar_date)} 봉 기준</p>
    <p class="muted small">${esc(c.note)} 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있어요.</p>
  </div>`;
}

function renderSignals(d) {
  $("#rules").innerHTML = d.rules.length ? d.rules.map((r) => ruleRow(r)).join("")
    : `<p class="muted">아직 조건이 없어요. 위의 <b>조건 추가</b>에서 만들어 보세요.</p>`;
  if (!d.rules.length && d.stocks.length) $("#rule-card").open = true;
  $("#events").innerHTML = d.events.length ? d.events.map((e) => `
      <div class="row small"><div><b>${esc(e.name)}</b> ${esc(e.rule)}<div class="muted">${esc(e.detail)}</div>
        ${e.card && e.card.ok ? `<div class="muted">카드: <b>${esc(e.card.decision)}</b> · 손절 ${fmtPrice(e.card.stop, e.market === "KR" ? "KRW" : "USD")} · 목표 ${fmtPrice(e.card.target, e.market === "KR" ? "KRW" : "USD")} · R:R ${e.card.rr.toFixed(2)}</div>` : ""}</div>
        <span class="muted nowrap">${e.at.slice(5, 16).replace("T", " ")}</span></div>`).join("")
    : `<p class="muted small">아직 기록된 신호가 없어요.</p>`;
}
function alertInline(msg) {
  const el = document.createElement("p");
  el.className = "error small"; el.textContent = msg;
  $("#view").prepend(el);
  setTimeout(() => el.remove(), 4000);
}

// ---- 리스크 점검 표시 ----
function optNum(sel) { const v = $(sel).value; return v === "" ? null : Number(v); }
function riskBox(r) {
  const cur = r.currency;
  return `
    <div class="preview">
      <div class="row"><span>제안 수량</span><b>${r.ok ? `${r.qty.toLocaleString("ko-KR")}주` : "매매 안 함"}</b></div>
      <div class="row small"><span>진입 · 손절 · 목표</span><span>${fmtPrice(r.entry, cur)} · ${fmtPrice(r.stop, cur)} · ${fmtPrice(r.target, cur)}</span></div>
      <div class="row small"><span>R:R (비용 반영)</span><span class="${r.rr >= r.limits.min_rr ? "" : "error"}">${r.rr.toFixed(2)} (최소 ${r.limits.min_rr})</span></div>
      <div class="row small"><span>손절 시 예상 손실</span><span>${fmtPrice(r.expected_loss_krw, "KRW")} (계좌 ${(r.expected_loss_krw / r.equity_krw * 100).toFixed(2)}%)</span></div>
      ${r.checks.map((c) => `<div class="row small"><span>${esc(c.name)} (${esc(c.limit)})${c.name === r.binding ? " ◀" : ""}</span><span>최대 ${c.max_qty.toLocaleString("ko-KR")}주</span></div>`).join("")}
      <div class="row small muted"><span>섹터 30%</span><span>${esc(r.sector)}</span></div>
      ${r.fx ? `<div class="row small muted"><span>환율</span><span>${r.fx.toFixed(2)}</span></div>` : ""}
      ${r.blocked.map((w) => `<p class="warnbox">⛔ ${esc(w)}</p>`).join("")}
      <p class="muted small">${esc(r.note)}</p>
    </div>`;
}

// ---- 승인 주문 표시 ----
const REQ_STATUS = { pending: "승인 대기", filled_mock: "모의 체결", rejected: "거절", expired: "만료", blocked: "차단", cancelled: "취소" };
function renderRequests(d) {
  const s = d.settings;
  const kill = $("#kill");
  kill.dataset.on = s.kill_switch ? "1" : "0";
  kill.textContent = s.kill_switch ? "주문 중지됨 · 해제" : "긴급 중지";
  kill.className = `small-btn nowrap ${s.kill_switch ? "killon" : "secondary danger"}`;
  const head = `<p class="muted small">화이트리스트: ${s.whitelist.length ? s.whitelist.map(esc).join(", ") : "없음 (설정에서 추가)"} · 하루 ${s.max_orders_per_day}회</p>`;
  const rows = d.requests.slice(0, 10).map((r) => {
    const o = r.order;
    const pendingUi = r.status === "pending" ? `
      <div class="two"><input id="pin-${r.id}" type="password" inputmode="numeric" placeholder="PIN">
        <button class="small-btn" data-req="${r.id}" data-act="approve">승인</button></div>
      <button class="secondary small-btn" data-req="${r.id}" data-act="reject">거절</button>
      <span class="muted small">만료 ${hhmm(r.expires_at)}</span>` : "";
    return `
      <div class="rule">
        <div class="rule-top"><div><b class="${o.side === "buy" ? "up" : "down"}">${o.side === "buy" ? "매수" : "매도"}</b> ${esc(o.name)}
          ${o.qty.toLocaleString("ko-KR")}주 × ${fmtPrice(o.price, o.currency)}</div>
          <span class="pill ${r.status === "pending" ? "on" : r.status === "filled_mock" ? "" : "warnpill"}">${REQ_STATUS[r.status] || r.status}</span></div>
        <div class="muted small">${r.created_at.slice(5, 16).replace("T", " ")}${o.stop ? ` · 손절 ${fmtPrice(o.stop, o.currency)} · 목표 ${fmtPrice(o.target, o.currency)}` : ""}${r.risk ? ` · R:R ${r.risk.rr.toFixed(2)}` : ""}${r.reason ? ` · ${esc(r.reason)}` : ""}</div>
        ${pendingUi}
      </div>`;
  }).join("");
  $("#reqs").innerHTML = head + (rows || `<p class="muted small">요청이 없어요. 아래 모의 주문 입력에서 <b>승인 주문으로 요청</b>을 누르세요.</p>`);
}

// ---- 자동매매 (모의) 표시 ----
const AUTO_ACT = { buy: "모의 매수", sell: "모의 매도", blocked: "차단", skip: "건너뜀", skip_entry: "진입 안 함", downgraded: "자동 중지" };
function renderWeekly(w) {
  const pct = (v, f = 2) => (v == null ? "-" : `${v > 0 ? "+" : ""}${v.toFixed(f)}%`);
  const lv = { ok: "on", gap: "warnpill", wait: "offpill", unknown: "offpill" };
  const rows = w.rows.map((r) => {
    const c = r.cumulative, e = r.expected || {};
    return `<div class="rule"><div class="rule-top"><b>${esc(r.name)}</b><span class="pill ${lv[r.verdict.level] || ""}">${esc({ ok: "정상 범위", gap: "큰 괴리", wait: "판단 보류", unknown: "확인 불가" }[r.verdict.level])}</span></div>
      <div class="small">이번 주 ${r.week.trades}건 ${r.week.pnl_krw ? `(${Math.round(r.week.pnl_krw).toLocaleString("ko-KR")}원)` : ""} · 누적 ${c.trades}건 · 보유 ${r.open}건</div>
      <div class="muted small">거래당 평균 모의 ${pct(c.avg_trade_pct)} vs 백테스트 ${pct(e.avg_trade_pct)} · 승률 ${pct(c.win_rate_pct, 1).replace("+", "")} vs ${pct(e.win_rate_pct, 1).replace("+", "")}${r.pace ? ` · 속도 ${r.pace.actual}건 / 기대 약 ${r.pace.expected.toFixed(1)}건` : ""}</div>
      <div class="muted small">${esc(r.verdict.text)}</div></div>`;
  }).join("");
  return `<p class="small">${esc(w.week)} (${esc(w.from)}~${esc(w.to)}) · 이번 주 청산 ${w.total_week.trades}건</p>${rows || `<p class="muted small">전략이 없어요.</p>`}
    <p class="muted small">${esc(w.criteria.note)} ${esc(w.note)}</p>`;
}

function renderAuto(d) {
  const s = d.settings, on = s.enabled;
  $("#au-pill").textContent = on ? "켜짐" : "꺼짐";
  $("#au-pill").className = `pill ${on ? "on" : "offpill"}`;
  const t = $("#au-toggle");
  t.dataset.on = on ? "1" : "0"; t.textContent = on ? "끄기" : "켜기";
  $("#au-pin").classList.toggle("hidden", on);
  const warns = [];
  if (d.kill_switch) warns.push("kill switch가 켜져 있어 자동매매가 멈춰 있어요.");
  if (s.downgraded) warns.push(`자동으로 꺼졌어요 (${esc(s.downgraded.at.slice(5, 16).replace("T", " "))}): ${esc(s.downgraded.reason)}`);
  const missing = s.strategies.filter((x) => (x.kind === "basket" ? x.tickers.map((t) => t.ticker) : [x.ticker])
    .some((t) => !d.whitelist.includes(`${x.market}:${t}`)));
  if (missing.length) warns.push(`화이트리스트에 없는 전략 종목: ${missing.map((x) => esc(x.name)).join(", ")} (설정 탭에서 추가해야 주문돼요)`);
  $("#au-warn").innerHTML = warns.map((w) => `<p class="error small">${w}</p>`).join("");
  $("#s-buys").value = s.max_auto_buys_per_day; $("#s-win").value = s.entry_window_min; $("#s-gap").value = s.max_gap_pct;
  const g = d.gate;
  $("#au-gate").innerHTML = g.checks.map((c) => `<div class="rule-top"><span>${c.ok ? "✓" : "○"} ${esc(c.name)}</span><span class="muted small">${esc(c.detail)}</span></div>`).join("")
    + `<p class="muted small">${esc(g.note)}</p>`;
  $("#au-open").innerHTML = d.open.length ? d.open.map((p) => {
    const cur = p.market === "KR" ? "KRW" : "USD";
    return `<div class="rule"><div class="rule-top"><b>${esc(p.name)}</b><span class="muted small">${mdate(p.opened_at)} 진입</span></div>
      <div class="muted small">${p.qty.toLocaleString("ko-KR")}주 × ${fmtPrice(p.entry_price, cur)} · 손절 ${fmtPrice(p.stop, cur)} · 목표 ${fmtPrice(p.target, cur)} · 최대 ${p.max_days}거래일</div></div>`;
  }).join("") : `<p class="muted small">없어요.</p>`;
  $("#au-strats").innerHTML = s.strategies.length ? s.strategies.map((x) => `
    <div class="rule"><div class="rule-top"><div><b>${esc(x.name)}</b> <span class="muted small">${esc(x.market)}:${esc(x.ticker)}</span></div>
      <span class="pill ${x.enabled ? "on" : "offpill"}">${x.enabled ? "켜짐" : "꺼짐"}</span></div>
      <div class="small">${esc(x.rule_text)} · 손절 ${x.stop_pct}% · 목표 ${x.target_pct}% · 최대 ${x.max_days}일</div>
      <div class="muted small">${x.kind === "basket"
        ? `walk-forward ${fmtPct(x.backtest.wf_total_pct)} (${x.backtest.wf_trades}건) · OOS ${fmtPct(x.backtest.out_sample_return_pct)} (${x.backtest.trades}건) · ${esc(x.backtest.report)} (과거 성과)`
        : `백테스트 검증 ${fmtPct(x.backtest.in_sample_return_pct)} · 확인 ${fmtPct(x.backtest.out_sample_return_pct)} · 거래 ${x.backtest.trades ?? "-"}건 (과거 성과)`}</div>
      <div class="rule-actions"><button class="secondary small-btn" data-sid="${x.id}" data-act="${x.enabled ? "off" : "on"}">${x.enabled ? "끄기" : "켜기"}</button>
        <button class="secondary small-btn danger" data-sid="${x.id}" data-act="del">삭제</button></div></div>`).join("")
    : `<p class="muted small">전략이 없어요. 아래에서 추가하세요.</p>`;
  $("#au-events").innerHTML = d.events.length ? d.events.map((e) => `
    <div class="rule"><div class="rule-top"><span><b>${esc(AUTO_ACT[e.action] || e.action)}</b> ${esc(e.name || "")}</span>
      <span class="muted small">${esc((e.at || "").slice(5, 16).replace("T", " "))}</span></div>
      <div class="muted small">${esc(e.detail)}</div></div>`).join("") : `<p class="muted small">아직 기록이 없어요.</p>`;
}

function renderScreen(d) {
  if (!d || !d.created_at) return `<p class="muted small">아직 스크리닝한 적이 없어요.</p>`;
  const cur = d.market === "KR" ? "KRW" : "USD";
  const u = d.universe, ex = u.excluded || {};
  const cards = d.candidates.map((c) => {
    const r = c.risk || {};
    const add = esc(JSON.stringify({ ticker: c.ticker, market: c.market, name: c.name }));
    return `<div class="rule"><div class="rule-top"><div><b>${esc(c.name)}</b> <span class="muted small">${esc(c.market)}:${esc(c.ticker)}${c.sector ? ` · ${esc(c.sector)}` : ""}</span></div>
      <span class="pill">${esc(c.style_label)}</span></div>
      <div class="small">${c.why.map(esc).join(" · ")}</div>
      ${c.stop == null ? `<div class="muted small">신호 카드 확인 불가</div>` : `<div class="small">진입 ${fmtPrice(c.entry_low, cur)}~${fmtPrice(c.entry_high, cur)} · 손절 ${fmtPrice(c.stop, cur)} (-${c.stop_pct.toFixed(1)}%) · 목표 ${fmtPrice(c.target, cur)} (+${c.target_pct.toFixed(1)}%, ${esc(c.target_basis)}) · 최대 ${c.max_days}거래일
        · R:R ${r.rr == null ? "-" : r.rr.toFixed(2)} · <b>${esc(c.decision)}</b></div>`}
      ${c.falsify ? `<div class="muted small">반증: ${esc(c.falsify)}</div>` : ""}
      ${c.flows ? `<div class="muted small">수급: ${esc(c.flows.text)}${c.flows.both_buying ? " · 외국인·기관 동반 순매수" : ""}</div>` : ""}
      <div class="muted small">리스크 점검: ${r.ok ? `통과, 제안 ${r.qty}주 (모의 계좌 기준)` : `막힘 · ${(r.problems || []).map(esc).join(" ")}`} · 확신도 ${esc(c.confidence)} (${esc(c.confidence_why)})</div>
      <div class="muted small">${mdate(c.bar_date)} 봉 기준 · 20일 평균 거래대금 ${fmtPrice(c.amount20, cur)}</div>
      <div class="rule-actions">${c.in_watchlist ? `<span class="muted small">이미 관심종목</span>`
        : `<button class="secondary small-btn" data-add="${add}">관심종목 추가</button>`}</div></div>`;
  }).join("");
  return `<div class="card"><h2>후보 <span class="muted small">스윙 ${d.counts.swing} · 단기 ${d.counts.short}</span></h2>
    <p class="small">${esc(d.created_at.slice(5, 16).replace("T", " "))} · ${esc(d.session)} · 전체 ${u.total}개 → 필터 후 ${u.after_filter}개 → ${d.scanned}개 훑음</p>
    ${cards || `<p class="muted small">조건에 맞는 후보가 없어요. 오늘은 해당 없음 (기본값은 '매매 안 함').</p>`}
    ${d.sectors && d.sectors.length ? `<details><summary class="small">주도 섹터 (훑은 종목의 60일 상대강도 평균)</summary>
      ${d.sectors.map((x) => `<div class="row small"><span>${esc(x.sector)} <span class="muted">${x.count}개</span></span><span class="${dirClass(x.avg_rs_pct)}">${x.avg_rs_pct > 0 ? "+" : ""}${x.avg_rs_pct.toFixed(1)}%p</span></div>`).join("")}
      <p class="muted small">섹터 출처: ${esc(d.sector_source || "-")}. 훑은 종목만으로 계산해 섹터 전체와 다를 수 있어요.</p></details>` : ""}
    <details><summary class="small">제외·출처</summary>
      <p class="muted small">제외: 거래대금 부족 ${ex.low_amount ?? 0} · 주가 하한 ${ex.low_price ?? 0} · 관리종목 ${ex.warning ?? 0} · 스팩 ${ex.spac ?? 0} · 우선주 ${ex.preferred ?? 0} · 값 없음 ${ex.no_data ?? 0}
        · 일봉 부족 ${d.no_data} · 20일 평균 거래대금 부족 ${d.thin}</p>
      <p class="muted small">종목 목록: ${esc(u.source || "-")} (${esc(u.date || "-")}${u.stale ? ", 오늘 못 받아 이전 목록" : ""}) · 일봉: ${esc(d.bars_source)} · 지수 ${esc(d.index.ticker)}${d.index.ok ? "" : " 확인 불가"}</p>
    </details>
    ${d.notes.map((n) => `<p class="muted small">${esc(n)}</p>`).join("")}
    <p class="muted small">금융 자문이 아니며 최종 판단과 책임은 사용자에게 있어요.</p></div>`;
}

function renderFinder(f) {
  if (!f || !f.tested) return `<p class="muted small">아직 찾은 적이 없어요.</p>`;
  const lv = { strong: ["강함", "on"], pass: ["게이트만 통과", "warnpill"] };
  const cands = f.candidates.map((c) => {
    const r = c.result, [t, cls] = lv[r.level] || ["-", ""];
    const data = esc(JSON.stringify({ ticker: c.ticker, market: c.market, params: c.params }));
    return `<div class="rule"><div class="rule-top"><div><b>${esc(c.name)}</b> <span class="muted small">${esc(c.label)}</span></div>
      <span class="pill ${cls}">${t}</span></div>
      <div class="muted small">검증 ${fmtPct(r.in_sample_pct)} · 확인 ${fmtPct(r.out_sample_pct)} · 전체 ${fmtPct(r.full_pct)} (보유만 ${fmtPct(r.buy_hold_pct)}) · 거래 ${r.trades}건 · MDD ${fmtPct(r.mdd_pct)} · 주변값 ${r.grid_positive}/9</div>
      ${r.reasons.length ? `<div class="muted small">약점: ${r.reasons.map(esc).join(" ")}</div>` : ""}
      <div class="rule-actions"><button class="secondary small-btn" data-cand="${data}">등록</button></div></div>`;
  }).join("");
  const presets = f.by_preset.map((p) => `<tr><th>${esc(p.label)}</th><td>${p.passed}/${p.tested}</td></tr>`).join("");
  return `<p class="small">${esc(f.created_at.slice(5, 16).replace("T", " "))} · ${f.tested}개 시험 · 통과 ${f.passed} · 강함 ${f.strong}</p>
    ${cands || `<p class="muted small">게이트를 통과한 후보가 없어요. 기본값은 '매매 안 함'이에요.</p>`}
    <details><summary class="small">전략별 통과 비율</summary><div class="tablewrap"><table class="bt"><tbody>${presets}</tbody></table></div></details>
    ${f.notes.map((n) => `<p class="muted small">${esc(n)}</p>`).join("")}`;
}

// ---- 모의 주문 표시 ----
function krw(v) { return v == null ? "확인 불가" : fmtPrice(v, "KRW"); }
function signed(v) { return v == null ? "확인 불가" : `${v > 0 ? "+" : ""}${fmtPrice(v, "KRW")}`; }
function renderOrders(d) {
  const p = d.portfolio;
  if (p.error) { $("#pf").innerHTML = `<p class="error">${esc(p.error)}</p>`; }
  else {
    const unreal = p.rows.reduce((a, r) => (a == null || r.pnl_krw == null ? null : a + r.pnl_krw), 0);
    $("#pf").innerHTML = `
      <h2>모의 계좌</h2>
      <div class="row"><span>평가 총액</span><b>${krw(p.equity_krw)}</b></div>
      <div class="row"><span>현금</span><span>${krw(p.cash_krw)}${p.cash_pct != null ? ` (${p.cash_pct.toFixed(1)}%)` : ""}</span></div>
      <div class="row"><span>평가손익</span><span class="${dirClass(unreal)}">${signed(unreal)}</span></div>
      <div class="row"><span>실현손익</span><span class="${dirClass(p.realized_krw)}">${signed(p.realized_krw)}</span></div>
      <div class="row small muted"><span>비용 합계 · 시작 자금</span><span>${krw(p.costs_krw)} · ${krw(p.settings.mock_capital_krw)}</span></div>
      ${p.fx ? `<div class="row small muted"><span>환율 USD/KRW</span><span>${p.fx.rate ? p.fx.rate.toFixed(2) : "확인 불가"} · ${esc(p.fx.source || "")} ${hhmm(p.fx.at)}</span></div>` : ""}
      ${p.unpriced.length ? `<p class="warnbox">현재가를 못 가져온 종목: ${p.unpriced.map(esc).join(", ")}</p>` : ""}
      ${p.rows.length ? `<h2 class="mt">보유</h2>` + p.rows.map((r) => `
        <div class="rule">
          <div class="rule-top"><b>${esc(r.name)}</b><span class="${dirClass(r.pnl_krw)}">${r.pnl_pct == null ? "-" : fmtPct(r.pnl_pct)}</span></div>
          <div class="muted small">${r.qty.toLocaleString("ko-KR")}주 · 평균 ${fmtPrice(r.avg_local, r.currency)} · 현재 ${fmtPrice(r.price, r.currency)}
            · 비중 ${r.weight_pct == null ? "-" : r.weight_pct.toFixed(1) + "%"}${r.weight_pct > d.limits.position_pct ? " ⚠" : ""}</div>
          <div class="small">평가손익 <span class="${dirClass(r.pnl_krw)}">${signed(r.pnl_krw)}</span></div>
        </div>`).join("") : `<p class="muted small mt">보유 중인 모의 종목이 없어요.</p>`}`;
  }
  $("#olog").innerHTML = d.orders.length ? d.orders.map((o) => `
    <div class="row small ${o.voided ? "voided" : ""}">
      <div><b class="${o.side === "buy" ? "up" : "down"}">${o.side === "buy" ? "매수" : "매도"}</b> ${esc(o.name)}
        ${o.qty.toLocaleString("ko-KR")}주 × ${fmtPrice(o.price, o.currency)}
        <div class="muted">${o.at.slice(5, 16).replace("T", " ")}${o.memo ? ` · ${esc(o.memo)}` : ""}${o.voided ? " · 취소됨" : ""}</div></div>
      ${o.voided ? "" : `<button class="secondary small-btn" data-void="${o.id}">기록 취소</button>`}
    </div>`).join("") : `<p class="muted small">아직 모의 주문 기록이 없어요.</p>`;
  if (!d.orders.length && d.stocks.length) $("#order-card").open = true;
}

function renderWatchlist(d) {
  $("#sessions").innerHTML = Object.values(d.sessions).map((s) =>
    `<span class="pill ${s.state === "open" ? "on" : ""}">${s.market === "KR" ? "국내" : "미국"} ${esc(s.label)}${
      s.next_open ? ` · 다음 개장 ${mdate(s.next_open)}` : ""}${s.holidays_checked === false ? " · 휴장 여부 확인 불가" : ""}</span>`).join("");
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

// ---- 매매 일지 표시 ----
function wonSigned(v) { return v == null ? "확인 불가" : `<span class="${dirClass(v)}">${v > 0 ? "+" : ""}${fmtPrice(v, "KRW")}</span>`; }
function statsRows(s) {
  const pct0 = (v) => (v == null ? "확인 불가" : `${v.toFixed(0)}%`);
  return `
    <div class="row small"><span>완료 거래</span><span>${s.trades}건 (이익 ${s.wins} · 손실 ${s.losses})</span></div>
    <div class="row small"><span>승률</span><span>${pct0(s.win_rate_pct)}</span></div>
    <div class="row small"><span>평균 이익 / 평균 손실</span><span>${pctOr(s.avg_win_pct)} / ${pctOr(s.avg_loss_pct)}</span></div>
    <div class="row small"><span>손익비</span><span>${s.payoff == null ? "확인 불가" : s.payoff.toFixed(2)}</span></div>
    <div class="row small"><span>거래당 기대값</span><span>${wonSigned(s.expectancy_krw)}</span></div>
    <div class="row small"><span>합계 손익 (비용 ${fmtPrice(s.costs_krw, "KRW")})</span><span>${wonSigned(s.total_pnl_krw)}</span></div>
    <div class="row small"><span>평균 R</span><span>${s.avg_r == null ? "확인 불가" : `${s.avg_r > 0 ? "+" : ""}${s.avg_r.toFixed(2)}R (${s.r_count}건)`}</span></div>
    <div class="row small"><span>규칙 지킨 비율</span><span>${s.rules_followed_pct == null ? "메모 없음" : `${pct0(s.rules_followed_pct)} (${s.rules_judged}건 응답)`}</span></div>
    ${s.no_plan ? `<div class="row small"><span>손절·목표 없이 한 거래</span><span class="warn">${s.no_plan}건</span></div>` : ""}
    ${s.small_sample && s.trades ? `<div class="warnbox">거래 ${s.trades}건으로 표본이 적어 결론을 유보해요.</div>` : ""}`;
}
function renderJournal(d) {
  const p = d.progress;
  $("#jr-top").innerHTML = `
    <div class="card"><h2>기록 진행</h2>
      <div class="row small"><span>첫 모의 주문</span><span>${p.first || "아직 없음"}</span></div>
      <div class="row small"><span>기록 기간</span><span>${p.days}일 / 목표 ${p.goal_days}일</span></div>
      <div class="bar"><span style="width:${p.pct.toFixed(0)}%"></span></div>
      <p class="muted small">실계좌·자동화 논의는 최소 3개월 기록과 비용 반영 후 성과가 확인된 뒤에만 해요.</p>
    </div>
    <div class="card"><h2>전체 성적</h2>${statsRows(d.overall)}</div>`;
  $("#jr-weeks").innerHTML = d.weeks.length ? d.weeks.map((w) => `
    <details class="week"><summary><b>${esc(w.week)}</b> <span class="muted small">${w.from.slice(5)}~${w.to.slice(5)}</span>
      <span class="right">${w.trades}건 ${wonSigned(w.total_pnl_krw)}</span></summary>
      ${statsRows(w)}
      <form data-week="${esc(w.week)}" class="add-form">
        <textarea name="memo" rows="3" maxlength="2000" placeholder="이번 주 잘한 점, 고칠 점, 다음 주 할 일">${esc(w.memo)}</textarea>
        <button type="submit" class="secondary">복기 메모 저장</button><p class="msg muted small"></p>
      </form></details>`).join("") : `<p class="muted small">아직 끝난 거래가 없어요. 모의 주문으로 사고 다 팔면 여기에 주별로 모여요.</p>`;
  const F = { yes: "지킴", no: "안 지킴", unknown: "모름" };
  $("#jr-trades").innerHTML = d.trades.length ? d.trades.map((t) => {
    const n = t.note || {};
    const cur = t.market === "KR" ? "KRW" : "USD";
    return `
    <details class="trade"><summary>
      <div class="rule-top"><div><b>${esc(t.name)}</b> <span class="muted small">${esc(t.ticker)}</span></div>
        <div class="right">${t.status === "open" ? `<span class="pill">보유 중</span> ${wonSigned(t.unrealized_krw)}` : `${pctOr(t.return_pct)} ${wonSigned(t.pnl_krw)}`}</div></div>
      <div class="muted small">${t.opened_at.slice(2, 10)} → ${t.closed_at ? t.closed_at.slice(2, 10) : "보유 중"}${t.days ? ` (${t.days}일)` : ""}
${t.status === "open" ? "" : ` · ${esc(t.vs_plan)}`}${t.r_multiple != null ? ` · ${t.r_multiple > 0 ? "+" : ""}${t.r_multiple.toFixed(2)}R` : ""}${n.followed ? ` · 규칙 ${F[n.followed]}` : ""}</div>
    </summary>
      <div class="row small"><span>수량 · 평균 매수 / 매도</span><span>${t.qty_bought}주 · ${fmtNum(t.avg_buy, cur)} / ${fmtNum(t.avg_sell, cur)}</span></div>
      <div class="row small"><span>손절 · 목표</span><span>${fmtNum(t.stop, cur)} · ${fmtNum(t.target, cur)}</span></div>
      <div class="row small"><span>비용</span><span>${fmtPrice(t.costs_krw, "KRW")}</span></div>
      <div class="row small"><span>연결된 신호</span><span>${t.signal ? esc(t.signal.rule) : "없음"}</span></div>
      ${t.entry_memo ? `<div class="row small"><span>진입 메모</span><span>${esc(t.entry_memo)}</span></div>` : ""}
      <form data-trade="${esc(t.id)}" class="add-form">
        <input name="exit_reason" maxlength="300" placeholder="청산 이유 (예: 손절가 도달)" value="${esc(n.exit_reason || "")}">
        <select name="followed">${["unknown", "yes", "no"].map((k) => `<option value="${k}" ${n.followed === k ? "selected" : ""}>규칙(손절·목표·한도) ${F[k]}</option>`).join("")}</select>
        <textarea name="lesson" rows="2" maxlength="500" placeholder="배운 점">${esc(n.lesson || "")}</textarea>
        <button type="submit" class="secondary">메모 저장</button><p class="msg muted small"></p>
      </form>
    </details>`;
  }).join("") : `<p class="muted small">아직 모의 주문이 없어요.</p>`;
  $("#jr-compare").innerHTML = d.compare.length ? `<div class="card"><h2>백테스트 vs 실제(모의)</h2>
    <div class="tablewrap"><table class="bt"><thead><tr><th></th><th>거래</th><th>승률</th><th>거래당 평균</th></tr></thead><tbody>
    ${d.compare.map((c) => `
      <tr><th colspan="4">${esc(c.name)} · ${esc(c.rule)}</th></tr>
      <tr><th>실제</th><td>${c.actual.trades}</td><td>${c.actual.win_rate_pct == null ? "-" : c.actual.win_rate_pct.toFixed(0) + "%"}</td><td>${pctCell(c.actual.avg_trade_pct)}</td></tr>
      <tr><th>백테스트</th>${c.backtest ? `<td>${c.backtest.trades}</td><td>${c.backtest.win_rate_pct == null ? "-" : c.backtest.win_rate_pct.toFixed(0) + "%"}</td><td>${pctCell(c.backtest.avg_trade_pct)}</td>`
        : `<td colspan="3" class="muted">같은 조건 백테스트 없음</td>`}</tr>`).join("")}
    </tbody></table></div><p class="muted small">진입 전 5일 안에 그 종목 조건 신호가 있었던 거래만 묶었어요.</p></div>` : "";
}

// ---- 브리핑 표시 ----
function fmtNum(v, cur) { return v == null ? "확인 불가" : cur ? fmtPrice(v, cur) : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 2 }); }
function pctOr(v) { return v == null ? `<span class="muted">확인 불가</span>` : `<span class="${dirClass(v)}">${fmtPct(v)}</span>`; }
const DISC_LV = { block: ["심각", "error"], warn: ["주의", "warn"], info: ["", "muted"] };

function discBox(x) {
  if (!x || !x.ok) return `<p class="muted small">${esc((x && x.text) || "공시 확인 불가")}</p>`;
  const a = x.assess || {};
  const top = (a.block || []).length || (a.warn || []).length
    ? `<p class="small ${(a.block || []).length ? "error" : "warn"}">${esc(x.text)}</p>` : `<p class="small">${esc(x.text)}</p>`;
  const ed = x.earnings_date ? `<p class="small">다음 실적 발표 예정 ${esc(x.earnings_date)}${a.days_to_earnings != null ? ` (D-${a.days_to_earnings})` : ""} · 출처 yfinance 일정 (보조)</p>` : "";
  const rows = (x.items || []).slice(0, 8).map((i) => `<div class="row small"><span>${esc(i.date)}</span>
    <span>${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title)}</a>` : esc(i.title)}
    <span class="${DISC_LV[i.level][1]}">${esc(i.kind)}${DISC_LV[i.level][0] ? " " + DISC_LV[i.level][0] : ""}</span></span></div>`).join("");
  return `${top}${ed}${rows || `<p class="muted small">최근 90일 공시 없음</p>`}
    <p class="muted small">출처 ${esc(x.source || "-")} · ${hhmm(x.fetched_at)} 조회${x.stale ? " (이전 값)" : ""}. 분류는 제목 규칙이라 틀릴 수 있어요. 원문을 확인하세요.</p>`;
}

function fundBox(x, cur) {
  if (!x || !x.ok) return `<p class="muted small">${esc((x && x.text) || "재무 확인 불가")}</p>`;
  const s = x.summary || {}, a = x.assess || {};
  const f = (v, d = 1, u = "") => (v == null ? "확인 불가" : v.toFixed(d) + u);
  const sg = (v) => (v == null ? "확인 불가" : `<span class="${dirClass(v)}">${v > 0 ? "+" : ""}${v.toFixed(1)}%</span>`);
  const big = (v) => (v == null ? "확인 불가" : cur === "KRW" ? `${Math.round(v / 1e8).toLocaleString("ko-KR")}억원` : `$${(v / 1e9).toFixed(1)}B`);
  const rows = [["PER", f(s.per)], ["PBR", f(s.pbr, 2)], ["ROE", f(s.roe, 1, "%")], ["영업이익률", f(s.op_margin, 1, "%")],
    [s.debt_ratio != null ? "부채비율" : "부채/자본", f(s.debt_ratio != null ? s.debt_ratio : s.debt_to_equity, 0, "%")],
    ["분기 매출 (전년 대비)", sg(s.q_revenue_yoy)], ["분기 영업이익 (전년 대비)", sg(s.q_op_yoy)],
    ["연간 매출 (전년 대비)", sg(s.revenue_yoy)], ["시가총액", big(s.marcap)]];
  return `${(a.warn || []).length ? `<p class="small warn">주의: ${esc(a.warn.join(", "))}</p>` : ""}
    ${(a.good || []).length ? `<p class="small">${esc(a.good.join(", "))}</p>` : ""}
    ${rows.map(([k, v]) => `<div class="row small"><span>${k}</span><span>${v}</span></div>`).join("")}
    <p class="muted small">${esc(x.period || "")} · 출처 ${esc(x.source || "-")} · ${hhmm(x.fetched_at)} 조회${x.stale ? " (이전 값)" : ""}. 재무는 근거 중 하나일 뿐이에요.</p>`;
}

function renderBrief(b) {
  const at = (iso) => (iso ? iso.slice(5, 16).replace("T", " ") : "확인 불가");
  const STATUS_T = { met: "충족", not_met: "미충족", no_data: "데이터 부족", off: "꺼짐" };
  const okMark = (ok) => (ok === false ? `<span class="error">확인 필요</span>` : ok === true ? "정상" : `<span class="muted">확인 불가</span>`);
  $("#br-body").innerHTML = `
    <div class="card">
      <h2>${esc(b.title)} <span class="muted small">${esc(b.date)}</span></h2>
      <div class="muted small">작성 ${at(b.created_at)} (한국시간) · ${esc(b.session_note)}</div>
      <div class="preview"><ul class="small">${b.summary.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
    </div>
    <div class="card"><h2>지수·환율</h2>
      ${b.indexes.map((i) => `<div class="row small"><div><b>${esc(i.name)}</b><div class="muted">${i.error ? esc("가격을 못 받았어요: " + i.error) : `${mdate(i.bar_date)} 봉 · ${esc(i.source)}`}</div></div>
        <div class="right">${fmtNum(i.close)}<div>${pctOr(i.change_pct)}</div></div></div>`).join("")}
      ${b.fx ? `<div class="row small"><div><b>USD/KRW</b><div class="muted">${mdate(b.fx.bar_date)} 봉 · ${esc(b.fx.source)}</div></div>
        <div class="right">${fmtNum(b.fx.rate)}<div>${pctOr(b.fx.change_pct)}</div></div></div>` : `<div class="row small"><b>USD/KRW</b><span class="muted">확인 불가</span></div>`}
    </div>
    <div class="card"><h2>관심종목</h2>
      ${b.stocks.length ? b.stocks.map((s) => `
        <div class="rule">
          <div class="rule-top"><div><b>${esc(s.name)}</b> <span class="muted small">${esc(s.ticker)}</span></div>
            <div class="right">${fmtNum(s.close, s.currency)} ${pctOr(s.change_pct)}</div></div>
          ${s.error ? `<div class="error small">가격을 못 받았어요: ${esc(s.error)}</div>` : `
          <div class="small">5일 ${pctOr(s.ret5_pct)} · 20일 ${pctOr(s.ret20_pct)} · 1년 고점 대비 ${pctOr(s.from_high_pct)}</div>
          <div class="small muted">거래량 ${s.vol_ratio == null ? "확인 불가" : `20일 평균의 ${s.vol_ratio.toFixed(1)}배`} · RSI(14) ${s.rsi14 == null ? "확인 불가" : s.rsi14.toFixed(0)}
            · 20일선 ${s.above_ma20 == null ? "확인 불가" : s.above_ma20 ? "위" : "아래"}</div>
          <div class="small muted">${mdate(s.bar_date)} 봉 · ${esc(s.source || "")} · ${hhmm(s.fetched_at)} 조회${s.stale ? " (이전 값)" : ""}</div>`}
        </div>`).join("") : `<p class="muted small">이 시장 관심종목이 없어요.</p>`}
    </div>
    ${b.macro ? `<div class="card"><h2>매크로 · 시장 환경 ${b.macro.ok ? `<span class="${b.macro.regime.level >= 2 ? "error" : b.macro.regime.level === 1 ? "warn" : ""}">${esc(b.macro.regime.label)}</span>` : ""}</h2>
      ${b.macro.ok ? `${b.macro.regime.why.length ? `<p class="small">${esc(b.macro.regime.why.join(", "))}</p>` : ""}
        ${b.macro.rows.map((r) => `<div class="row small"><span>${esc(r.name)}</span><span>${esc(r.text)}
          <span class="muted">20일 ${r.chg20 == null ? "-" : (r.chg20 > 0 ? "+" : "") + r.chg20.toFixed(2)} · ${esc(r.date)}</span></span></div>`).join("")}
        <p class="muted small">출처 ${esc(b.macro.source)} · ${at(b.macro.fetched_at)} 조회${b.macro.stale ? " (이전 값)" : ""}. 관측일 기준이라 하루 이상 늦을 수 있어요. ${esc(b.macro.regime.note)}</p>`
        : `<p class="muted small">${esc(b.macro.text)}</p>`}</div>` : ""}
    ${b.disclosures ? `<div class="card"><h2>공시 (최근 3일)·실적 일정</h2>${b.disclosures.length ? b.disclosures.map((r) => `
      <div class="row small"><div><b>${esc(r.name)}</b> <span class="muted">${esc(r.date)}</span><div>${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)}</a>` : esc(r.title)}</div></div>
        <div class="right ${DISC_LV[r.level][1]}">${esc(r.kind)} ${DISC_LV[r.level][0]}</div></div>`).join("") : `<p class="muted small">최근 3일 공시 없음</p>`}
      ${(b.disclosures_missing || []).length ? `<p class="muted small">공시 확인 불가: ${esc(b.disclosures_missing.join(", "))} (키·연결)</p>` : ""}</div>` : ""}
    ${b.holdings.length ? `<div class="card"><h2>모의 보유 종목</h2>${b.holdings.map((h) => `
      <div class="row small"><div><b>${esc(h.name)}</b> ${h.qty}주<div class="muted">평균 ${fmtNum(h.avg, h.currency)} · 현재 ${fmtNum(h.price, h.currency)}
        ${h.stop || h.target ? `<br>손절 ${fmtNum(h.stop, h.currency)} · 목표 ${fmtNum(h.target, h.currency)}` : ""}</div>
        ${h.near.length ? `<div class="warn">${esc(h.near.join(", "))}</div>` : ""}</div>
        <div class="right">${pctOr(h.pnl_pct)}<div class="muted">비중 ${h.weight_pct == null ? "확인 불가" : h.weight_pct.toFixed(1) + "%"}</div></div></div>`).join("")}</div>` : ""}
    <div class="card"><h2>조건 상태</h2>
      ${b.rules.length ? b.rules.map((r) => `<div class="row small"><div><b>${esc(r.name)}</b> ${esc(r.text)}<div class="muted">${esc(r.detail || "")}</div></div>
        <span class="nowrap">${STATUS_T[r.status] || esc(r.status)}</span></div>`).join("") : `<p class="muted small">조건이 없어요.</p>`}
      ${b.events.length ? `<p class="small"><b>지난 24시간 기록</b></p>${b.events.map((e) => `<div class="small">${at(e.at)} ${esc(e.name)} · ${esc(e.rule)}</div>`).join("")}` : ""}
    </div>
    <div class="card"><h2>리스크 상태 (모의 계좌)</h2>
      ${b.risk.map((r) => `<div class="row small"><div>${esc(r.name)}<div class="muted">${esc(r.limit)}</div></div>
        <div class="right">${esc(r.value)}<div>${okMark(r.ok)}</div></div></div>`).join("")}
    </div>
    <p class="muted small">${esc(b.disclaimer)}</p>`;
}

// ---- 백테스트 결과 ----
function num2(v, d = 2) { return v == null ? "-" : Number(v).toFixed(d); }
function pctCell(v) { return v == null ? "-" : `<span class="${dirClass(v)}">${fmtPct(v)}</span>`; }
function curveSvg(curve) {
  if (curve.length < 2) return "";
  const W = 320, H = 150, P = 4;
  const vals = curve.flatMap((c) => [c.strategy, c.buy_hold]).filter((v) => v != null);
  const min = Math.min(...vals), max = Math.max(...vals), span = max - min || 1;
  const line = (key) => curve.filter((c) => c[key] != null).map((c, i, arr) =>
    `${(P + (curve.indexOf(c) / (curve.length - 1)) * (W - 2 * P)).toFixed(1)},${(H - P - ((c[key] - min) / span) * (H - 2 * P)).toFixed(1)}`).join(" ");
  const y1 = (H - P - ((1 - min) / span) * (H - 2 * P)).toFixed(1);
  return `
    <svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="자산 변화 그래프">
      <line x1="0" x2="${W}" y1="${y1}" y2="${y1}" stroke="var(--line)" stroke-dasharray="4 4"/>
      <polyline points="${line("buy_hold")}" fill="none" stroke="var(--muted)" stroke-width="1.5"/>
      <polyline points="${line("strategy")}" fill="none" stroke="var(--accent)" stroke-width="2"/>
    </svg>
    <div class="row small muted"><span><b style="color:var(--accent)">━</b> 조건대로 매매 · <b>━</b> 그냥 보유</span>
      <span>${mdate(curve[0].date)} ~ ${mdate(curve[curve.length - 1].date)}</span></div>`;
}
function renderBacktest(r) {
  const m = r.metrics, cols = [["full", "전체"], ["in_sample", "앞 70%"], ["out_sample", "뒤 30%"], ["buy_hold", "그냥 보유"]];
  const rowsDef = [
    ["기간", (x) => x.start ? `${x.start.slice(2, 7).replace("-", ".")}~<br>${x.end.slice(2, 7).replace("-", ".")}` : "-"],
    ["거래 수", (x) => x.trades ?? "-"],
    ["총수익", (x) => pctCell(x.total_return_pct)],
    ["연평균", (x) => pctCell(x.cagr_pct)],
    ["최대 낙폭", (x) => pctCell(x.mdd_pct)],
    ["샤프", (x) => num2(x.sharpe)],
    ["승률", (x) => x.win_rate_pct == null ? "-" : `${x.win_rate_pct.toFixed(0)}%`],
    ["평균 이익/손실", (x) => x.avg_win_pct == null && x.avg_loss_pct == null ? "-" : `${fmtPct(x.avg_win_pct)}<br>${fmtPct(x.avg_loss_pct)}`],
    ["손익비", (x) => num2(x.payoff)],
    ["평균 보유일", (x) => num2(x.avg_days, 1)],
    ["보유한 날 비율", (x) => x.exposure_pct == null ? "-" : `${x.exposure_pct.toFixed(0)}%`],
  ];
  const p = r.params, v = r.verdict;
  const gridRows = [...new Set(r.grid.map((g) => g.stop_pct))].map((sp) => `<tr><th>손절 ${sp}%</th>${
    r.grid.filter((g) => g.stop_pct === sp).map((g) => `<td>${pctCell(g.total_return_pct)}<div class="muted">${g.trades}건</div></td>`).join("")}</tr>`).join("");
  const targets = [...new Set(r.grid.map((g) => g.target_pct))];
  $("#bt-result").innerHTML = `
    <div class="card">
      <h2>${esc(r.name)} <span class="muted small">${esc(r.ticker)}</span></h2>
      <div>${esc(r.rule_text)} → 다음 날 시가 진입, 손절 ${p.stop_pct}% · 목표 ${p.target_pct}% · 최대 ${p.max_days}일</div>
      <div class="${v.level === "ok" ? "preview" : "warnbox"}"><b>${esc(v.title)}</b>
        <ul class="small">${v.reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      ${curveSvg(r.curve)}
      <div class="tablewrap"><table class="bt">
        <thead><tr><th></th>${cols.map(([, n]) => `<th>${n}</th>`).join("")}</tr></thead>
        <tbody>${rowsDef.map(([label, f]) => `<tr><th>${label}</th>${cols.map(([k]) => `<td>${f(m[k] || {})}</td>`).join("")}</tr>`).join("")}</tbody>
      </table></div>
      <p class="muted small">앞 70%는 조건을 정할 때 본 구간, 뒤 30%는 처음 보는 구간이라고 생각하면 돼요. 뒤 30%에서도 비슷해야 믿을 만해요.</p>
    </div>
    <div class="card"><h2>주변 값 점검 (총수익)</h2>
      <div class="tablewrap"><table class="bt"><thead><tr><th></th>${targets.map((t) => `<th>목표 ${t}%</th>`).join("")}</tr></thead>
      <tbody>${gridRows}</tbody></table></div>
      <p class="muted small">손절·목표를 조금 바꿔도 결과가 비슷해야 우연이 아닐 가능성이 커요.</p></div>
    <div class="card"><h2>거래 목록 <span class="muted small">최근 ${Math.min(30, r.trades.length)} / ${r.trades.length}건</span></h2>
      ${r.trades.length ? r.trades.slice(-30).reverse().map((t) => `
        <div class="row small"><div>${t.entry_date.slice(2)} → ${t.exit_date.slice(2)} <span class="muted">(${t.days}일, ${esc(t.reason)})</span>
          <div class="muted">${fmtPrice(t.entry, r.currency)} → ${fmtPrice(t.exit, r.currency)}</div></div>
          <span class="${dirClass(t.return_pct)} nowrap">${fmtPct(t.return_pct)}</span></div>`).join("")
        : `<p class="muted small">이 기간에 조건이 새로 충족된 적이 없어 거래가 없어요.</p>`}
    </div>
    <div class="card"><h2>데이터·가정</h2>
      <div class="row small"><span>출처</span><span>${esc(r.data.source)}</span></div>
      <div class="row small"><span>데이터 기간</span><span>${r.data.first} ~ ${r.data.last} (${r.data.bars}일)</span></div>
      <div class="row small"><span>받은 시각</span><span>${r.data.fetched_at.slice(0, 16).replace("T", " ")}</span></div>
      <div class="row small"><span>수수료 · 매도세 · 슬리피지</span><span>${p.fee_pct}% · ${p.sell_tax_pct}% · ${p.slippage_pct}%</span></div>
      <ul class="small muted">${r.limits.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
      <p class="small muted">${esc(r.disclaimer)}</p>
    </div>`;
  $("#bt-result").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderBatch(r) {
  const s = r.summary, v = r.verdict, p = r.params;
  const ok = r.rows.filter((x) => !x.error), bad = r.rows.filter((x) => x.error);
  const sumRows = [
    ["계산한 종목", `${s.tested}개${s.failed ? ` <span class="muted">(실패 ${s.failed})</span>` : ""}`],
    ["거래 합계", `${s.trades}건`],
    ["승률", s.win_rate_pct == null ? "-" : `${s.win_rate_pct.toFixed(0)}%`],
    ["거래 1건 평균 / 중앙값", `${pctCell(s.avg_trade_pct)} / ${pctCell(s.median_trade_pct)}`],
    ["이익 합 ÷ 손실 합", num2(s.profit_factor)],
    ["플러스인 종목", `${s.positive_stocks} / ${s.tested}`],
    ["뒤 30%에서 플러스", `${s.oos_positive} / ${s.oos_tested}`],
    ["그냥 보유보다 나은 종목", `${s.beat_buy_hold} / ${s.tested}`],
    ["평균 총수익 (조건 / 보유)", `${pctCell(s.avg_total_return_pct)} / ${pctCell(s.avg_buy_hold_pct)}`],
    ["평균 최대 낙폭", pctCell(s.avg_mdd_pct)],
  ];
  $("#bt-result").innerHTML = `
    <div class="card">
      <h2>여러 종목 백테스트 <span class="muted small">${s.tested}개 종목</span></h2>
      <div>${esc(r.rule_text)} → 다음 날 시가 진입, 손절 ${p.stop_pct}% · 목표 ${p.target_pct}% · 최대 ${p.max_days}일 · 최근 ${p.years}년</div>
      <div class="${v.level === "ok" ? "preview" : "warnbox"}"><b>${esc(v.title)}</b>
        <ul class="small">${v.reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      <div class="tablewrap"><table class="bt"><tbody>${sumRows.map(([k, x]) => `<tr><th>${k}</th><td class="right">${x}</td></tr>`).join("")}</tbody></table></div>
    </div>
    <div class="card"><h2>종목별 결과</h2>
      <div class="tablewrap"><table class="bt">
        <thead><tr><th>종목</th><th class="nowrap">거래</th><th class="nowrap">총수익</th><th class="nowrap">뒤 30%</th><th class="nowrap">보유</th></tr></thead>
        <tbody>${ok.map((x) => `<tr>
          <th><a href="#" data-member="${esc(x.id)}">${esc(x.name)}</a> <span class="muted">${esc(x.ticker)}</span><div class="muted">${x.verdict === "ok" ? "플러스" : "근거 부족"} · 주변 ${x.grid_positive}/9</div></th>
          <td>${x.trades ?? 0}</td><td>${pctCell(x.total_return_pct)}</td>
          <td>${x.out_sample_trades ? pctCell(x.out_sample_pct) : "-"}</td><td>${pctCell(x.buy_hold_pct)}</td></tr>`).join("")}</tbody>
      </table></div>
      ${bad.length ? `<p class="error small">계산 못 한 종목: ${bad.map((x) => `${esc(x.name)} (${esc(x.error)})`).join(", ")}</p>` : ""}
      <p class="muted small">종목 이름을 누르면 그 종목의 자세한 리포트가 열려요. "주변"은 손절·목표를 조금 바꾼 9가지 중 플러스인 수예요.</p>
    </div>
    <div class="card"><h2>데이터·가정</h2>
      ${ok.map((x) => `<div class="small" style="margin:6px 0"><b>${esc(x.name)}</b> <span class="muted">${esc(x.ticker)}</span> · ${esc(x.source)}
        <div class="muted">${x.period} · 받은 시각 ${x.fetched_at.slice(0, 16).replace("T", " ")}</div></div>`).join("")}
      <ul class="small muted">${r.limits.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
      <p class="small muted">${esc(r.disclaimer)}</p>
    </div>`;
  $("#bt-result").scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---- 종목 상세 ----
function chartSvg(bars, cur, ma20 = null, ma60 = null) {
  if (bars.length < 2) return `<p class="muted">차트를 그릴 데이터가 부족해요.</p>`;
  const W = 320, H = 140, P = 4;
  const closes = bars.map((b) => b.close);
  const all = closes.concat((ma20 || []).filter((v) => v != null), (ma60 || []).filter((v) => v != null));
  const min = Math.min(...all), max = Math.max(...all), span = max - min || 1;
  const x = (i) => (P + (i / (closes.length - 1)) * (W - 2 * P)).toFixed(1);
  const y = (c) => (H - P - ((c - min) / span) * (H - 2 * P)).toFixed(1);
  const line = (vals) => vals.map((c, i) => (c == null ? null : `${x(i)},${y(c)}`)).filter(Boolean).join(" ");
  const up = closes[closes.length - 1] >= closes[0];
  const ma = (vals, color, dash) => vals && vals.some((v) => v != null)
    ? `<polyline points="${line(vals)}" fill="none" stroke="${color}" stroke-width="1.2" stroke-dasharray="${dash}"/>` : "";
  const lo = Math.min(...closes), hi = Math.max(...closes);
  return `
    <svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="종가와 이동평균 차트">
      ${ma(ma60, "var(--muted)", "4 3")}${ma(ma20, "#d97706", "")}
      <polyline points="${line(closes)}" fill="none" stroke="var(${up ? "--up" : "--down"})" stroke-width="2" stroke-linejoin="round"/>
    </svg>
    <div class="row small muted"><span>${mdate(bars[0].date)} ~ ${mdate(bars[bars.length - 1].date)} 종가${ma20 ? " · 주황 20일선 · 회색 점선 60일선" : ""}</span>
      <span>최저 ${fmtPrice(lo, cur)} · 최고 ${fmtPrice(hi, cur)}</span></div>`;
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
      <div class="card">${chartSvg(d.bars, d.currency, d.ma20, d.ma60)}</div>
      <div class="card"><h2>섹터 · 상대강도</h2>
        <div class="row small"><span>섹터</span><span>${d.sector ? `<b>${esc(d.sector.sector)}</b>${d.sector.industry && d.sector.industry !== d.sector.sector ? ` · ${esc(d.sector.industry.slice(0, 40))}` : ""}` : "확인 불가"}</span></div>
        <p class="muted small">출처: ${d.sector ? esc(d.sector.source) : "자동 분류에서 못 찾았어요"}. 섹터 30% 한도 계산에 써요.</p>
        <form id="sec-form" class="two"><input id="sec-in" maxlength="30" placeholder="섹터 직접 지정 (비우면 자동)" value="${d.sector && d.sector.user ? esc(d.sector.sector) : ""}">
          <button class="secondary small-btn" type="submit">저장</button></form>
        <p id="sec-msg" class="muted small"></p>
        ${d.strength ? ["20", "60"].filter((n) => d.strength[`rs${n}`] != null).map((n) => `<div class="row small"><span>${n}일 수익률 vs ${esc(d.strength.index)}</span>
          <span>${fmtPct(d.strength[`ret${n}`])} vs ${fmtPct(d.strength[`idx${n}`])} → <b class="${dirClass(d.strength[`rs${n}`])}">${d.strength[`rs${n}`] > 0 ? "+" : ""}${d.strength[`rs${n}`].toFixed(1)}%p</b></span></div>`).join("")
          + `<p class="muted small">상대강도 = 종목 수익률 - 지수 수익률. ${mdate(d.strength.bar_date)} 봉 기준, 지수 출처 ${esc(d.strength.index_source || "-")}.</p>` : `<p class="muted small">지수 대비 상대강도 확인 불가</p>`}
      </div>
      ${market === "KR" ? `<div class="card"><h2>수급 (외국인·기관)</h2>
        ${d.flows && d.flows.ok ? `<p class="small">${esc(d.flows.text)}${d.flows.summary.foreign_ratio != null ? ` · 외국인 보유 ${d.flows.summary.foreign_ratio.toFixed(1)}%` : ""}</p>
          ${d.flows.summary.recent.slice().reverse().map((x) => `<div class="row small"><span>${esc(x.date)}</span>
            <span>외국인 <span class="${dirClass(x.foreign)}">${x.foreign == null ? "-" : `${x.foreign > 0 ? "+" : ""}${Math.round(x.foreign).toLocaleString("ko-KR")}`}</span>
            · 기관 <span class="${dirClass(x.institution)}">${x.institution == null ? "-" : `${x.institution > 0 ? "+" : ""}${Math.round(x.institution).toLocaleString("ko-KR")}`}</span></span></div>`).join("")}
          <p class="muted small">단위 주. ${esc(d.flows.summary.from)}~${esc(d.flows.summary.to)} · 출처 ${esc(d.flows.source)} · ${hhmm(d.flows.fetched_at)} 조회${d.flows.stale ? " (이전 값)" : ""}. 수급은 근거 중 하나일 뿐이에요.</p>`
          : `<p class="muted small">${esc((d.flows && d.flows.text) || "수급 확인 불가")}</p>`}</div>` : ""}
      <div class="card"><h2>재무·밸류</h2>${fundBox(d.fundamentals, d.currency)}</div>
      <div class="card"><h2>공시·실적 일정</h2>${discBox(d.disclosures)}</div>
      <div class="card"><h2>지금 진입한다면 (신호 카드)</h2>
        <p class="muted small">조건 충족과 상관없이, 마지막 봉 기준으로 손절·목표·R:R을 계산해 본 거예요. R:R 1.5 미만이면 '매매 안 함'.</p>
        ${["swing", "short"].map((k) => d.cards && d.cards[k] ? `<details ${k === "swing" ? "open" : ""}><summary class="small">${k === "swing" ? "스윙" : "단기"} · ${esc(d.cards[k].decision)}</summary>
          ${cardBox(d.cards[k], d.currency, k === "swing" ? "스윙" : "단기")}</details>` : "").join("")}</div>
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
      <button id="mock-order">이 종목 모의 주문</button>
      <button class="secondary danger" id="del">관심종목에서 삭제 (이 종목의 조건도 삭제)</button>`;
    $("#sec-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const r = await api(`/api/sectors/${market}/${encodeURIComponent(ticker)}`, { method: "PUT", body: JSON.stringify({ sector: $("#sec-in").value }) });
        $("#sec-msg").textContent = r.sector ? `저장했어요: ${r.sector.sector} (${r.sector.source})` : "지정을 해제했어요 (자동 분류도 없음).";
      } catch (err) { $("#sec-msg").textContent = err.message; }
    });
    $("#mock-order").addEventListener("click", () => {
      sessionStorage.setItem("orderPreset", `${market}/${ticker}`);
      location.hash = "#orders";
    });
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
    a.classList.toggle("active", a.dataset.tab === (TABS[key] ? (tab.nav || key) : "watchlist")));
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
