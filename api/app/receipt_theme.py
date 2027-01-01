"""Shared thermal-printer receipt CSS tokens and theme toggle for server-rendered HTML pages.

Strict two-colour palette: ink (#14213D) and paper (#F5F0E6) plus tints only.
Dark mode swaps ink and paper, follows prefers-color-scheme, and honours the saved toggle.
"""

from __future__ import annotations

THEME_INIT_SCRIPT = """<script>
(function(){try{var s=localStorage.getItem("shorttrace-theme");
if(s==="dark"||s==="light"){document.documentElement.dataset.theme=s;}}catch(e){}})();
</script>"""

THEME_TOGGLE_SCRIPT = """<script>
(function(){
  var btn=document.getElementById("rcpt-theme-toggle");
  if(!btn)return;
  function cur(){
    var s=document.documentElement.dataset.theme;
    if(s==="dark"||s==="light")return s;
    return window.matchMedia&&window.matchMedia("(prefers-color-scheme: dark)").matches
      ?"dark":"light";
  }
  function sync(){
    var dark=cur()==="dark";
    btn.textContent=dark?"LIGHT":"DARK";
    btn.setAttribute("aria-pressed",dark?"true":"false");
    btn.setAttribute("aria-label",dark?"Switch to light mode":"Switch to dark mode");
  }
  btn.addEventListener("click",function(){
    var next=cur()==="dark"?"light":"dark";
    document.documentElement.dataset.theme=next;
    try{localStorage.setItem("shorttrace-theme",next);}catch(e){}
    sync();
  });
  sync();
})();
</script>"""

THEME_TOGGLE_BUTTON = (
    '<button id="rcpt-theme-toggle" type="button" class="theme-btn" '
    'aria-pressed="false" aria-label="Switch to dark mode">DARK</button>'
)

