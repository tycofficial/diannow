// Only an old, partially cached page asks for this classic script. The Pro
// entry loads its own versioned modules and never references this script.
(() => {
  const script = document.currentScript
  if (!script?.src || window.__proLanding || document.querySelector('script[type="module"][src*="/assets/pro-"]')) return
  const home = new URL('../', script.src)
  if (home.origin !== location.origin || !['','index.html','wifi/','wifi/index.html']
      .some(path => home.pathname+path===location.pathname)) return
  window.__proLanding = true
  const stamp = 'diannow-pro-home'
  function recover() {
    const show = () => {
      if (document.getElementById('pro-reload')) return
      const box = document.createElement('div')
      box.id = 'pro-reload'
      box.setAttribute('role','alert')
      box.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:#14161a;color:#fff;display:grid;place-content:center;padding:22px;gap:16px;font:16px system-ui'
      box.append('页面资源未加载完整，请重新打开原网址。')
      const retry = document.createElement('button')
      retry.textContent = '重新加载 Diannow Pro'
      retry.style.cssText = 'font:inherit;background:#ceefd9;color:#143124;border:0;border-radius:8px;padding:12px 18px;cursor:pointer'
      retry.onclick = () => { retry.disabled=true; load(true).finally(()=>{retry.disabled=false}) }
      box.append(retry)
      document.body.append(box)
    }
    if (document.body) show()
    else document.addEventListener('DOMContentLoaded',show,{once:true})
  }
  async function load(manual) {
    const stop = new AbortController()
    const timeout = setTimeout(()=>stop.abort(),7500)
    try {
      if (!manual) {
        // Avoid a reload loop on a CDN still returning the old document.
        if (Date.now() - Number(sessionStorage.getItem(stamp)||0) < 45000) return recover()
        sessionStorage.setItem(stamp,String(Date.now()))
      }
      const page = await fetch(home,{cache:'reload',credentials:'omit',redirect:'error',signal:stop.signal})
      if (!page.ok || !(await page.text()).includes('assets/pro-')) return recover()
      if (location.href===home.href) location.reload()
      else location.replace(home.href)
    } catch { recover() }
    finally { clearTimeout(timeout) }
  }
  load(false)
})()
