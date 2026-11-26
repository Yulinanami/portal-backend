# ruff: noqa: E501
"""自包含认证页面模板与 /sso-assets 静态脚本（彻底脱离旧版 src/portal/app.py）。"""

from __future__ import annotations

import html
import json

AUTH_CSS = (
    ":root{--bg:#f2f5fb;--surface:#fff;--ink:#0f172a;--muted:#526176;--line:#dfe6f1;"
    "--brand:#2563eb;--brand2:#7c3aed;--error:#b42318;--ok:#087751}"
    "@media(prefers-color-scheme:dark){:root{--bg:#0a1020;--surface:#121b2d;"
    "--ink:#e7eef9;--muted:#a2b1c7;--line:#293851;--brand:#679bff;--brand2:#b296ff;"
    "--error:#ffb4ac;--ok:#6de4b3}}"
    "*{box-sizing:border-box}html{min-height:100%;background:var(--bg)}"
    "body{margin:0;min-height:100vh;"
    "background:radial-gradient(1200px 600px at 10% -10%,"
    "color-mix(in srgb,var(--brand) 12%,transparent),transparent 60%),"
    "radial-gradient(900px 500px at 100% 0%,"
    "color-mix(in srgb,var(--brand2) 10%,transparent),transparent 55%),var(--bg);"
    'color:var(--ink);font:15px/1.65 -apple-system,"Segoe UI","PingFang SC",'
    '"Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}'
    "a{color:var(--brand);text-underline-offset:4px}button{font:inherit;cursor:pointer}"
    "button:disabled{cursor:wait;opacity:.55}"
    "button:focus-visible,a:focus-visible{outline:3px solid var(--brand);outline-offset:5px}"
    "[hidden]{display:none!important}.wrap{max-width:1120px;margin:auto;padding:26px 22px 10px}"
    ".auth{max-width:760px;margin:40px auto 0}"
    ".auth-head{text-align:center;margin-bottom:26px}"
    ".brand{display:inline-block;font-size:13px;font-weight:600;color:var(--muted);"
    "text-decoration:none;margin-bottom:28px}"
    "h1{font-size:26px;line-height:1.4;margin:0 0 8px;letter-spacing:.2px}"
    ".auth-head p{margin:0;color:var(--muted);font-size:13.5px}"
    ".auth-options{display:grid;grid-template-columns:1fr 1fr;gap:16px}"
    ".opt{display:flex;gap:14px;align-items:center;text-align:left;padding:22px 20px;"
    "border-radius:18px;background:var(--surface);color:var(--ink);border:1px solid var(--line);"
    "box-shadow:0 10px 30px rgba(15,23,42,.06);transition:border-color .18s,box-shadow .18s}"
    ".opt:hover:not(:disabled){border-color:var(--brand);box-shadow:0 14px 34px rgba(15,23,42,.10)}"
    ".opt-ico{width:44px;height:44px;flex:0 0 auto;border-radius:13px;display:grid;"
    "place-items:center;font-size:21px;font-weight:700;color:#fff;"
    "background:linear-gradient(135deg,#2563eb,#7c3aed)}"
    ".alt .opt-ico{background:linear-gradient(135deg,#0284c7,#0891b2)}"
    ".opt-title,.opt-desc{display:block}.opt-title{font-weight:650;font-size:15px}"
    ".opt-desc{color:var(--muted);font-size:12.5px;margin-top:3px}"
    ".status{text-align:center;color:var(--muted);font-size:13px;margin-top:20px;"
    "min-height:24px;overflow-wrap:anywhere}.status p{margin:0}"
    ".status[data-state=error]{color:var(--error)}.status[data-state=success]{color:var(--ok)}"
    ".status[data-state=checking] p:before{content:'';display:inline-block;width:12px;height:12px;"
    "margin-right:8px;border:2px solid var(--line);border-top-color:var(--brand);"
    "border-radius:50%;vertical-align:-3px;animation:spin .8s linear infinite}"
    ".request-id{display:block;font-size:11px;margin-top:6px;color:var(--muted)}"
    ".primary,.secondary{border:1px solid var(--line);padding:10px 18px;border-radius:10px;"
    "background:var(--surface);color:var(--ink);min-height:44px}"
    ".primary{background:#2563eb;border-color:#2563eb;color:#fff}"
    ".text-button{display:block;background:none;border:0;color:var(--brand);"
    "margin:10px auto 0;padding:8px 16px}"
    ".help{font-size:12px;color:var(--muted);text-align:center;margin:22px 0 0}"
    "footer{color:var(--muted);font-size:12px;text-align:center;padding:30px 20px 34px}"
    ".account{max-width:460px}.identity{border:1px solid var(--line);border-radius:18px;"
    "background:var(--surface);padding:28px;text-align:center}"
    ".identity-actions{display:flex;justify-content:center;gap:12px;flex-wrap:wrap}"
    ".identity-actions a{display:inline-block;text-decoration:none}"
    "@keyframes spin{to{transform:rotate(360deg)}}"
    "@media(max-width:720px){.auth-options{grid-template-columns:1fr}"
    ".wrap{padding:20px 16px 10px}.auth{margin-top:22px}.brand{margin-bottom:24px}"
    ".opt{min-height:100px}h1{font-size:24px}}"
    "@media(prefers-reduced-motion:reduce){*,*:before{animation:none!important;transition:none!important}}"
)