SHARED_RECEIPT_CSS = """
    :root {
      --ink: #14213d;
      --paper: #f5f0e6;
      --backdrop: color-mix(in srgb, var(--paper) 90%, var(--ink));
      --ink-80: color-mix(in srgb, var(--ink) 80%, var(--paper));
      --ink-60: color-mix(in srgb, var(--ink) 60%, var(--paper));
      --ink-30: color-mix(in srgb, var(--ink) 30%, var(--paper));
      --ink-18: color-mix(in srgb, var(--ink) 18%, var(--paper));
      --ink-10: color-mix(in srgb, var(--ink) 10%, var(--paper));
      --ink-06: color-mix(in srgb, var(--ink) 6%, var(--paper));
      --font-sans: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      --font-mono: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
      color-scheme: light;
    }
    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="light"]) {
        --ink: #f5f0e6;
        --paper: #14213d;
        --backdrop: color-mix(in srgb, var(--paper) 92%, var(--ink));
        color-scheme: dark;
      }
    }
    :root[data-theme="dark"] {
      --ink: #f5f0e6;
      --paper: #14213d;
      --backdrop: color-mix(in srgb, var(--paper) 92%, var(--ink));
      color-scheme: dark;
    }
    :root[data-theme="light"] {
      --ink: #14213d;
      --paper: #f5f0e6;
      --backdrop: color-mix(in srgb, var(--paper) 90%, var(--ink));
      color-scheme: light;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--font-sans);
      background: var(--backdrop);
      color: var(--ink);
      line-height: 1.5;
      overflow-x: hidden;
    }
    a { color: var(--ink); text-underline-offset: 2px; }
    :focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
    main { max-width: 38rem; margin: 0 auto; padding: 1.15rem 0.9rem 2.5rem; }
    .topbar {
      display: flex; align-items: center; justify-content: space-between;
      gap: 0.5rem; padding-bottom: 0.65rem; margin-bottom: 0.9rem;
      border-bottom: 1.5px dashed var(--ink-30);
    }
    .brand {
      font-family: var(--font-mono); font-size: 1.15rem; font-weight: 800;
      letter-spacing: 0.04em; text-transform: uppercase; text-decoration: none;
      color: var(--ink);
    }
    .theme-btn {
      font-family: var(--font-mono); font-size: 0.72rem; font-weight: 700;
      letter-spacing: 0.08em; text-transform: uppercase; padding: 0.3rem 0.55rem;
      background: var(--paper); color: var(--ink); border: 1.5px solid var(--ink);
      border-radius: 2px; cursor: pointer;
    }
    .theme-btn:hover { background: var(--ink-10); }
    .card {
      position: relative;
      background: var(--paper);
      border: 1px solid var(--ink-30);
      border-bottom: 0;
      border-radius: 2px 2px 0 0;
      padding: 1rem 1rem 1.25rem;
      margin-bottom: 1.35rem;
    }
    .card::after {
      content: "";
      position: absolute; left: -1px; right: -1px; bottom: -8px; height: 8px;
      background:
        linear-gradient(135deg, var(--paper) 50%, transparent 50%) 0 0 / 12px 8px repeat-x,
        linear-gradient(-135deg, var(--paper) 50%, transparent 50%) 0 0 / 12px 8px repeat-x;
      filter: drop-shadow(0 1px 0 var(--ink-30));
      pointer-events: none;
    }
    .stamp {
      display: inline-block;
      font-family: var(--font-mono); font-size: 0.72rem; font-weight: 700;
      letter-spacing: 0.08em; text-transform: uppercase;
      padding: 0.18rem 0.5rem; border-radius: 2px;
      border: 1.5px solid var(--ink); background: var(--ink-10); color: var(--ink);
      margin-bottom: 0.55rem;
    }
    .stamp-solid { background: var(--ink); color: var(--paper); }
    h1 { font-size: 1.15rem; margin: 0 0 0.45rem; overflow-wrap: anywhere; }
    .dest {
      font-family: var(--font-mono); font-size: 0.82rem; color: var(--ink-80);
      word-break: break-all; margin: 0 0 0.4rem;
    }
    .meta {
      font-family: var(--font-mono); font-size: 0.76rem; color: var(--ink-60);
      margin-bottom: 0.3rem; font-variant-numeric: tabular-nums;
    }
    .excerpt {
      font-family: var(--font-mono); font-size: 0.86rem;
      padding: 0.6rem 0.7rem; margin-top: 0.5rem; border-radius: 2px;
      word-break: break-word; overflow-wrap: anywhere;
    }
    .excerpt p { margin: 0; }
    .excerpt.before {
      background: var(--ink-06); border: 1px dashed var(--ink-30);
      border-left: 3px dashed var(--ink-60);
    }
    .excerpt.after {
      background: var(--ink-10); border: 1px solid var(--ink-30);
      border-left: 3px solid var(--ink);
    }
    mark.del {
      background: var(--ink-18); color: var(--ink);
      text-decoration: line-through; text-decoration-thickness: 1.5px;
      padding: 0 3px; border-radius: 2px;
    }
    mark.ins {
      background: var(--ink); color: var(--paper); font-weight: 600;
      padding: 0 3px; border-radius: 2px;
    }
    ul { margin: 0.5rem 0 0; padding-left: 1.25rem; font-family: var(--font-mono); }
    li { margin-bottom: 0.4rem; font-size: 0.86rem; }
    .actions { display: grid; gap: 0.6rem; margin-top: 1rem; }
    .btn-primary {
      display: block; text-align: center; padding: 0.75rem 1rem; border-radius: 2px;
      background: var(--ink); color: var(--paper); border: 1.5px solid var(--ink);
      font-family: var(--font-mono); font-size: 0.88rem; font-weight: 700;
      letter-spacing: 0.04em; text-transform: uppercase; text-decoration: none;
      cursor: pointer; width: 100%;
    }
    .btn-secondary {
      display: block; text-align: center; padding: 0.65rem 1rem; border-radius: 2px;
      background: var(--paper); color: var(--ink); border: 1.5px solid var(--ink);
      font-family: var(--font-mono); font-size: 0.84rem; font-weight: 700;
      text-decoration: none; cursor: pointer; width: 100%;
    }
    .btn-danger { border-style: dashed; background: var(--ink-06); }
    label { display: block; font-weight: 600; margin-bottom: 0.35rem; }
    input {
      width: 100%; padding: 0.62rem 0.72rem; font-family: var(--font-mono);
      font-size: 0.94rem; border: 1.5px solid var(--ink-60); border-radius: 2px;
      background: var(--paper); color: var(--ink); margin-bottom: 0.75rem;
    }
    .error {
      font-family: var(--font-mono); font-size: 0.84rem; padding: 0.6rem 0.7rem;
      background: var(--ink-10); border: 1.5px solid var(--ink);
      border-left: 4px solid var(--ink); margin: 0 0 0.75rem;
    }
    footer {
      margin-top: 1.25rem; padding-top: 0.75rem; border-top: 1px dashed var(--ink-30);
      font-family: var(--font-mono); font-size: 0.76rem; color: var(--ink-60);
    }
"""
