// 홈 화면 앱 설치용 최소 서비스 워커.
// 시세 데이터는 캐시하지 않는다(항상 서버에서 새로 받음). 화면 파일만 오프라인 대비로 보관.
const CACHE = "st-shell-v1";
const SHELL = ["/", "/static/style.css", "/static/app.js", "/static/icon.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
  self.clients.claim();
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return;
  // 네트워크 우선, 실패하면 저장된 화면 파일
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});