PLATFORM_LOGIN_JS = """(function () {
  'use strict';
  const config = JSON.parse(document.getElementById('platform-config').textContent);
  const $ = id => document.getElementById(id);
  let active = null, generation = 0;
  function status(text, state, requestId = '') {
    $('hint').textContent = text;
    $('status').dataset.state = state;
    $('request-id').textContent = requestId ? '查询编号：' + requestId : '';
    $('request-id').hidden = !requestId;
  }
  function ready() {
    $('retry').disabled = false;
    $('retry').textContent = '使用 OIDC 登录';
    status('使用院网身份登录' + config.name, 'ready');
  }
  function externalUrl(value) {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
      throw new Error('平台返回了无效授权地址，请联系管理员。');
    }
    return url.href;
  }
  async function login() {
    if (active || $('retry').disabled) return;
    const controller = new AbortController();
    active = controller;
    const current = ++generation;
    $('retry').disabled = true;
    $('retry').textContent = '正在登录…';
    status('正在使用 OIDC 登录' + config.name + '…', 'checking');
    const timeout = setTimeout(() => controller.abort(), 16000);
    try {
      const response = await fetch(config.prepareUrl, {
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      const body = await response.json();
      if (current !== generation) return;
      if (response.status === 401) {
        const raw = body.data && body.data.login_url;
        const url = raw && new URL(raw, location.origin);
        if (!url || url.origin !== location.origin) {
          throw new Error('门户会话已过期，请返回门户重新登录。');
        }
        location.replace(url.href);
        return;
      }
      if (!response.ok || body.code !== 'OK') {
        const error = new Error(body.message || '暂时无法登录' + config.name + '，请稍后重试。');
        error.requestId = body.request_id;
        throw error;
      }
      const target = externalUrl(body.data && body.data.authorization_url);
      status('正在前往统一身份认证，完成后进入' + config.name + '…', 'checking');
      location.replace(target);
    } catch (error) {
      if (current !== generation) return;
      const text = error.name === 'AbortError'
        ? '登录请求超时，请检查院网连接后重试。'
        : error instanceof SyntaxError || error instanceof TypeError
          ? '无法获取授权地址，请检查服务后重试。'
          : error.message;
      status(text, 'error', error.requestId);
      $('retry').disabled = false;
      $('retry').textContent = '重新使用 OIDC 登录';
    } finally {
      clearTimeout(timeout);
      if (active === controller) active = null;
    }
  }
  $('retry').addEventListener('click', login);
  function stop() { generation += 1; if (active) active.abort(); active = null; }
  $('cancel').addEventListener('click', stop);
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', event => { if (event.persisted) { stop(); ready(); } });
  ready();
})();"""

