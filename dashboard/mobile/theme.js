/* Apply an explicit reader theme before the stylesheet loads. */
(() => {
  'use strict';
  // Android can request its switch button before deferred mobile.js runs.
  if (location.pathname !== '/reader-pane') {
    window.OrreryComputers = {bind() { this.requested = true; }};
  }
  const key = 'orrery.mobile.theme.v1';
  const root = document.documentElement;
  if (location.pathname === '/reader-pane') root.dataset.readerPane = '';
  const sizeKey='orrery.mobile.reader-size';
  function textSize(percent){
    if(percent)try{localStorage.setItem(sizeKey,String(percent));}catch(_){}
    else try{percent=Number(localStorage.getItem(sizeKey));}catch(_){}
    percent=[90,100,110,120,130,140,150].includes(percent)?percent:100;
    root.style.setProperty('--reader-scale',String(percent/100));
    return percent;
  }
  textSize();
  const light = window.AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables;
  const themeColor = document.querySelector('meta[name="theme-color"]');
  const darkCanvas = themeColor.content;
  const system=matchMedia('(prefers-color-scheme: light)');
  let mode='dark', theme;
  try {
    mode=localStorage.getItem(key)||'dark';
  } catch (_) {
    // A browser may disable storage. The current page can still switch themes.
  }

  function apply() {
    theme=(mode==='auto'?system.matches:mode==='light')?'light':'dark';
    for (const [property, value] of Object.entries(light)) {
      if (theme === 'light') root.style.setProperty(property, value);
      else root.style.removeProperty(property);
    }
    root.dataset.colorTheme = theme;
    document.querySelector('meta[name="color-scheme"]').content = theme;
    themeColor.content = theme === 'light' ? light['--bg'] : darkCanvas;
    const button = document.getElementById('mobile-theme');
    if (!button) return;
    document.querySelector('.mobile-brand img').src = theme === 'light' ? '/assets/orbit-light.svg' : '/assets/orbit.svg';
    const label = theme === 'dark' ? 'Use light theme' : 'Use dark theme';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.querySelector('use').setAttribute('href', theme === 'dark' ? '#icon-sun' : '#icon-moon');
  }

  apply();
  window.addEventListener('storage', event => {
    if(event.key===sizeKey)textSize();
    if (event.key !== key) return;
    mode = event.newValue || 'dark';
    apply();
  });
  function set(value){
    mode=value;
    try{localStorage.setItem(key,mode);}catch(_){}
    apply();
  }
  window.OrreryMobileTheme={set,textSize,get mode(){return mode;}};
  system.addEventListener?.('change',apply);
  document.addEventListener('DOMContentLoaded', () => {
    apply();
    document.getElementById('mobile-theme').addEventListener('click',()=>set(theme==='dark'?'light':'dark'));
  }, {once: true});
})();
