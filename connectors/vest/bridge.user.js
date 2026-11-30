// ==UserScript==
// @name         Vest token bridge
// @namespace    trading-connector
// @version      2
// @description  Send the current Vest user JWT to the loopback connector bridge.
// @match        https://next.vestmarkets.com/*
// @run-at       document-start
// @grant        unsafeWindow
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// ==/UserScript==
(function () {
  'use strict';

  // Paste the port and key printed by `python -m connectors.vest.bridge`.
  const PORT = 8765;
  const KEY = 'PASTE_BRIDGE_KEY';

  const page = typeof unsafeWindow !== 'undefined' ? unsafeWindow : window;
  const RequestCtor = page.Request;
  const HeadersCtor = page.Headers;

  // --- token validation (keep in sync with bridge.py) ---
  const GATEWAY = 'api-gateway.hz.vestmarkets.com';

  function isGateway(value) {
    try {
      const url = new URL(typeof value === 'string' ? value : value && value.url, page.location.href);
      return url.protocol === 'https:' && url.host === GATEWAY;
    } catch (e) {
      return false;
    }
  }

  function isUserToken(token) {
    if (typeof token !== 'string') return false;
    const parts = token.split('.');
    if (parts.length !== 3) return false;
    try {
      let payload = parts[1].replace(/-/g, '+').replace(/_/g, '/');
      while (payload.length % 4) payload += '=';
      const claims = JSON.parse(page.atob(payload));
      if (!claims || typeof claims !== 'object') return false;
      if (claims.userId === undefined || claims.userId === null || claims.userId === '') return false;
      if (claims.accountId !== undefined && claims.accountId !== null) return false;
      const exp = Number(claims.exp);
      return Number.isFinite(exp) && exp * 1000 > Date.now();
    } catch (e) {
      return false;
    }
  }
  // --- end token validation ---

  // --- sender (keep in sync with bridge tests) ---
  function createSender(post, valid, retryBaseMs, retryMaxMs) {
    let last = '';
    let inflight = '';
    let retryTimer = 0;
    let retryMs = 0;

    function scheduleRetry(token) {
      if (retryTimer) return;
      retryMs = retryMs ? Math.min(retryMs * 2, retryMaxMs) : retryBaseMs;
      retryTimer = setTimeout(function () {
        retryTimer = 0;
        if (token !== last && valid(token)) send(token);
      }, retryMs);
    }

    function send(token) {
      if (!valid(token) || token === last || token === inflight) return;
      inflight = token;
      post(token, function (ok) {
        if (inflight === token) inflight = '';
        if (ok) {
          last = token;
          retryMs = 0;
          if (retryTimer) {
            clearTimeout(retryTimer);
            retryTimer = 0;
          }
        } else {
          scheduleRetry(token);
        }
      });
    }

    return send;
  }
  // --- end sender ---

  const send = createSender(function (token, done) {
    GM_xmlhttpRequest({
      method: 'POST',
      url: `http://127.0.0.1:${PORT}/token`,
      headers: { 'Content-Type': 'application/json', 'X-Bridge-Key': KEY },
      data: JSON.stringify({ token }),
      timeout: 5000,
      onload: function (response) {
        done(response.status >= 200 && response.status < 300);
      },
      onerror: function () { done(false); },
      ontimeout: function () { done(false); },
    });
  }, isUserToken, 3000, 60000);

  function bearer(headers) {
    if (!headers) return null;
    if (HeadersCtor && headers instanceof HeadersCtor) return headers.get('authorization');
    return headers.Authorization || headers.authorization || null;
  }

  // fetch tap: only Vest's own gateway requests, only a user-scoped JWT.
  const nativeFetch = page.fetch;
  if (typeof nativeFetch === 'function') {
    page.fetch = function (input, init) {
      try {
        if (isGateway(input)) {
          const value = bearer((init && init.headers)
            || (RequestCtor && input instanceof RequestCtor ? input.headers : null));
          if (typeof value === 'string' && value.startsWith('Bearer ')) send(value.slice(7));
        }
      } catch (e) {}
      return nativeFetch.apply(this, arguments);
    };
  }

  // XHR tap: remember the request URL, then check the gateway before the header.
  const XHR = page.XMLHttpRequest;
  if (XHR && XHR.prototype) {
    const open = XHR.prototype.open;
    const setHeader = XHR.prototype.setRequestHeader;
    XHR.prototype.open = function (method, url) {
      try { this.__vestBridgeUrl = url; } catch (e) {}
      return open.apply(this, arguments);
    };
    XHR.prototype.setRequestHeader = function (name, value) {
      try {
        if (isGateway(this.__vestBridgeUrl)
          && String(name).toLowerCase() === 'authorization'
          && typeof value === 'string' && value.startsWith('Bearer ')) {
          send(value.slice(7));
        }
      } catch (e) {}
      return setHeader.apply(this, arguments);
    };
  }

  // Vest broadcasts its session to sibling tabs; ask for a snapshot too.
  try {
    const channel = new page.BroadcastChannel('vest-session-sync');
    channel.onmessage = function (event) {
      const pair = event && event.data && event.data.snapshot && event.data.snapshot.userPair;
      if (pair && typeof pair.accessToken === 'string') send(pair.accessToken);
    };
    channel.postMessage({ type: 'request-session' });
  } catch (e) {}
})();