PLATFORM_DISPLAY_NAMES: dict[str, str] = {
    "newapi": "模型服务",
    "aistation": "算力平台",
    "dify": "智能体平台",
    "research": "科研助手",
    "datahub": "科研数据平台",
    "skillhub": "SkillHub",
    "mcphub": "MCPHub",
    "edu": "在线教育",
}


def get_sso_asset(name: str) -> tuple[bytes, str] | None:
    if name == "platform-login.js":
        return PLATFORM_LOGIN_JS.encode("utf-8"), "text/javascript; charset=utf-8"
    if name == "auth.css":
        return AUTH_CSS.encode("utf-8"), "text/css; charset=utf-8"
    return None


def render_error_page(message: str, detail: str = "") -> str:
    extra = f'<div class="panel"><code>{html.escape(detail)}</code></div>' if detail else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录失败 · 统一门户</title><style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;
background:#f2f5fb;font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#0f172a}}
.card{{width:min(460px,92vw);padding:34px 36px;background:#fff;border:1px solid #e3e9f3;border-radius:16px;
box-shadow:0 18px 44px rgba(15,23,42,.12)}}h1{{font-size:21px;margin:0 0 14px}}
.err{{background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;padding:12px 14px;border-radius:10px;
font-size:14px;margin-bottom:16px}}.panel{{background:#f8fafc;border:1px solid #e2e8f0;
padding:10px 12px;border-radius:8px;margin-bottom:16px;overflow-x:auto}}
.btn{{display:inline-block;padding:10px 20px;border-radius:9px;background:#2563eb;color:#fff;
text-decoration:none;font-weight:600;font-size:14px}}
</style></head><body><div class="card"><h1>登录失败</h1>
<div class="err">{html.escape(message)}</div>{extra}
<a class="btn" href="/login">重新登录</a></div></body></html>"""


def render_admin_login_page(message: str = "", username: str = "", csrf: str = "") -> str:
    notice = f'<p class="err">{html.escape(message)}</p>' if message else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>管理员登录 · 统一门户</title><style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;
background:#f2f5fb;font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#0f172a}}
.card{{width:min(420px,92vw);padding:34px 36px;background:#fff;border:1px solid #e3e9f3;border-radius:16px;
box-shadow:0 18px 44px rgba(15,23,42,.12)}}h1{{font-size:21px;margin:0 0 6px}}
.sub{{color:#64748b;font-size:13px;margin:0 0 24px}}label{{display:block;font-size:13px;color:#334155;margin:0 0 16px}}
input{{display:block;width:100%;margin-top:7px;padding:11px 12px;border:1px solid #cfd9e8;border-radius:9px;
font:14px inherit;color:#0f172a;background:#fff}}input:focus{{outline:2px solid #93c5fd;border-color:#2563eb}}
button{{width:100%;padding:11px 14px;border:0;border-radius:9px;background:#2563eb;color:#fff;font:600 14px inherit;
cursor:pointer}}button:hover{{background:#1d4ed8}}.err{{background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;
padding:9px 11px;border-radius:8px;font-size:13px;margin:0 0 16px}}.back{{display:block;text-align:center;
margin-top:18px;color:#2563eb;text-decoration:none;font-size:13px}}
</style></head><body><form class="card" method="post" action="/admin-login">
<h1>管理员登录</h1><p class="sub">本地管理员账号，仅限门户管理使用</p>{notice}
<input type="hidden" name="_csrf" value="{html.escape(csrf, quote=True)}">
<label>账号<input name="username" value="{html.escape(username, quote=True)}"
 autocomplete="username" required autofocus></label>
<label>密码<input name="password" type="password" autocomplete="current-password" required></label>
<button type="submit">登录</button>
<a class="back" href="/start">返回院 SSO 登录</a></form></body></html>"""


