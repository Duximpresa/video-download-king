"""Isolated, ephemeral Qt browser for Douyin's normal public page requests."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def run(input_path: str, output_path: str) -> int:
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtNetwork import QNetworkCookie, QNetworkProxy
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript

    config = json.loads(Path(input_path).read_text(encoding="utf-8"))
    media_id = config["media_id"]
    if not isinstance(media_id, str) or not media_id.isdigit():
        return 1
    app = QApplication([sys.argv[0]])
    proxy_url = QUrl(config.get("proxy") or "")
    if proxy_url.host():
        kind = QNetworkProxy.Socks5Proxy if proxy_url.scheme().startswith("socks") else QNetworkProxy.HttpProxy
        QNetworkProxy.setApplicationProxy(QNetworkProxy(
            kind, proxy_url.host(), proxy_url.port(1080 if kind == QNetworkProxy.Socks5Proxy else 8080),
            proxy_url.userName(), proxy_url.password(),
        ))
    else:
        QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.NoProxy))
    profile = QWebEngineProfile(app)  # off-the-record: no account/browser state on disk
    page = QWebEnginePage(profile, app)
    page.setAudioMuted(True)
    def retry_with_cookies() -> None:
        if completed or not config.get("cookies"):
            return
        # Try a fresh public session first: exported challenge cookies can be stale.
        for name, value in config["cookies"].items():
            if name.startswith("__ac_"):
                continue
            cookie = QNetworkCookie(name.encode(), (value or "").encode())
            cookie.setDomain(".douyin.com")
            cookie.setPath("/")
            profile.cookieStore().setCookie(cookie, QUrl("https://www.douyin.com"))
        QTimer.singleShot(300, lambda: page.load(QUrl(f"https://www.douyin.com/video/{media_id}")))

    script = QWebEngineScript()
    script.setWorldId(QWebEngineScript.MainWorld)
    script.setInjectionPoint(QWebEngineScript.DocumentCreation)
    script.setSourceCode("""
        (() => {
          const accept = data => {
            const detail = data && data.aweme_detail;
            if (detail && String(detail.aweme_id) === MEDIA_ID)
              window.__vdkDetail = JSON.stringify(detail);
          };
          const originalFetch = window.fetch;
          window.fetch = function(...args) {
            const pending = originalFetch.apply(this, args);
            pending.then(response => {
              if (response.url.includes('/aweme/v1/web/aweme/detail/'))
                response.clone().json().then(accept).catch(() => {});
            }).catch(() => {});
            return pending;
          };
          const send = XMLHttpRequest.prototype.send;
          XMLHttpRequest.prototype.send = function(...args) {
            this.addEventListener('load', () => {
              if (!(this.responseURL || '').includes('/aweme/v1/web/aweme/detail/')) return;
              try { accept(this.responseType === 'json' ? this.response : JSON.parse(this.responseText)); }
              catch (_) {}
            });
            return send.apply(this, args);
          };
        })();
    """.replace("MEDIA_ID", json.dumps(media_id)))
    page.scripts().insert(script)
    completed = False

    def receive(value: str) -> None:
        nonlocal completed
        if completed or not value:
            return
        try:
            detail = json.loads(value)
            if str(detail.get("aweme_id")) != media_id or not detail.get("video") and not detail.get("images"):
                return
        except (ValueError, TypeError, AttributeError):
            return
        completed = True
        Path(output_path).write_text(json.dumps(detail, ensure_ascii=False), encoding="utf-8")
        app.quit()

    poll = QTimer(app)
    poll.timeout.connect(lambda: page.runJavaScript("window.__vdkDetail || ''", receive))
    poll.start(300)
    QTimer.singleShot(config.get("timeout", 45) * 1000, app.quit)
    QTimer.singleShot(20000, retry_with_cookies)
    page.load(QUrl(f"https://www.douyin.com/video/{media_id}"))
    app.exec()
    poll.stop()
    page.deleteLater()
    return 0 if completed else 1


if __name__ == "__main__":
    raise SystemExit(run(*sys.argv[1:3]))