def render_start_page(sso_base: str) -> str:
    login_win_url = f"{sso_base.rstrip('/')}/index_v/index.html"
    login_win_js = json.dumps(login_win_url, ensure_ascii=False)
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 · 统一门户</title><style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;background:#f2f5fb;
font:15px/1.65 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#0f172a}}
.auth{{max-width:760px;margin:64px auto 0;padding:0 22px}}
.auth-head{{text-align:center;margin-bottom:28px}}.auth-head h1{{font-size:26px;margin:0 0 8px}}
.auth-head p{{margin:0;color:#526176;font-size:14px}}
.auth-options{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
.opt{{display:flex;gap:14px;align-items:center;text-align:left;padding:22px 20px;border-radius:18px;
background:#fff;color:#0f172a;border:1px solid #dfe6f1;box-shadow:0 10px 30px rgba(15,23,42,.06);
cursor:pointer;transition:border-color .18s,box-shadow .18s}}
.opt:hover{{border-color:#2563eb;box-shadow:0 14px 34px rgba(15,23,42,.10)}}
.opt-ico{{width:44px;height:44px;flex:0 0 auto;border-radius:13px;display:grid;place-items:center;
font-size:20px;font-weight:700;color:#fff;background:linear-gradient(135deg,#2563eb,#7c3aed)}}
.alt .opt-ico{{background:linear-gradient(135deg,#0284c7,#0891b2)}}
.opt-title{{font-weight:650;font-size:15px}}.opt-desc{{color:#526176;font-size:12.5px;margin-top:3px}}
.hint{{text-align:center;color:#526176;font-size:13px;margin-top:20px}}
.admin-wrap{{text-align:center;margin:20px 0 6px}}
.admin-link{{display:inline-flex;align-items:center;padding:9px 18px;border:1px solid #cfd9e8;
border-radius:9px;background:#fff;color:#2563eb;text-decoration:none;font-size:13px}}
.foot{{text-align:center;color:#64748b;font-size:12px;margin-top:16px;padding-bottom:32px}}
.auth-loading{{position:fixed;inset:0;display:none;place-items:center;background:rgba(15,23,42,.38);backdrop-filter:blur(2px)}}
.auth-loading.on{{display:grid}}.box{{background:#fff;padding:24px 32px;border-radius:14px;text-align:center;
box-shadow:0 18px 40px rgba(15,23,42,.18)}}
.spinner{{width:28px;height:28px;margin:0 auto 10px;border:3px solid #dbe4f0;border-top-color:#2563eb;
border-radius:50%;animation:spin .8s linear infinite}}
@keyframes spin{{to{{transform:rotate(360deg)}}}}
@media(max-width:720px){{.auth-options{{grid-template-columns:1fr}}}}
</style></head><body>
<section class="auth">
  <div class="auth-head">
    <h1>登录统一门户</h1>
    <p>院 MSSO 单点登录 · 一次登录，通行所有接入系统</p>
  </div>
  <div class="auth-options">
    <button class="opt" onclick="tryExisting()">
      <div class="opt-ico">✓</div>
      <div><div class="opt-title">我已登录院办公网</div>
           <div class="opt-desc">在弹窗里快速验证，不会离开门户</div></div>
    </button>
    <button class="opt alt" onclick="openLogin()">
      <div class="opt-ico">↗</div>
      <div><div class="opt-title">还没登录院办公网</div>
           <div class="opt-desc">打开院网登录，完成后自动进入</div></div>
    </button>
  </div>
  <p class="hint" id="hint">登录完成后本页会自动进入，不需要手动刷新。</p>
</section>
<div class="admin-wrap"><a class="admin-link" href="/admin-login">管理员登录</a></div>
<div class="foot">MSSO 单点登录 · 统一门户</div>
<div class="auth-loading" id="loading" role="status" aria-live="polite">
  <div class="box"><div class="spinner"></div><p id="loading-text">正在登录…</p></div>
</div>
<script>
var timer = null, frame = null, popup = null, mode = '', armed = 0, busy = false, ticks = 0;
function hint(text){{ document.getElementById('hint').textContent = text; }}
function loading(text){{
  document.getElementById('loading-text').textContent = text || '正在登录…';
  document.getElementById('loading').classList.add('on');
}}
function idle(){{ document.getElementById('loading').classList.remove('on'); }}
function cleanup(){{ if (timer) {{ clearInterval(timer); timer = null; }} }}
function who(){{
  if (busy) return; busy = true;
  fetch('/api/whoami', {{cache:'no-store'}}).then(function(r){{
    if (r.ok) {{
      cleanup();
      loading('登录成功，正在进入门户…');
      try {{ if (popup && !popup.closed) popup.close(); }} catch (e) {{}}
      location.replace('/#services/all');
    }}
  }}).catch(function(){{}}).then(function(){{ busy = false; }});
}}
function watch(){{
  cleanup(); ticks = 0; armed = Date.now();
  if (!frame) {{
    frame = document.createElement('iframe');
    frame.style.display = 'none';
    document.body.appendChild(frame);
  }}
  timer = setInterval(function(){{
    ticks += 1;
    if (popup && popup.closed) {{
      cleanup();
      if (mode === 'login') {{ goTop(); }}
      else {{ idle(); hint('没有检测到院网登录，请点右侧“还没登录院办公网”。'); }}
      return;
    }}
    who();
    if (Date.now() - armed > 2000 && ticks < 40) {{ frame.src = '/sso/begin?_=' + Date.now(); }}
  }}, 2500);
}}
function tryExisting(){{
  mode = 'check';
  popup = window.open('/sso/begin', 'mssocheck', 'width=560,height=680');
  if (!popup) {{ hint('弹窗被拦截，正在用当前页尝试登录…'); loading('正在跳转院网登录…'); location.href = '/sso/begin'; return; }}
  hint('正在验证院网会话，稍等…');
  loading('正在验证院网登录状态…');
  watch();
}}
function openLogin(){{
  mode = 'login';
  popup = window.open({login_win_js}, 'mssologin', 'width=1180,height=820');
  if (!popup) {{ hint('弹窗被拦截了，请允许弹窗后再试。'); idle(); return; }}
  hint('已打开院网登录窗口，登录完成后本页会自动进入。');
  loading('请在院网登录窗口中完成登录，完成后会自动进入门户…');
  watch();
}}
function goTop(){{
  armed = 0;
  cleanup();
  loading('院网登录已完成，正在进入门户…');
  requestAnimationFrame(function(){{
    setTimeout(function(){{ location.href = '/sso/begin'; }}, 80);
  }});
}}
window.addEventListener('focus', function(){{
  if (mode === 'login' && armed && Date.now() - armed > 5000) {{ goTop(); return; }}
  who();
}});
</script></body></html>"""


def render_platform_login_page(platform: str, back_url: str) -> str:
    name = PLATFORM_DISPLAY_NAMES[platform]
    config = {
        "platform": platform,
        "name": name,
        "prepareUrl": f"/sso/{platform}/prepare",
        "returnUrl": back_url,
    }
    config_json = json.dumps(config, ensure_ascii=False).replace("<", "\\u003c")
    safe_name = html.escape(name)
    safe_back = html.escape(back_url, quote=True)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>登录{safe_name} · 统一门户</title>
  <link rel="stylesheet" href="/sso-assets/auth.css">
  <script id="platform-config" type="application/json">{config_json}</script>
  <script src="/sso-assets/platform-login.js" defer></script>
</head>
<body>
  <main class="wrap"><section class="auth account" aria-labelledby="title">
    <div class="auth-head">
      <span class="brand">AI4S · 农业科研共享平台</span>
      <h1 id="title">登录{safe_name}</h1>
      <p>院网统一身份认证</p>
    </div>
    <div class="identity">
      <div class="status" id="status" data-state="ready" role="status" aria-live="polite" aria-atomic="true">
        <p id="hint">使用院网身份登录{safe_name}</p>
        <span id="request-id" class="request-id" hidden></span>
      </div>
      <p class="help">点击下方按钮继续。院网登录状态有效时，无需重复输入账号密码。</p>
      <div class="identity-actions">
        <button class="primary" id="retry" type="button">使用 OIDC 登录</button>
        <a class="text-button" id="cancel" href="{safe_back}">返回门户</a>
      </div>
    </div>
    <noscript><p class="status">请启用浏览器 JavaScript 后继续登录。</p></noscript>
  </section></main>
  <footer>院 MSSO 单点登录 · 统一门户</footer>
</body>
</html>"""
